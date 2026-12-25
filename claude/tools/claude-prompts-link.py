#!/usr/bin/env python3
"""Make ~/.claude/<kind> hold one link per prompt file, public and private.

    python tools/claude-prompts-link.py              check: exit 0 right, 1 wrong
    python tools/claude-prompts-link.py --apply      make it right
    python tools/claude-prompts-link.py --self-test

The public prompts live in ai-kit (`claude/<kind>/`), the private ones in this
repo (`<kind>/`). Claude Code reads one folder per kind, so that folder is a
real directory of per-file links into both. A name in both places is refused,
never resolved by picking a side. README.md files are not prompts and are
skipped. Sibling of tools/claude-rules-link.py.

ai-kit is found with --ai-kit, else beside this repo's parent (Mac: the bank
is ai-kit's submodule) or as ../ai-kit (PC: siblings).

Exit: 0 right (or made right), 1 wrong or something in the way, 2 ai-kit not
found.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(os.path.abspath(__file__)).parent.parent
KINDS = ("agents", "commands")
SKIP = {"README.md"}


def find_ai_kit(repo: Path, given: str | None) -> Path | None:
    """The ai-kit checkout that holds `claude/`, or None."""
    candidates = [Path(given)] if given else [repo.parent, repo.parent / "ai-kit"]
    for c in candidates:
        if (c / "claude").is_dir():
            return c.resolve()
    return None


def prompt_files(folder: Path) -> dict[str, Path]:
    """Prompt files in one source folder, by name."""
    if not folder.is_dir():
        return {}
    return {p.name: p for p in folder.glob("*.md") if p.name not in SKIP}


def wanted(public: Path, private: Path) -> tuple[dict[str, Path], list[str]]:
    """Name -> source over both folders, and the names found in both."""
    pub, priv = prompt_files(public), prompt_files(private)
    clash = sorted(set(pub) & set(priv))
    want = {n: p for n, p in {**pub, **priv}.items() if n not in clash}
    return want, clash


def is_link(path: Path) -> bool:
    """A symlink, or on Windows a junction."""
    return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())


def remove_link(path: Path) -> None:
    """Remove a link and never what it points at."""
    try:
        os.unlink(path)
    except OSError:
        os.rmdir(path)


def same(a: Path, b: Path) -> bool:
    return Path(os.path.realpath(a)) == Path(os.path.realpath(b))


def problems(target: Path, want: dict[str, Path], clash: list[str]) -> list[str]:
    """What is wrong with `target`, in plain words. Empty means right."""
    out = [f"{n} is in both the public and the private folder" for n in clash]
    if is_link(target):
        return out + [f"{target} is one link to a whole folder"]
    if not target.is_dir():
        return out + [f"{target} does not exist"]
    for p in sorted(target.iterdir()):
        if p.name not in want:
            out.append(f"{p.name} is in {target} but in neither source")
    for name, src in sorted(want.items()):
        link = target / name
        if not link.is_symlink():
            out.append(f"{name} is missing or is not a link")
        elif not same(link, src):
            out.append(f"{name} links somewhere other than {src}")
    return out


def apply(target: Path, want: dict[str, Path]) -> list[str]:
    """Make `target` right. Returns what it could not fix (real files)."""
    if is_link(target):
        remove_link(target)
    target.mkdir(parents=True, exist_ok=True)
    stuck = []
    for p in sorted(target.iterdir()):
        if p.name in want and p.is_symlink() and same(p, want[p.name]):
            continue
        if p.is_symlink():
            remove_link(p)
        elif p.name not in want or p.exists():
            stuck.append(f"{p} is a real file; moved nothing, delete it by hand")
    for name, src in want.items():
        link = target / name
        if not link.exists() and not link.is_symlink():
            os.symlink(src, link)
    return stuck


def run(repo: Path, ai_kit: Path, claude_dir: Path, do_apply: bool) -> int:
    bad = 0
    for kind in KINDS:
        want, clash = wanted(ai_kit / "claude" / kind, repo / kind)
        target = claude_dir / kind
        if do_apply:
            for s in apply(target, want):
                print(f"claude-prompts-link: {s}")
        left = problems(target, want, clash)
        for p in left:
            print(f"claude-prompts-link: WRONG: {p}")
        if left:
            bad = 1
        else:
            print(f"claude-prompts-link: {target} holds {len(want)} link(s)")
    if bad and not do_apply:
        print(
            "claude-prompts-link: fix with: python tools/claude-prompts-link.py --apply"
        )
    return bad


def self_test() -> int:
    total = passed = 0

    def check(label: str, cond: bool) -> None:
        nonlocal total, passed
        total += 1
        if cond:
            passed += 1
        else:
            print(f"self-test FAIL: {label}")

    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        kit, repo, home = td / "ai-kit", td / "ai-kit" / "bank", td / "home"
        for f in (
            "claude/agents/a.md",
            "claude/agents/README.md",
            "bank/agents/p.md",
            "claude/commands/c.md",
        ):
            (kit / f).parent.mkdir(parents=True, exist_ok=True)
            (kit / f).write_text("x", encoding="utf-8")
        home.mkdir()
        check(
            "ai-kit found as the repo's parent",
            find_ai_kit(repo, None) == kit.resolve(),
        )
        check(
            "ai-kit not found is None", find_ai_kit(td / "lone" / "bank", None) is None
        )
        try:
            os.symlink(repo / "agents", home / "agents", target_is_directory=True)
        except OSError as exc:
            print(f"self-test: CANNOT CREATE LINKS here ({exc}), so nothing was tested")
            return 1
        check("a whole-folder link is wrong", run(repo, kit, home, False) == 1)
        check("apply makes it right", run(repo, kit, home, True) == 0)
        check(
            "both sources linked, README skipped",
            sorted(p.name for p in (home / "agents").iterdir()) == ["a.md", "p.md"],
        )
        check("the private source survives", (repo / "agents" / "p.md").is_file())
        check(
            "every kind is linked, not only agents",
            (home / "commands").is_dir()
            and [p.name for p in (home / "commands").iterdir()] == ["c.md"],
        )
        check("a second apply changes nothing", run(repo, kit, home, True) == 0)
        (kit / "claude" / "agents" / "a.md").unlink()
        check("a removed source makes its link wrong", run(repo, kit, home, False) == 1)
        check(
            "apply removes the stale link",
            run(repo, kit, home, True) == 0
            and [p.name for p in (home / "agents").iterdir()] == ["p.md"],
        )
        (kit / "claude" / "agents" / "p.md").write_text("x", encoding="utf-8")
        check("a name in both places is refused", run(repo, kit, home, True) == 1)
        (kit / "claude" / "agents" / "p.md").unlink()
        (home / "agents" / "stray.md").write_text("real", encoding="utf-8")
        check(
            "a real file in the way is refused and kept",
            run(repo, kit, home, True) == 1
            and (home / "agents" / "stray.md").is_file(),
        )

    print(f"claude-prompts-link self-test: {passed}/{total} checks passed")
    return 0 if passed == total else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="claude-prompts-link")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--ai-kit", default=None)
    ap.add_argument("--claude-dir", default=str(Path.home() / ".claude"))
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    kit = find_ai_kit(REPO, a.ai_kit)
    if kit is None:
        print(
            "claude-prompts-link: no ai-kit with a claude/ folder found; pass --ai-kit"
        )
        return 2
    return run(REPO, kit, Path(a.claude_dir), a.apply)


if __name__ == "__main__":
    sys.exit(main())
