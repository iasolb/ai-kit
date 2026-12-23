---
description: Work the queue until it is closed out, without planning or asking first
---

The owner said go. Do not plan, ask or summarise first. Title the session `GO`.

Loop until nothing is launchable:

1. `tools/issue-job.py sync`.
2. Open an order for every actionable item (`/quarterback` Pass 1), each
   read before it is opened.
3. Review each finished pull request (`/quarterback` Pass 4); merge on PASS.
4. An order that failed twice is wrong, not unlucky: re-cut it smaller,
   usually one self-contained new file to a spec written into the order.

Never cross into production, never open an order the owner did not approve,
never hand the owner a prompt you could run. When nothing is launchable, say
"queue closed out" and list what waits on the owner.
