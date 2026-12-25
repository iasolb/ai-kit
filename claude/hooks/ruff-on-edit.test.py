"""Test that the ruff-on-edit hook formats adopted repos and nothing else.

Both twins are driven end to end against throwaway folders:

- ruff-on-edit.ps1 through powershell.exe (Windows);
- ruff-on-edit.sh through bash (Git Bash on Windows with RUFF_ON_EDIT_ANY_OS=1,
  plain bash elsewhere).

Each case that must change a file is paired with one that must leave a file
byte-identical (rules/shared/memory-integrity.md rule 2):

- adopted repo: messy code is formatted, F401 is reported and NOT removed
- un-adopted repo under a folder that has a ruff.toml: untouched, because a
  ruff.toml above the git root does not count
- a non-Python file in an adopted repo: untouched
- ruff unreachable: one line on stdout, exit 0, file untouched

Run it (self-test-all.py also picks it up):
    python hooks/ruff-on-edit.test.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The nearest ruff.toml above this folder (the repo root).
RUFF_TOML = next(
    p / "ruff.toml" for p in HERE.parents if (p / "ruff.toml").is_file()
).read_text(encoding="utf-8")
MESSY = "import os\nimport sys\nx=1\nprint( x , sys.argv )\n"
FORMATTED = "import os\nimport sys\n\nx = 1\nprint(x, sys.argv)\n"

PASS = 0
FAIL = 0


def want(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS  {name}")
    else:
        FAIL += 1
        print(f"FAIL  {name} {detail}")


def git_bash() -> str | None:
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    if not git:
        return None
    # ...\Git\cmd\git.exe -> ...\Git\bin\bash.exe; System32's bash is WSL.
    cand = Path(git).resolve().parent.parent / "bin" / "bash.exe"
    return str(cand) if cand.is_file() else None


def layout(root: Path) -> dict:
    """root/ruff.toml is the trap: it sits ABOVE both git roots."""
    (root / "ruff.toml").write_text(RUFF_TOML, encoding="utf-8")
    adopted = root / "adopted"
    plain = root / "plain"
    for repo in (adopted, plain):
        (repo / ".git").mkdir(parents=True)
        (repo / "pkg").mkdir()
    (adopted / "ruff.toml").write_text(RUFF_TOML, encoding="utf-8")
    files = {
        "adopted_py": adopted / "pkg" / "messy.py",
        "plain_py": plain / "pkg" / "messy.py",
        "adopted_txt": adopted / "pkg" / "notes.txt",
        "missing_py": adopted / "pkg" / "noruff.py",
    }
    for f in files.values():
        f.write_bytes(MESSY.encode())
    return files


def run(argv: list, path: Path, env: dict) -> subprocess.CompletedProcess:
    payload = {
        "hook_event_name": "PostToolUse",
        "tool_name": "Edit",
        "tool_input": {"file_path": path.as_posix()},
    }
    return subprocess.run(
        argv,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


def cases(label: str, argv: list, env: dict, bare_env: dict) -> None:
    root = Path(tempfile.mkdtemp(prefix="ruff-on-edit-"))
    try:
        files = layout(root)
        r = run(argv, files["adopted_py"], env)
        got = files["adopted_py"].read_text(encoding="utf-8")
        want(f"{label}: adopted repo file is formatted", got == FORMATTED, repr(got))
        want(f"{label}: F401 import is kept, not auto-removed", "import os" in got)
        want(
            f"{label}: the unfixable F401 is fed back on stderr with exit 2",
            r.returncode == 2 and "F401" in r.stderr,
            f"rc={r.returncode} err={r.stderr[-300:]!r}",
        )
        r = run(argv, files["adopted_py"], env)
        want(
            f"{label}: rerun on the formatted file is idempotent",
            files["adopted_py"].read_text(encoding="utf-8") == FORMATTED,
        )

        r = run(argv, files["plain_py"], env)
        want(
            f"{label}: un-adopted repo (ruff.toml only above the git root) untouched",
            files["plain_py"].read_bytes() == MESSY.encode() and r.returncode == 0,
            f"rc={r.returncode} err={r.stderr[-300:]!r}",
        )

        r = run(argv, files["adopted_txt"], env)
        want(
            f"{label}: non-Python file in adopted repo untouched",
            files["adopted_txt"].read_bytes() == MESSY.encode()
            and r.returncode == 0
            and not r.stdout
            and not r.stderr,
        )

        r = run(argv, files["missing_py"], bare_env)
        want(
            f"{label}: ruff unreachable prints one line, exits 0, file untouched",
            r.returncode == 0
            and "ruff not found" in r.stdout
            and len(r.stdout.strip().splitlines()) == 1
            and files["missing_py"].read_bytes() == MESSY.encode(),
            f"rc={r.returncode} out={r.stdout!r} err={r.stderr[-300:]!r}",
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)


def conf(root: Path, py: str) -> Path:
    c = root / "workbench.conf"
    c.write_text(f"PYTHON_PATH={py}\n", encoding="utf-8")
    return c


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="ruff-on-edit-conf-"))
    try:
        for d in ("good", "bad", "home"):
            (work / d).mkdir()
        good = conf(work / "good", sys.executable)
        bad = conf(work / "bad", str(work / "no-python.exe"))
        empty_home = work / "home"

        ps = shutil.which("powershell.exe")
        if ps:
            print("=== ruff-on-edit.ps1, end to end ===")
            argv = [
                ps,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(HERE / "ruff-on-edit.ps1"),
            ]
            env = dict(os.environ, WORKBENCH_CONF=str(good))
            sysroot = os.environ.get("SystemRoot", r"C:\Windows")
            bare = dict(
                os.environ,
                WORKBENCH_CONF=str(bad),
                PATH=os.pathsep.join(
                    [
                        str(Path(sysroot) / "System32"),
                        str(Path(sysroot) / "System32" / "WindowsPowerShell" / "v1.0"),
                    ]
                ),
            )
            cases("ps1", argv, env, bare)
        else:
            print("SKIP  ps1 half: no powershell.exe here")

        bash = git_bash()
        if bash:
            print("=== ruff-on-edit.sh, end to end ===")
            argv = [bash, str(HERE / "ruff-on-edit.sh")]
            py = Path(sys.executable).as_posix()
            (work / "good" / "workbench.conf").write_text(
                f"PYTHON_PATH={py}\n", encoding="utf-8"
            )
            env = dict(os.environ, WORKBENCH_CONF=str(good), RUFF_ON_EDIT_ANY_OS="1")
            # Bare: coreutils only, no ruff on PATH, an empty HOME, a dead PYTHON_PATH.
            coreutils = (
                Path(bash).parent.parent / "usr" / "bin"
                if os.name == "nt"
                else Path("/usr/bin")
            )
            bare = dict(
                os.environ,
                WORKBENCH_CONF=str(bad),
                RUFF_ON_EDIT_ANY_OS="1",
                HOME=str(empty_home),
                PATH=os.pathsep.join([str(coreutils), "/bin"]),
            )
            cases("sh", argv, env, bare)
        else:
            print("SKIP  sh half: no bash here")
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print(f"\nassertions: {PASS} passed, {FAIL} failed")
    return 0 if FAIL == 0 and PASS > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
