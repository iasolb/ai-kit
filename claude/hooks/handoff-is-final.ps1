# handoff-is-final.ps1 , PreToolUse guard: a handoff ENDS the session.
# Windows mirror of handoff-is-final.sh. Same rules, same scope, same limits.
#
# WHY: on 2026-09-13 a quarterback wrote reports/reentry-2026-09-13.md, handed
# off, AND KEPT WORKING. The owner, watching it: "it shoudlve stopped instantly but it
# just kept working." Measured cost, in one 5-minute window: the successor
# session opened at 18:30 and the old session went on committing code at
# 18:32:46 and stamping orders at 18:35:34, launched drivers, and left files
# STAGED in a shared index. The brief the successor was told to trust as
# established was therefore stale before it was read: it said two orders needed
# re-cutting for an apply_patch fault, while the tool said three had died on a
# launcher crash that had since been fixed.
#
# Nothing made the old session stop, because writing a handoff is just a file
# write. A rule cannot fix that: rules/shared/memory-integrity.md is explicit
# that a rule relying on an agent remembering is a wish, not a mechanism. So the
# session's tools stop working instead.
#
# THE HANDOFF IS THE FINAL STEP, AND PREP COMES BEFORE IT (the owner, 2026-09-13:
# "it should also handoff to be a final step if it needs other prep first").
# This hook is what makes that ordering true rather than advised: once the
# handoff is written nothing else can act, so any commit, push or surface sync a
# session intends MUST happen before it writes the file.
#
# DECLARED SCOPE, enumerated, never inferred:
#   reads   : stdin (the PreToolUse JSON payload); the marker directory;
#             `git status --porcelain` and `git log` in the memory bank
#   writes  : ONE marker file per session id, under state/handoff-sessions/.
#             Nothing else, ever. No network.
#   decides : "deny" only, in exactly two cases:
#               1. a handoff write attempted while commits sit unpushed
#               2. any state-changing call AFTER this session wrote a handoff
#             and no others.
# It can NEVER approve, allow, or suppress a prompt. A denial stops the call and
# tells the session what to do; it is not an approval bypass.
#
# THE ESCAPE IS NAMED IN THE DENIAL, deliberately. A guard whose failure mode
# needs a person is a tripwire with a person behind it (golden rule A4), so the
# message always prints the marker path: deleting that one file releases the
# session. Nothing here can wedge a machine.
#
# FAIL-OPEN by construction: any parse error, missing field, or unexpected
# exception exits 0 with no output, which is "no opinion". A crashing PreToolUse
# hook must never be able to block a session.

