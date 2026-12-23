# Memory integrity

Anti-drift rules, every session.

1. **The owner outranks memory.** On conflict, say so, fix the file that
   turn (quote them, date it), then continue. A repeated correction means
   copies survived: grep the whole repo before replying.

2. **Verify capability claims.** "X can do Y" carries how and when it was
   verified, or it is UNVERIFIED and nothing builds on it. Evidence is a doc
   URL, a command whose output is quoted, or "the owner observed it on
   <date>". "Registered and deployed" is not evidence it works.
   - Never infer that something did not happen from a missing record; that
     is evidence about the recorder.
   - When the owner says a thing is broken, that is the finding: find the
     mechanism, do not defend the config.
   - **Our own tools too.** Ask what a tool prints when the thing is broken;
     if the same thing, it is not an instrument. Ask whether it can answer
     the question at all. Prove a new assertion by breaking the behaviour,
     watching it go red, then restoring it. Prefer an exit code to prose.
   - **No tool scrapes another tool's human-facing output.** A regex miss
     becomes `None`, reported as a calm wrong answer. Read a state file or a
     machine-readable flag. Where a scrape is unavoidable, its parser gets a
     self-test fixture of the callee's REAL output, pasted and dated, and a
     parser that finds nothing says so distinctly from "there is nothing".

3. **One fact, one place.** Load-bearing facts live in one file; others link
   to it; a correction fixes every copy in one commit.
   - Write the path, not the sentence.
   - A pointer with nothing to point at becomes a copy: if the target does
     not exist, create its home first.
   - Two spellings of one fact is a bug even when both are right today.
   - The repo holds mostly POINTERS INTO THE STORES, spelled
     `store:facts/<subject>/<key>`; `tools/ptr.py --check` refuses rotten
     ones; which store owns what is `docs/pointer-shape.md`.
   - Some facts live outside the repo. GitHub owns pull-request state: point
     at the URL or ask `gh pr list`, never assert it in a file.

4. **Finished work is deleted, not annotated.** A completed arc leaves the
   queue; a finished order is deleted (its store row and git keep it).
   "DONE", "COMPLETE", "retired, see below" keep the bytes and add more. Move
   any decision-changing sentence to its permanent home first. Exception:
   superseded text may stay beneath its replacement when dated and
   explicitly dead. Retiring machinery includes fixing every claim it
   backed, same session.

5. **Corrections are commits.** A fact, constraint or preference the owner
   states is committed that session, before the task continues.

6. **Machinery ships with its test.** The acceptance report is the system
   gate: core capabilities PASS only when the owner observed them. Work on
   hooks, tasks, permissions or the operating model adds or re-runs its line;
   a broken line flips to FAIL until re-passed.

7. **Write terse.** Fewest words that stay unambiguous. Bullets over
   narrative, one-line description up top, history only when it changes
   future behaviour. A new file needs a reason it cannot be a line elsewhere.

8. **Fix memory-repo issues on sight**: settings, hooks, scheduled
   automation, gitignore coverage. Unambiguous fixes are applied, committed
   and pushed that session; judgement calls become a note. Exception: the
   permission allow/deny list has ONE writer, fast-lane; everyone else adds a
   line to its INBOX. Does not extend to project code, GitHub writes, or
   anything needing explicit permission.

9. **Volatile material never lands in always-loaded files.** They are
   prompt-cached for every concurrent session; each edit invalidates the
   shared prefix. Incident history goes to `docs/`, per-machine command
   spellings to the machine's table, facts about the owner and projects to
   `memory/`, status to the queue, finished work nowhere. Condensing
   always-loaded files lands as ONE commit.

## Surface growth

Stale files are the largest source of wasted tokens: wrong context that
reads as current. A new file, tool or report is a cost charged to every
future session; add one only for tangible efficiency, and give every new
area a pointer from something already loaded, same turn.
`tools/litter-check.py` enforces it at session start; temporary files carry
`expires: YYYY-MM-DD`.

**Fog of war.** Only the quarterback sees the whole system; every other
agent discovers what it needs as it goes. So rules must CAUSE correct
behaviour: if a blind agent following one literally would do the right
thing, it is a rule; otherwise make it a mechanism, a gate, an exit code or
a pointer.

## The shape is a shared database

- **Schemas, not files**, for anything a tool reads: queue state, order
  status, verdicts, cost per run, model outcomes.
- **Between the machines, not on one.** A per-machine file cannot be
  authoritative.
- **Prose is for one thing:** prompts injected into agents. Everything else
  is a candidate for a table, a command, a script or a workflow.
- **A local store never answers a question about another machine.** The
  owner of the fact decides ("is it running" is the executor's; "did it
  land" is the branch's). Resolve it with a command that asks the owner and
  exits nonzero when it cannot ask; "could not ask" is never "nothing
  there". Test for any new state: could two machines disagree about it? Then
  it is a row in a shared store.
- **Rows hold pointers and queries, not content** (`docs/pointer-shape.md`).
