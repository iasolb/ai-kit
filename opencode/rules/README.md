# rules/

opencode's own mechanics only. The shared rules (operating model, memory
integrity, style, cost, documentation, dev practices, planning mode, lanes)
have one public copy, `../claude/rules/shared/`, read by both tools; a
`rules/shared/<name>.md` pointer resolves there through the memory repo's
links.

| File | What it settles |
|---|---|
| `opencode/git-github.md` | The ownership split (sessions open PRs, merging stays the owner's), repos a session owns, the feature-branch flow, and pathspec commits, adapted for the `permission` block. |
| `opencode/permission-block.md` | The `permission` block as the opencode allowlist, its single writer, and how MCP-routed commands bypass the bash matcher. |
| `opencode/jobs.md` | The order pipeline adapted for opencode. |
