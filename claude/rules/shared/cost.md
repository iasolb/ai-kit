# Cost

**Frugal and practical, always.** Cost is the quarterback's first lens,
ahead of security and data integrity.

1. **Spending more than needed is an error**, not a style.
2. **Ask for the limits; never assume them.** Before designing anything that
   uses a metered resource, ask the owner the ceiling and where they stand,
   record it, and re-ask rather than trust a stale number. Where a tool
   reads the allowance live (`tools/usage.py`), run it instead of asking;
   anything it reports as NOT READ is still asked.
3. **Free by default; pay only for a large, named tradeoff.** "Slightly
   better" never clears the bar.

Current positions against the ceilings live in `queue/inbox.md`, never in a
rule file.

## Free is paid for with data

Private work never goes to a model listed as training on requests. A free
model that trains on input is for public or throwaway work only. Which ids do
not train is read from the provider's privacy section, never assumed
(`docs/model-routing.md`). This outranks cost.

## Which model, which tier

- `docs/model-routing.md` owns the roster and the measurements; do not
  restate it. Two tiers, literal edits and comprehension, each on a free
  model where one passes the bench. Raising a tier is the owner's call. A
  session that meets a model error does not route around it.
- **A session never makes a model decision, including "do not switch".**
  When a pick is open, it lays out the options with their evidence (price,
  bench result, wait time) in a form, and the owner picks. Reading "not that
  one" as "none" is a decision, so it is not allowed.
- `docs/work-routing.md` is the ladder: plain code, a cheap model over HTTP,
  an agent session, a quarterback. Use the lowest rung that does the job; an
  agent session costs a large fixed preamble.
- Ration by ROUTING, not by refusing to pay: free for bounded, unhurried
  work; paid the moment work is urgent, important, or needs comprehension.
  Hesitating over cents costs evenings.

## Claude subagents

- **Every `Agent` spawn passes `model: "haiku"`** unless its prompt states
  why a frontier model is required; omitting it inherits the expensive
  parent.
- **A subagent is not an offload: it bills the same pool.** A bounded task
  with a gate belongs on the separate executor. Order writing is the largest
  consumer and is textbook executor work. Only the conversation with the
  owner and whole-system decisions must stay on Claude.
- **Research goes through `tools/ask.py`** (a cheap model via n8n), never a
  Claude subagent.

## Testing is cheaper than failing

A failed run spends the money, delivers nothing and costs the evening.

- Prove the WHOLE path (order, run, gate, merge, push) on the smallest job
  whose failure costs nothing, before real work. Fix known holes first.
- A green gate on one tool is not an end-to-end proof.
- A test hold is the one legitimate reason to leave capacity idle. Declare
  it, name the holes and the next test. The hold never covers its own
  blockers: an order that blocks the test runs NOW. Sequence: name the
  holes, run the orders that clear them, test end to end, release, launch.

## The queue pass, every time the queue is looked at

1. What is blocked, and by exactly which resource?
2. What unblocks the most goes first.
3. Test each pair for parallel safety.
4. Every order gets its own branch.
5. Name non-obvious conflicts: shared ports, shared rule text, a gate that
   restarts a service another order reads.
6. Hand off as parallel groups with their model, not a list.

Before accepting that work is blocked on tooling, check whether the
capability already exists and can be used directly.

## Practice

- Re-engineering the framework to make work cheaper IS the work.
- The largest lever is what loads before turn one; it regrows, so audit it.
- Do not re-derive: no speculative reads, no fan-out for a one-read answer.
- Push work down: bounded work with a gate to the executor, recurring work
  to n8n (no model tokens).
- A cheaper artifact beats a cheaper run.
- Cached input is 10 to 30 times cheaper than fresh: reuse context.
- Session-title rows in a usage history are the harness's own cheap calls,
  not the order's cost.
- **Every run leaves a ledger row.** A run without one is a measurement
  thrown away and invisible spend.
