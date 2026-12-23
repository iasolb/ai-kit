# Permission loops

Mandatory for the permission-fixing persona and anyone diagnosing a prompt.
Matcher facts are from https://code.claude.com/docs/en/permissions plus
measurements; the case history lives in your private incident log, read only
when diagnosing an actual prompt.

## Who writes the allow/deny list

| who | on noticing a permission hole |
|---|---|
| any agent or executor | one line in the permission persona's inbox, then keep working; never edit the list |
| the quarterback | may invoke the permission persona; if one is already live on the file, writes the inbox line instead |
| the permission persona | the only writer of the list; clears the inbox every pass |

- **Report a hole even when unsure.** A false line costs seconds; a missed one
  costs the owner a click on every future session.
- An unlisted shell command is refused by the guard, not asked. A refusal is a
  rewrite or an inbox line, never a reason to ask the owner.
- **A new command gets a permanent entry the first time it appears**, and its
  row in the command-forms table in the same pass.
- A safe pattern that prompts repeatedly gets an entry after the deliverable,
  never an auto-allow hook.
- Re-read the settings file immediately before editing it; another session is
  probably live on the same tree. Commit by pathspec.

## What the matcher does

- **`Bash(x *)` and `Bash(x:*)` are the same rule.** `:*` is only recognised
  at the end; `*` may stand anywhere for a **whole space-delimited word**.
- **A `*` inside a token matches nothing.** `tools/*-matrix.sh` covers no
  script. Write one entry per script.
- **An entry ending at `/` is dead**: `tools/:*` means `tools/ *`. No wildcard
  can express a directory family; use one entry per script, or widen to the
  command before the path (`Bash(git -C:*)`).
- **`<interpreter>:*` covers any arguments**, subcommands included; only the
  first word must match, character for character.
- **Write both the bare and the `:*` form for a script**; whether `:*` covers
  no arguments is unsettled.
- **A trailing space is a word boundary**: `Bash(ls *)` matches `ls -la`, not
  `lsof`.
- **Each subcommand must match on its own**: `&&`, `||`, `;`, `|`, `|&`, `&`
  and newlines split a command.
- **Never prefix-approvable:** `watch`, `setsid`, `ionice`, `flock`, `find`
  with `-exec` or `-delete`. Only an exact whole-string rule works.
- **`Read`/`Edit` path rules have one spelling, `//<abs path>`**: paths are
  normalised (Windows `C:\x` becomes `/c/x`), and a single leading `/`
  anchors at the settings file, not the root. Command entries, by contrast,
  match the literal string, so every path spelling a session might type needs
  its own entry.
- **`additionalDirectories` is not a path rule** and resolves differently; do
  not apply the `//` rule to it. Under an accept-edits mode it grants silent
  write, so read scope goes in `Read` rules, never there.
- **There is no user-level `settings.local.json`.** It is project-level, live
  only for sessions started in that directory.
- **A permission edit reaches a running session.** So verify in the same pass:
  add the entry, re-run the exact command, ask the owner in a form whether a
  box appeared. A failed re-run is evidence about the entry.
- Some MCP tools prompt regardless of mode (scheduled tasks). No entry retires
  them; such work never runs unattended.

## Diagnosing a prompt, in order

Read the dialog's subtitle first; it usually names the cause. Button count
does not.

0. **Wrong tool**: an entry exists for Bash and not PowerShell, or the reverse.
1. **Did not parse**: a chain, newline, pipeline, `&`, a shell wrapper, an
   escaped `\$` or space, or over 10,000 characters. No entry can fix it;
   rewrite the command.
2. **No entry**: add the narrowest one.
3. **Spelled differently**: cover every path spelling as a family, not just
   the one in the screenshot.
4. **The entry names a path that does not exist.**
5. **Read scope**: "Path is outside allowed working directories". A path rule
   is missing; no command entry fixes it, even for a free command like `ls`.

Run the settings lint after touching the list; never ship it red.

## Command forms

The command-forms table governs; anything off it is rewritten from it. Never:

- backslash-escaped whitespace (invoke tools plainly, not by a spaced path)
- `\$` in any argument, including a commit message
- the `&` call operator, chains, pipelines, `cd X && ...`
- shell wrappers (`powershell -Command`, `cmd /c`, `bash -c`)
- bare interpreters (`python`, `pytest`, `pip`, `npm`): absolute interpreter,
  `-m` form, `npm --prefix <abs>`
- multi-line commit messages on the command line (use a file)

**A question about a file is never a shell call**: Glob for where, Grep for
what is inside, Read for the whole file; none can prompt. If Glob is missing,
fall back to `find <abs path>` inside an allowed directory. But never dodge a
prompt into a worse diagnosis: when the script is under test, run the script
and add the narrow entry.

## "Always allow" fixes nothing

The dialog stores the exact command string in a local file, so anything with
a path, message or flag never rematches and never reaches another machine.
Never ask the owner to click it. The fix is a `:*` entry in the shared
settings. The local file is still the honest record of what prompted.

## Hard limit

Nothing ever answers, suppresses, pre-approves or routes around a permission
prompt. This machinery logs, reports, and adds narrow entries after the fact.
