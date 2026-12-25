#!/usr/bin/env python3
"""Make ~/.claude/rules hold exactly the always-loaded rule files, as links.

    python tools/claude-rules-link.py              check: exit 0 right, 1 wrong
    python tools/claude-rules-link.py --apply      make it right
    python tools/claude-rules-link.py --self-test

WHY (2026-10-09): Claude Code loads EVERY .md under ~/.claude/rules into every
session and every subagent. The installer linked the whole rules/ folder there
so CLAUDE.md's `@rules/...` imports would resolve, and that also loaded the
twelve read-on-demand files, about 60k tokens a session that the byte-budget
lint never counted. The always-loaded set is CLAUDE.md's own `@rules/`
imports, read from the file, never a list kept here.

PUBLIC RULES (2026-12-23): an imported rule that exists in ai-kit
(`claude/rules/<path>`) is the public copy, and the only one. This repo's
`rules/<path>` is then a git-ignored link to it, made here, so CLAUDE.md's
imports, the lint byte budget and every `rules/shared/...` pointer keep
resolving. Where the OS refuses a link (Windows without Developer Mode) it
copies instead and says so; re-run after each pull. A real file here that
differs from the public copy is refused, never overwritten. The read-on-demand
rules CLAUDE.md lists ("- `rules/...md`: trigger") are linked the same way,
into this repo only: they never go into ~/.claude/rules, which auto-loads.
So is every opencode rule in ai-kit `opencode/rules/opencode/`, onto this
repo's `rules/opencode/`. TOOLS (2026-12-23): every name in this repo's
`tools/.gitignore` is ai-kit's `claude/tools/<name>`, linked the same way;
hooks are linked the same way from `hooks/.gitignore` to ai-kit
`claude/hooks/<name>`.

Exit: 0 right (or made right), 1 wrong or a real file in the way, 2 no
CLAUDE.md to read the imports from, or a rule missing with ai-kit not found.
"""

from __future__ import annotations

import argparse
import filecmp
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(os.path.abspath(__file__)).parent.parent
# This linker is the one tool a private repo cannot link: a fresh clone needs
# it to make every other link. It stays a real copy there, checked against
# ai-kit's on every run so the two cannot drift.
SELF = "tools/claude-rules-link.py"
IMPORT_RE = re.compile(r"^\s*@(rules/\S+\.md)\s*$")
ON_DEMAND_RE = re.compile(r"^\s*-\s*`(rules/[^`\s]+\.md)`")


def find_ai_kit(repo: Path, given: str | None) -> Path | None:
    """The ai-kit checkout that holds `claude/`, or None. Same search as
    tools/claude-prompts-link.py: the repo's parent (Mac) or ../ai-kit (PC)."""
    candidates = [Path(given)] if given else [repo.parent, repo.parent / "ai-kit"]
    for c in candidates:
        if (c / "claude").is_dir():
            return c.resolve()
    return None


def public_source(kit: Path | None, rel: str) -> Path | None:
    """The public copy of a rule (`rules/...`), or None. `rules/opencode/` is
    under ai-kit `opencode/`, every other rule under `claude/`."""
    if kit is None:
        return None
    src = kit / ("opencode" if rel.startswith("rules/opencode/") else "claude") / rel
    return src if src.is_file() else None


def opencode_rules(kit: Path | None) -> list[str]:
    """Every public opencode rule, as this repo's `rules/opencode/<name>`.
    opencode has no CLAUDE.md to list them: ai-kit's folder is the declaration."""
    d = kit / "opencode" / "rules" / "opencode" if kit else None
    if d is None or not d.is_dir():
        return []
    return sorted(f"rules/opencode/{p.name}" for p in d.glob("*.md"))


def linked_files(repo: Path, folder: str) -> list[str]:
    """The files this repo takes from ai-kit, as `<folder>/<name>`. Serves
    both `tools` and `hooks`: the names in `<folder>/.gitignore` are the
    declaration: one file both lists the links and keeps them out of git.
    Blank lines and `#` comments are skipped."""
    f = repo / folder / ".gitignore"
    if not f.is_file():
        return []
    names = (ln.strip() for ln in f.read_text(encoding="utf-8").splitlines())
    return sorted(f"{folder}/{n}" for n in names if n and not n.startswith("#"))


