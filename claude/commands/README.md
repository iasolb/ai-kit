# commands/

Slash commands. Every file here is listed in every session, so each earns its
place. Paths like `tools/` and `queue/` are relative to your private memory
repo.

| command | does |
|---|---|
| `/quarterback` | senior session: structural faults, orders, pull request review |
| `/start` | opens an attended quarterback session |
| `/headless` | prepares work to run while you are away |
| `/reenter` | continues from the last session's handoff file |
| `/go` | works the queue until it is closed out |
| `/triage` | re-ranks the queue; `partial` runs every turn |
| `/eod` | end-of-day tidy, commit and push |
| `/fast-lane` | process bugs and the permission list |
| `/debug` `/explain` `/find` `/research` `/scaffold` | lightweight, no ritual |

Subagents (QA crawl, QA cleanup, UX audit) are called through the Agent
tool, not a command: see `../agents/`.

Commands that apply only to you live in your private repo's `commands/`; the
installer links both folders into `~/.claude/commands`.
