# rules/

Standing rules, one file per topic, written for anyone. Import the ones you
want from your `CLAUDE.md` with an `@rules/<path>.md` line; an unimported rule
never loads. Paths inside the rules (`tools/`, `docs/`, `queue/`) are relative
to your private memory repo.

Your private repo keeps only what can apply to you alone, plus the import
lines. A link tool makes each imported public rule appear at the same path in
the private repo, so imports, budgets and pointers resolve there.

## shared/, always loaded

| file | settles |
|---|---|
| `operating-model.md` | how work moves (issue orders, CI gate, one production gate), the personas, and the golden rules |
| `memory-integrity.md` | how memory stays honest: the owner outranks it, claims carry evidence, one fact one place, finished work deleted |
| `style.md` | how Claude reports: exact steps, decoded language, forms for questions, deliver the thing, keep going |
| `cost.md` | frugality: ask for limits, free by default, routing by tier, test before real work |

## shared/ and claude/, read on demand

`documentation.md`, `dev-practices.md`, `planning-mode.md`, and in
`claude/`: `git-github.md`, `jobs.md`, `permission-loops.md`,
`session-dirs.md`. These are older generalized copies; their rewrite as the
single public source is the next step of the move.
