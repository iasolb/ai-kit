# Jobs (opencode)

How an opencode run works an order. Writing orders, the queue and the passes
are in this kit's `claude/rules/claude/jobs.md`; work is always
owner-initiated, and a run never authors or launches its own.

## One order, end to end, no stops

- **The order is the whole reading list.** Read only what it names.
- **One order per run.** If it asks for more than one thing, do the first and
  report the rest. Finish by pasting real output as evidence, running the
  gate, reporting, and ending. Never roll into another order.
- **The only legitimate end is the order finished.** Every other halt is a
  defect: a prompt, a lost server, a restart, "waiting for input", a tidy
  pause. If the environment can stop a run, the environment is the bug.
  Record each stop (what the run had just done, what it was about to do) in
  the permission persona's inbox. Nothing else observes a stall: the run
  resumes, completes, and the log looks clean.
- **A run that genuinely cannot proceed marks the order `blocked`** with the
  reason written into it: a reported state, not a pause. Never end a turn
  hoping someone says "continue".

## Refused commands

- **The run's whole contract: run the command; if it is refused, record the
  exact command and carry on.** Never diagnose the refusal, read the
  permission config, or work out what is allowed.
- **An order never mentions the permission list.** "X is not allowed yet"
  creates work: a capable model goes to confirm the gap and spends the run
  searching for a config file outside its reach. State a capability
  positively ("docker is available") or say nothing.

| what happened | where it goes |
|---|---|
| a raw refusal: rejected, rewritten, moved on | one row in the refusal log (a CSV) |
| a judgement: a real hole, or one nobody should close without deciding | one line in the permission persona's inbox |

A refusal is structured data (command, order, time) to count and group. Mixed
into the inbox, repeats of one known refusal grew it past what its reader
could load in one call and buried the lines that needed a decision.

## Model preference

An order may say `model: cheap` as a cost preference. It is never a gate:
never stall an order, or ask for a restart, over which model runs it.

## Wrap-up

No per-persona turn log. A structural finding with more than one instance is
a row in the store's findings table, holding a pointer, never a copy.
