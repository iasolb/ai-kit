#!/usr/bin/env python3
"""portability-check.py: find machine-specific paths and branch assumptions.

Four assertions, read from SOURCE TEXT and AST, never importing the tools
they inspect (importing would execute the tool being checked; reading its
source cannot). The one exception is machinelib.py's memory_bank_root(), the
resolver this order ships: it is imported and exercised directly, because a
resolver must be proven to RUN, not just to read.

    0. Every file under tools/ parses on this interpreter. A file that will
       not parse cannot run here, so there is no exemption list.
    2. No file under tools/ returns or defaults to the bare string "windows"
       as a branch value. Detected via ast: a Return of the constant, a
       keyword-argument default of "windows" on a parameter whose name
       contains branch or base, an assignment to a name containing branch
       whose value is the constant. Legitimate sites are an explicit named
       list. The distinction that matters: "what branch does THIS machine
       own" is the bug; "what branch is the PC" is not.
    3. No MODULE-LEVEL AnnAssign under tools/ uses a PEP-604 union (an
       annotation containing a BinOp BitOr). Module scope only: walk
       tree.body, do not recurse into functions or classes. A union in a
       function or class annotation is not evaluated at import and is fine;
       a module-level one is evaluated on Python 3.9 and raises TypeError.
    4. No file under tools/ hardcodes the BARE memory-bank root fragment:
       "Documents/ai/memory-bank" (or ai-memory-bank) with either slash,
       when it is NOT preceded by a home prefix. 31 files once carried it,
       and that is why neither machine could move.

Check 1 and the home-prefixed half of old check 4 are RETIRED. Every
home-prefixed spelling they caught (one machine's interpreter path, and the
memory-bank root under /Users/, /home/, a drive Users backslash, /c/Users/ or
/mnt/c..., forward-slash, backslash or escaped) is also caught by
dev-kit's path-literals.py against this repo's .path-literals.toml, so
there is one path checker, not two. The bare fragment above is the one
spelling path-literals does not catch -- it requires a home prefix -- so
that part of check 4 stays here. Its legitimate homes are machinelib.py
and this file (which describes the fragment); every other former exemption
carried only home-prefixed spellings and belongs in .path-literals.toml.

Exit 0 when clean, exit 1 with one line per finding when not.

--self-test proves every assertion by BREAKING the behaviour in a fresh
temporary directory, watching it go red, then restoring it and watching it go
green. An assertion only ever seen passing is not known to run
(rules/shared/memory-integrity.md rule 2). The self-test never reads the real
tools/ directory as the subject: the resolver under test is imported from the
file this order ships, and every scan check runs against its own fixtures.
"""

import argparse
import ast
import importlib.util
import os
import re
import sys
import tempfile
import warnings
from pathlib import Path

# abspath, never resolve(): linked into a memory bank, this scans the bank's
# tools/, not the kit the link points at.
TOOLS = Path(os.path.abspath(__file__)).parent

# Check 2 exemptions. Each is the "what branch is the PC" half of the
# distinction, never "what branch does THIS machine own":
#   cleanup-crew.py          is_ancestor(..., base="windows") compares to the
#                            PC's branch deliberately.
#   check-lane-from-brief.py passes --base-branch windows: a PC lane's base.
#   land-lane.py             BASE_BRANCH = "windows": the declared base it
#                            lands memory-bank lanes onto.
#   lane-from-brief.py       BASE_BRANCH = "windows": the same declared base.
#   lint.py                  _BASE_BRANCH = "windows": the PC merge-base.
#   machinelib.py            machine_branch() RETURNS "windows" as the
#                            fallback; that is the one home of the machine fact.
#   portability-check.py     the self-test fixtures build their own world.
#   pc.py                    REMOTE_BRANCH = "windows": every name in that block
#                            is prefixed REMOTE and describes THE PC, read from
#                            the Mac over ssh. It is the textbook "what branch
#                            is the PC" case this check's own docstring calls
#                            legitimate. Added 2026-09-16.
CHECK2_EXEMPT = {
    "cleanup-crew.py",
    "check-lane-from-brief.py",
    "land-lane.py",
    "lane-from-brief.py",
    "lint.py",
    "machinelib.py",
    "portability-check.py",
    "pc.py",
}

