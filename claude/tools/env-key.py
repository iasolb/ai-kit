#!/usr/bin/env python3
"""Bring ONE named key from another machine's .env file, printing only its length.

    python tools/env-key.py find  <KEY> --under <host>:<remote dir>
    python tools/env-key.py merge <KEY> --from <host>:<remote .env> --into <local .env>
                                  [--scratch <dir>]
    python tools/env-key.py --self-test

A remote path is always written `<host>:<path>`. A bare `/Users/...` argument is
rewritten by Git Bash into `C:/Program Files/Git/Users/...` before Python sees
it (measured 2026-10-17, the first live `find`); `mac:/Users/...` arrives intact.

WHY (A3, 2026-10-17). One API key had to come off a laptop. A session did it
by hand: `ssh <host> grep -rl --include=.env ...` for the file NAME, scp of
that file into its scratchpad, a one-off script merging the one key into a
project's .env, then deleting the copy. Two forms failed on the way: an output
redirect (the shell guard refuses `>` into a file) and an unquoted
`--include=.env*`, which zsh expands as a glob and aborts with "no matches
found". Moving a secret by hand is how one lands in a transcript, so the flow
is this tool, and an agent that moves secrets uses nothing else.

THE NON-NEGOTIABLE: A VALUE NEVER REACHES STDOUT OR STDERR. The tool prints the
key's NAME, its LENGTH and what happened to the local file. The self-test runs
the whole flow on a sentinel value and fails if the sentinel shows up in
anything printed.

SCOPE, DECLARED (docs/scoped-by-declaration.md). Remote access is READ-ONLY:
`find` lists file NAMES (grep -l), `merge` copies one file down with scp. The
hosts are ENV_KEY_HOSTS and nothing else: a JSON object mapping each ssh alias
(from ~/.ssh/config) to what that host is, printed with every run so a
production host is never touched unannounced. The local file written is a
`.env` or `.env.local` under ENV_KEY_LOCAL_ROOTS (separated by the platform's
path separator; default: the folder holding the memory bank), and never one
git would commit. Both are settings (environment, then workbench.conf).
Anything off those lists is refused with nothing changed; widening them is a
settings change, never an argument.

Exit: 0 done, 1 the remote step failed, 2 refused with nothing changed, 3 the
key is in no file found (find) or absent or empty in the remote file (merge).
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import machinelib  # noqa: E402


def hosts() -> dict[str, str]:
    """ENV_KEY_HOSTS: the ssh aliases this tool may read from, and what each is.
    Unset is {} (every host refused). Raises ValueError when it is not a JSON
    object of non-empty strings, never a guess."""
    raw = machinelib._optional_setting("ENV_KEY_HOSTS") or "{}"
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"ENV_KEY_HOSTS is not JSON: {exc}") from None
    if not isinstance(parsed, dict) or not all(
        isinstance(k, str) and k and isinstance(v, str) and v for k, v in parsed.items()
    ):
        raise ValueError("ENV_KEY_HOSTS must map ssh aliases to descriptions")
    return parsed


def local_roots() -> tuple[Path, ...]:
    """ENV_KEY_LOCAL_ROOTS, else the folder holding the memory bank: the only
    trees a merged key may be written into."""
    raw = machinelib._optional_setting("ENV_KEY_LOCAL_ROOTS")
    if raw:
        return tuple(Path(v).expanduser() for v in raw.split(os.pathsep) if v)
    return (machinelib.memory_bank_root().parent,)


LOCAL_NAMES = (".env", ".env.local")

SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
REMOTE_PATH = re.compile(r"^/[A-Za-z0-9_./@+-]+$")
ASSIGN = re.compile(
    r"^\s*(?:export\s+)?(?P<k>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?P<v>.*?)\s*$"
)
QUOTED = re.compile(r"""^(?P<q>["'])(?P<inner>.*)(?P=q)(?:\s+#.*)?$""")
BARE_VALUE = re.compile(r"^[A-Za-z0-9_./:+=@,-]*$")

Runner = Callable[[list[str]], subprocess.CompletedProcess]


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def say(msg: str) -> None:
    print(f"env-key: {msg}")


def _tail(text: str | None) -> str:
    return " | ".join((text or "").strip().splitlines()[-3:]) or "(no message)"


def parse_value(raw: str) -> str:
    """A .env value as python-dotenv reads it: quotes stripped, and on an
    unquoted value a ` #` starts a comment."""
    m = QUOTED.match(raw)
    if m:
        inner = m["inner"]
        return (
            inner.replace('\\"', '"').replace("\\\\", "\\") if m["q"] == '"' else inner
        )
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def read_key(data: bytes, key: str) -> tuple[str | None, int]:
    """(the key's value, how many lines assign it). The last assignment wins,
    as python-dotenv reads a file."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    value, hits = None, 0
    for line in text.splitlines():
        m = ASSIGN.match(line)
        if m and m["k"] == key:
            value, hits = parse_value(m["v"]), hits + 1
    return value, hits


def render_line(key: str, value: str) -> str:
    if BARE_VALUE.match(value):
        return f"{key}={value}"
    return '%s="%s"' % (key, value.replace("\\", "\\\\").replace('"', '\\"'))


def merged(text: str, key: str, value: str) -> tuple[str, str, int | None]:
    """(the new text, unchanged|replaced|appended, the old value's length).
    One key, one line: the first assignment is rewritten, any later ones go."""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    hits = [
        i for i, ln in enumerate(lines) if (m := ASSIGN.match(ln)) and m["k"] == key
    ]
    if not hits:
        return nl.join(lines + [render_line(key, value)]) + nl, "appended", None
    old = parse_value(ASSIGN.match(lines[hits[-1]])["v"])
    if len(hits) == 1 and old == value:
        return text, "unchanged", len(old)
    lines[hits[0]] = render_line(key, value)
    for i in reversed(hits[1:]):
        del lines[i]
    return nl.join(lines) + nl, "replaced", len(old)


def local_refusal(local: Path, roots: tuple[Path, ...]) -> str | None:
    """Why `local` may not be written, or None. Judged on where the write would
    really land: a symlinked `.env`, or a symlinked folder above it, is
    followed before the name, the roots and git are checked, so a link cannot
    carry the write outside the roots or into a tracked file."""
    p = Path(os.path.abspath(local))
    real = p.resolve(strict=False)
    for name in (p.name, real.name):
        if name not in LOCAL_NAMES:
            return (
                f"the local file must be named {' or '.join(LOCAL_NAMES)}, not {name}"
            )
    real_roots = [Path(r).resolve(strict=False) for r in roots]
    if not any(real.is_relative_to(r) for r in real_roots):
        return f"{p} lands at {real}, under none of {', '.join(map(str, real_roots))}"
    if real.parent.is_dir():
        r = subprocess.run(
            ["git", "-C", str(real.parent), "check-ignore", "-q", real.name],
            capture_output=True,
        )
        if r.returncode == 1:
            return f"{real} sits in a git repo that does not ignore it, so the key would be committed"
    return None


def remote_refusal(host: str, path: str) -> str | None:
    known = hosts()
    if host not in known:
        listed = ", ".join(known) or "none"
        return f"host {host!r} is not listed (ENV_KEY_HOSTS: {listed}), or the path is not host:path"
    if not REMOTE_PATH.match(path) or ".." in path.split("/"):
        return (
            f"remote path {path!r} must be absolute, with no spaces, quotes, shell "
            "characters or `..`"
        )
    return None


def find_command(key: str, host: str, under: str) -> list[str]:
    # On the Mac the remote shell is zsh, where an unquoted `--include=.env*` is
    # a glob that matches nothing and aborts ("no matches found"), so it is
    # single-quoted. And the remote command is ONE argument: the `ssh` Python
    # finds on the PC is Git's MSYS build, which re-parses its command line
    # sh-style and strips single quotes from a separate argument, so zsh got
    # the bare glob anyway (measured 2026-10-17, first live find). Inside one
    # double-quoted argument the single quotes survive. key and under are
    # already checked against KEY and REMOTE_PATH, so neither can carry a quote.
    return ["ssh", *SSH_OPTS, host, f"grep -rlsIw '--include=.env*' -e {key} {under}"]


def find(key: str, target: str, runner: Runner = run) -> int:
    """The NAMES of the .env* files under `target` (host:dir) that mention
    `key`. grep -l prints names only, so no value can come back."""
    host, _, under = target.partition(":")
    why = None if KEY.match(key) else f"{key!r} is not a key name"
    why = why or remote_refusal(host, under)
    if why:
        say(f"REFUSED, {why}")
        return 2
    say(f"find on {host} ({hosts()[host]})")
    r = runner(find_command(key, host, under))
    names = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
    if names:
        for n in names:
            print(n)
        if r.returncode == 2:
            say("some paths could not be read, so the list may be short")
        return 0
    # grep -s says nothing on a plain no-match, so exit 1 WITH a message is the
    # shell failing, never an empty answer (the zsh glob error is exit 1 too).
    if r.returncode == 1 and not (r.stderr or "").strip():
        say(f"no .env* file under {under} names {key}")
        return 3
    say(f"the remote search failed (exit {r.returncode}): {_tail(r.stderr)}")
    return 1


def merge(
    key: str,
    source: str,
    local: Path,
    runner: Runner = run,
    scratch: str | None = None,
    roots: tuple[Path, ...] | None = None,
) -> int:
    """Copy `source` (host:path) down with scp into a scratch folder, write only
    `key` into `local`, delete the copy. Prints the length, never the value."""
    roots = local_roots() if roots is None else roots
    host, _, path = source.partition(":")
    why = None if KEY.match(key) else f"{key!r} is not a key name"
    why = why or remote_refusal(host, path) or local_refusal(local, roots)
    if why:
        say(f"REFUSED, {why}")
        return 2
    say(f"merge from {host} ({hosts()[host]})")
    with tempfile.TemporaryDirectory(prefix="env-key-", dir=scratch) as tmp:
        copy = Path(tmp) / "remote.env"
        r = runner(["scp", *SSH_OPTS, "-q", f"{host}:{path}", str(copy)])
        if r.returncode != 0 or not copy.is_file():
            say(f"scp from {source} failed (exit {r.returncode}): {_tail(r.stderr)}")
            rc = 1
        else:
            value, hits = read_key(copy.read_bytes(), key)
            rc = _write(key, value, hits, source, local)
    if Path(tmp).exists():
        say(f"scratch copy NOT deleted, remove {tmp} now")
        return 1
    say("scratch copy deleted")
    return rc


def _write(key: str, value: str | None, hits: int, source: str, local: Path) -> int:
    if not value:
        say(f"{key} is {'empty' if hits else 'not set'} in {source}; nothing merged")
        return 3
    times = "once" if hits == 1 else f"{hits} times, the last one used"
    say(f"{key}: {len(value)} chars, from {source} (assigned {times})")
    before = local.read_bytes().decode("utf-8") if local.is_file() else ""
    text, what, old = merged(before, key, value)
    if what == "unchanged":
        say(f"{local} unchanged, it already holds this value")
        return 0
    with open(local, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    say(
        f"{local} {what}"
        + (f" (the old value was {old} chars)" if old is not None else "")
    )
    return 0


def self_test() -> int:
    """The checks below, with ENV_KEY_HOSTS pinned to one test host."""
    saved = os.environ.get("ENV_KEY_HOSTS")
    os.environ["ENV_KEY_HOSTS"] = json.dumps({"mac": "a test laptop, remote shell zsh"})
    try:
        return _self_test()
    finally:
        if saved is None:
            os.environ.pop("ENV_KEY_HOSTS", None)
        else:
            os.environ["ENV_KEY_HOSTS"] = saved


def _self_test() -> int:
    checks = [0, 0]

    def want(label: str, condition: bool) -> None:
        checks[0] += 1
        if condition:
            checks[1] += 1
            print("  ok    %s" % label)
        else:
            print("  FAIL  %s" % label)

    sentinel = "SENTINEL-v4lue-9f3c2a7e"
    printed: list[str] = []

    def quiet(fn: Callable[[], int]) -> int:
        """Run fn with stdout and stderr captured; everything printed is kept
        for the leak check at the end."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = fn()
        printed.append(out.getvalue() + err.getvalue())
        return rc

    calls: list[list[str]] = []

    def scp_from(fixture: Path | None, rc: int = 0) -> Runner:
        def runner(cmd: list[str]) -> subprocess.CompletedProcess:
            calls.append(cmd)
            if fixture is not None and rc == 0:
                Path(cmd[-1]).write_bytes(fixture.read_bytes())
            return subprocess.CompletedProcess(
                cmd,
                rc,
                "",
                "" if rc == 0 else "ssh: connect to host mac port 22: timed out",
            )

        return runner

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        roots = (base / "home",)
        proj = base / "home" / "sample-app"
        proj.mkdir(parents=True)
        scratch = base / "scratch"
        scratch.mkdir()
        # The source file's real shape, 2026-10-17: spaces around the `=`.
        remote = base / "mac.env"
        remote.write_text(
            f"# census\nCENSUS_API_KEY = {sentinel}\nFRED_API_KEY = other-secret\n",
            encoding="utf-8",
        )
        local = proj / ".env"
        src = "mac:/srv/work/projects/census-env/.env"

        def do(
            key: str = "CENSUS_API_KEY",
            source: str = src,
            into: Path = local,
            runner: Runner | None = None,
        ) -> int:
            return quiet(
                lambda: merge(
                    key, source, into, runner or scp_from(remote), str(scratch), roots
                )
            )

        want(
            "a key in the Mac's `KEY = value` shape is merged into a fresh .env",
            do() == 0
            and local.read_text(encoding="utf-8") == f"CENSUS_API_KEY={sentinel}\n",
        )
        want(
            "and ONLY that key: the file's other secrets stay behind",
            "other-secret" not in local.read_text(encoding="utf-8"),
        )
        want(
            "the copy is pulled with scp, batch mode, from the host:path given",
            calls[-1][:6]
            == ["scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-q"]
            and calls[-1][6] == src,
        )
        want(
            "the report names the key and its length",
            f"CENSUS_API_KEY: {len(sentinel)} chars" in printed[-1],
        )
        want(
            "and says the scratch copy is gone, which it is",
            "scratch copy deleted" in printed[-1] and not any(scratch.iterdir()),
        )
        first = local.read_bytes()
        want(
            "a second run changes nothing and says so",
            do() == 0 and "unchanged" in printed[-1] and local.read_bytes() == first,
        )

        local.write_bytes(
            b'KEEP=1\r\nexport CENSUS_API_KEY="stale"\r\nCENSUS_API_KEY=older\r\n'
        )
        want(
            "an existing assignment is replaced, and a duplicate dropped",
            do() == 0
            and local.read_bytes()
            == f"KEEP=1\r\nCENSUS_API_KEY={sentinel}\r\n".encode()
            and "replaced" in printed[-1],
        )

        for line, value in (
            ('export K="a b"', "a b"),
            ("K='x#y'", "x#y"),
            ("K=v # note", "v"),
            ('K="q" # note', "q"),
            ("K = spaced", "spaced"),
            ("K=", ""),
        ):
            want(
                f"the line {line!r} reads as {value!r}",
                read_key(line.encode(), "K")[0] == value,
            )
        want(
            "the last assignment wins, as python-dotenv reads it",
            read_key(b"K=one\nK=two\n", "K") == ("two", 2),
        )
        odd = 'has space "and" # hash'
        want(
            "a value with spaces, quotes or a hash is quoted and reads back intact",
            read_key(merged("", "K", odd)[0].encode(), "K")[0] == odd,
        )

        before = local.read_bytes()
        want(
            "a key the remote file lacks exits 3 and leaves the local file alone",
            do(key="MISSING_KEY") == 3 and local.read_bytes() == before,
        )
        empty = base / "empty.env"
        empty.write_text("CENSUS_API_KEY=\n", encoding="utf-8")
        want(
            "an empty value exits 3, nothing merged",
            do(runner=scp_from(empty)) == 3 and local.read_bytes() == before,
        )
        want(
            "a failed scp exits 1 and leaves the local file alone",
            do(runner=scp_from(None, rc=255)) == 1 and local.read_bytes() == before,
        )
        want(
            "and the scratch folder is empty after every run",
            not any(scratch.iterdir()),
        )

        n = len(calls)
        want("an unlisted host is refused", do(source="pc:/x/.env") == 2)
        want(
            "a remote path with a space or a shell character is refused",
            do(source="mac:/a b/.env") == 2 and do(source="mac:/a;rm/.env") == 2,
        )
        want("a key name that is not a name is refused", do(key="A;rm") == 2)
        want(
            "a local file outside the declared roots is refused",
            do(into=base / "elsewhere" / ".env") == 2,
        )
        # A LINK INSIDE THE ROOTS pointing out of them (security review,
        # 2026-12-23): judged on where the write lands, never the spelling.
        outside = base / "elsewhere"
        outside.mkdir()
        (outside / ".env").write_text("UNTOUCHED=1\n", encoding="utf-8")
        (proj / ".env.local").symlink_to(outside / ".env")
        (proj / "linked").symlink_to(outside, target_is_directory=True)
        want(
            "a .env symlinked out of the roots is refused, its target untouched",
            do(into=proj / ".env.local") == 2
            and do(into=proj / "linked" / ".env") == 2
            and (outside / ".env").read_text(encoding="utf-8") == "UNTOUCHED=1\n",
        )
        (proj / ".env.local").unlink()
        (proj / "linked").unlink()
        want(
            "a local .env.example is refused (it is the committed one)",
            do(into=proj / ".env.example") == 2,
        )
        repo = base / "home" / "repo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], capture_output=True)
        want("a .env git would commit is refused", do(into=repo / ".env") == 2)
        (repo / ".gitignore").write_text(".env\n", encoding="utf-8")
        want("and accepted once it is ignored", do(into=repo / ".env") == 0)
        want("no refused run ever reached the remote", len(calls) == n + 1)

        cmd = find_command("CENSUS_API_KEY", "mac", "/srv/work/Documents")
        # Red-proven 2026-10-17 by dropping the quotes: this one fails.
        want(
            "find single-quotes the include glob, so zsh on the Mac cannot expand it",
            "'--include=.env*'" in cmd[-1] and cmd[:6] == ["ssh", *SSH_OPTS, "mac"],
        )
        # The first version passed the glob as its own argument and this test
        # agreed with it; the live run did not. Red-proven 2026-10-17 by
        # splitting the remote command back into separate arguments.
        want(
            "and sends the remote command as ONE argument, so Git's ssh keeps the quotes",
            len(cmd) == 7
            and cmd[-1]
            == "grep -rlsIw '--include=.env*' -e CENSUS_API_KEY /srv/work/Documents",
        )
        want("find lists names only (grep -l)", " -rlsIw " in cmd[-1])

        def ssh(rc: int, out: str, err: str = "") -> Runner:
            return lambda c: subprocess.CompletedProcess(c, rc, out, err)

        want(
            "find prints the names grep returned and exits 0",
            quiet(lambda: find("K", "mac:/srv/work", ssh(0, "/srv/work/a/.env\n"))) == 0
            and "/srv/work/a/.env" in printed[-1],
        )
        want(
            "no match exits 3",
            quiet(lambda: find("K", "mac:/srv/work", ssh(1, ""))) == 3,
        )
        # The live run's real stderr, 2026-10-17. Exit 1 like a no-match, so it
        # was reported as "no file"; red-proven by dropping the stderr check.
        want(
            "a zsh glob error is a FAILURE (exit 1), never 'no file found'",
            quiet(
                lambda: find(
                    "K",
                    "mac:/u",
                    ssh(1, "", "zsh:1: no matches found: --include=.env*\n"),
                )
            )
            == 1,
        )
        want(
            "an ssh failure exits 1",
            quiet(lambda: find("K", "mac:/u", ssh(255, "", "Connection refused"))) == 1,
        )
        want(
            "find refuses an unlisted host",
            quiet(lambda: find("K", "pc:/u", ssh(0, ""))) == 2,
        )
        # The live run's real argument, 2026-10-17: Git Bash's rewrite of a bare
        # `--under /srv/work/...`. Refused, never searched.
        want(
            "a path Git Bash rewrote is refused before anything runs",
            quiet(
                lambda: find(
                    "K", "C:/Program Files/Git/srv/work/Documents", ssh(0, "x")
                )
            )
            == 2,
        )

    os.environ["ENV_KEY_HOSTS"] = '["mac"]'
    try:
        hosts()
        raised = False
    except ValueError:
        raised = True
    want("an ENV_KEY_HOSTS that is not an object is refused, never guessed", raised)
    os.environ["ENV_KEY_HOSTS"] = "{}"
    want(
        "an empty ENV_KEY_HOSTS lists no host, so every host is refused",
        hosts() == {} and remote_refusal("mac", "/x/.env") is not None,
    )

    # THE POINT OF THE TOOL. Red-proven 2026-10-17 by printing the value in
    # _write's report line: this check failed.
    want(
        "the value never appeared in anything printed, on any run",
        len(printed) > 10 and not any(sentinel in p for p in printed),
    )

    print("\nenv-key self-test: %d/%d checks passed" % (checks[1], checks[0]))
    return 0 if checks[1] == checks[0] else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="env-key")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("verb", nargs="?", choices=("find", "merge"))
    ap.add_argument("key", nargs="?")
    ap.add_argument("--under", help="find: <host>:<remote directory searched>")
    ap.add_argument("--from", dest="source", help="merge: <host>:<remote .env path>")
    ap.add_argument("--into", help="merge: the local .env written")
    ap.add_argument("--scratch", help="merge: where the copy sits while it is read")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if not a.verb or not a.key:
        ap.error("say find or merge, then the key's name")
    try:
        hosts()
    except ValueError as exc:
        say(f"REFUSED, {exc}")
        return 2
    if a.verb == "find":
        if not a.under:
            ap.error("find needs --under <host>:<remote dir>")
        return find(a.key, a.under)
    if not (a.source and a.into):
        ap.error("merge needs --from <host>:<path> and --into <local .env>")
    return merge(a.key, a.source, Path(a.into), scratch=a.scratch)


if __name__ == "__main__":
    raise SystemExit(main())
