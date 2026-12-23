# Jobs: orders, the queue, and the passes

Mandatory for the quarterback. The golden rules are in
`shared/operating-model.md`; this is the detail behind the ones that govern
orders and the queue.

**Work is always owner-initiated.** A session works what the owner handed it,
or a backlog the owner approved in plain words. It never authors its own
work, never flips a held order runnable on its own judgement, never schedules
itself.

## Writing an order

Order quality is the measured top cause of failed runs. Before opening one,
re-read it start to finish as its executor: it sees the whole file literally,
with no idea which part is newest.

- **Nothing contradicts anything else.** A two-file scope with a
  reformat-the-repo deliverable, "do not commit" above "commit", a test file
  it may not touch: two instructions that cannot both be obeyed.
- **No path is a place to go.** The executor's checkout is the declared repo;
  a path belongs only inside a command.
- **Nothing to wait for or verify elsewhere.** An executor cannot see whether
  another order landed and burns the run trying.
- **The gate is red before the work and green after it.** Run it on the base
  first. Already green cannot detect the work; red for an unrelated reason can
  never land; a gate that cannot execute (relative path, refused store) is no
  gate. Check when cutting, not when landing.
- **Every path exists, and you opened every file you make a claim about.**
- **Assertions are counted, and named.** A gate can be blind to the test half
  of a deliverable. Make the count the gate with a floor above the current
  count, AND name the behaviours the new assertions must cover: a floor counts
  lines and cannot tell an assertion from `assert True`. A pytest gate names
  each new test by node id, since a missing node id is a hard error. Refuse a
  changed test whose every assert is constant. Read the assertion list of a
  green landing before trusting it: a stub easier to use than the real thing
  tests the stub.
- **Every edit is exact BEFORE text and exact AFTER text**, each small enough
  to be unique. "Find where X happens and add this" is a scan, not an anchor,
  and partial application of scan steps is the dominant failure, with the
  dropped half arbitrary. A described range plus an AFTER block forces the
  model to invent the search text, and it gets it wrong. A new file is given
  whole.
- **Generate the spec, do not type it.** Make the change in a scratch copy,
  run the real tests there, and let a tool write the order from those files,
  refusing a BEFORE that is not unique in the real checkout or an AFTER nobody
  ran. A fully generated spec needs no model: apply it mechanically.
- **Every literal block is a fence**, never an indented block: in Python, YAML
  or a Makefile the indent is the content.
- **Superseded text is deleted in the same edit.** Appended re-cuts are how an
  order collects instructions that cannot all be true.

## When a run ends

- **Read the executor's log verbatim before saying why it ended.** A summary
  line ("gate went red", "stopped on its own") is a classifier's guess, and
  every classifier has been wrong: one hid a crash in the landing step, one
  hid a gate path with an eaten backslash. Read the log before reporting a
  verdict, before re-cutting, and above all before blaming the model. This
  stops only when reading costs more than it saves.
- **Landed / failed is a work order, not a status line.** Landed: record it,
  delete its litter (branch, scratch, logs). Failed: diagnose now, from its
  own log. Diagnosis says re-cut: re-cut this turn. A recurring failure gets a
  named diagnosis in the tool, not another hand diagnosis.
- **Twice failed means the order is wrong.** Re-cut it smaller; never launch a
  third time unchanged.

## Faults

- **"I found X and will fix it after Y" is banned.** A deferred fault leaves a
  record that makes the next session think it is handled. The turn is not
  done while anything named broken is unfixed.
- **The fix includes the assertion that stops it recurring**, proven by
  breaking the behaviour and watching it go red.
- **A tool known to answer the wrong question is fixed or made to refuse**;
  left answering, the next session trusts it.
- **A manual step in a routine is reported as the missing automation.** The
  test: would the routine finish with nobody watching? Every guard answers
  "what clears this when nobody is here".

## Ad hoc work, and the one exception

- **A session doing an order's work by hand is a flag**, reported that turn
  with what stopped it being an order. Fix what made the executor fail, not
  the deliverable: hand delivery hides the blocker behind a success.
