#!/usr/bin/env python3
"""agents-in-flight.py: is any GitHub opencode agent still working, or waiting on a review?

    python tools/agents-in-flight.py              # exit 0 nothing in flight, 3 work in flight, 4 could not ask
    python tools/agents-in-flight.py --repos      # the repos it would ask, and stop
    python tools/agents-in-flight.py --self-test

WHY (2026-10-23: "why are you ending turn so early we need a hook to make you
watch these agents work"). Once GitHub agents are the executor, nothing stops a
session ending its turn while an agent runs or an agent PR sits unreviewed.
hooks/agents-in-flight.sh runs this at Stop and blocks the stop while it exits 3.

WHICH REPOS. The OPENCODE_AGENT_REPOS setting (comma-separated owner/name, in
the environment or ~/.claude/workbench.conf via machinelib), plus every repo
with a running issue job in the jobs store when the machine declares one
(MEMDB_URL or MEMDB_URL_REF). A configured list alone missed two repos with agents running
(2026-10-25), which is why the store is asked too. No repos at all is COULD NOT
ASK, never quiet.

It asks GitHub, the owner of the answer, every time; nothing is cached. A repo
gh cannot answer for is reported as COULD NOT ASK (exit 4), never as quiet.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT_BRANCH = "opencode/"


def configured_repos() -> list[str]:
    """OPENCODE_AGENT_REPOS: the environment, then the machine's config file."""
    sys.path.insert(0, HERE)
    import machinelib

    raw = machinelib._optional_setting("OPENCODE_AGENT_REPOS")
    return [r.strip() for r in raw.split(",") if r.strip()]


def repos_with_open_jobs() -> list[str]:
    """Repos of every running issue job, from the store (tools/issue-job.py writes
    the row before the issue). A machine that declares no store has none to ask,
    which is an empty list. Raises RuntimeError when a store is declared but
    cannot be asked: unknown, never empty."""
    sys.path.insert(0, HERE)
    import memdb

    if not memdb.store_declared():
        return []
    rc, rows, err = memdb.ask(
        "SELECT order_path FROM jobs WHERE status = 'running' "
        "AND order_path LIKE 'https://github.com/%/issues/%'"
    )
    if rc != 0:
        raise RuntimeError(f"the store did not answer: {err}")
    return [u.split("/")[3] + "/" + u.split("/")[4] for (u,) in rows]


def all_repos() -> tuple[list[str], list[str]]:
    """Configured repos plus every repo with a running issue job; the second
    item names a failure."""
    repos = configured_repos()
    try:
        extra = repos_with_open_jobs()
    except Exception as exc:
        return repos, [f"the jobs store: {exc}"]
    return list(dict.fromkeys([*repos, *extra])), []


