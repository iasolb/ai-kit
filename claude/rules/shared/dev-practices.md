# Dev practices

Read when writing code. Coding conduct for sessions and executors alike
(scope, dependencies, matching neighbours, running checks, one function one
job, the PR body) is dev-kit `agents/conduct.md`; not restated here.

## The database is the event source

- **The store announces a state change from a trigger, in the transaction
  that commits it.** The announcement cannot disagree with the data; nothing
  to arm, no interval to tune.
- **Banned:** polling a file, inferring a change from a timestamp, a session
  arming a monitor, a heartbeat (it is polling: something keeps judging an
  age).
- **The table is the truth; the notification is the fast path.** A
  notification is fire-and-forget, so a consumer that missed it catches up by
  querying for terminal rows not yet acted on. That query is the one safety
  net, labelled as one.
- **The payload is pointers and a timestamp**: ids, a verdict, a sha,
  `produced_at`. Fire on a transition, not every write.
- **Two entries per run, a start and an end.** The end is guaranteed: the run
  writes it on every exit path, and the launcher writes one for a child it
  reaped. If the machine died, the next launcher start reconciles once.
  `running` means a start with no end, never an age judgement.
- **The thing that knows an event happened announces it.** A schedule is only
  a named safety net, never the primary path. If something cannot announce,
  say what is missing instead of falling back to a timer.

## Shape

- **State a tool reads is a schema** in a store every machine reaches.
- **Behaviour is a command, script or workflow**, never prose describing what
  someone should do. Prose is only for prompts injected into a model.
- **A structured file that must be a file goes through one sanctioned
  encoder/decoder** with a lossless round-trip check. Never hand-build a
  format by string concatenation: what comes out is not the format, and
  nothing can read it back.

## Hooks

- **A session-start hook is on the critical path**: a hang stops the app
  starting. Register each through one wrapper that bounds its time, drains
  stdin and prints that it killed a hook.
- **Never wrap a hook whose exit code decides** (a guard's deny, a stop
  hook's exit 2); the wrapper exits 0 and silently disables it.
- **Platform selection happens once, in the wrapper**, not in each script;
  register each hook once.
- **Never build a path as `$REPO/.git/...`**: `.git` is a file in a submodule
  or worktree. Use `git rev-parse --absolute-git-dir`.
- **A wait loop ends on its iteration count alone**, whatever a probe inside
  it says. A probe that cannot fail loudly must not steer a loop.
- **A fixture matches the real repo shape**: test clones, submodules and
  worktrees. When a test and the world disagree, suspect the fixture.

## Decisions, not defaults

- **No GUI API client.** Explore an API with `curl`, `httpie` or a script; a
  collection that must persist is a checked-in `.http` file, a script, or a
  markdown list of `curl` commands. A ban names its replacement.
- **Strict typing is the default**, so strict-looking patterns are
  deliberate: `_ = call()`, explicit `-> None`, `cast()`, `Any` only at a real
  dynamic boundary. Never suggest removing them as cleanup.
- **Locality of behaviour.** Files that do one job live in one folder named
  for it, with its own README, never spread by file type. A repo that
  duplicates another's intent becomes a folder in it; each move is an issue
  and one small PR.
