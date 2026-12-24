# Permission block (opencode)

The `permission` block in `opencode.jsonc` is opencode's allow/deny list:
bash patterns, edit/webfetch/websearch/question/todowrite toggles, and the
external-directory allowlist. Who writes it, the diagnosis order and the
command forms are this kit's `claude/rules/claude/permission-loops.md`; the
permission persona is the only writer here too. This file is what differs.

## The live config is not the repo copy

- **Runs load `~/.config/opencode/opencode.jsonc`.** The copy in this kit is a
  template for new machines. Editing only the template changes nothing a run
  will load.
- **Edit both, and verify by reading the entry back out of the live file.**
  The live file is not in git, so a commit is no evidence a fix works.

## Six ways the matcher differs from Claude's

1. **No built-in read-only set.** opencode asks for every command no entry
   matches, `ls`, `cat`, `head`, `grep` and `cd` included. Porting a Claude
   allow list misses everything Claude never had to name.
2. **Every command in a pipeline needs its own match.** `git *` does not cover
   the `head -40` it pipes into.
3. **The config is not hot-reloaded, and the server holds it, not the app.**
   Restarting the app can re-attach to an old server still running yesterday's
   config: commands then prompt while plainly present in the file. Stop the
   process holding the server's port, then start the app; compare that
   process's start time with your edit before concluding an entry fails. A
   standalone `opencode run` (no `--attach`) starts its own server, so a fix
   reaches the next standalone run with no restart. Never restart a server
   other runs are attached to.
4. **`*` matches characters, not whole words** (https://opencode.ai/docs/permissions),
   the opposite of Claude's matcher. A mid-path wildcard such as
   `.venvs/*/bin/python *` is expected to work; back it with literal
   spellings until a live prompt confirms it.
5. **A trailing ` *` requires an argument.** `"docker ps *"` does not match a
   bare `docker ps`. Write both forms.
6. **A leading `VAR=value` is part of the matched string.** The env-prefixed
   form needs its own entry.

## `opencode run --auto` is permanently forbidden

Its own help text: auto-approve everything "not explicitly denied
(dangerous!)". No session, order, script, hook or workflow passes it. The
template allows only enumerated read-only `opencode` subcommands, never
`opencode *`, because a character matcher cannot cover them without also
matching `run`. It is one
flag away on the command every run starts with, and it inherits every gap in
the allow list, not just the one that stalled. A prompt means the command
shape is wrong or an entry is missing: rewrite it, or report the hole.

## MCP calls bypass the bash matcher

A shell-form deny does not match an MCP-routed call. Keep `git` and `gh` on
the shell tool; where a rule needs a mechanical guarantee, deny the MCP tool
too, and if that is impossible say so and honour the rule in prose.

## Never allow "run the script the run just wrote"

It amounts to arbitrary code execution: the filename does not exist when the
entry is written, and a directory-wide entry runs anything put there. Test by
comparing contents and record behaviour as untested, or request one named
file, with what it does, for a decision on its merits.

## Scoped by declaration

Anything that changes state declares its targets as an enumerated list in its
own file. A rule or run never works out at runtime what is in bounds.
