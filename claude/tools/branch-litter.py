#!/usr/bin/env python3
"""tools/branch-litter.py

Classify local git branches into MERGED, HOLDS WORK, and UNREADABLE.

- MERGED: all commits are already in the selected base branch (base..branch is empty).
- HOLDS WORK: there are commits on the branch not in the base; print count and newest subject.
- UNREADABLE: git commands failed for this branch; print the reason.

Prints a simple per-branch line with last commit date for visibility, and a final
one-line summary: how many safe (MERGED) vs how many hold work (HOLDS WORK).

Hard requirements from the task description are respected:
- It never deletes anything.
- The base defaults to the repository's own default branch (origin/HEAD), so
  one tool is right in a repo whose trunk is main and in one whose trunk is not.
- Skips the current branch, the base branch, and any additional branches
  supplied with --skip-branch.
- Repo is resolved from this file's location: Path(os.path.abspath(__file__)).parent.parent
- If a branch cannot be read, it is UNREADABLE with a reason.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def repo_root() -> Path:
    # Resolve the repository root from this file's location, as required.
    return Path(os.path.abspath(__file__)).parent.parent


def git_cmd(repo: Path, args: list[str]) -> subprocess.CompletedProcess:
    cmd = ["git", "-C", str(repo)] + args
    return subprocess.run(  # noqa: UP022
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )


def last_commit_date(repo: Path, branch: str) -> str:
    res = git_cmd(repo, ["log", "-1", "--format=%cd", "--date=iso", branch])
    if res.returncode == 0 and res.stdout.strip():
        return res.stdout.strip()
    return "unknown"


def branches_list(repo: Path) -> list[str]:
    res = git_cmd(repo, ["for-each-ref", "--format=%(refname:short)", "refs/heads/"])
    if res.returncode != 0:
        return []
    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    return lines


def default_base(repo: Path) -> str:
    """The repository's default branch, from origin/HEAD; `main` when unset."""
    res = git_cmd(repo, ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"])
    name = res.stdout.strip() if res.returncode == 0 else ""
    return name.split("/", 1)[1] if "/" in name else "main"


def current_branch(repo: Path) -> str:
    res = git_cmd(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    if res.returncode != 0:
        return ""
    return res.stdout.strip()


def classify_branch(repo: Path, b: str, base: str) -> tuple[str, dict]:
    # Returns (category, data)
    # category in {"MERGED", "HOLDS WORK", "UNREADABLE"}
    data: dict = {}
    # Try to read commits that are in branch but not in the selected base.
    res = git_cmd(repo, ["log", "--oneline", f"{base}..{b}"])
    if res.returncode != 0:
        data["reason"] = (res.stderr or "unknown error").strip()
        return "UNREADABLE", data
    out = res.stdout.strip()
    if out == "":
        # A local branch can be merged while its remote counterpart still has
        # commits absent from the base. Check that ref before calling it merged.
        remote = git_cmd(repo, ["log", "--oneline", f"{base}..origin/{b}"])
        if remote.returncode == 0 and remote.stdout.strip():
            lines = [ln for ln in remote.stdout.strip().splitlines() if ln.strip()]
            subject = lines[0].split(" ", 1)[1] if " " in lines[0] else lines[0]
            data["count"] = len(lines)
            data["newest_subject"] = ("REMOTE ONLY: " + subject)[:73]
            data["date"] = last_commit_date(repo, b)
            return "HOLDS WORK", data
        data["date"] = last_commit_date(repo, b)
        return "MERGED", data
    else:
        # HOLDS WORK: count and newest subject (from first line)
        lines = [ln for ln in out.splitlines() if ln.strip()]
        count = len(lines)
        newest = lines[0]
        # newest may be "<hash> <subject>"; extract subject portion after first space
        subject = newest.split(" ", 1)[1] if " " in newest else newest
        # Truncate long subjects for readability
        if len(subject) > 60:
            subject = subject[:57] + "..."
        data["count"] = count
        data["newest_subject"] = subject
        data["date"] = last_commit_date(repo, b)
        return "HOLDS WORK", data


def main_default(
    base_branch: str | None = None, skip_branches=None, repo: Path | None = None
) -> int:
    repo = repo or repo_root()
    base_branch = base_branch or default_base(repo)
    current = current_branch(repo)
    skip = {base_branch, *(skip_branches or [])}
    safe_count = 0
    hold_count = 0

    # Print MERGED branches
    merged: list[tuple[str, dict]] = []
    holds: list[tuple[str, dict]] = []
    unreadable: list[
        tuple[str, dict]
    ] = []  # not used for summary, but kept for completeness

    names = branches_list(repo)
    for b in names:
        if b == current or b in skip:
            continue
        cat, data = classify_branch(repo, b, base_branch)
        if cat == "MERGED":
            merged.append((b, data))
            safe_count += 1
        elif cat == "HOLDS WORK":
            holds.append((b, data))
            hold_count += 1
        else:
            unreadable.append((b, data))

    # Print categorized output with last-commit dates
    if merged:
        print("MERGED")
        for name, d in merged:
            date = d.get("date", "")
            print(f"{name}\t{date}")
        print("")

    if holds:
        print("HOLDS WORK")
        for name, d in holds:
            cnt = d.get("count", 0)
            subj = d.get("newest_subject", "")
            date = d.get("date", "")
            # Align output in a readable fashion
            print(f"{name}\t{cnt} commits\tNewest: {subj}\tDate: {date}")
        print("")

    if unreadable:
        print("UNREADABLE")
        for name, d in unreadable:
            reason = d.get("reason", "unknown")
            date = d.get("date", "")
            print(f"{name}\tDate: {date}\tReason: {reason}")
        print("")

    print(f"Summary: safe={safe_count}, hold={hold_count}")
    return 0


def self_test() -> int:
    """Against a throwaway repository: a trunk that is not `main`, a merged
    branch, a branch holding work, and a merged branch whose remote is ahead."""
    import tempfile

    checks = failures = 0

    def want(label: str, ok: bool) -> None:
        nonlocal checks, failures
        checks += 1
        failures += 0 if ok else 1
        print(("  ok    " if ok else "  FAIL  ") + label)

    with tempfile.TemporaryDirectory(prefix="branch-litter-") as td:
        repo = Path(td)
        ident = ["-c", "user.name=fixture", "-c", "user.email=fixture.invalid"]

        def git(*args: str) -> str:
            return subprocess.run(
                ["git", "-C", str(repo), *ident, *args],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        git("init", "--quiet", "--initial-branch=trunk")
        (repo / "a.txt").write_text("a\n", encoding="utf-8")
        git("add", "a.txt")
        git("commit", "--quiet", "-m", "first")
        git("update-ref", "refs/remotes/origin/trunk", "HEAD")
        git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        git("branch", "merged")
        git("branch", "ahead-remote")
        git("switch", "--quiet", "-c", "work")
        (repo / "b.txt").write_text("b\n", encoding="utf-8")
        git("add", "b.txt")
        git("commit", "--quiet", "-m", "unlanded work")
        git("update-ref", "refs/remotes/origin/ahead-remote", "HEAD")
        git("switch", "--quiet", "trunk")

        want(
            "the base is the repo's default branch, not main",
            default_base(repo) == "trunk",
        )
        want(
            "a branch with nothing beyond the base is MERGED",
            classify_branch(repo, "merged", "trunk")[0] == "MERGED",
        )
        cat, data = classify_branch(repo, "work", "trunk")
        want(
            "a branch with a commit beyond the base HOLDS WORK, newest subject named",
            cat == "HOLDS WORK" and data.get("newest_subject") == "unlanded work",
        )
        cat, data = classify_branch(repo, "ahead-remote", "trunk")
        want(
            "a merged branch whose REMOTE is ahead holds work, never safe to delete",
            cat == "HOLDS WORK" and data["newest_subject"].startswith("REMOTE ONLY"),
        )
        want(
            "a branch that does not exist is UNREADABLE, with a reason",
            classify_branch(repo, "nope", "trunk")[0] == "UNREADABLE",
        )
    print(f"self-test: {checks} check(s), {failures} failure(s)")
    return 1 if failures else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="branch-litter")
    ap.add_argument("--self-test", action="store_true", help="run internal self-test")
    ap.add_argument(
        "--base",
        default=None,
        help="base branch to compare against (default: the repo's origin/HEAD)",
    )
    ap.add_argument(
        "--skip-branch",
        action="append",
        default=[],
        help="additional protected branch to omit; repeat as needed",
    )
    args = ap.parse_args(argv)

    if (
        getattr(args, "self_test", False)
        or getattr(args, "self-test", False)
        or (len(sys.argv) > 1 and sys.argv[1] == "--self-test")
    ):
        return self_test()

    return main_default(args.base, args.skip_branch)


if __name__ == "__main__":
    raise SystemExit(main())
