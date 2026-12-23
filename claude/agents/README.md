# agents/

Claude Code subagents. Every file here is listed in every session, so each one
earns its place by being used.

| agent | does |
|---|---|
| `fast-lane` | fixes process bugs and permission-list gaps; sole writer of the allow/deny list |
| `usage-advisor` | spend against ceilings, and the cheapest tier for a piece of work |
| `web-qa-crawler` | drives your web app's flows in the sandboxed browser and reports friction; never edits |
| `qa-cleanup-crew` | applies only the crawler findings you marked approved |
| `ux-auditor` | checks a screen against its audience's pattern; never flags styling |

Before first use: add your staging hosts to `web-qa-crawler.md`'s authorized
targets, and your projects root to `qa-cleanup-crew.md`'s Gate 1.

Agents tied to one person's machines (an ssh reader for their hosts, say) live
in their private repo's `agents/`; the installer links both folders into
`~/.claude/agents`.