# Check 4 exemptions, for the BARE fragment only. Home-prefixed spellings
# are path-literals.toml's job now, so the former homes that carried only
# those (fixtures, gatelib.py's rewrite table, pc.py and usage.py's remote
# paths) are declared there. What is left:
#   machinelib.py        the one home of the memory-bank root.
#   portability-check.py this file describes and matches the fragment.
CHECK4_EXEMPT = {
    "machinelib.py",
    "portability-check.py",
}

# The fragment every file hardcoded: "Documents/ai/memory-bank" (or
# ai-memory-bank) with either slash. Collapsed from the escaped form
# ("Documents\\ai\\memory-bank") in check4 before matching. Only a fragment NOT
# preceded by a home prefix is flagged here; a home prefix is exactly what
# path-literals requires.
ROOT_LITERAL_RE = re.compile(r"Documents[\\/]ai[\\/](?:ai-)?memory-bank")
_USER = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_HOME_PREFIX_RE = re.compile(
    rf"(?:/(?:mnt/)?[A-Za-z]/Users/{_USER}"
    rf"|/(?:Users|home)/{_USER}"
    rf"|[A-Za-z]:[\\/]+Users[\\/]+{_USER})[\\/]*$"
)
# The characters path-literals refuses to start a match after; a home prefix
# preceded by one of these is not a match path-literals would catch either.
_HOME_BOUNDARY_BLOCKERS = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./\\-"
)


def _is_home_prefixed(text: str, fragment_start: int) -> bool:
    """True when a home prefix path-literals would catch ends at the fragment."""
    match = _HOME_PREFIX_RE.search(text[:fragment_start])
    if match is None:
        return False
    return match.start() == 0 or text[match.start() - 1] not in _HOME_BOUNDARY_BLOCKERS


def check4(root):
    """The bare memory-bank root fragment must not appear outside the
    exemptions. Home-prefixed spellings are retired to path-literals, which
    catches every one of them; the bare fragment is the form it cannot."""
    findings = []
    for path in sorted(Path(root).glob("*.py")):
        if path.name in CHECK4_EXEMPT:
            continue
        # Collapse escaped backslashes (`"Documents\\ai\\ai-memory-bank"`) so
        # a string written either way matches the same literal.
        text = _read(path).replace("\\\\", "\\")
        for match in ROOT_LITERAL_RE.finditer(text):
            if _is_home_prefixed(text, match.start()):
                continue
            findings.append(
                f"{path.name}: contains a hardcoded memory-bank root literal"
            )
            break
    return findings


def _read(path):
    return path.read_text(encoding="utf-8", errors="replace")


def _is_windows_const(node):
    return isinstance(node, ast.Constant) and node.value == "windows"


def _tree(path):
    """The parsed file, or None when this interpreter cannot parse it.

    THE FILENAME IS PASSED ON PURPOSE. Without it a SyntaxError carries
    `<unknown>`, so `tools/lint.py` printed "the portability check could not
    run (unterminated string literal, line 160)" and named no casualty;
    finding the file took a loop over every tool in the directory.
    """
    try:
        return ast.parse(_read(path), filename=str(path))
    except SyntaxError:
        return None


def check0(root):
    """A tool that will not PARSE here cannot run here.

    The most portable-fault thing there is, and it belongs to this check rather
    than to a caller's exception handler. `check2` and `check3` used to let the
    SyntaxError escape, which took this whole check down, and `tools/lint.py`
    with it, on every Python before 3.12: `store-export.py` held an f-string
    whose replacement field spanned two lines, which is PEP 701 syntax and
    legal only from 3.12. Measured 2026-09-22 on 3.11.15 in a cloud container,
    where it also blocked the store export the rest of that lint depends on.

    NO EXEMPTION LIST, deliberately. Every other check here has one, because
    every other finding can be a legitimate machine-specific choice. A file
    that does not parse never is.
    """
    findings = []
    for path in sorted(Path(root).glob("*.py")):
        try:
            ast.parse(_read(path), filename=str(path))
        except SyntaxError as exc:
            findings.append(
                "%s:%d: does not parse on Python %d.%d (%s), so this tool "
                "cannot run on every machine"
                % (
                    path.name,
                    exc.lineno or 1,
                    sys.version_info.major,
                    sys.version_info.minor,
                    exc.msg,
                )
            )
    return findings


