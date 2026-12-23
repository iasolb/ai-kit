# ai-kit

Small standalone tools for working with AI coding agents, taken from a setup
that runs Claude Code and opencode agents every day. Each file in `tools/` runs
on its own with plain Python 3 (tested on 3.13) and carries a `--self-test`.
These are the working copies, rough edges included, kept in sync with the
private originals automatically.

## Tools

| tool | what it does for you |
|---|---|
| `gatefloor.py` | Runs a test gate and fails it unless at least N checks passed, so an agent cannot go green by deleting tests. |
| `gate-selftest.py` | Counts the assertions a self-test really ran; one that printed nothing counts as zero, not as a pass. |
| `check-confined.py` | Checks that a branch's diff stayed inside the files a task was allowed to touch. |
| `check-tool-contracts.py` | Finds scripts that parse another script's human-readable output, and assertions hard-coded to pass. |
| `summarize-log.py` | Summarizes a long log with a cheap hosted model over plain HTTP (needs `ZEN_API_KEY`). |
| `prose-stats.py` | Word and dash counts for prose files, for keeping agent instructions short. |
| `toon.py` | Encodes JSON as TOON, a compact text format for handing structured data to a model (a list of same-shaped records becomes one header plus rows), decodes it back, and `check` proves a file round-trips without dropping a key. One file: `from toon import encode, decode`. |
| `find-duplicates.py` | Finds the same paragraph written in two places across your markdown (agent instructions, docs, notes), skipping code blocks, tables and text marked superseded. Run it with `--root <repo> --paths docs rules`; needs `toon.py` beside it. |
| `litter-check.py` | Lists the files that said they were temporary and outlived it: an `expires: YYYY-MM-DD` line near the top, a handoff brief superseded by a newer one, a stray script at the repo root. Reports, never deletes. `--root <repo>`; its lane check needs the setup it came from and says so when skipped. |

Try one: `python tools/gatefloor.py --self-test`

## Layout

One folder per agent harness, each with its own README and installer:

| folder | what it holds |
|---|---|
| `claude/` | Claude Code: agents, slash commands, hooks, rules, settings, install scripts |
| `opencode/` | opencode: config, agents, commands, the shell-form guard plugin |
| `n8n/` | n8n: the compose file and setup script |
| `tools/` | standalone agent tools (table above) |

These were three separate repos (`claude-workbench`, `opencode-workbench`,
`n8n-workbench`), folded in 2026-12-23. The real tooling is moving here from a
private repo, personal values pulled out into private config, so this becomes
the one source rather than a copy. `ai-memory-bank` is that private repo (a
submodule; you cannot fetch it, and do not need it).

Siblings: `data-kit` (data tools), `cloud-kit` (machine and git sync),
`dev-kit` (editor config), `research-kit` (the research libraries).
