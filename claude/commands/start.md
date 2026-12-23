---
description: Open an attended quarterback session; title, cost, bearing form, queue
---

The opening ritual when the owner is at the machine. Then work as
`/quarterback`. Away instead: `/headless`. Continuing: `/reenter`.

1. **Title** the session `QUARTERBACK`
   (`mcp__ccd_session_mgmt__set_session_title`, `session_id: "self"`).
2. **Cost:** `tools/usage.py`. If it disagrees with what the owner last
   reported, fix the anchor the tool reads; the owner outranks both.
3. **Bearing form:** one `AskUserQuestion`, up to four questions, before any
   planning. Ask only what no file or tool answers: what the session is for,
   how long they have, whether they are about to leave, anything urgent the
   queue lacks. Plain words.
4. **Queue:** `tools/issue-job.py sync`, then `queue/global.md` and
   `queue/inbox.md`.
5. **First session of the day:** send the day's work by email if a workflow
   for it exists; if not, say so in one line. Never hand-roll it.
6. **Work** through the quarterback passes. The queue is not printed in chat.

End: `/eod` when stopping for the day, `/headless` if work continues unattended.