def gh_json(args: list[str]):
    """Run gh and parse its JSON, or raise RuntimeError naming why it failed."""
    p = subprocess.run(["gh", *args], capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(
            (p.stderr or p.stdout).strip().splitlines()[-1:] or ["gh failed"]
        )
    return json.loads(p.stdout or "[]")


def running(runs: list[dict]) -> list[str]:
    return [
        r["url"]
        for r in runs
        if r.get("status") in ("queued", "in_progress", "waiting", "pending")
    ]


def agent_prs(prs: list[dict]) -> list[str]:
    """Agent PRs still owed a review. An APPROVED one is reviewed and waits on a
    merge, which a session may not be allowed to make, so it must not block the
    stop forever (2026-12-07: a reviewed, green PR blocked every turn end while
    it waited on the owner's merge)."""
    return [
        p["url"]
        for p in prs
        if str(p.get("headRefName", "")).startswith(AGENT_BRANCH)
        and p.get("reviewDecision") != "APPROVED"
    ]


def awaiting_merge(prs: list[dict]) -> list[str]:
    return [
        p["url"]
        for p in prs
        if str(p.get("headRefName", "")).startswith(AGENT_BRANCH)
        and p.get("reviewDecision") == "APPROVED"
    ]


def check(repos, ask=gh_json) -> tuple[list[str], list[str], list[str]]:
    """(lines describing work in flight, repos that could not be asked,
    approved agent PRs waiting on a merge: reported, never blocking)."""
    if not repos:
        return [], ["no repos: set OPENCODE_AGENT_REPOS"], []
    lines, unasked, waiting = [], [], []
    for repo in repos:
        try:
            runs = ask(
                [
                    "run",
                    "list",
                    "--repo",
                    repo,
                    "--workflow",
                    "opencode.yml",
                    "--limit",
                    "10",
                    "--json",
                    "status,url",
                ]
            )
            prs = ask(
                [
                    "pr",
                    "list",
                    "--repo",
                    repo,
                    "--state",
                    "open",
                    "--json",
                    "url,headRefName,reviewDecision",
                ]
            )
        except (RuntimeError, json.JSONDecodeError, FileNotFoundError) as exc:
            unasked.append(f"{repo}: {exc}")
            continue
        lines += [
            f"AGENT RUNNING   {u}  (gh run watch <id> --repo {repo})"
            for u in running(runs)
        ]
        lines += [
            f"PR TO REVIEW    {u}  (review the diff and its checks; good: gh pr review --approve, "
            f"then merge if you can; not good: send it back with /oc)"
            for u in agent_prs(prs)
        ]
        waiting += [
            f"AWAITING MERGE  {u}  (approved; tell the owner it needs their merge)"
            for u in awaiting_merge(prs)
        ]
    return lines, unasked, waiting


def self_test() -> int:
    bad = 0

    def want(cond: bool, what: str) -> None:
        nonlocal bad
        bad += not cond
        print(("PASS  " if cond else "FAIL  ") + what)

    # Shapes copied from real `gh ... --json` output, 2026-10-23.
    runs = [
        {"status": "completed", "url": "u/1"},
        {"status": "in_progress", "url": "u/2"},
        {"status": "queued", "url": "u/3"},
    ]
    prs = [
        {
            "url": "p/126",
            "headRefName": "opencode/issue125-20261023",
            "reviewDecision": "",
        },
        {
            "url": "p/132",
            "headRefName": "dependabot/pip/pytest-cov",
            "reviewDecision": "",
        },
        {
            "url": "p/164",
            "headRefName": "opencode/issue160-20261207",
            "reviewDecision": "APPROVED",
        },
    ]
    want(
        running(runs) == ["u/2", "u/3"],
        "a run in progress or queued is in flight, a completed one is not",
    )
    want(
        agent_prs(prs) == ["p/126"],
        "only an unapproved opencode/ branch is owed a review; dependabot is not",
    )
    want(awaiting_merge(prs) == ["p/164"], "an approved agent PR waits on a merge")

    def fake(args):
        return runs if args[0] == "run" else prs

    lines, unasked, waiting = check(("a/b",), fake)
    want(
        len(lines) == 3 and not unasked,
        "check reports two runs and one PR to review for one repo",
    )
    want(
        len(waiting) == 1 and "p/164" in waiting[0],
        "the approved PR is reported, outside the blocking lines",
    )

    def quiet(args):
        return []

    want(
        check(("a/b",), quiet) == ([], [], []),
        "nothing in flight is an empty answer, not an error",
    )
    _, unasked, _ = check((), quiet)
    want(
        len(unasked) == 1 and "OPENCODE_AGENT_REPOS" in unasked[0],
        "no repos at all is COULD NOT ASK, naming the setting, never quiet",
    )

    def broken(args):
        raise RuntimeError("HTTP 401")

    lines, unasked, _ = check(("a/b",), broken)
    want(
        lines == [] and unasked and "a/b" in unasked[0],
        "a repo gh cannot answer for is COULD NOT ASK, never silence",
    )
    print(f"\n{'PASS' if not bad else 'FAIL'}: {bad} failing")
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument(
        "--repos", action="store_true", help="print the repos it would ask, and stop"
    )
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    repos, store_fail = all_repos()
    if a.repos:
        print("\n".join(store_fail + repos))
        return 4 if store_fail else 0
    lines, unasked, waiting = check(repos)
    unasked = store_fail + unasked
    for line in lines + waiting:
        print(line)
    for u in unasked:
        print(f"COULD NOT ASK   {u}")
    if unasked:
        return 4
    return 3 if lines else 0


if __name__ == "__main__":
    sys.exit(main())