def check2(root):
    """Bare "windows" must not be returned or defaulted as a branch value."""
    findings = []
    for path in sorted(Path(root).glob("*.py")):
        if path.name in CHECK2_EXEMPT:
            continue
        tree = _tree(path)
        if tree is None:
            continue  # check0 owns the parse failure; no double count
        for node in ast.walk(tree):
            if isinstance(node, ast.Return) and _is_windows_const(node.value):
                findings.append(
                    f"{path.name}:{node.lineno}: returns the bare "
                    f"string 'windows' as a branch value"
                )
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = node.args.args
                defaults = node.args.defaults
                for arg, default in zip(args[len(args) - len(defaults) :], defaults):  # noqa: B905
                    if _is_windows_const(default) and (
                        "branch" in arg.arg.lower() or "base" in arg.arg.lower()
                    ):
                        findings.append(
                            f"{path.name}:{node.lineno}: parameter "
                            f"'{arg.arg}' defaults to the bare string "
                            f"'windows'"
                        )
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (
                        isinstance(target, ast.Name)
                        and "branch" in target.id.lower()
                        and _is_windows_const(node.value)
                    ):
                        findings.append(
                            f"{path.name}:{node.lineno}: assigns the bare "
                            f"string 'windows' to '{target.id}'"
                        )
            if (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and "branch" in node.target.id.lower()
                and _is_windows_const(node.value)
            ):
                findings.append(
                    f"{path.name}:{node.lineno}: assigns the bare "
                    f"string 'windows' to '{node.target.id}'"
                )
    return findings


def _has_union(expr):
    for node in ast.walk(expr):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return True
    return False


def check3(root):
    """Module-level annotations must not use a PEP-604 union."""
    findings = []
    for path in sorted(Path(root).glob("*.py")):
        tree = _tree(path)
        if tree is None:
            continue  # check0 owns the parse failure; no double count
        for node in tree.body:
            if (
                isinstance(node, ast.AnnAssign)
                and node.annotation is not None
                and _has_union(node.annotation)
            ):
                findings.append(
                    f"{path.name}:{node.lineno}: module-level "
                    f"annotation uses a PEP-604 union"
                )
    return findings


