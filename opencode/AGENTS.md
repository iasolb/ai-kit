# opencode-workbench: notes for coding agents

How every agent works (scope, verifying, git, the PR body) is dev-kit's
agents/conduct.md, loaded on every run. This file adds only what is specific
to this repo; keep it short and true.

## Checks to run before opening a pull request

- `ruff check .` and `ruff format --check .`

## Layout

- `agents/`
- `commands/`
- `data/`
- `docs/`
- `install/`
- `lib/`
- `plugins/`
- `rules/`
- `tools/`: only the opencode plugin's test; the framework tools are `../claude/tools/`
