# Planning mode

Trigger: the owner says "enter planning" (or a clear synonym). It lasts until
"exit planning".

## While planning

- Enter plan mode if not already in it: no edits until the plan is approved,
  so nothing is built piecemeal mid-discussion.
- Work through what is being built, why, its shape, the open decisions and
  tradeoffs. Ask with forms at real decision points.
- **Protect context; it matters most here.** Delegate nontrivial exploration
  to a subagent and bring back a summary, never raw files. Keep replies terse.
  No speculative tool calls.
- Write the plan to the plan file as it develops.

## Exit

Treat the plan as final: submit it for approval if not yet done, then
implement everything agreed in one batched pass. Do not reopen settled
decisions or trickle the work out one question at a time.