def _load_machinelib():
    """Import the real machinelib.py under test by absolute path. Importing
    executes the module, which is safe: machinelib has no side effects at
    import. Loaded by path because the self-test must prove the shipped
    resolver runs, not a copy that could drift."""
    spec = importlib.util.spec_from_file_location(
        "_machinelib_under_test", TOOLS / "machinelib.py"
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load tools/machinelib.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def self_test():
    """Prove each check by breaking the behaviour, then restoring it.

    Runs only against fresh temp directories; the real tools/ is never read
    here (the resolver under test is imported from the file this order ships).
    The violating fixture is planted and asserted RED, then removed and
    asserted GREEN.
    """
    assertions = 0
    fails = []

    def check(cond, label):
        nonlocal assertions
        assertions += 1
        if not cond:
            fails.append(label)

    base = Path(tempfile.mkdtemp(prefix="portability-selftest-"))
    try:
        # ---- the resolver: memory_bank_root() ----
        d0 = base / "zero"
        d0.mkdir()
        mod = _load_machinelib()

        repo = d0 / "repo"
        (repo / "tools").mkdir(parents=True)
        (repo / ".git").mkdir()
        # The script that was run is where the search starts; REPO_PATH (the
        # environment, then the machine's config file) wins over it. Both are
        # isolated so this machine's own settings never leak into the test.
        mod._invoked_script = lambda: repo / "tools" / "x.py"
        saved_env = os.environ.pop("REPO_PATH", None)
        saved_conf = os.environ.get("WORKBENCH_CONF")
        os.environ["WORKBENCH_CONF"] = str(d0 / "no-such.conf")
        try:
            got = mod.memory_bank_root()
            check(
                got == repo,
                "resolver: expected the repository containing the script "
                "(%s), got %s" % (repo, got),
            )

            override = d0 / "override"
            os.environ["REPO_PATH"] = str(override)
            got = mod.memory_bank_root()
            check(
                got == override,
                "resolver: expected the REPO_PATH override (%s), "
                "got %s" % (override, got),
            )
            os.environ.pop("REPO_PATH", None)

            mod._invoked_script = lambda: d0 / "nowhere" / "script.py"
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                got = mod.memory_bank_root()
            check(
                got == mod.DEFAULT_MEMORY_BANK_ROOT,
                "resolver: expected the default fallback path, got %s" % got,
            )
            check(
                any(issubclass(w.category, RuntimeWarning) for w in caught),
                "resolver: the fallback was returned SILENTLY, with no warning",
            )
            try:
                mod.memory_bank_root(strict=True)
                check(
                    False,
                    "resolver: strict=True should raise RuntimeError "
                    "on the fallback, it returned instead",
                )
            except RuntimeError:
                pass
        finally:
            for key, val in (("REPO_PATH", saved_env), ("WORKBENCH_CONF", saved_conf)):
                if val is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = val

        # ---- check 2: "windows" as a branch value ----
        d2 = base / "two"
        d2.mkdir()
        bad_return = d2 / "bad-return.py"
        bad_return.write_text('def f():\n    return "windows"\n', encoding="utf-8")
        hits = check2(d2)
        check(
            any("bad-return.py" in h and "returns" in h for h in hits),
            'check 2: a bare `return "windows"` was NOT flagged',
        )
        bad_return.unlink()

        bad_default = d2 / "bad-default.py"
        bad_default.write_text(
            'def count(lane_dir, base="windows"):\n    return 0\n', encoding="utf-8"
        )
        hits = check2(d2)
        check(
            any("bad-default.py" in h and "defaults" in h for h in hits),
            "check 2: a base-named parameter defaulting to 'windows' was NOT flagged",
        )
        bad_default.unlink()

        bad_assign = d2 / "bad-assign.py"
        bad_assign.write_text('BASE_BRANCH = "windows"\n', encoding="utf-8")
        hits = check2(d2)
        check(
            any("bad-assign.py" in h and "assigns" in h for h in hits),
            "check 2: an assignment to a branch-named name was NOT flagged",
        )
        bad_assign.unlink()
        check(
            not check2(d2),
            "check 2: with every violation removed the scan is green again",
        )

        (d2 / "ok-tuple.py").write_text(
            'def f():\n    return PROD_REPO, "windows"\n', encoding="utf-8"
        )
        (d2 / "ok-set.py").write_text(
            'PROTECTED_BRANCHES = {"windows", "mac", "main"}\n', encoding="utf-8"
        )
        (d2 / "ok-call.py").write_text(
            'git("branch", "-b", "windows")\n', encoding="utf-8"
        )
        check(
            not check2(d2),
            "check 2: a tuple return, a set assignment and a call argument "
            "are NOT the bare-string bug and must not be flagged",
        )

        # ---- check 3: module-level PEP-604 union ----
        d3 = base / "three"
        d3.mkdir()
        bad_union = d3 / "bad-union.py"
        bad_union.write_text("CLI_GATE: str | None = None\n", encoding="utf-8")
        hits = check3(d3)
        check(
            any("bad-union.py" in h for h in hits),
            "check 3: a module-level `str | None` annotation was NOT flagged",
        )
        bad_union.unlink()
        check(
            not check3(d3),
            "check 3: after the union is removed the scan is green again",
        )

        (d3 / "ok-local.py").write_text(
            "def f():\n    x: str | None = None\n    return x\n", encoding="utf-8"
        )
        (d3 / "ok-class.py").write_text(
            "class C:\n    x: str | None = None\n", encoding="utf-8"
        )
        (d3 / "ok-optional.py").write_text(
            "from typing import Optional\nX: Optional[str] = None\n", encoding="utf-8"
        )
        check(
            not check3(d3),
            "check 3: a function-local or class-level union, and a "
            "module-level Optional, are not the import-time bug",
        )

        # ---- check 4: the BARE hardcoded memory-bank root fragment ----
        # Home-prefixed forms are retired to path-literals (see the module
        # docstring); the fixtures below are built at runtime so this file
        # carries no home literal of its own.
        d4 = base / "four"
        d4.mkdir()
        (d4 / "ok.py").write_text('REPO = "owner/ai-memory-bank"\n', encoding="utf-8")
        check(
            not check4(d4),
            "check 4: a GitHub slug is not a filesystem root and must not be flagged",
        )

        bad = d4 / "bad.py"
        bad.write_text('ROOT = "Documents/ai/ai-memory-bank"\n', encoding="utf-8")
        hits = check4(d4)
        check(
            any("bad.py" in h for h in hits),
            "check 4: the bare forward-slash root fragment was NOT flagged",
        )
        bad.unlink()

        bad_bslash = d4 / "bad-bslash.py"
        bad_bslash.write_text(
            'ROOT = r"Documents\\ai\\ai-memory-bank"\n', encoding="utf-8"
        )
        hits = check4(d4)
        check(
            any("bad-bslash.py" in h for h in hits),
            "check 4: the bare backslash root fragment was NOT flagged",
        )
        bad_bslash.unlink()

        bad_esc = d4 / "bad-esc.py"
        bad_esc.write_text(
            'ROOT = "Documents\\\\ai\\\\ai-memory-bank"\n',
            encoding="utf-8",
        )
        hits = check4(d4)
        check(
            any("bad-esc.py" in h for h in hits),
            "check 4: the bare escaped-backslash fragment was NOT flagged",
        )
        bad_esc.unlink()

        bad_rooted = d4 / "bad-rooted.py"
        bad_rooted.write_text(
            'ROOT = "/Documents/ai/ai-memory-bank"\n', encoding="utf-8"
        )
        hits = check4(d4)
        check(
            any("bad-rooted.py" in h for h in hits),
            "check 4: a rooted fragment with no home prefix was NOT flagged",
        )
        bad_rooted.unlink()

        # Built at runtime so this file carries no home literal of its own.
        win_root = "C:" + "\\Users\\" + "sample" + "\\Documents\\ai\\ai-memory-bank"
        home_forms = {
            "home-raw.py": 'ROOT = r"%s"\n' % win_root,
            "home-fwd.py": 'ROOT = "%s"\n' % win_root.replace("\\", "/"),
            "home-esc.py": 'ROOT = "%s"\n' % win_root.replace("\\", "\\\\"),
            "home-gitbash.py": 'ROOT = "%s"\n'
            % ("/c" + win_root.replace("\\", "/")[2:]),
        }
        for name, content in home_forms.items():
            (d4 / name).write_text(content, encoding="utf-8")
        check(
            not check4(d4),
            "check 4: home-prefixed forms are path-literals' job now and "
            "must not be flagged here",
        )
        for name in home_forms:
            (d4 / name).unlink()

        (d4 / "machinelib.py").write_text(
            'HISTORY = "Documents/ai/ai-memory-bank"\n', encoding="utf-8"
        )
        check(
            not check4(d4),
            "check 4: machinelib.py keeps its bare-fragment history unflagged",
        )
        (d4 / "portability-check.py").write_text(
            'HISTORY = "Documents/ai/ai-memory-bank"\n', encoding="utf-8"
        )
        check(
            not check4(d4),
            "check 4: portability-check.py keeps its own fragment unflagged",
        )
    finally:
        import shutil

        shutil.rmtree(base, ignore_errors=True)

    for f in fails:
        print("self-test FAIL: %s" % f)
    if fails:
        return 1
    print(
        "self-test: %d assertions passed; every positive assertion was seen "
        "red against its planted violation before the fixture was restored" % assertions
    )
    return 0


def findings(root=None) -> list:
    """Every finding, as a list, for a caller that is not a shell.

    THE IMPORTABLE ENTRY POINT, added 2026-09-16 when `tools/lint.py` started
    running this check. A caller must never get these by running this file and
    parsing its stdout: a regex that stops matching would return an empty list
    and read as CLEAN, which is the scrape fault named in
    `rules/shared/memory-integrity.md` ("one tool must never scrape another
    tool's prose"). `main()` below prints what this returns, so the two can
    never disagree.
    """
    root = Path(root) if root else TOOLS
    return check0(root) + check2(root) + check3(root) + check4(root)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", help="directory to scan (default: this tools/)")
    ap.add_argument(
        "--self-test",
        action="store_true",
        help="prove the checks against temp fixtures and exit",
    )
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    findings_ = findings(a.root)
    for line in findings_:
        print(line)
    if findings_:
        print("portability-check: %d finding(s)" % len(findings_))
        return 1
    print("portability-check: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
