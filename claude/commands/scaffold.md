---
description: Scaffold a project's structure only; declarations real, everything else stubbed
---

Scaffold the project below, STRUCTURE ONLY. No ritual.
Target: $ARGUMENTS

A readable structure is worth more than a working component: everything later
is built against it, and code written before the shape settles gets thrown
away while hiding the shape.

## Built for real, and nothing else

1. The directory pattern and file placement: the deliverable.
2. Declarations: schema DDL, config and manifests, types, dataclasses, enums,
   typed signatures, route paths, interface contracts.
3. A cheap validator proving a declaration is self-consistent.
4. A README explaining the layout.
5. Anything already RUN against real inputs with a result someone acted on.
   Keep it; deleting it destroys evidence.

Everything else is a stub: logic, I/O, queries, network, transforms,
rendering, auth, retries. Untested code whose dependencies do not exist yet
is a guess dressed as working code.

## Stub shape

- Python: typed signature, one-line docstring of what it will do, body
  `raise NotImplementedError` (not `pass`, which fails silently).
- Classes: typed attributes; `__init__` only assigns them; methods stubbed.
- SQL: full DDL with keys and constraints. No seed data.
- A new repo gets a `.gitattributes` in its first commit.
- Every stub file opens with a comment saying what will fill it.

## Do not

- Write tests against stubs: they go green and assert nothing.
- Create empty directories "for later".
- Leave a stub that reads as finished.
- Delete working code to fit the rule; if it passed the run test and you
  still doubt it, ask.

Write only inside the target directory. If the target is unclear, ask once in
a form.
