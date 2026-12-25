# shell-form-guard.ps1 , PreToolUse guard on the Bash and PowerShell tools.
# Windows mirror of shell-form-guard.sh. Same rules, same scope, same limits;
# the .sh header carries the full rule-by-rule rationale and is the one to
# read. Keep the two in step: a rule that fires on one platform and not the
# other is a hole that only shows up on the machine you are not using.
#
# WHY: some shell FORMS can never match a permission allowlist entry, however
# correct that entry is, because the matcher treats a newline, a chain or a
# redirect as a command separator. Every one of those forms costs the owner a
# click that no settings change can ever retire. This hook refuses the forms
# instead, and tells the session what to write instead.
#
# DECLARED SCOPE, enumerated, never inferred:
#   reads   : stdin (the PreToolUse JSON payload)
#   writes  : NOTHING. No file, no network, no state.
#   decides : "deny" only, on the syntactic forms numbered 1-20 in the .sh
#             mirror, and no others. Numbers are stable and are cited by
#             docs/command-forms.md and rules/claude/permission-loops.md; rule 3 is
#             RETIRED (a bare `cd` is free) and its number is deliberately not
#             reused.
# It can NEVER approve, allow, or suppress a prompt. That pattern is
# permanently forbidden: a hook that answers prompts is how an autonomous
# setup gets its whole fleet flagged. A denial is not an approval bypass: it
# stops the call and tells the session to rewrite the command, which is work
# the session does, not work the owner clicks.
# The correct spelling of every allowed form is docs/command-forms.md.
#
# FAIL-OPEN by construction: any parse error, missing field, or unexpected
# exception exits 0 with no output, which is "no opinion". A crashing
# PreToolUse hook must never be able to block a shell.