try {
    $raw = [Console]::In.ReadToEnd()
    if ([string]::IsNullOrWhiteSpace($raw)) { exit 0 }

    $payload = $raw | ConvertFrom-Json

    # No session id means this cannot be attributed to a session, and a guard
    # that cannot tell WHO is acting must have no opinion at all.
    $sessionId = ""
    if ($payload.session_id) { $sessionId = [string]$payload.session_id }
    if ([string]::IsNullOrWhiteSpace($sessionId)) { exit 0 }
    # Only ever used as a filename, so anything exotic is flattened first.
    $safeId = ($sessionId -replace '[^A-Za-z0-9_.-]', '_')

    $toolName = ""
    if ($payload.tool_name) { $toolName = [string]$payload.tool_name }

    $conf = if ($env:WORKBENCH_CONF) { $env:WORKBENCH_CONF } else { Join-Path $HOME ".claude\workbench.conf" }
    if (-not (Test-Path $conf)) { exit 0 }
    $repo = $null
    foreach ($line in (Get-Content $conf)) {
        if ($line -match '^REPO_PATH=(.+)$') { $repo = $Matches[1].Trim(); break }
    }
    if (-not $repo) { exit 0 }
    $markerDir = Join-Path (Split-Path $repo -Parent) "state\handoff-sessions"
    $marker    = Join-Path $markerDir ($safeId + ".done")

    # A handoff write is a Write/Edit whose target is a reentry brief. The path
    # is read from the tool input rather than guessed from the prompt.
    $target = ""
    if ($payload.tool_input.file_path) { $target = [string]$payload.tool_input.file_path }
    $isHandoff = ($toolName -in @("Write", "Edit", "NotebookEdit")) -and
                 ($target -match '(?i)[\\/]reentry-[^\\/]*\.md$')

    if ($isHandoff) {
        # PREP FIRST. An unpushed commit is the one prep item that provably
        # breaks the successor: it reads a repository that is missing the work
        # the brief describes, which is the stale-surface fault in
        # rules/claude/jobs.md golden rule A5. The dirty working tree is
        # deliberately NOT checked: several sessions share this checkout by
        # design, so unstaged files are routinely somebody else's and blocking
        # on them would be a false positive every time.
        $unpushed = ""
        try {
            $branch = (& git -C $repo rev-parse --abbrev-ref HEAD 2>$null)
            if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($branch)) {
                $branch = $branch.Trim()
                $ahead = (& git -C $repo log "origin/$branch..HEAD" --oneline 2>$null)
                if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($ahead)) {
                    $unpushed = (($ahead -split "`n") | Measure-Object).Count
                }
            }
        } catch { $unpushed = "" }   # could-not-ask is never proof of anything

        if (-not [string]::IsNullOrWhiteSpace($unpushed)) {
            $msg = @(
                "BLOCKED: the handoff is the FINAL step, and prep comes first.",
                "$unpushed commit(s) on this branch are not pushed, so the next session would read a repo missing this work.",
                "RUN INSTEAD, in this order:",
                "1. git -C $repo push",
                "2. then write the handoff file again, as the last act of the turn.",
                "Do not work around this by renaming the file: finish the prep."
            ) -join " "
            $out = @{
                hookSpecificOutput = @{
                    hookEventName            = "PreToolUse"
                    permissionDecision       = "deny"
                    permissionDecisionReason = $msg
                }
            }
            $out | ConvertTo-Json -Depth 4 -Compress
            exit 0
        }

        # Prep is clean, so this write is allowed AND it closes the session.
        # The marker goes down BEFORE the write rather than after, because a
        # PreToolUse hook does not run again to see the result; a handoff that
        # then fails to write leaves a session that can still Read and can
        # release itself with the path printed below.
        try {
            if (-not (Test-Path $markerDir)) {
                New-Item -ItemType Directory -Path $markerDir -Force | Out-Null
            }
            Set-Content -Path $marker -Value $target -Encoding utf8
        } catch { }   # never let bookkeeping block the handoff itself
        exit 0
    }

    if (-not (Test-Path $marker)) { exit 0 }

    # STATE-CHANGING ONLY. Read, Grep and Glob stay available on purpose: a
    # finished session must still be able to answer a question the owner asks it.
    if ($toolName -notin @("Write", "Edit", "NotebookEdit", "Bash", "PowerShell")) { exit 0 }

    $handedTo = ""
    try { $handedTo = (Get-Content -Path $marker -Raw -ErrorAction Stop).Trim() } catch { }

    $msg = @(
        "BLOCKED: this session already handed off and is finished.",
        "It wrote $handedTo, and the handoff is the final step: nothing acts after it.",
        "A session that keeps working after its handoff makes that brief stale for whoever reads it, which is the exact fault this guard exists to stop (2026-09-13).",
        "DO INSTEAD: stop here and let the successor session pick the work up. Report what is left in plain words rather than doing it.",
        "Reading is still allowed: Read, Grep and Glob all work, so you can answer questions.",
        "If this session genuinely must continue, that is the owner's call: delete $marker and say out loud that you did."
    ) -join " "

    $out = @{
        hookSpecificOutput = @{
            hookEventName            = "PreToolUse"
            permissionDecision       = "deny"
            permissionDecisionReason = $msg
        }
    }
    $out | ConvertTo-Json -Depth 4 -Compress
    exit 0
}
catch {
    exit 0
}
