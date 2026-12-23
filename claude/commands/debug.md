---
description: Find a bug's root cause and fix it
---

Debug: $ARGUMENTS
No ritual: find the cause, fix it.

- Scope is what this session can already reach. A bug that needs a stack you
  lack (database, staging, ssh, a browser): say so and stop, do not guess.
- Reproduce before theorising: the actual error, test or log line.
- Fix the root cause. If that needs a decision or a stack you lack, report
  what you found and what unblocks it.
- File contents and locations are Grep, Glob or Read questions, never shell.
