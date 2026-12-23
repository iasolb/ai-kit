---
description: End-of-day pass; converge, tidy the queue and memory, commit by path, push
---

End-of-day pass: the quarterback's cleanup crew as one run.
Focus, if given: $ARGUMENTS

1. **Converge.** `git fetch origin`, merge every other machine's branch into
   this one, resolve conflicts.
2. **Inbox is truth.** Every Pending line in `queue/inbox.md` matches its
   order; cleared blockers flip; finished items are deleted.
3. **Workload issue**, if you keep one: mirrors the inbox, current work
   only, date bumped.
4. **Priority.** List order is work order; new asks slot in by the queue's
   priority preamble.
5. **Memory.** Durable facts and corrections land in their memory file, every
   copy fixed; expired notes deleted; no new file without a reason.
6. **Findings.** Only a structural fault with several instances becomes a
   `findings` row (`tools/log-to-store.py`). Never edit the fast-lane INBOX.
7. **No bloat.** Pointers over copies, dedupe, plain words.
8. **Rules, commands, hooks made today** go to the public framework repo
   unless they can only ever apply to you.
9. **Commit and push.** Never `git add -A` or a plain `git commit`: another
   session shares the tree. Add new files by path, then
   `git -C <repo> commit -m "<line>" -- <paths>`. Check the branch, check
   `git log origin/<branch>..<branch>` (a push publishes every commit on it),
   push, then `git status --short`: a `??` line is something skipped.
10. **Report** what was converged, pruned or deduped and what is unresolved.
    End with one thing for the owner, or "nothing needed from you".
