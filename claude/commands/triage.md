---
description: Re-rank the queue and fold in what this session learned; `partial` is the every-turn form
---

Re-rank and refresh the queue. Focus, if given: $ARGUMENTS
A command, not a persona: act, then stop.

| invoked as | does | when |
|---|---|---|
| `/triage` | steps 1 to 7 | when asked, or the queue has visibly drifted |
| `/triage partial` | steps 1, 5, 7, then regenerate | end of every turn that changed anything |

Partial never re-ranks, reclassifies or rewrites untouched items. Its test:
did this turn produce a fact that would send a future session the wrong way?
If yes, fix that item. If partial keeps meeting the same mess, say so and run
the full pass.

The queue reaches the owner through their app or issue, never printed in
chat. Regenerate those surfaces as the turn's LAST act.

## Accuracy

- Any tool call after a read makes that read stale. Every number and state
  word comes from the LAST read, and is said only when it is a finding.
- Never state a future as a fact ("that will land"). Verify, or say
  unverified.
- Before sending: could every claim point at a line of output above it?

## The pass

1. **Read, do not remember.** `queue/global.md`, `queue/current.md`, and
   the open order issues (`tools/issue-job.py sync` first).
2. **Re-rank** by tier, then by how much an item multiplies future turns:
   0 cost, only on a MEASURED ceiling (rare; two passes running with no new
   measurement means the second is wrong); 1 framework work; 2 the owner's
   public surfaces; 3 specific personal tooling; 4 dev work; 5 nebulous.
3. **Classify** each item: actionable (open one order, the smallest step),
   needs the owner (ask in a form; re-ask a dismissed one smaller), parked,
   finished (delete; move any decision-changing fact to its home first).
   Parked items get a `LATER:` headline prefix and live in their own section
   at the bottom, ordered among themselves. Far down the list is not parked.
   Remove `LATER:` when its blocker clears.
4. **Shorten.** The files may only get smaller.
5. **Fold in what this session learned**: a blocker that cleared (name the
   evidence), a fact falsified, a plan proven wrong, a new constraint, a tier
   change. Quote the evidence briefly and date it. Replace the stale text,
   do not append.
6. **Headlines** read as today's status in plain words, no internal ids.
7. **Convert.** Goals with no open order is the defect this exists to stop:
   open at least one. Name conflicts between orders that share a port, rule
   text, or a service one restarts and another reads.

## Limits

- Never resequence against the owner's stated order; report disagreements.
- Never invent work.
- A marked-up queue from the owner is input to interpret, not text to paste.

Close with one or two lines: what moved, what was deleted, what was
corrected from this session's findings.