def _same_file(a: Path, b: Path) -> bool:
    """`a` is a link to `b`, or (the copy fallback) has identical bytes."""
    if Path(os.path.realpath(a)) == Path(os.path.realpath(b)):
        return True
    return a.is_file() and filecmp.cmp(a, b, shallow=False)


def public_problems(repo: Path, kit: Path | None, want: list[str]) -> list[str]:
    """What is wrong with this repo's copies of the public rules."""
    out = []
    for rel in want:
        local, src = repo / rel, public_source(kit, rel)
        if src is None:
            if not local.is_file():
                out.append(f"{rel} is imported but is in neither repo")
            continue
        if not local.exists():
            out.append(f"{rel} is public but not linked into this repo")
        elif not _same_file(local, src):
            out.append(f"{rel} here differs from the public copy {src}")
    return out


def is_source(repo: Path, kit: Path | None, rel: str) -> bool:
    """`rel` here IS the public copy (this repo is ai-kit's `claude/`), so
    git tracking it is right, not a committed link."""
    src = public_source(kit, rel)
    return src is not None and os.path.abspath(repo / rel) == os.path.abspath(src)


def self_problems(repo: Path, kit: Path | None) -> list[str]:
    """This linker's real copy, when it differs from ai-kit's."""
    src, local = public_source(kit, SELF), repo / SELF
    if src is None or not local.is_file() or is_source(repo, kit, SELF):
        return []
    if _same_file(local, src):
        return []
    return [f"{SELF} differs from ai-kit's copy; copy {src} over it"]


def tracked(repo: Path, rels: list[str]) -> list[str]:
    """Each linked rule path git still tracks. A tracked path gets this
    machine's link committed (measured 2026-12-23: three links with Mac paths
    reached the PC's branch). Not a git repo: nothing to check."""
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "ls-files", "--", *rels],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return []
    return [
        f"{rel} is tracked by git, so this machine's link gets committed; "
        f"run: git -C {repo} rm --cached {rel}"
        for rel in out.split()
    ]


