# rules/

opencode's own mechanics only. The shared rules (operating model, memory
integrity, style, cost, documentation, dev practices, planning mode, lanes)
have one public copy, `../claude/rules/shared/`, read by both tools; a
`rules/shared/<name>.md` pointer resolves there through the memory repo's
links.

| File | What it settles |
|---|---|
| `opencode/git-github.md` | How the `permission` block enforces the Claude git rules: last match wins, the default denies, `gh` kept on the shell tool. |
| `opencode/permission-block.md` | Live config versus template, six ways the matcher differs from Claude's, the `--auto` ban, MCP bypass, and never allowing a run's own new scripts. |
| `opencode/jobs.md` | How a run works one order end to end: no stops, and where a refused command is recorded. |

Each adds only what differs from its `../claude/rules/claude/` counterpart;
read that first.