- **Work that blocks the executor is never given to the executor.** It would
  fail for the reason it exists to fix. The test: would this fault affect the
  executor sent to fix it? Scoping, launch, guards, permissions, the gate
  runner, the store it records into: yes. The session takes it that turn;
  everything downstream still goes out as orders.
- **The queue is a level.** Launchable orders below free capacity means cut
  more, now. One at a time is the defect. Split work across file spaces so
  orders run in parallel. A fully blocked queue means cut a new order against
  a standing goal.
- **Size generously.** An evening is a dozen orders, not three; work that is
  genuinely too big is split, never held back.

## The queue is the session's

The owner picks from a triaged queue; the session does the triage.

- **Every order carries a status at all times.** An untriaged order is the
  session's defect. A verdict is read from the run, never inferred from a
  file existing.
- **Finished orders leave the queue**: stamp the verdict in one commit, remove
  in the next, so a wrong removal keeps its evidence one commit back.
- **True state comes from the store or the orders' own fields**, never from
  narrative prose; when they disagree, the prose is fixed that pass.
- **The owner's stated order is the order**, applied first and exactly. Never
  resequence on your own reasoning or append a stated priority to the bottom.
  A marked-up queue from the owner is input: take the judgements and rebuild
  the files properly.
- **Re-read the queue between tasks**; the owner reorders from the phone.
- **What reaches the owner** is a short list of real action items in plain
  words, each with what it needs from them. Never the raw queue, a count of
  untriaged orders, or a tool to run. Anything the owner must do gets its own
  line with a tappable link.

### Triage ladder, highest first

| tier | what |
|---|---|
| 0 | cost, only when a measured ceiling is close; rare by design, so a tier that fires every pass is wrong |
| 1 | the framework itself: anything that makes every future turn slower or more error-prone, faults it caused first |
| 2 | the owner's public surfaces, accurate |
| 3 | one-off personal tooling asks; a recurring one is an automation gap |
| 4 | project work |
| 5 | future planning: never dropped, surfaced when it becomes relevant |

Within a tier, rank by what it unblocks, not by recency. **Triage promotes an
unblocker on sight.** A hold lasts only as long as its written reason; the
next pass checks the reason and promotes if it passed. Never ask the owner to
promote work they already prioritised.

## Answering questions and handing off

- **A question asked twice becomes a command that resolves the answer** from
  the system that owns it, every call. A command that returns a cached
  sentence is a copy. Commands surface through a starting view the store
  builds, so a new one costs no always-loaded text.
- **Each executor gets a view assembled for its job**: its order, the files it
  may write, the commands for its task, nothing else. A hand-written reading
  list can name something it has no business seeing.
- **An order carries commands a query returned**, with directions written
  alongside, never commands typed from recollection.

## Syncing surfaces

A surface is anything the owner reads or a session trusts, including the
other machine's copy. **Synced means regenerated**, not pushed: a block
narrated from memory, a queue file the tool disagrees with, or a machine
branch nobody moved are all stale with every commit pushed.

| when | what |
|---|---|
| every turn chunk | partial: regenerate the generated blocks, fold what was learned into the queue, push |
| every session | full: re-rank, re-read standing goals, delete finished narration, refresh the owner's workload view, confirm no machine is behind |

The partial is unconditional. A stale surface is worse than a missing one.

## The hygiene pass, every turn

1. Converge first (fetch and merge siblings), publish last.
2. The queue is truth; the owner's workload view mirrors it, current work
   only.
3. The owner's stated priority is applied first.
4. Durable facts and corrections land in memory that pass; expired
   transients go.
5. Deduplicate to the canonical file before the pass ends.

## What cannot run unattended

- Anything that creates or changes a scheduled task: the platform prompts
  regardless of permission mode.
- Anything waiting on another order's output or on the owner.
- A gate needing a stack that is not up.

Before an unattended batch, check every command it needs against the allow and
deny lists and raise all gaps in one form while the owner is still around. A
denied command means the order is re-planned, never queued hopefully. Never
widen permissions or pre-trigger prompts to buy autonomy.