def untracked_lists(repo: Path) -> list[str]:
    """Each `<folder>/.gitignore` link list git does not track. A path commit
    skips a new file, so the files it lists left git while the list stayed
    behind, and a pull elsewhere had neither (measured 2026-12-25 on hooks).
    Not a git repo: nothing to check."""
    out = []
    for folder in ("tools", "hooks"):
        rel = f"{folder}/.gitignore"
        if not linked_files(repo, folder):
            continue
        try:
            known = subprocess.run(
                ["git", "-C", str(repo), "ls-files", "--", rel],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return []
        if not known:
            out.append(
                f"{rel} lists links but git does not track it, so a pull "
                f"elsewhere gets no list; run: git -C {repo} add {rel}"
            )
    return out


def apply_public(repo: Path, kit: Path | None, want: list[str]) -> list[str]:
    """Link each public rule into this repo. Returns what it could not fix."""
    notes = []
    for rel in want:
        local, src = repo / rel, public_source(kit, rel)
        if src is None or (local.exists() and _same_file(local, src)):
            continue
        if local.is_symlink():
            _remove_link(local)
        elif local.exists():
            notes.append(f"{local} is a real file that differs from {src}; left it")
            continue
        local.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(src, local)
        except OSError:
            shutil.copyfile(src, local)
            notes.append(f"{rel}: no link allowed here, COPIED; re-run after a pull")
    return notes


def _listed(repo: Path, pattern: re.Pattern[str]) -> list[str] | None:
    """Every `rules/...` path `pattern` captures in CLAUDE.md. None: no CLAUDE.md."""
    claude = repo / "CLAUDE.md"
    if not claude.is_file():
        return None
    out = []
    for line in claude.read_text(encoding="utf-8").splitlines():
        m = pattern.match(line)
        if m:
            out.append(m.group(1))
    return out


def wanted(repo: Path) -> list[str] | None:
    """The `@rules/...` imports in CLAUDE.md, repo-relative. None: no CLAUDE.md."""
    return _listed(repo, IMPORT_RE)


def on_demand(repo: Path) -> list[str]:
    """The read-on-demand rules CLAUDE.md lists as "- `rules/...md`: trigger"."""
    return _listed(repo, ON_DEMAND_RE) or []


def _rel_md(target: Path) -> list[str]:
    """Every .md under a real target dir, relative, forward slashes."""
    return sorted(p.relative_to(target).as_posix() for p in target.rglob("*.md"))


def problems(
    repo: Path, target: Path, want: list[str], check_targets: bool = True
) -> list[str]:
    """What is wrong with `target`, in plain words. Empty means right.
    `check_targets=False` skips where each link points, for a caller (the lint
    in a lane worktree) whose repo is not the checkout the links point into."""
    rules = "rules/"
    if target.is_symlink():
        return [f"{target} is ONE link to a whole folder, so every file in it loads"]
    if not target.is_dir():
        return [f"{target} does not exist, so CLAUDE.md's imports cannot resolve"]
    found = _rel_md(target)
    need = [w[len(rules) :] for w in want]
    out = []
    for rel in found:
        if rel not in need:
            out.append(f"{rel} is auto-loaded but CLAUDE.md does not import it")
    for rel in need:
        link = target / rel
        src = repo / rules / rel
        if not link.is_symlink():
            out.append(f"{rel} is missing or is not a link")
        elif check_targets and Path(os.path.realpath(link)) != Path(
            os.path.realpath(src)
        ):
            out.append(f"{rel} links somewhere other than {src}")
    return out


def _remove_link(path: Path) -> None:
    """Remove a link and never what it points at. A Windows directory link
    needs rmdir; a file link, or any link on POSIX, needs unlink."""
    try:
        os.unlink(path)
    except OSError:
        os.rmdir(path)


def _foreign(link: Path, repo: Path) -> bool:
    """True when `link` is live and points outside this repo's rules/.

    ~/.claude/rules is one folder per machine, but any checkout's copy of this
    tool can run against it. Running the public kit's copy (whose CLAUDE.md is
    a template with no imports) once removed all four live rule links another
    checkout had made (2026-12-24). A live link into someone else's rules/ is
    that checkout's choice: left alone and reported, never undone. A dead link
    is anyone's to clear."""
    if not os.path.exists(link):
        return False
    raw = Path(os.readlink(link))
    if not raw.is_absolute():
        raw = link.parent / raw
    try:
        Path(os.path.abspath(raw)).relative_to(Path(os.path.abspath(repo / "rules")))
    except ValueError:
        return True
    return False


def apply(repo: Path, target: Path, want: list[str]) -> list[str]:
    """Make `target` right. Returns what it could not fix: a real file, or a
    live link another checkout made."""
    rules = "rules/"
    if target.is_symlink():
        _remove_link(target)
    target.mkdir(parents=True, exist_ok=True)
    need = [w[len(rules) :] for w in want]
    stuck = []
    for rel in _rel_md(target):
        if rel in need:
            continue
        p = target / rel
        if p.is_symlink() and _foreign(p, repo):
            stuck.append(
                f"{p} links into another checkout; left alone. Run that "
                "checkout's tools/claude-rules-link.py instead"
            )
        elif p.is_symlink():
            _remove_link(p)
        else:
            stuck.append(
                f"{p} is a real file, not a link; moved nothing, delete it by hand"
            )
    for rel in need:
        link, src = target / rel, repo / rules / rel
        if link.is_symlink():
            if Path(os.path.realpath(link)) == Path(os.path.realpath(src)):
                continue
            if _foreign(link, repo):
                stuck.append(f"{link} links into another checkout; left alone")
                continue
            _remove_link(link)
        elif link.exists():
            stuck.append(f"{link} is a real file where a link belongs")
            continue
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(src, link)
    return stuck


def run(repo: Path, target: Path, do_apply: bool, kit: Path | None = None) -> int:
    want = wanted(repo)
    if want is None:
        print(f"claude-rules-link: no CLAUDE.md in {repo}, so no import list to follow")
        return 2
    rules = want + [r for r in on_demand(repo) + opencode_rules(kit) if r not in want]
    tools = linked_files(repo, "tools")
    hooks = linked_files(repo, "hooks")
    public = rules + tools + hooks
    if kit is None and any(not (repo / w).exists() for w in public):
        print(
            "claude-rules-link: ai-kit not found and a listed rule is missing "
            "here; pass --ai-kit <path>"
        )
        return 2
    if do_apply:
        for s in apply_public(repo, kit, public) + apply(repo, target, want):
            print(f"claude-rules-link: {s}")
    left = (
        public_problems(repo, kit, public)
        + problems(repo, target, want)
        + (
            tracked(repo, [r for r in public if not is_source(repo, kit, r)])
            + untracked_lists(repo)
            if kit is not None
            else []
        )
        + self_problems(repo, kit)
    )
    for p in left:
        print(f"claude-rules-link: WRONG: {p}")
    if left:
        if not do_apply:
            print(
                "claude-rules-link: fix with: python tools/claude-rules-link.py --apply"
            )
        return 1
    print(
        f"claude-rules-link: {target} holds exactly the {len(want)} imported "
        f"rule file(s), as links; {len(rules)} listed rule(s) match ai-kit"
        + (f"; {len(tools)} linked tool(s)" if tools else "")
        + (f"; {len(hooks)} linked hook(s)" if hooks else "")
    )
    return 0


def self_test() -> int:
    total = passed = 0

    def want_(label: str, cond: bool) -> None:
        nonlocal total, passed
        total += 1
        if cond:
            passed += 1
        else:
            print(f"self-test FAIL: {label}")

    def repo_at(td: Path) -> Path:
        repo = td / "repo"
        for rel in ("shared/a.md", "shared/b.md", "shared/lanes.md", "claude/jobs.md"):
            (repo / "rules" / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / "rules" / rel).write_text("x", encoding="utf-8")
        (repo / "CLAUDE.md").write_text(
            "# g\n@rules/shared/a.md\n@rules/shared/b.md\nsee `rules/claude/jobs.md`\n",
            encoding="utf-8",
        )
        return repo

    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        repo = repo_at(td)
        target = td / "claude" / "rules"
        target.parent.mkdir()
        try:
            os.symlink(repo / "rules", target, target_is_directory=True)
        except OSError as exc:
            print(f"self-test: CANNOT CREATE LINKS here ({exc}), so nothing was tested")
            return 1
        want_(
            "imports are read from CLAUDE.md, prose mentions are not",
            wanted(repo) == ["rules/shared/a.md", "rules/shared/b.md"],
        )
        want_("a link to the whole folder is wrong", run(repo, target, False) == 1)
        want_("apply makes it right", run(repo, target, True) == 0)
        want_(
            "only the two imports are left",
            _rel_md(target) == ["shared/a.md", "shared/b.md"],
        )
        want_(
            "the repo's own files survive removing the folder link",
            (repo / "rules" / "claude" / "jobs.md").is_file()
            and (repo / "rules" / "shared" / "lanes.md").is_file(),
        )
        want_(
            "each one links to the repo copy",
            Path(os.path.realpath(target / "shared" / "a.md"))
            == Path(os.path.realpath(repo / "rules" / "shared" / "a.md")),
        )
        want_("a second apply changes nothing", run(repo, target, True) == 0)
        (repo / "CLAUDE.md").write_text("@rules/shared/a.md\n", encoding="utf-8")
        want_(
            "an import removed from CLAUDE.md makes its link wrong",
            run(repo, target, False) == 1,
        )
        want_(
            "and apply removes that link",
            run(repo, target, True) == 0 and _rel_md(target) == ["shared/a.md"],
        )
        (target / "shared" / "stray.md").write_text("real", encoding="utf-8")
        want_(
            "a real file in the way is refused and kept",
            run(repo, target, True) == 1 and (target / "shared" / "stray.md").is_file(),
        )
        (target / "shared" / "stray.md").unlink()
        other = td / "other" / "rules" / "shared" / "o.md"
        other.parent.mkdir(parents=True)
        other.write_text("o", encoding="utf-8")
        os.symlink(other, target / "shared" / "o.md")
        os.symlink(td / "gone.md", target / "shared" / "dead.md")
        want_(
            "a live link into another checkout is refused and kept",
            run(repo, target, True) == 1 and (target / "shared" / "o.md").is_symlink(),
        )
        want_(
            "a dead link is cleared",
            not (target / "shared" / "dead.md").is_symlink(),
        )
        (target / "shared" / "o.md").unlink()

    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        want_("no CLAUDE.md is exit 2", run(td, td / "rules", False) == 2)
        repo = repo_at(td)
        want_(
            "a missing target is wrong, and apply creates it",
            run(repo, td / "none" / "rules", False) == 1
            and run(repo, td / "none" / "rules", True) == 0,
        )

    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        kit = td / "kit"
        repo = kit / "bank"
        (kit / "claude" / "rules" / "shared").mkdir(parents=True)
        (kit / "claude" / "rules" / "shared" / "pub.md").write_text("public", "utf-8")
        (repo / "rules" / "shared").mkdir(parents=True)
        (repo / "rules" / "shared" / "own.md").write_text("private", "utf-8")
        (repo / "CLAUDE.md").write_text(
            "@rules/shared/pub.md\n@rules/shared/own.md\n", encoding="utf-8"
        )
        target = td / "home" / "rules"
        want_(
            "ai-kit is found as the repo's parent",
            find_ai_kit(repo, None) == kit.resolve(),
        )
        want_(
            "a public rule not yet linked is wrong", run(repo, target, False, kit) == 1
        )
        want_("apply links public and private", run(repo, target, True, kit) == 0)
        want_(
            "the repo path now resolves to the public copy",
            (repo / "rules" / "shared" / "pub.md").read_text("utf-8") == "public",
        )
        want_(
            "~/.claude reaches the public copy through the repo path",
            (target / "shared" / "pub.md").read_text("utf-8") == "public",
        )
        want_("a second apply changes nothing", run(repo, target, True, kit) == 0)
        local = repo / "rules" / "shared" / "pub.md"
        _remove_link(local)
        local.write_text("stale fork", encoding="utf-8")
        want_(
            "a real file that differs from the public copy is refused and kept",
            run(repo, target, True, kit) == 1
            and local.read_text("utf-8") == "stale fork",
        )
        local.write_text("public", encoding="utf-8")
        want_(
            "an identical copy (the no-link fallback) is right",
            run(repo, target, False, kit) == 0,
        )
        local.unlink()
        want_(
            "a missing rule with ai-kit not found is exit 2",
            run(repo, target, False, None) == 2,
        )
        local.write_text("public", encoding="utf-8")
        (kit / "claude" / "rules" / "claude").mkdir()
        (kit / "claude" / "rules" / "claude" / "od.md").write_text("od", "utf-8")
        (repo / "CLAUDE.md").write_text(
            "@rules/shared/pub.md\n@rules/shared/own.md\n"
            "- `rules/claude/od.md`: read on demand\n",
            encoding="utf-8",
        )
        want_(
            "a listed on-demand rule is read from CLAUDE.md",
            on_demand(repo) == ["rules/claude/od.md"],
        )
        want_(
            "an on-demand public rule not yet linked is wrong",
            run(repo, target, False, kit) == 1,
        )
        want_("apply links it", run(repo, target, True, kit) == 0)
        od = repo / "rules" / "claude" / "od.md"
        want_(
            "its repo path resolves to the public copy",
            od.is_file() and od.read_text("utf-8") == "od",
        )
        want_(
            "and it is NOT auto-loaded from ~/.claude/rules",
            not (target / "claude" / "od.md").exists(),
        )
        git = ["git", "-C", str(repo)]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "rules/claude/od.md"], check=True)
        want_(
            "a linked rule git still tracks is wrong",
            run(repo, target, False, kit) == 1,
        )
        subprocess.run([*git, "rm", "-q", "--cached", "rules/claude/od.md"], check=True)
        want_("untracked again, it is right", run(repo, target, False, kit) == 0)
        (kit / "opencode" / "rules" / "opencode").mkdir(parents=True)
        (kit / "opencode" / "rules" / "opencode" / "oc.md").write_text("oc", "utf-8")
        want_(
            "a public opencode rule not yet linked is wrong",
            run(repo, target, False, kit) == 1,
        )
        want_("apply links it too", run(repo, target, True, kit) == 0)
        oc = repo / "rules" / "opencode" / "oc.md"
        want_(
            "its repo path resolves to ai-kit's opencode copy",
            oc.is_file() and oc.read_text("utf-8") == "oc",
        )
        want_(
            "and it never reaches ~/.claude/rules",
            not (target / "opencode" / "oc.md").exists(),
        )
        (kit / "claude" / "tools").mkdir(parents=True)
        (kit / "claude" / "tools" / "pub.py").write_text("print(1)\n", "utf-8")
        (repo / "tools").mkdir(exist_ok=True)
        (repo / "tools" / ".gitignore").write_text(
            "# linked from ai-kit\npub.py\n\n", encoding="utf-8"
        )
        (kit / "claude" / "hooks").mkdir(parents=True)
        (kit / "claude" / "hooks" / "pub.sh").write_text("echo 1\n", "utf-8")
        (repo / "hooks").mkdir(exist_ok=True)
        (repo / "hooks" / ".gitignore").write_text("pub.sh\n", encoding="utf-8")
        want_(
            "the tools/.gitignore names are the linked tools",
            linked_files(repo, "tools") == ["tools/pub.py"],
        )
        want_(
            "the hooks/.gitignore names are the public hooks",
            linked_files(repo, "hooks") == ["hooks/pub.sh"],
        )
        want_(
            "a link list git does not track is wrong, for tools and hooks",
            len(untracked_lists(repo)) == 2,
        )
        subprocess.run(
            [*git, "add", "tools/.gitignore", "hooks/.gitignore"], check=True
        )
        want_("tracked, the lists are right", untracked_lists(repo) == [])
        want_(
            "a declared public tool not yet linked is wrong",
            run(repo, target, False, kit) == 1,
        )
        want_("apply links the tool", run(repo, target, True, kit) == 0)
        tool = repo / "tools" / "pub.py"
        want_(
            "the bank's tools/<name> is ai-kit's claude/tools/<name>",
            tool.is_file()
            and Path(os.path.realpath(tool))
            == Path(os.path.realpath(kit / "claude" / "tools" / "pub.py")),
        )
        hook = repo / "hooks" / "pub.sh"
        want_(
            "the bank's hooks/<name> is ai-kit's claude/hooks/<name>",
            hook.is_file()
            and Path(os.path.realpath(hook))
            == Path(os.path.realpath(kit / "claude" / "hooks" / "pub.sh")),
        )
        (kit / "claude" / "rules" / "shared" / "pub.md").unlink()
        local.unlink()
        want_("an import in neither repo is wrong", run(repo, target, True, kit) == 1)
        (kit / "claude" / "rules" / "shared" / "pub.md").write_text("public", "utf-8")
        local.write_text("public", encoding="utf-8")
        own = repo / SELF
        (kit / "claude" / SELF).write_text("linker v2\n", "utf-8")
        own.write_text("linker v1\n", encoding="utf-8")
        want_(
            "a linker copy that differs from ai-kit's is wrong",
            run(repo, target, False, kit) == 1,
        )
        own.write_text("linker v2\n", encoding="utf-8")
        want_(
            "an identical linker copy is right",
            run(repo, target, False, kit) == 0,
        )
        pub = kit / "claude"
        (pub / "CLAUDE.md").write_text("@rules/shared/pub.md\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(kit), "init", "-q"], check=True)
        subprocess.run(
            ["git", "-C", str(kit), "add", "claude/rules/shared/pub.md"], check=True
        )
        want_(
            "run inside ai-kit itself, its own tracked rules are not links",
            run(pub, td / "home2" / "rules", True, kit) == 0,
        )

    print(f"claude-rules-link self-test: {passed}/{total} checks passed")
    return 0 if passed == total else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="claude-rules-link")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--claude-dir", default=str(Path.home() / ".claude"))
    ap.add_argument("--ai-kit", default=None)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    kit = find_ai_kit(REPO, a.ai_kit)
    return run(REPO, Path(a.claude_dir) / "rules", a.apply, kit)


if __name__ == "__main__":
    sys.exit(main())
