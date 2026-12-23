# Lanes and handoffs

Read when work is handed to another session or executor.

## Grouping work

- **Job** = one order: one bounded change with a gate whose exit code decides.
- **Lane** = an ordered sequence of jobs sharing a file space. Position is the
  sequence; there are no dependency edges to re-derive.
- **Queue** = every lane.
- **Fewer lanes than jobs.** The lane count is set by file spaces, not jobs. A
  new lane needs a file space no lane owns; wanting a job sooner means moving
  it up its lane.
- **Only a lane's head is launchable.** A blocked head stalls its lane and is
  reported; nothing skips ahead. Every job gets a fresh executor and its own
  gate.

## Parallel safety

A handoff always says which jobs start together, which wait, and why. Two
jobs are parallel only if all three hold:

1. Different working trees, or different files with no shared branch.
2. Neither consumes the other's output.
3. Neither gate reads what the other writes, shared singletons included: a
   server, a bound port, a dev database.

Write it in the order too, so it survives the handoff.

## Monitoring is default

Launching work creates the obligation to land it, without being asked. Land
each as it finishes, not in a batch. A finished job is not a landed one:
verify the diff stayed in its named files and the gate ran, then land. The
store announces each end; nothing polls and no session arms a watcher.

## Handing off

- **If this session can start it, it starts it.** Handing over text for work
  the session could run is manufactured work. Hand over text only for another
  machine, a harness this session cannot reach, or the owner's credentials.
- **Then hand the literal prompt, not a description**: one paste-ready block
  per parallel session, the model inside the command
  (`<tool> run -m <provider>/<model> "..."`), and why that tier in a clause.
  Pick from what the owner actually has, not a public catalogue; label a pick
  that is a guess.
- **Only the quarterback issues handoff prompts**; every other persona reports
  state and stops.
- **A session near its context limit ends with a paste-ready reentry prompt**:
  read only the reentry file and treat its findings as established, a first
  act with exact commands, the next steps in order, settled decisions not to
  reopen, and the model.
- **Answering a stop hook is the same turn**: answer it in one line; do not
  restate the ask.