try {
    $raw = [Console]::In.ReadToEnd()
    if ([string]::IsNullOrWhiteSpace($raw)) { exit 0 }

    $payload = $raw | ConvertFrom-Json
    $command = $payload.tool_input.command
    if ([string]::IsNullOrWhiteSpace($command)) { exit 0 }

    # Rule 8 needs to know which shell tool is being called. If the field is
    # absent, rule 8 simply does not fire: no opinion, never a wrong deny.
    $toolName = ""
    if ($payload.tool_name) { $toolName = [string]$payload.tool_name }

    # Quoted spans are stripped before the chain check: a `&&` inside a commit
    # message or a grep pattern is TEXT, not a chain, and blocking it is a
    # false positive. Caught by this guard blocking its own commit.
    $unquoted = [regex]::Replace($command, '"[^"]*"', '')
    $unquoted = [regex]::Replace($unquoted, "'[^']*'", '')

    # First word, after any leading VAR=value env assignments.
    $head = [regex]::Replace($command.Trim(), '^(\s*[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+', '')
    $first = ($head -split '\s+')[0]
    if ($null -eq $first) { $first = "" }
    # A token carrying a path separator is an absolute or relative invocation,
    # not a bare one. Only bare names are checked below.
    $bare = ""
    if ($first -notmatch '[/\\]') { $bare = ($first -replace '(?i)\.exe$', '').ToLower() }

    # wsl is a WRAPPER, so a rule that keys on the first word sees the launcher
    # and not the command that actually runs.
    #
    # WHICH RULES APPLY INSIDE WSL, AND WHY IT IS NOT ALL OF THEM. Most rules
    # here exist because a form MATCHES NO ENTRY and therefore costs a click.
    # Inside wsl that premise is false when the wrapper itself is blanket
    # allowed: a bare interpreter, an npm with no prefix, or a bash <script>
    # all run silent. Firing those rules inside wsl would be a false block,
    # which is worse than the hole, so they deliberately do NOT fire. What
    # survives is the family that was never about clicks: reaching for the
    # WRONG TOOL (rule 12, which costs a round trip and returns worse answers
    # than the Grep tool) and rewriting a file nobody read (rule 15). Rules 1,
    # 2, 7, 10, 11, 13 and 18 already scan the whole command string, so they
    # were never fooled by the wrapper.
    function Get-InnerTokens([string[]]$toks) {
        if ($toks.Count -eq 0 -or ($toks[0] -replace '(?i)\.exe$', '').ToLower() -ne 'wsl') {
            return @{ Tokens = $toks; Wrapped = $false }
        }
        $rest = @($toks[1..($toks.Count - 1)])
        $valued = @('-d', '--distribution', '-u', '--user', '--cd', '--shell-type')
        while ($rest.Count -gt 0) {
            $t = $rest[0]
            if ($valued -contains $t) {
                if ($rest.Count -le 2) { $rest = @() } else { $rest = @($rest[2..($rest.Count - 1)]) }
            } elseif ($t.StartsWith('-') -or $t -eq 'env' -or $t -match '^[A-Za-z_][A-Za-z0-9_]*=') {
                if ($rest.Count -le 1) { $rest = @() } else { $rest = @($rest[1..($rest.Count - 1)]) }
            } else {
                break
            }
        }
        return @{ Tokens = $rest; Wrapped = $true }
    }

    $unwrapped = Get-InnerTokens @($head -split '\s+' | Where-Object { $_ -ne '' })
    $wslWrapped = $unwrapped.Wrapped
    $innerFirst = ""
    if ($unwrapped.Tokens.Count -gt 0) { $innerFirst = $unwrapped.Tokens[0] }
    $innerBare = ""
    if ($innerFirst -notmatch '[/\\]') { $innerBare = ($innerFirst -replace '(?i)\.exe$', '').ToLower() }

    $reasons = @()
    if ($command -match "`n") {
        $reasons += "it spans multiple lines, and the permission matcher treats a newline as a command separator, so the trailing lines match no allowlist entry"
    }
    # `||` ADDED 2026-09-16, closing a DRIFT from the .sh, which has checked both
    # since it was written. Measured by running tools/guard-test.py on the PC for
    # the first time: `false || true` was ALLOWED here and denied on the Mac. The
    # PC is the executor, so the half of the fleet that runs every driver had the
    # weaker guard, and nothing said so because this file had never been tested
    # on Windows at all (the test invoked the .sh by path, which Windows cannot
    # execute).
    if ($unquoted.Contains("&&") -or $unquoted.Contains("||")) {
        $reasons += "it chains with && or || , so the matcher sees sub-commands that match no allowlist entry"
    }
    # Rule 3 RETIRED: a bare `cd` is free and is wanted. The chain that used to
    # follow it is still denied by rules 1/2/6/7.
    if (@("python", "python3", "py", "pytest", "pip", "pip3") -contains $bare -and $command -notmatch '-m\s+venv\b') {
        $reasons += "it invokes a bare $bare , and the allowlisted form is the ABSOLUTE venv interpreter path (docs/command-forms.md)"
    }
    if ($bare -eq "npm" -and -not $command.Contains("--prefix")) {
        $reasons += "it invokes npm with no --prefix , so it depends on the cwd and matches no entry (use npm --prefix <absolute repo path> run <script>)"
    }
    if ($unquoted.Contains(";")) {
        $reasons += "it chains with ; , so the matcher sees sub-commands that match no allowlist entry (one command per tool call)"
    }
    # Rules 22-24, 2026-09-27: three forms that prompted the owner on ONE day although
    # the cmdlet itself is allowlisted (tools/prompt-report.py). No entry fixes any.
    if ($command -match ':\$(true|false)\b') {
        $reasons += "it passes a flag value like -Confirm:`$false , and any dollar sigil makes the command one the matcher cannot resolve, so it prompts even though the cmdlet is allowlisted. DROP IT: Remove-Item on a file does not ask for confirmation, and Remove-Item <absolute path> is already allowed"
    }
    if ($command.TrimStart().StartsWith("(")) {
        $reasons += "it starts with ( , a property read like (Get-Item X).LastWriteTime , which matches no allowlist entry. Use Get-Item <path> | Select-Object LastWriteTime"
    }
    if ($command -match '[A-Za-z]:[\\/][^\s,]*["'']?\s*,\s*["'']?[A-Za-z]:[\\/]') {
        $reasons += "it passes two PATHS separated by a comma, and the matcher reads the text after a comma as its own command, so it matches nothing. One path per call"
    }
    # Strip chains first, then REDIRECTIONS (`2>&1`, `>&2`, `&>file`). What is
    # left is a genuine call operator or background job. A redirection is not
    # an `&` operator and denying it AS ONE is a false positive (caught live).
    # Redirecting into a FILE is rule 18, decided separately.
    $amp = $unquoted.Replace("&&", "").Replace(">&", "").Replace("&>", "")
    if ($amp.Contains("&")) {
        $reasons += "it uses a single & , which the parser reads as an operator rather than part of a command string, so no allowlist entry can ever match it (call the absolute path directly)"
    }
    if (@("powershell", "pwsh", "cmd") -contains $bare) {
        $reasons += "it wraps the real work in a $bare -Command/-c string, which can never match an allowlist entry (the entries are written against the INNER command) and which hides any inner ; chain from this guard inside a quoted span. Run the inner command directly on the PowerShell tool, or use Glob to find files and Grep or Read to inspect them"
    }
    # Rule 21. An interpreter handed INLINE CODE (-c, -Command), at ANY spelling.
    # Rules 4 and 9 denied this already but keyed on $bare, which is blank above
    # for any token carrying a path separator, so the ABSOLUTE spelling of the
    # identical form slipped past the whole guard and prompted the owner on
    # C:\...\Python313\python.exe -c "import json,os,subprocess; root=..."
    # No entry can fix it: the allowlisted interpreter forms are -m <module> and
    # a NAMED SCRIPT, and the inner ; chain hides from rule 7 inside the quoted
    # payload while the permission matcher still splits the string on it.
    # Basename, so python / python.exe / C:\...\python.exe are ONE rule. Flag is
    # looked for in $unquoted, so a -c inside a payload or pattern is text.
    #
    # THE FLAG MATCH IS CASE-SENSITIVE FOR `-c` AND ONLY FOR `-c`, fixed here
    # 2026-09-16 to match the .sh, which has been right since 2026-09-04.
    # `(?i)` over the whole alternation made `-C` match, and `-C` IS GIT'S
    # REPOSITORY FLAG, used by nearly every command this repo runs. So
    # `python pc.py run git -C <repo> log` was DENIED on the PC and allowed on
    # the Mac. The .sh carries the same fixture ("git -C via interpreter") and
    # the comment explaining it; this file had the bug the comment describes.
    # `-Command` stays case-insensitive, because PowerShell's own flag is.
    $inlineInterp = ""
    if ($first) { $inlineInterp = ((($first -split '[/\\]')[-1]) -replace '(?i)\.exe$', '').ToLower() }
    $inlineFlag = ($unquoted -cmatch '(^|\s)-c(\s|$)') -or ($unquoted -match '(?i)(^|\s)-command(\s|$)')
    if ((@("python", "python3", "py", "node", "ruby", "perl", "bash", "sh", "zsh", "powershell", "pwsh", "cmd") -contains $inlineInterp) -and $inlineFlag) {
        $reasons += "it hands INLINE CODE to $inlineInterp with -c/-Command, which matches no allowlist entry at any path spelling: the allowed interpreter forms are -m <module> and a named script. An inner ; chain also hides from the chain rule inside the quoted payload while the permission matcher still splits on it. A question about a file is the Read, Grep or Glob tool, none of which can ever prompt; if it is genuinely a script, put it in a file and invoke that file"
    }
    # Rule 10. Checked against the WHOLE command, not $unquoted: the entire
    # point is that it hides inside a quoted argument, where it still leaves a
    # dollar the matcher cannot resolve.
    if ($command.Contains('\$')) {
        $reasons += "it contains a backslash-escaped dollar , which is not the escape either shell here uses (PowerShell escapes with a backtick, Bash wants single quotes for a literal dollar) and which leaves a dollar sigil the permission matcher cannot resolve, so it cannot prove the command read-only and cannot prefix-match an entry. Observed twice: one dialog offered no Always allow at all, and the other prompted on a bare grep. Use single quotes, or drop the sigil from the text"
    }
    # Rule 11. Whole command, same reasoning as rule 10: the escape is usually
    # inside a path argument, and the harness labels it out loud.
    if ($command -match '\\[ \t]') {
        $reasons += "it contains a backslash-escaped space or tab , which the harness itself flags as 'Contains backslash-escaped whitespace' and which leaves a command string the matcher cannot resolve, so no allowlist entry can ever match it, and those dialogs offer no Always allow. No allowed form needs an escaped space: built-in read-only commands like git, tail, ls and grep are FREE when invoked BARE, and 'absolute paths' means the path ARGUMENTS, never an invented absolute path to the binary itself"
    }
    # Rule 12. Bash tool only, and the pipe is looked for in $unquoted so a `|`
    # inside a quoted regex is TEXT, not a pipeline. PowerShell is deliberately
    # excluded: its Get-* | Select-Object form is allowlistable and silent.
    # Rule 13. `git commit` with no standalone `--` pathspec separator. Checked
    # on $unquoted so a commit MESSAGE mentioning "commit" or "--" is not the
    # trigger. `--amend` is carved out: docs/command-forms.md prescribes
    # `git commit --amend -F <file>` for a message body, which has no pathspec.
    # `--no-edit` is carved out too, because it is the only legal way to
    # CONCLUDE A MERGE: git refuses a partial commit while MERGE_HEAD exists
    # ("fatal: cannot do a partial commit during a merge"), so there is no
    # pathspec spelling to rewrite to. The premise of the rule (a pathspec is
    # always available) is simply false mid-merge. The carve-out is narrow on
    # purpose: `--no-edit` is what concludes a merge, and a session using it to
    # sneak a plain commit past the guard would still be committing a tree it
    # just resolved by hand.
    if ($unquoted -match '(^|\s)commit(\s|$)' -and $unquoted -match '(^|\s)git(\s|$)|(^|\s)git\s' -and $unquoted -notmatch '\s--(\s|$)' -and $unquoted -notmatch '--amend' -and $unquoted -notmatch '--no-edit') {
        $reasons += "it runs git commit with no ' -- <path>' pathspec separator. Plain git commit commits the whole INDEX, including files another session staged, and several sessions share this working tree by design. That is how a permissions diff once shipped inside an unrelated commit. Use git -C <repo> commit -m '<one line>' -- <path> <path> (rules/claude/git-github.md)"
    }
    # Rule 14. A drive letter followed by DOUBLED separators (C:\\ or C:\\\\).
    # Whole command: the doubling is inside a path argument. Anchored on the
    # drive letter on purpose, so a UNC path (\\server\share, no drive letter)
    # and a quoted regex are not false positives.
    if ($command -match '[A-Za-z]:\\\\') {
        $reasons += "it contains a drive letter followed by DOUBLED backslashes (C:\\ or worse), which is JSON escaping that leaked into a real command. settings.json and settings.local.json are JSON, where \\ means ONE backslash, so a command copied out of either file has every separator doubled and matches no entry, however correct that entry is. A doubled AND a quadrupled spelling of one command have both been Always-allowed here and neither ever rematched, because a stored approval is keyed to the exact string. Type the path with single backslashes from docs/command-forms.md, and never copy a command out of a settings file"
    }
    # Rule 15. In-place stream edit (`sed -i`, `perl -pi`, `ruby -i`). Each
    # PIPELINE SEGMENT is checked on its own so a trailing `| grep -i x` after a
    # read-only `sed -n` is not a false positive: the -i must be an option of
    # the sed/perl/ruby invocation itself. Short-option CLUSTERS count
    # (`perl -pi -e`), and so does `-i.bak`.
    foreach ($seg in ($command -split '\|')) {
        $segToks = @((Get-InnerTokens @($seg.Trim() -split '\s+' | Where-Object { $_ -ne "" })).Tokens)
        if ($segToks.Count -lt 2) { continue }
        $prog = (($segToks[0] -split '[/\\]')[-1] -replace '(?i)\.exe$', '').ToLower()
        if (@("sed", "perl", "ruby") -notcontains $prog) { continue }
        $inPlace = $false
        foreach ($t in $segToks[1..($segToks.Count - 1)]) {
            if ($t -match '^-[A-Za-z]*i' -or $t.StartsWith("--in-place")) { $inPlace = $true }
        }
        if ($inPlace) {
            $reasons += "it edits a file IN PLACE with $prog , which is the wrong tool and always prompts. The harness says so itself ('sed command contains operations that require explicit approval'): sed is in the built-in read-only set only while its script writes nothing, so -i takes it straight back out. Editing a file is the Edit tool, which acceptEdits already covers and which can never prompt; and an in-place edit addressed by LINE NUMBER rewrites text no one read"
            break
        }
    }
    if (($toolName -eq "Bash" -or $wslWrapped) -and @("grep", "rg", "cat", "head", "tail", "find", "ls") -contains $innerBare -and $unquoted.Contains("|")) {
      if ($innerBare -eq "rg") {
        $reasons += "it shells out to ripgrep. THE GREP TOOL IS RIPGREP, so this is the same engine reached the long way round: it costs a round trip, it cannot prompt only because the wrapper is blanket-allowed, and it hands back a wall of text instead of structured matches. Use the Grep tool, which takes the same pattern plus glob, type, -A/-B/-C context, and output_mode=files_with_matches when you only need the file list"
      } else {
        $reasons += "it pipes $innerBare into another command to answer a question about file CONTENTS. Every stage may be free on its own and the pipeline still prompts, because the docs treat sort and sed as write-capable (sort -o writes a file) so an unquoted glob anywhere in the pipe forces a click. Use the Grep tool (search inside files), Read (one file) or Glob (find files): none of them can ever prompt"
      }
    }
    # Rule 22. Select-String PIPED into anything, on the PowerShell tool.
    # Searching inside files is the Grep tool: same engine, cannot prompt,
    # structured matches instead of text to reformat. The owner was prompted
    # 2026-08-21 on
    #   Select-String -Path "<file>" -Pattern "replace" | ForEach-Object { ... }
    # where Select-String IS allowlisted and ForEach-Object is not, and the
    # matcher requires every stage of a pipe to match independently. NO ENTRY is
    # wanted for the destination: a ForEach-Object script block is improvised
    # code, so an entry matching it would permit invoking any script text (rule
    # 16 reasoning). NARROW on purpose: only Select-String as the SOURCE of a
    # pipe. A bare Select-String is untouched, and so is
    # Get-ChildItem | Select-Object, which is allowlisted and verified silent.
    if ($toolName -eq "PowerShell" -and $unquoted -match '(?i)(^|\s)select-string\b[^|]*\|') {
        $reasons += "it pipes Select-String into another command to answer a question about file CONTENTS. Select-String is allowlisted but the destination stage is not, and the matcher requires every stage of a pipeline to match on its own, so the pipe prompts. No entry is wanted for a ForEach-Object script block either: that is improvised code, and an entry matching it would permit invoking any script text. Use the Grep tool, which is the same search engine, takes -n for line numbers plus glob/type filters and -A/-B/-C context, and can never prompt"
    }
    if ($toolName -eq "PowerShell" -and @("curl", "wget") -contains $bare) {
        $reasons += "it runs $bare on the PowerShell tool, where $bare is an ALIAS for Invoke-WebRequest and rejects curl flags outright, and where no allowlist entry covers it. Run the identical command on the Bash tool instead, which Bash(curl:*) already allows"
    }
    # Rule 16. PowerShell tool only: on Bash a leading `[` is the test builtin.
    if ($toolName -eq "PowerShell" -and $first.StartsWith("[")) {
        $reasons += "it starts with a .NET type literal, so it is improvised CODE rather than a command from docs/command-forms.md, and no allowlist entry can cover the family without permitting arbitrary script text (the entry for [scriptblock]::Create would allow building and invoking anything). To check a .ps1 parses, run tools/parse-check.ps1 <path> from the CLAUDE WORKBENCH (it is not in the memory bank; the allowlisted spelling is in docs/command-forms-windows.md) by its absolute path, which parses and never invokes; for a .sh use bash -n <path> on the Bash tool. To read a file use Read, to find one use Glob, to search one use Grep: none of those can ever prompt"
    }
    # Rule 17. Bash tool only. A flag after `bash` is exempt, which keeps the
    # allowed `bash -n <path>` syntax check working.
    $bt = @($head -split '\s+')
    if ($toolName -eq "Bash" -and $first -eq "bash" -and $bt.Count -gt 1 -and -not $bt[1].StartsWith("-")) {
        $reasons += "it runs a script as ``bash <path>``, which matches no entry: every script permission here is written as the script PATH itself, so putting ``bash`` in front makes the command string start with ``bash`` and match nothing. Invoke the script BARE by its absolute path instead. The ``bash -n <path>`` syntax check is unaffected"
    }
    # Rule 18. OUTPUT redirect to a FILE, both tools. Looked for in $unquoted so
    # a `>` inside a quoted commit message or grep pattern is TEXT. `2>&1` and
    # `>&2` fall out for free: the target class excludes `&`, so they match
    # nothing. INPUT redirection is untouched (allowed database-import forms
    # use it).
    $nullTargets = @('/dev/null', '$null', 'nul', 'con', '/dev/stdout', '/dev/stderr')
    $redirTargets = @()
    foreach ($m in [regex]::Matches($unquoted, '(?:\d?>>?|&>>?)\s*([^\s|;&<>]+)')) {
        if ($nullTargets -notcontains $m.Groups[1].Value.ToLower()) { $redirTargets += $m.Groups[1].Value }
    }
    if ($redirTargets.Count -gt 0) {
        $reasons += "it redirects output into a FILE, which prompts even when the bare command IS allowlisted, and an Always allow on one such command does not cover the next, because a stored approval is keyed to the EXACT string and output filenames change. No settings.json entry can retire this, and the form is not needed anyway: this tool already RETURNS stdout and stderr to the session, so run the command bare and read what comes back. If the real problem is that the output is LONG and the interesting line is hidden by the truncation in the middle, filter at the SOURCE instead of capturing everything. To put text in a file, use the Write tool. A null device target, 2>&1, >&2 and INPUT redirection are all still allowed"
    }

    # Rule 19. BASH tool only: an UNQUOTED Windows drive path (`C:\...`). Checked
    # in $unquoted, so a QUOTED backslash path is exempt: double quotes preserve
    # the separators in Git Bash, so that form at least runs (it still matches no
    # entry, but it is not broken). PowerShell is untouched: backslash is correct
    # there, and the identical command was verified silent on it.
    if ($toolName -eq "Bash" -and $unquoted -match '[A-Za-z]:\\') {
        $reasons += "it passes an UNQUOTED Windows path with BACKSLASHES on the Bash tool. Git Bash strips those backslashes before the command runs, so the form cannot work at all, whatever the permission list says: git answers ""cannot change to CUsersyouproject"". It also matches no allowlist entry, and NO ENTRY SHOULD BE ADDED, because that would bless a command that is already broken. Use the POSIX spelling on the Bash tool (/c/Users/...), which every entry here is written against. On the PowerShell tool the backslash spelling is the correct one and is never denied by this rule"
    }

    # Rule 20. A git command run INSIDE wsl against a /mnt/... path, which is the
    # Windows filesystem reached through the WSL bridge. That bridge can serve
    # STALE bytes, and git run that way has falsely reported a clean working
    # tree. The bridge is what makes the mistake reachable: every Windows repo
    # gains a second, worse spelling that looks fine.
    if ($wslWrapped -and $innerBare -eq "git" -and $command -match '/mnt/[A-Za-z]/') {
        $reasons += "it runs git INSIDE wsl against a /mnt/ path, which is the Windows filesystem seen through the WSL bridge. That bridge can serve STALE bytes: git run this way has reported a CLEAN working tree over files that were in fact modified, so the answer looks authoritative and is wrong. It also matches no git entry, since every one of them is written against a Windows or POSIX-on-Windows path. Run git on the WINDOWS side with the forms in docs/command-forms.md: git -C C:/Users/... on PowerShell, or git -C /c/Users/... on Bash. Reserve wsl git for repos that genuinely LIVE in the Linux filesystem"
    }

    # Rule 23. `intake` may never commit or push, full stop. Its own scope
    # (agents/intake.md) already said so in prose ("does not... commit, push,
    # or create another card"), and on 2026-08-28 a haiku run of it committed
    # and pushed a self-authored card to the shared branch anyway, under an
    # ambiguous "do the real job" framing, in the SAME turn it was told twice
    # not to (reports/personas/_LOG.md, "A HAIKU SUBAGENT COMMITTED AND
    # PUSHED..."). A written "does not" is not a boundary a model reliably
    # holds; this is the mechanical one. Keyed on `agent_type` from the
    # PreToolUse payload (present only inside a subagent call, doc-verified
    # 2026-08-28: https://code.claude.com/docs/en/hooks.md), so this can
    # never fire for the main thread or any other subagent, including ones
    # that legitimately commit (cleanup-crew, fast-lane).
    $agentType = ""
    if ($payload.agent_type) { $agentType = [string]$payload.agent_type }
    if ($agentType -eq "intake" -and $unquoted -match '(^|\s)git(\s|$)|(^|\s)git\s' -and $unquoted -match '(^|\s)(commit|push)(\s|$)') {
        $reasons += "the intake agent tried to $(if ($unquoted -match '\bpush\b') { 'push' } else { 'commit' }), which its own scope (agents/intake.md) forbids outright, it says plainly: does not commit, push, or create another card. This is not a permission gap to route around: write the order file and stop, the quarterback reviews and launches. If this order genuinely needs to ship, report that back instead of committing it yourself"
    }

    # Rule 24. ssh with FLAGS between `ssh` and the HOST. Every ssh permission
    # here is a PREFIX entry, `Bash(ssh <host>:*)`, so a flag in position 1 makes
    # the command string start `ssh -o ...` and match nothing, whatever the host
    # is. MEASURED TWICE as a real cost: it is one of the three named causes of
    # the 2026-09-02 Mac prompt storm (rules/claude/permission-loops.md, "Keep
    # ssh calls in the `ssh <host> <command>` shape"), and on 2026-09-14 a
    # quarterback ran `ssh -o ConnectTimeout=10 -o BatchMode=yes aibench uptime`
    # and cost the owner a click on the first minute of a session. The rule was written
    # down both times and held neither time, which is what makes it a mechanism
    # rather than a sentence: a rule that needs a session to remember it is a
    # wish (rules/shared/memory-integrity.md, fog of war).
    #
    # The timeout the flags were reaching for belongs in the CALLER, not the
    # command: tools/pc.py and tools/usage.py both bound the hang that way and
    # are the worked examples.
    if ($first -eq "ssh" -and $bt.Count -gt 1 -and $bt[1].StartsWith("-")) {
        $reasons += "it puts FLAGS between ``ssh`` and the HOST. Every ssh permission here is a PREFIX entry written as ``ssh <host>:*``, so a command starting ``ssh -o ...`` matches no entry at all and prompts every time, however safe the flags are. No entry can fix the family either, because the flags vary per call. Use the bare ``ssh <host> <command>`` shape, which the entries are written against; if you needed a timeout, bound it in the CALLER rather than on the command line (tools/pc.py and tools/usage.py both do). Measured as a prompt cause on 2026-09-02 and again on 2026-09-14"
    }

    # ------------------------------------------------------------------
    # Rules 25-28 were added 2026-09-14 from the ONLY honest record of what
    # actually prompted: the stored "always allow" clicks in
    # <cwd>/.claude/settings.local.json, 592 entries deep.
    #
    # THE CONTROL GROUP IS WHAT MAKES THIS EVIDENCE RATHER THAN OPINION.
    # Shapes this guard ALREADY covers appear ZERO times in that file:
    # `Get-Content` 0, `Select-String` piped 0. Shapes it did NOT cover
    # accounted for 56 clicks: object pipelines 26, Copy-Item 11, a quoted
    # Windows path as the Bash command 10, Import-Csv 9. A covered shape stops
    # reaching him; an uncovered one keeps billing him forever.
    # ------------------------------------------------------------------

    # Rule 25. A PowerShell pipeline whose stages include a SCRIPTBLOCK filter or
    # an aggregator. 26 clicks, the single largest cluster in the record, and
    # every one of them improvised: Get-Process | Where-Object { ... },
    # Import-Csv ... | Measure-Object, Get-ScheduledTask | Where-Object { ... }.
    #
    # Two independent reasons no entry can ever retire these, and both matter:
    #  - the matcher requires EVERY stage of a pipe to match on its own, and a
    #    `{ $_.x -eq 'y' }` scriptblock is improvised CODE, so an entry matching
    #    it would permit invoking arbitrary script text (rule 16 reasoning);
    #  - a stored approval is keyed to the EXACT string, and these strings carry
    #    a port range, a minute offset or a column name that changes every call.
    #    The record proves it: FOUR near-identical Get-NetTCPConnection lines
    #    differing only in the port ceiling, each its own click.
    #
    # NARROW DELIBERATELY: keyed on Where-Object / ForEach-Object /
    # Measure-Object / Group-Object, never on Select-Object or Format-Table
    # alone, because `Get-ChildItem | Select-Object` is allowlisted and VERIFIED
    # SILENT (rule 22's note). Blocking a form that already works would cost more
    # than the prompt does.
    if ($toolName -eq "PowerShell" -and $unquoted -match '\|' -and $unquoted -match '(?i)(^|\s|\|)\s*(where|foreach|measure|group)-object\b') {
        $reasons += "it builds an IMPROVISED QUERY in a PowerShell pipeline (Where-Object / ForEach-Object / Measure-Object / Group-Object). No allowlist entry can ever retire this shape, for two separate reasons: the matcher requires every stage of a pipe to match on its own and a script block is arbitrary code, and a stored approval is keyed to the EXACT string while these strings always carry a changing port, offset or column. Measured: 26 clicks, the largest single cluster in the record, including four near-identical lines differing only in a port number. ASK THE SYSTEM THAT OWNS THE ANSWER INSTEAD. Driver windows, live processes and lane health: tools/driver-health.py. Run, cost, queue and landing state: tools/memdb.py. File CONTENTS, including a CSV: the Read and Grep tools, which can never prompt. If it is genuinely a new recurring question, it is a script in tools/ with its own entry, which is golden rule A6"
    }

    # Rule 26. Import-Csv on the PowerShell tool. 9 clicks, every one of them a
    # question about a file this session can simply READ, and most of them a
    # COUNT of rows in automation/driver-errors.csv or model-ledger.csv, which is
    # a question tools/memdb.py already answers from the store. Separate from
    # rule 25 because a bare Import-Csv with no pipe prompts on its own: the path
    # argument changes, so no stored approval ever rematches.
    if ($toolName -eq "PowerShell" -and $unquoted -match '(?i)(^|\s|\()import-csv\b') {
        $reasons += "it reads a CSV through the shell. That is a question about file CONTENTS, and the Read and Grep tools answer it without ever prompting, while this form prompts every time because the stored approval is keyed to the exact path string. Measured: 9 clicks, most of them counting rows in automation/driver-errors.csv or automation/model-ledger.csv, which is a question tools/memdb.py answers from the store rather than by re-parsing the file"
    }

    # Rule 27. Copy-Item. 11 clicks, and not one of them could ever rematch: the
    # source and destination change every call by construction, so "always allow"
    # stores a string that is dead on arrival. Every instance in the record was a
    # TEXT file (an order copied to ORDER.md, a command .md mirrored into the
    # workbench), which Read followed by Write does exactly, with no prompt.
    if ($toolName -eq "PowerShell" -and $unquoted -match '(?i)(^|\s)copy-item\b') {
        $reasons += "it copies a file with Copy-Item, whose source and destination change on every call, so a stored approval is dead the moment it is written and this prompts forever. Measured: 11 clicks, every one a TEXT file. Use Read then Write, which copies the same bytes and can never prompt. If the file is genuinely binary or the copy is genuinely bulk, that needs its own enumerated entry rather than this form"
    }

    # Rule 28. A QUOTED Windows drive path as the COMMAND on the Bash tool.
    # Rule 19 catches the UNQUOTED spelling and deliberately exempts this one,
    # reasoning that double quotes survive Git Bash so the form "at least runs".
    # That is true and it is not the whole story: rule 19's own comment already
    # said "it still matches no entry", and nobody connected that sentence to the
    # click record, where it cost 10 clicks. Running and being permitted are
    # different questions. CORRECTION, 2026-09-14, evidence in the record.
    #
    # Keyed on the FIRST token only, so a Windows path inside a commit message or
    # a grep pattern is untouched: the defect is the path being the COMMAND.
    if ($toolName -eq "Bash" -and $command -match '^\s*"[A-Za-z]:\\') {
        $reasons += "it runs a QUOTED Windows path with BACKSLASHES as the command on the Bash tool. The quotes keep Git Bash from eating the separators, so it runs, but every Bash entry here is written against the POSIX spelling, so it matches NO entry and prompts every time. Measured: 10 clicks. Use the POSIX form on the Bash tool, /c/Users/... unquoted, which the entries are written against. Rule 19 covers the unquoted spelling and used to exempt this one on the grounds that it at least runs, which confused RUNNING with being PERMITTED"
    }

    # Rule 29, 2026-09-27. opencode by ABSOLUTE PATH, and `opencode debug config`.
    # The absolute path prompted the owner (the allow and the `run --auto` denies are
    # written against the bare name, so an absolute-path allow would dodge the
    # deny; bare `opencode` resolves on both tools). `debug config` prints the
    # resolved config with {env:ZEN_API_KEY} EXPANDED to the real key, measured
    # the same evening, and a long output is persisted to a session file.
    if ($first -match '(?i)[\\/]opencode(\.exe)?$') {
        $reasons += "it runs opencode by its ABSOLUTE PATH. Every opencode permission, including the denies on ``opencode run --auto``, is written against the BARE name, so this matches no allow (it prompted the owner 2026-09-27) and an allow for it would route around the deny. Run bare ``opencode <args>``, which resolves on both tools"
    }
    if ($unquoted -match '(?i)(^|\s)opencode(\.exe)?\s+debug\s+config\b') {
        $reasons += "``opencode debug config`` prints the resolved config with the Zen API key EXPANDED in plain text, and a long output is saved to a session file. Never run it. To check an entry loaded, Grep the live C:\Users\...\.config\opencode\opencode.jsonc"
    }

    # Rule 30, 2026-10-06. BASH tool only: BRACE EXPANSION, {a,b}, unquoted. The
    # Bash prompt names it ("Brace expansion") and no allowlist entry can match a
    # command the matcher cannot parse, so the rewrite is listing the paths. A
    # quoted brace is exempt ($unquoted), so sed and awk scripts still pass.
    if ($toolName -eq "Bash" -and $unquoted -match '(?<![$\w])\{[^\s{}]*,[^\s{}]*\}') {
        $reasons += "it uses BRACE EXPANSION, {a,b}, on the Bash tool. The matcher cannot parse it and prompts with Brace expansion, and no allowlist entry can ever fix that. List the paths instead: one absolute path per argument, for example wc -c /c/Users/.../x/a.md /c/Users/.../x/b.md"
    }

    # Rule 31, 2026-10-17. A FORMAT argument written --format= (or --pretty=)
    # with a percent or brace placeholder. It reaches the matcher MANGLED, so it
    # prompts although git and docker are allowlisted blanket, and no entry can
    # fix it. It prompted the owner 2026-10-16 on git branch --format=%(refname:short).
    # Looked for in $unquoted: a quoted value after the equals sign is stripped,
    # leaving the equals sign bare (the mangled form too), while a commit
    # message merely mentioning the flag is text and passes.
    if ($unquoted -match '--(format|pretty)=([%{]|\s|$)') {
        $reasons += "it passes --format= or --pretty= followed by a percent or brace placeholder, which reaches the permission matcher MANGLED, so it prompts although git and docker are allowlisted, and no entry can ever fix it. Prompted the owner 2026-10-16 on git branch --format=%(refname:short). Use a plain flag (--oneline, or git branch with no format at all) or the SPACE form, --format followed by the quoted value"
    }

    # Rule 32, 2026-10-17. A system Python OTHER than Python313 by absolute
    # path. Only Python313 and the named venvs are allowlisted, so a guessed
    # version prompts every time. It prompted the owner 2026-10-16 on Python312.
    if ($first -match '(?i)Programs[\\/]Python[\\/]Python(\d+)[\\/]python(\.exe)?$' -and $Matches[1] -ne '313') {
        $reasons += "it runs Python$($Matches[1]) by absolute path, and only Python313 and the named venvs are allowlisted, so this prompts every time. Prompted the owner 2026-10-16 on a guessed Python312. Use C:\Users\...\AppData\Local\Programs\Python\Python313\python.exe on PowerShell, or the /c/Users/... spelling on the Bash tool"
    }

    # Rule 34, 2026-10-25. An unquoted @{ on the PowerShell tool is a hashtable
    # or scriptblock to the parser, so git's stash@{0} prompted the owner twice (logged
    # 2026-10-25 20:50 and earlier). Quoted, it is plain text and passes.
    if ($toolName -eq 'PowerShell' -and $unquoted -match '@\{') {
        $reasons += "it has an unquoted @{ on the PowerShell tool (like stash@{0}), which PowerShell parses as a script block, so it prompts. Single-quote that argument: 'stash@{0}'"
    }

    # Rule 33, 2026-10-25. The forms above pass, so ask whether any allow entry
    # covers the command at all; allowlist-guard.py denies when none does
    # (the owner: "stop doing this and guardrail it"). Fail-open: no output, no opinion.
    if ($reasons.Count -eq 0) {
        $py = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
        $allowGuard = Join-Path $PSScriptRoot 'allowlist-guard.py'
        if ((Test-Path -LiteralPath $py) -and (Test-Path -LiteralPath $allowGuard)) {
            $verdict = $raw | & $py $allowGuard
            if ($verdict) { $verdict }
        }
        exit 0
    }

    # ACTION FIRST, WHY LAST (the owner, 2026-08-30: "the why block seems less useful to
    # me, and might cause brief headless searching"). A driver reads top-down and
    # acts on what it reads first. Leading with a paragraph of reasoning sends it
    # investigating the permission system, which is the same failure as an order
    # naming the permission list: three runs were lost to that in one day
    # (rules/opencode/jobs.md). The reasons stay, at the bottom, for a person
    # diagnosing a loop.
    $why = $reasons -join "; and "
    $roots = ""
    $confPath = Join-Path $HOME ".claude\workbench.conf"
    if (Test-Path $confPath) {
        foreach ($confLine in [System.IO.File]::ReadAllLines($confPath)) {
            if ($confLine -match '^GUARD_ALLOWED_ROOTS=(.*)$') { $roots = $Matches[1].Trim() }
        }
    }
    if ($roots) { $rootsText = "which here are $roots." } else { $rootsText = "which are the folders the allow list in settings.json names." }
    $guidance = @(
        "BLOCKED by shell-form-guard. RUN INSTEAD:",
        "one command per tool call; no chains, pipes or ';'; absolute paths, never 'cd X &&';",
        "the absolute interpreter with -m, never a bare 'python' or 'pytest';",
        "on the Bash tool use POSIX paths (/c/Users/...), on PowerShell use backslashes.",
        "READING OR SEARCHING A FILE? Use Read, Grep or Glob: no COMMAND form of theirs can prompt.",
        "BUT A FREE TOOL IS NOT A FREE PATH. Read/Grep/Glob DO prompt when the path is outside the allowed roots,",
        $rootsText,
        "Point them at a root, never at a PARENT of one: ~ itself is outside, so a Glob over the home folder prompts.",
        "Do NOT ask for permission and do NOT retry as-is: rewriting is the session's work.",
        "Forms and spellings: docs/command-forms.md.",
        "(why, only if you are diagnosing the guard itself: $why)"
    ) -join " "

    $out = @{
        hookSpecificOutput = @{
            hookEventName            = "PreToolUse"
            permissionDecision       = "deny"
            permissionDecisionReason = $guidance
        }
    }
    $out | ConvertTo-Json -Depth 4 -Compress
    exit 0
}
catch {
    exit 0
}
