#!/usr/bin/env python3
"""state.py: one-line binary answers for repository and lint state.

Each subcommand prints one line and exits 0 for a clean result, 1 for a
checked problem, and 2 when the check could not run. Read-only.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

# abspath, not resolve: through a link, the repo is the one the link sits in.
TOOLS_DIR = Path(os.path.abspath(__file__)).parent
DEFAULT_REPO = TOOLS_DIR.parent


def git_check(repo: Path) -> tuple[str, int]:
    """One line for a checkout: dirty, untracked, unpushed, and branch."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain=v1", "-b"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"git: CHECK FAILED: {exc}", 2
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip() or f"git exited {proc.returncode}"
        return f"git: CHECK FAILED: {detail}", 2
    branch = "?"
    dirty = untracked = unpushed = 0
    upstream = None
    for line in proc.stdout.splitlines():
        if line.startswith("## "):
            head = line[3:]
            branch, sep, rest = head.partition("...")
            if sep:
                upstream = rest.split(" ", 1)[0] if rest else ""
                match = re.search(r"\[ahead (\d+)\]", rest)
                if match:
                    unpushed = int(match.group(1))
                if "[gone]" in rest:
                    upstream = "gone"
        elif line.startswith("??"):
            untracked += 1
        else:
            dirty += 1
    unpushed_text = (
        str(unpushed) if upstream not in (None, "", "gone") else "no upstream"
    )
    problem = dirty > 0 or untracked > 0 or unpushed > 0
    return (
        f"git: branch {branch}, {dirty} dirty, {untracked} untracked, "
        f"{unpushed_text} unpushed"
    ), (1 if problem else 0)


def lint_check(
    interpreter: str | None = None, script: str | None = None
) -> tuple[str, int]:
    """Wrap the repo's tools/lint.py --quiet and pass its verdict through.

    A repo with no lint.py gets "lint: CHECK FAILED", exit 2, never a pass."""
    interpreter = interpreter or sys.executable
    script = script or str(TOOLS_DIR / "lint.py")
    if not Path(script).is_file():
        return f"lint: CHECK FAILED: no lint at {script}", 2
    try:
        proc = subprocess.run(
            [interpreter, script, "--quiet"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"lint: CHECK FAILED: {exc}", 2
    out = (proc.stdout or "").strip() or (proc.stderr or "").strip()
    first = out.splitlines()[0] if out else ""
    return (
        f"lint: {first}" if first else f"lint: exit {proc.returncode}",
        proc.returncode,
    )


def self_test() -> int:
    checks: list[tuple[bool, str]] = []

    def want(ok: bool, message: str) -> None:
        checks.append((ok, message))

    with tempfile.TemporaryDirectory(prefix="state-selftest-") as td:
        repo = Path(td) / "repo"
        repo.mkdir()
        subprocess.run(
            ["git", "-C", str(repo), "init", "-b", "main"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(repo), "config", "user.name", "test"], check=True
        )
        subprocess.run(
            ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
            check=True,
        )
        (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "tracked.txt"], check=True)
        subprocess.run(
            ["git", "-C", str(repo), "commit", "-m", "base"],
            check=True,
            capture_output=True,
        )
        line, rc = git_check(repo)
        want(
            rc == 0 and "0 dirty" in line and "no upstream" in line,
            "a clean checkout reports its branch and no upstream",
        )
        (repo / "tracked.txt").write_text("changed\n", encoding="utf-8")
        (repo / "new.txt").write_text("new\n", encoding="utf-8")
        line, rc = git_check(repo)
        want(
            rc == 1 and "1 dirty" in line and "1 untracked" in line,
            "tracked and untracked changes are both reported",
        )

        ok = Path(td) / "lint-ok.py"
        ok.write_text("print('stub ok')\n", encoding="utf-8")
        bad = Path(td) / "lint-bad.py"
        bad.write_text(
            "import sys\nprint('stub violations')\nsys.exit(1)\n", encoding="utf-8"
        )
        line, rc = lint_check(sys.executable, str(ok))
        want(rc == 0 and line == "lint: stub ok", "a passing lint is named")
        line, rc = lint_check(sys.executable, str(bad))
        want(
            rc == 1 and line == "lint: stub violations",
            "a failing lint remains nonzero and names its finding",
        )
        line, rc = lint_check(sys.executable, str(Path(td) / "absent.py"))
        want(
            rc == 2 and line.startswith("lint: CHECK FAILED"),
            "a repo with no lint says it could not check, never a pass",
        )

    for ok, message in checks:
        print(("PASS  " if ok else "FAIL  ") + message)
    passed = sum(ok for ok, _ in checks)
    print(f"\nself-test: {passed}/{len(checks)} checks passed")
    return 0 if passed == len(checks) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=str(DEFAULT_REPO))
    parser.add_argument("--self-test", action="store_true")
    sub = parser.add_subparsers(dest="subcommand")
    sub.add_parser("git", help="dirty/untracked/unpushed for the checkout")
    sub.add_parser("lint", help="the lint gate, one line")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.subcommand == "git":
        line, rc = git_check(Path(args.repo))
    elif args.subcommand == "lint":
        line, rc = lint_check()
    else:
        parser.error("a subcommand is required (git, lint), or --self-test")
    print(line)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
