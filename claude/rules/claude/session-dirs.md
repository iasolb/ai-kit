# Workspace dirs

Read when working in the session workspace. Where these live on each machine
is in your private layer; if a machine has none, ask where a deliverable goes
rather than inventing a path.

- **Drop zone** (`context/`): files the owner puts there for you. Check it at
  session start and whenever they say something is "in context".
- **Outputs** (`outputs/`): deliverables the owner asked for. Theirs to clean.
- **Scratch is the session's, and the session keeps it clean.** One subfolder
  per job, named for the work, never loose files; scratch worktrees,
  throwaway scripts, test output, downloads under inspection. Delete a
  subfolder when its job lands or is dropped; a finished job's folder left
  behind is litter. Run the lifecycle with a tool (new, drop), not by hand.
  Nothing scratch goes anywhere else.
- **A one-off redirect ("straight to downloads") is one dated instance**, not
  a new default. A second redirect promotes it and deletes the note.
