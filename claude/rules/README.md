# rules/

Standing rules, one file per topic, written for anyone. Import the always-loaded
ones from your `CLAUDE.md` with an `@rules/<path>.md` line; list the rest there
as read-on-demand with their trigger. Paths inside the rules (`tools/`,
`docs/`, `queue/`) are relative to your private memory repo.

Your private repo keeps only what can apply to you alone: the import lines,
which repos and grants are yours, machine paths. A link tool makes each public
rule appear at the same path in the private repo, so imports, budgets and
pointers resolve there.

## Always loaded (`shared/`)

| file | settles |
|---|---|
| `operating-model.md` | how work moves (issue orders, CI gate, one production gate), the personas, the golden rules |
| `memory-integrity.md` | memory stays honest: the owner outranks it, claims carry evidence, one fact one place, finished work deleted |
| `style.md` | how Claude reports: exact steps, decoded language, forms for questions, deliver the thing, keep going |
| `cost.md` | frugality: ask for limits, free by default, routing by tier, test before real work |

## Read on demand

| file | trigger | settles |
|---|---|---|
| `shared/lanes.md` | work is handed over | grouping jobs by file space, parallel safety, handoff prompts |
| `shared/dev-practices.md` | writing code | the database as event source, hooks, shape of state, standing tool decisions |
| `shared/documentation.md` | writing docs or a public surface | docstring depth, public brevity |
| `shared/planning-mode.md` | "enter planning" | no edits, decisions not narration, one batched build |
| `claude/git-github.md` | anything touching git | repo kinds, who does what, landing, grants, the race table, shared working tree |
| `claude/jobs.md` | the quarterback | writing orders, run endings, faults, triage, syncing surfaces |
| `claude/permission-loops.md` | diagnosing a prompt | who writes the allow list, matcher facts, diagnosis order, command forms |
| `claude/session-dirs.md` | using the workspace dirs | drop zone, outputs, scratch kept clean |
