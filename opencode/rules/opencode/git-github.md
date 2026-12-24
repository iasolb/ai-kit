# Git and GitHub (opencode)

Everything in this kit's `claude/rules/claude/git-github.md` applies here
unchanged: repo kinds, landing, grants, the race table, pathspec commits on a
shared working tree. This file adds only how opencode enforces it.

- **The `permission` block is the gate, and the LAST matching rule wins.**
  The template allows `gh *` broadly and denies each owner-only call after
  it. A deny placed above the broad allow does nothing.
- **The template's denies are the conservative default**: `gh pr merge`,
  `gh issue create`, `gh issue comment`, `gh release create`, `gh api`.
  `gh pr create` stays allowed, so a session that pushes a feature branch
  opens the PR and hands over its full URL. Widen a deny only for a grant your
  private list declares, and only through the list's one writer
  (`permission-block.md`).
- **Keep `git` and `gh` on the plain shell tool.** An MCP-routed GitHub call
  never reaches the bash matcher, so its denies cannot see it.
