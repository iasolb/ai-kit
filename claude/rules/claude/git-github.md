# Git and GitHub

Read before anything that touches git or GitHub. Which repos and grants apply
to you is a list in your private layer; this file is how to use it.

## Every repo

- **Lint and CI on every pull request, protected default branch.** A shared
  lint config and a reusable lint workflow, copied in by one adopt tool.
- **`.gitattributes` in every repo, any language, from the first commit.**
- **Two repo kinds, declared, never inferred:**
  - *Project repos:* PR required, required checks pass, admins enforced,
    auto-merge on. Branch, PR, `gh pr merge --auto --squash`; never a direct
    push.
  - *Direct-push repos* (the memory repo, the kits): tools push to them, so
    only force-push and deletion are blocked; lint runs on push.
- Protection is applied by a tool that refuses a required check name that has
  never reported.
- **A security review comments on every new PR.** Read its first line before
  merging; any `critical` or `high` means fix first.

## Who does what

| the work | who |
|---|---|
| repo descriptions, topics, archive state; issues; branch and PR hygiene; READMEs and other public surfaces | the session, by hand: a few `gh` calls needing judgement about current truth |
| a bounded code change with a gate whose exit code decides | the executor, as an order |
| deploying to production; force-push, history rewrite, visibility, rename, releases, deleting a repo or a branch with unique work | the owner |

## Landing

**Work the owner specced, whose gate is green and was actually run, lands
without asking.** Both halves are conditions.

- *Specced* means the owner asked for it, or it comes from a backlog the
  owner approved in plain words. Work nobody asked for does not exist.
- *Green* means executed. Blocked, skipped or never-ran is `unverified`, and
  unverified never lands.
- **Someone other than the author verifies first**: the diff stays inside the
  files the order named, the gate really ran, every claim has its evidence.
- Landing is not deploying. Staging deploys automatically after work lands,
  same pass, never asked; verify inside the running container with a string
  new in this deploy, never from build output. Production waits for the owner.
- The owner is told what landed, in plain words. The grant removes the
  approval, not the report.

## Grants a session holds in the owner's repos

Each is declared in the private list; none implies another.

- **Open PRs and issues, comment, and close PRs** (say why in a comment
  first). Stale and superseded drafts are litter.
- **An issue a session opens is a work order**: files enumerated, acceptance
  stated, evidence sources named. Never edit an issue the owner wrote; open
  one beside it.
- **Read-only deploy keys**, one per host, titled host plus date. Never
  `--allow-write`; never delete a key you do not recognise, report it.
- **Description, topics and archive state on public repos.** Unarchive only
  to edit, re-archive in the same pass.
- **Repos the session maintains on its own initiative** are a declared list;
  every other repo is committed and pushed only to deliver specced, gated
  work. If a push is neither, leave it committed and hand over the command.
- **Before every push to a public repo**, check the diff for usernames,
  hostnames, IPs, emails, employer or school names and absolute paths.

## Races: look up the winner, never judge it

A race resolved by reasoning is resolved differently next time. When a race
is not in this table, resolve it, then add the row the same turn. Better
still, remove the race: most are two machines disagreeing about state that
belongs in a shared store.

| the race | who wins | do not |
|---|---|---|
| an append-only data file diverges | **union**, with a tool that appends only the other side's rows | pick a side: it silently deletes the other machine's rows |
| order status or claim differs between machines | **the executor's machine** | reset it on the other machine; it gets overwritten |
| two launchers want one order | **the store's atomic claim**; the loser moves on | clear another machine's claim by hand |
| a branch is behind because siblings landed | **rebase the branch** | merge the base in: its diff then shows the siblings' files as deletions |
| per-machine state files | **each machine owns its own** | resolve another machine's file |
| a branch holds several orders and one should land | **cherry-pick that order's commit** onto the base | widen the order's file list to make the check pass |
| one side deleted an order the other claimed | **the deletion**: a decision beats bookkeeping | |
| a merged PR vs an automation resetting its order to pending | **the merge**: stamp the order landed | race a live lander; let it adopt |
| a branch and its base both add one new file | **the copy that was run and checked**, usually the base (`--ours` during a rebase is the base) | assume seniority |
| two PRs take the same migration number | **the first merged keeps it**; the other merges main in, renumbers, re-runs every gate | rebase a pushed branch; renumber before the first merges |
| two test runs share one test database | **neither: serialise** | |
| a rebase conflicts outside a sparse checkout | disable sparse, resolve, re-apply | trust `checkout --theirs`: it updates 0 paths silently |
| a scratch copy predates a landing in a file it changes | **the landing**: re-cut from the current base | hand-merge the old copy |
| two sessions' uncommitted edits in one shared file | **commit the whole file**, naming the other session's lines | strip their lines, or wait |

## Several sessions, one working tree

- **Commit by pathspec**: `git -C <repo> commit -m "<one line>" -- <path>...`.
  Plain `commit` takes another session's staged files; `add -A` takes their
  edits.
- **Pathspec skips untracked files**: `git add` a new file first.
- **`git status --short` before claiming done**; a `??` line is the only tell.
- **Pathspec is not ownership.** It commits the working tree, so a file
  another session is mid-edit on goes in half-finished. Commit only paths you
  own; leave another owner's file edited and uncommitted, and say so.
- **Each machine lives on its own branch** of the memory repo; session start
  fetches and merges the siblings. Resolve conflicts at once: keep both sides'
  facts, dedupe, commit, push. Never leave memory or config unpushed.
- A web session on a generated branch pushes the same commits to the machine
  branch the others read. A dead branch's rejected push is the branch
  working, not an error to route around.

## Always fine

`status`, `diff`, `log`, `gh pr view`, `gh pr list`. Branch create or delete,
reset, stash, cleaning local state: fine when needed, said before doing.
GitHub owns PR state: ask `gh`, never assert it in a file.
