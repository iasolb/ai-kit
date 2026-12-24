"""scrape-census: re-measure which tools parse another tool's printed output

This module answers: which local Python files (in a directory) both run
another tool (via subprocess.*) that references a sibling Python file, and
which files parse text (via re.*). It exposes two entry points:
- census(tools_dir: Path) -> (scrapers, scanned_count)
- main(argv: list[str]) -> int

The self-test mode (--self-test) builds a tiny fixture directory and checks
six behaviours exactly as described in the gate. The tests are designed to run
without any external dependencies and never touch the real repository.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import sys
import tempfile
from pathlib import Path

PyTuple = tuple[str, list[str], list[int]]  # (file, callees, lines)


def _py_filenames_in_dir(directory: Path) -> list[str]:
    files = sorted([p.name for p in directory.glob("*.py") if p.is_file()])
    return files


def _extract_strs(node: ast.AST) -> list[str]:
    strs: list[str] = []
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            strs.append(child.value)
        # For compatibility with older Python ASTs
        if (
            hasattr(ast, "Str")
            and isinstance(child, ast.Str)
            and isinstance(child.s, str)
        ):
            strs.append(child.s)
    return strs


def _collect_calls(tree: ast.AST) -> list[ast.Call]:
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            calls.append(node)
    return calls


def _is_subprocess_call(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        if func.value.id == "subprocess" and func.attr in {
            "run",
            "check_output",
            "call",
            "check_call",
            "Popen",
        }:
            return True
    return False


def _captures_output(call: ast.Call) -> bool:
    """Only a call that KEEPS the child's stdout can be scraping it. WHY
    (2026-10-06 re-measure): drive-lane.py sends go.py to DEVNULL and
    queue-pass.py reads only an exit code, and both were counted."""
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr == "check_output":
        return True
    for kw in call.keywords:
        if (
            kw.arg == "capture_output"
            and isinstance(kw.value, ast.Constant)
            and kw.value.value is True
        ):
            return True
        if (
            kw.arg == "stdout"
            and isinstance(kw.value, ast.Attribute)
            and kw.value.attr == "PIPE"
        ):
            return True
    return False


def _names_file(s: str, f: str) -> bool:
    """f appears in s as a whole file name: "queue-state.py" does not name "state.py"."""
    return re.search(r"(?<![\w.-])" + re.escape(f) + r"(?![\w.-])", s) is not None


def _is_re_usage(call: ast.Call) -> bool:
    func = call.func
    # re.X or X on import-from style
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        if func.value.id == "re" and func.attr in {
            "search",
            "match",
            "fullmatch",
            "findall",
            "finditer",
            "compile",
        }:
            return True
    if isinstance(func, ast.Name) and func.id in {
        "search",
        "match",
        "fullmatch",
        "findall",
        "finditer",
        "compile",
    }:
        return True
    return False


def _find_py_in_args(call: ast.Call, py_filenames: list[str]) -> list[str]:
    # Return list of py filenames found anywhere in the call's arguments
    found: list[str] = []

    def _scan(node: ast.AST) -> None:
        nonlocal found
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            s = node.value
            for f in py_filenames:
                if _names_file(s, f) and f not in found:
                    found.append(f)
        for child in ast.iter_child_nodes(node):
            _scan(child)

    for a in call.args:
        _scan(a)
    for kw in call.keywords:
        _scan(kw.value)
    return found


def census(tools_dir: Path) -> tuple[list[PyTuple], int]:
    """Scan a directory (non-recursively) for Python files and detect scrapers.

    Returns (scrapers, scanned_count) where scrapers is a list of tuples:
      (filename, [callees...], [line_numbers...])
    scanned_count is the total number of .py files found in the directory.
    """
    scrapers: list[PyTuple] = []

    if not tools_dir.exists() or not tools_dir.is_dir():
        return (scrapers, 0)

    py_files = sorted(tools_dir.glob("*.py"))
    scanned_count = len(py_files)
    filenames = [p.name for p in py_files]
    if not py_files:
        return (scrapers, 0)

    # For quick existence checks of sibling py files
    py_set = set(filenames)

    for pf in py_files:
        try:
            source = pf.read_text(encoding="utf-8")
        except Exception:
            # unreadable; skip and do not count as clean
            print(f"unreadable: {pf}")
            continue
        try:
            tree = ast.parse(source, filename=str(pf))
        except SyntaxError:
            print(f"unreadable: {pf}")
            continue

        callees: dict[str, list[int]] = {}
        has_re = False

        for call in _collect_calls(tree):
            if _is_subprocess_call(call) and _captures_output(call):
                # collect any py file name in the args
                found = _find_py_in_args(call, filenames)
                if found:
                    # Only consider known sibling py files that exist in dir
                    for f in found:
                        if f in py_set:
                            callees.setdefault(f, []).append(call.lineno)
            if _is_re_usage(call):
                has_re = True

        if callees and has_re:
            # Build tuple: (file, sorted callees, flattened lines per callee in same order)
            sorted_callees = sorted(callees.keys())
            lines_flat: list[int] = []
            for callee in sorted_callees:
                lines = sorted(set(callees[callee]))
                lines_flat.extend(lines)
            scrapers.append((pf.name, sorted_callees, lines_flat))

    scrapers.sort(key=lambda t: t[0])
    return (scrapers, scanned_count)


def _print_scraper_line(entry: PyTuple) -> None:
    file, callees, lines = entry
    callee_part = ", ".join(callees)
    lines_part = ", ".join(str(n) for n in lines)
    print(f"{file} runs {callee_part} at line {lines_part}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="scrape-census.py",
        description="Re-measure tools that run other tools and parse text.",
    )
    parser.add_argument(
        "--dir",
        dest="dir",
        default=None,
        help="Directory to scan (default: script dir)",
    )
    parser.add_argument(
        "--self-test",
        dest="self_test",
        action="store_true",
        help="Run internal self-tests",
    )
    args = parser.parse_args(argv)

    if args.self_test:
        return _self_test()

    # abspath, not resolve: through a link, scan the folder the link sits in.
    base_dir = Path(args.dir) if args.dir else Path(os.path.abspath(__file__)).parent
    if not base_dir.exists() or not base_dir.is_dir():
        print(f"scrape-census: could not read {base_dir}", file=sys.stderr)
        return 3

    scrapers, scanned = census(base_dir)
    for entry in scrapers:
        _print_scraper_line(entry)
    print(
        f"scrape-census: {len(scrapers)} of {scanned} tools run another tool and parse text"
    )
    return 0


def _self_test() -> int:
    # Build a small temporary fixture directory with several Python files
    with tempfile.TemporaryDirectory() as td:
        dir_path = Path(td)
        # Common helpers
        (dir_path / "b.py").write_text("# helper script\n", encoding="utf-8")
        # 1) a1.py: calls subprocess.run(["python", "b.py"]) and re.search
        (dir_path / "a1.py").write_text(
            'import subprocess\nimport re\nsubprocess.run(["python", "b.py"], capture_output=True)\n'
            "m = re.search('x', 'y')\n",
            encoding="utf-8",
        )
        # 5) a5.py: runs b.py with its output thrown away, and uses re
        (dir_path / "a5.py").write_text(
            'import subprocess, re\nsubprocess.run(["python", "b.py"], stdout=subprocess.DEVNULL)\n'
            're.search("x", "y")\n',
            encoding="utf-8",
        )
        # 6) a6.py: check_output keeps the output, and uses re
        (dir_path / "a6.py").write_text(
            'import subprocess, re\nout = subprocess.check_output(["python", "b.py"])\n'
            're.search("x", out)\n',
            encoding="utf-8",
        )
        # 7) a7.py: names queue-b.py, which must not also count as b.py
        (dir_path / "queue-b.py").write_text("# helper\n", encoding="utf-8")
        (dir_path / "a7.py").write_text(
            'import subprocess, re\nsubprocess.run(["python", "tools/queue-b.py"], capture_output=True)\n'
            're.search("x", "y")\n',
            encoding="utf-8",
        )
        # 2) a2.py: runs b.py but does not use re
        (dir_path / "a2.py").write_text(
            'import subprocess\nsubprocess.run(["python", "b.py"])\n', encoding="utf-8"
        )
        # 3) a3.py: uses re only, no subprocess
        (dir_path / "a3.py").write_text(
            'import re\nre.search("x", "y")\n', encoding="utf-8"
        )
        # 4) a4.py: calls missing.py but no such file is in dir, and uses re
        (dir_path / "a4.py").write_text(
            'import subprocess, re\nsubprocess.run(["python", "missing.py"])\nre.search("x", "y")\n',
            encoding="utf-8",
        )

        # Run census on fixture dir
        scrapers, scanned = census(dir_path)

        # Collect a map for checks
        found = {e[0]: {"callees": e[1], "lines": e[2]} for e in scrapers}

        checks = []

        def want(name: str, ok: bool) -> None:
            checks.append((name, ok))
            print(f"{'PASS' if ok else 'FAIL'} {name}")

        # 1. a1.py should be reported with b.py callee and line 2
        ok1 = (
            "a1.py" in found
            and found["a1.py"]["callees"] == ["b.py"]
            and 3 in found["a1.py"]["lines"]
        )
        want("fixture1_detects_a1", ok1)

        # 2. a2.py should not be reported
        ok2 = "a2.py" not in found
        want("fixture2_no_report_a2", ok2)

        # 3. a3.py should not be reported (re usage only)
        ok3 = "a3.py" not in found
        want("fixture3_no_report_a3", ok3)

        # 4. a4.py calls missing.py which is not in dir; should not be reported
        ok4 = "a4.py" not in found
        want("fixture4_no_report_missing", ok4)

        # 5. census returns number of fixture *.py files as scanned count
        # 7 fixture files plus the helpers b.py and queue-b.py
        ok5 = scanned == 9
        want("fixture5_scanned_count_9", ok5)

        # Red-proven 2026-10-06: dropping _captures_output fails 7; restoring
        # the substring match fails 9.
        want("fixture7_output_sent_to_devnull_is_not_a_scrape", "a5.py" not in found)
        want(
            "fixture8_check_output_is_a_scrape",
            "a6.py" in found and found["a6.py"]["callees"] == ["b.py"],
        )
        want(
            "fixture9_callee_matches_a_whole_file_name_only",
            "a7.py" in found and found["a7.py"]["callees"] == ["queue-b.py"],
        )

        # 6. main with non-existent dir returns 3
        rc = main(["--dir", "/this/path/does/not/exist"])
        ok6 = rc == 3
        want("fixture6_nonexistent_dir_rc_3", ok6)

        total = len(checks)
        passed = sum(1 for _, v in checks if v)
        print(f"scrape-census self-test: {passed}/{total} checks passed")
        return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
