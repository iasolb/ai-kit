#!/usr/bin/env python3
"""Secrets live in the OS keystore. workbench.conf carries a REFERENCE.

WHY. On 2026-09-05 a diagnostic printed ~/.claude/workbench.conf into a
session transcript and exposed three live credentials at once
(two Tailscale keys and the Zen/opencode key). Every one had to be rotated.
The file was doing exactly what it was designed to do, which is the problem:
it is read by six tools, quoted in docs, and the obvious thing to do when
debugging it is to cat it. A plaintext secret in a file that people cat is a
disclosure waiting for its occasion.

So the SHAPE changes, not the discipline. workbench.conf keeps the key names
and gains `_REF` values that name a keystore item:

    ZEN_API_KEY_REF=keychain:zen-api-key

Printing the conf now discloses nothing. Resolving a value is an explicit act
with an audit trail (the OS keystore), and rotating one touches the keystore
rather than a git-adjacent file.

    tools/secret.py get ZEN_API_KEY      # value to stdout, ONLY when asked
    tools/secret.py set ZEN_API_KEY      # value read from stdin, never argv
    tools/secret.py list                 # names and refs, never values
    tools/secret.py migrate              # conf values -> keystore, no printing
    tools/secret.py send MEMDB_URL mac   # this machine's value -> mac, on stdin
    tools/secret.py receive MEMDB_URL    # (the remote half of send) stage it
    tools/secret.py exec <abs cmd> ...   # import staged, resolve refs, exec
    tools/secret.py --self-test

NEVER PASS A SECRET IN argv: it is world-readable in `ps` and lands in shell
history. `set` reads stdin for that reason.

THE MAC'S KEYCHAIN IS LOCKED TO EVERY ssh SESSION, reads and writes alike
(security exit 36, measured 2026-10-16), and open to its login session. So a
secret crosses machines in two halves: `send` reads the value in-process here
and pipes it to `receive` over ssh, which can only STAGE it (a 0600 file); and
`exec`, run by a login-session launchd agent, moves anything staged into the
keychain, resolves every `_REF` into the environment, and execs the command.
That is how a login-session launcher gets an API key and the store address.

SETTINGS (environment, then the conf): SECRET_NAMES, the comma-separated
names this tool manages (default below); SECRET_REMOTES, a JSON object
mapping each ssh alias `send` may deliver to onto its remote interpreter and
this tool's path there, e.g. {"laptop": {"python": "$HOME/bin/python3",
"tool": "$HOME/kit/tools/secret.py"}}; unset, `send` delivers nowhere.
WORKBENCH_CONF and SECRET_STAGING_DIR move the conf and the staging folder.

Windows is NOT implemented and says so loudly rather than falling back to
plaintext. A silent fallback would put the value straight back in the file
this exists to empty (rules/shared/memory-integrity.md rule 2).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import platform
import re
import subprocess
import sys

CONF = os.path.expanduser(
    os.environ.get("WORKBENCH_CONF") or "~/.claude/workbench.conf"
)
# MEMDB_URL is a secret: the shared store wants a password and the URL carries
# it (a passwordless URL fails inside pg8000's auth, measured from the Mac
# 2026-10-16).
DEFAULT_SECRET_NAMES = (
    "TAILSCALE_API_KEY",
    "TAILSCALE_AUTH_KEY",
    "ZEN_API_KEY",
    "MEMDB_URL",
)
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
REF_PREFIX = "keychain:"
STAGING = os.path.expanduser(
    os.environ.get("SECRET_STAGING_DIR") or "~/.claude/secret-staging"
)


def setting(name: str, conf: dict[str, str] | None = None) -> str:
    """$NAME when set and non-empty, else NAME from the conf, else ''."""
    return os.environ.get(name) or (parse_conf() if conf is None else conf).get(
        name, ""
    )


def secret_names(conf: dict[str, str] | None = None) -> tuple[str, ...]:
    """SECRET_NAMES, else the defaults. Raises ValueError on a non-name."""
    raw = setting("SECRET_NAMES", conf)
    names = (
        tuple(n.strip() for n in raw.split(",") if n.strip())
        if raw
        else DEFAULT_SECRET_NAMES
    )
    bad = [n for n in names if not NAME.match(n)]
    if bad:
        raise ValueError(f"SECRET_NAMES holds non-names: {', '.join(bad)}")
    return names


def name_refusal(name: str, conf: dict[str, str] | None = None) -> str | None:
    """Why `name` may not be stored, staged or sent; None when it is declared."""
    try:
        names = secret_names(conf)
    except ValueError as exc:
        return str(exc)
    if name not in names:
        return f"{name} is not a declared secret; add it to SECRET_NAMES."
    return None


def remotes(conf: dict[str, str] | None = None) -> dict[str, tuple[str, str]]:
    """WHERE `send` DELIVERS, declared (docs/scoped-by-declaration.md):
    SECRET_REMOTES, ssh alias -> (remote interpreter, this tool's path there).
    Write `$HOME`, which the REMOTE shell expands to that machine's home; never
    `~`: Git for Windows' ssh rewrote `~/dev/...` to the PC's OWN home before
    sending it, measured 2026-10-16. Unset is {}; malformed raises ValueError."""
    raw = setting("SECRET_REMOTES", conf) or "{}"
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"SECRET_REMOTES is not JSON: {exc}") from None
    out: dict[str, tuple[str, str]] = {}
    if not isinstance(parsed, dict):
        raise ValueError("SECRET_REMOTES must be a JSON object")
    for alias, spec in parsed.items():
        if not (
            isinstance(spec, dict)
            and isinstance(spec.get("python"), str)
            and isinstance(spec.get("tool"), str)
            and re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", alias)
        ):
            raise ValueError(
                f"SECRET_REMOTES[{alias!r}] needs a plain alias, python and tool"
            )
        out[alias] = (spec["python"], spec["tool"])
    return out


def parse_conf(path: str = CONF) -> dict[str, str]:
    """KEY=value pairs. A missing file is {} and never an exception."""
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.readlines()
    except FileNotFoundError:
        return out
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        key, _, val = line.partition("=")
        val = val.strip().strip('"').strip("'")
        out[key.strip()] = val
    return out


def _keychain_service(ref: str) -> str:
    if not ref.startswith(REF_PREFIX):
        raise ValueError(f"not a keystore reference: {ref!r}")
    return ref[len(REF_PREFIX) :]


class KeystoreUnavailable(RuntimeError):
    """The keystore could not be ASKED. Never the same answer as "absent"."""


# `security find-generic-password -w` exit codes, MEASURED on the Mac
# 2026-10-16 over ssh. 44 is the only "the item does not exist" answer:
#   44, stderr "security: SecKeychainSearchCopyNext: The specified item could
#       not be found in the keychain."
#   36, no stderr, for zen-api-key, an item that DOES exist (its attributes
#       read fine): the login keychain is locked in an ssh session.
# Every non-zero code used to return None, so `list` printed MISSING for a key
# that was there and every caller was told "no secret" when the truth was "could
# not ask" (rules/shared/memory-integrity.md rule 2).
NOT_FOUND_RC = 44


def classify_lookup(rc: int, stdout: str, stderr: str) -> str | None:
    """The value, None for a genuinely absent item, or KeystoreUnavailable.

    Pure, so the measured exit codes are asserted without a keychain. The
    exception text carries the exit code and stderr only, never stdout.
    """
    if rc == 0:
        return stdout.rstrip("\n")
    if rc == NOT_FOUND_RC:
        return None
    detail = f": {stderr.strip()}" if stderr.strip() else ""
    hint = (
        " (36 is a locked keychain, which is every ssh session; run it "
        "from the Mac's login session)"
        if rc == 36
        else ""
    )
    raise KeystoreUnavailable(
        f"keychain could not be read, security exit {rc}{detail}{hint}"
    )


def keystore_get(service: str) -> str | None:
    """The value, or None if the item is absent. Raises KeystoreUnavailable
    when the keystore cannot be asked, which is not absence."""
    if platform.system() != "Darwin":
        raise NotImplementedError(
            f"no keystore backend for {platform.system()}. Implement one before "
            "putting a secret back in workbench.conf."
        )
    proc = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", service, "-w"],
        capture_output=True,
        text=True,
    )
    return classify_lookup(proc.returncode, proc.stdout, proc.stderr)


def keystore_set(service: str, value: str) -> None:
    if platform.system() != "Darwin":
        raise NotImplementedError(f"no keystore backend for {platform.system()}.")
    # -U updates in place instead of erroring when the item already exists.
    proc = subprocess.run(
        [
            "/usr/bin/security",
            "add-generic-password",
            "-s",
            service,
            "-a",
            os.environ.get("USER", "claude"),
            "-w",
            value,
            "-U",
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 36:
        raise KeystoreUnavailable(
            f"keychain write refused for {service}, "
            f"security exit 36 (locked in this session)"
        )
    if proc.returncode != 0:
        raise RuntimeError(
            f"keychain write failed for {service}: {proc.stderr.strip()}"
        )


def _ensure_ref(name: str, service: str, conf_path: str | None = None) -> None:
    """Append `<name>_REF=keychain:<service>` to the conf unless it is there."""
    conf_path = conf_path or CONF
    if parse_conf(conf_path).get(f"{name}_REF") != f"{REF_PREFIX}{service}":
        with open(conf_path, "a", encoding="utf-8") as fh:
            fh.write(f"{name}_REF={REF_PREFIX}{service}\n")


def receive(name: str, value: str, staging: str | None = None) -> str:
    """Stage a value for the login session to import. Returns the path.

    The file is created 0600 inside a 0700 directory and is deleted by
    import_staged the moment the keychain holds the value.
    """
    staging = staging or STAGING
    os.makedirs(staging, mode=0o700, exist_ok=True)
    path = os.path.join(staging, name)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(value)
    return path


def import_staged(staging: str | None = None) -> list[str]:
    """Move staged values into the keystore and delete each file once its value
    reads back. Raises (KeystoreUnavailable, RuntimeError) and keeps the file
    when the keystore will not take it."""
    staging = staging or STAGING
    try:
        names = sorted(os.listdir(staging))
    except FileNotFoundError:
        return []
    moved: list[str] = []
    for name in names:
        if name not in secret_names():
            continue
        path = os.path.join(staging, name)
        with open(path, encoding="utf-8") as fh:
            value = fh.read().strip()
        service = name.lower().replace("_", "-")
        keystore_set(service, value)
        if keystore_get(service) != value:
            raise RuntimeError(
                f"{name} did not read back from the keystore; its staged file is kept"
            )
        _ensure_ref(name, service)
        os.remove(path)
        moved.append(name)
    return moved


def secret_env(
    conf: dict[str, str], environ: dict[str, str], getter=None
) -> tuple[dict[str, str] | None, str]:
    """The environment with every `_REF` resolved, or (None, why not).

    Pure apart from `getter` (keystore_get by default). A name already in the
    environment is left alone. Any ref that cannot be read is a refusal, never
    a quietly smaller environment.
    """
    getter = getter or keystore_get
    env = dict(environ)
    for key in sorted(conf):
        if not key.endswith("_REF"):
            continue
        name = key[: -len("_REF")]
        if env.get(name):
            continue
        try:
            val = getter(_keychain_service(conf[key]))
        except (KeystoreUnavailable, ValueError) as exc:
            return None, f"{name}: {exc}"
        if val is None:
            return None, f"{name}: {key} names a keystore item that does not exist"
        env[name] = val
    return env, ""


def resolve(name: str, conf: dict[str, str] | None = None) -> str | None:
    """Environment first, then a `_REF` into the keystore, then a legacy
    plaintext value in the conf. A keystore that cannot be asked RAISES
    KeystoreUnavailable rather than returning None.

    The legacy branch is deliberate and TEMPORARY: it keeps every existing
    consumer working during the migration. It also WARNS on stderr, so a value
    still sitting in plaintext is visible rather than comfortable.
    """
    env = os.environ.get(name)
    if env:
        return env
    conf = parse_conf() if conf is None else conf
    ref = conf.get(f"{name}_REF", "")
    if ref:
        got = keystore_get(_keychain_service(ref))
        if got:
            return got
        print(
            f"[secret] {name}_REF points at {ref} but no such keystore item "
            f"exists, so {name} is UNRESOLVED. Add it: "
            f"tools/secret.py set {name}",
            file=sys.stderr,
        )
        return None
    legacy = conf.get(name)
    if legacy:
        print(
            f"[secret] {name} is still a PLAINTEXT value in {CONF}. "
            f"Move it: tools/secret.py migrate",
            file=sys.stderr,
        )
        return legacy
    return None


def migrate() -> int:
    """Move plaintext values into the keystore and rewrite the conf to refs.

    Never prints a value, on any path, including failure paths.
    """
    conf = parse_conf()
    moved: list[str] = []
    for name in secret_names():
        val = conf.get(name)
        if not val:
            continue
        service = name.lower().replace("_", "-")
        keystore_set(service, val)
        # Read it back. A write that did not land must not be followed by
        # deleting the only copy.
        if keystore_get(service) != val:
            print(
                f"[secret] {name} did NOT read back from the keystore. "
                f"Conf left untouched.",
                file=sys.stderr,
            )
            return 1
        moved.append(name)
    if not moved:
        print("[secret] nothing to migrate: no plaintext secrets in the conf.")
        return 0

    with open(CONF, encoding="utf-8") as fh:
        lines = fh.readlines()
    out: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        key = stripped.split("=", 1)[0].strip() if "=" in stripped else ""
        if key in moved:
            service = key.lower().replace("_", "-")
            out.append(f"{key}_REF={REF_PREFIX}{service}\n")
        else:
            out.append(raw)
    with open(CONF, "w", encoding="utf-8") as fh:
        fh.writelines(out)
    print(
        f"[secret] moved {len(moved)} secret(s) into the keystore and "
        f"replaced them with references: {', '.join(moved)}"
    )
    return 0


def cmd_list() -> int:
    conf = parse_conf()
    for name in secret_names():
        ref = conf.get(f"{name}_REF")
        if ref:
            try:
                state = (
                    "present"
                    if keystore_get(_keychain_service(ref)) is not None
                    else "MISSING"
                )
            except KeystoreUnavailable as exc:
                state = f"UNREADABLE HERE, {exc}"
            print(f"{name}: {ref}  [{state}]")
        elif conf.get(name):
            print(f"{name}: PLAINTEXT IN CONF  [move it: tools/secret.py migrate]")
        else:
            print(f"{name}: not configured")
    return 0


def self_test() -> int:
    import tempfile

    passed = failed = 0

    def want(label: str, cond: bool) -> None:
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"PASS  {label}")
        else:
            failed += 1
            print(f"FAIL  {label}")

    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "workbench.conf")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(
                "# comment\n"
                "REPO_PATH=/tmp/x\n"
                "export ZEN_API_KEY='sk-plain'\n"
                'TAILSCALE_API_KEY_REF="keychain:tailscale-api-key"\n'
                "junkline\n"
            )
        c = parse_conf(p)
        want("plain assignment parses", c.get("REPO_PATH") == "/tmp/x")
        want("export prefix and quotes stripped", c.get("ZEN_API_KEY") == "sk-plain")
        want(
            "ref value parses",
            c.get("TAILSCALE_API_KEY_REF") == "keychain:tailscale-api-key",
        )
        want("junk and comments skipped", "junkline" not in c and "# comment" not in c)
        want(
            "missing file is {} not an exception",
            parse_conf(os.path.join(td, "nope")) == {},
        )

    # THE MEASURED EXIT CODES (2026-10-16, see NOT_FOUND_RC). Absent and
    # locked must be different answers, and locked must never be a value.
    want(
        "exit 0 returns the value, trailing newline stripped",
        classify_lookup(0, "v\n", "") == "v",
    )
    want(
        "exit 44 (item not found) is None, the one true absence",
        classify_lookup(
            44,
            "",
            "security: SecKeychainSearchCopyNext: The "
            "specified item could not be found in the keychain.\n",
        )
        is None,
    )
    try:
        classify_lookup(36, "", "")
        want("exit 36 (locked keychain, ssh) RAISES rather than reading absent", False)
    except KeystoreUnavailable as exc:
        want(
            "exit 36 (locked keychain, ssh) RAISES rather than reading absent",
            "36" in str(exc) and "locked" in str(exc),
        )
    try:
        classify_lookup(51, "leaked?", "denied")
        want("any other failure raises too, and never carries stdout", False)
    except KeystoreUnavailable as exc:
        want(
            "any other failure raises too, and never carries stdout",
            "leaked?" not in str(exc) and "denied" in str(exc),
        )

    want(
        "a ref strips its prefix",
        _keychain_service("keychain:zen-api-key") == "zen-api-key",
    )
    try:
        _keychain_service("sk-actually-a-secret")
        want("a bare value is REFUSED as a ref", False)
    except ValueError:
        want("a bare value is REFUSED as a ref", True)

    # DISCRIMINATION: an absent keystore item must be distinguishable from a
    # present one, or resolve() cannot tell "no secret" from "no answer".
    if platform.system() == "Darwin":
        want(
            "an absent keystore item returns None, not a value",
            keystore_get("claude-selftest-definitely-absent-xyz") is None,
        )
        try:
            keystore_set("claude-selftest-roundtrip", "value-under-test")
        except KeystoreUnavailable as exc:
            # Said out loud, never counted as a pass: an ssh session cannot
            # write the keychain, so the roundtrip is unproven HERE.
            print(f"SKIP  keychain roundtrip, unprovable in this session: {exc}")
        else:
            want(
                "a written keystore item reads back exactly",
                keystore_get("claude-selftest-roundtrip") == "value-under-test",
            )
            subprocess.run(
                [
                    "/usr/bin/security",
                    "delete-generic-password",
                    "-s",
                    "claude-selftest-roundtrip",
                ],
                capture_output=True,
                text=True,
            )
            want(
                "and it is gone once deleted",
                keystore_get("claude-selftest-roundtrip") is None,
            )

    # STAGING (the half of a cross-machine send that works over ssh).
    with tempfile.TemporaryDirectory() as td:
        stage = os.path.join(td, "staging")
        path = receive("MEMDB_URL", "postgresql://u:pw@h/db", stage)
        with open(path, encoding="utf-8") as fh:
            want(
                "receive stages the value verbatim",
                fh.read() == "postgresql://u:pw@h/db",
            )
        if os.name == "posix":
            want(
                "the staged file is 0600 and its directory 0700",
                (os.stat(path).st_mode & 0o777) == 0o600
                and (os.stat(stage).st_mode & 0o777) == 0o700,
            )
        want(
            "nothing staged imports nothing, and is not an error",
            import_staged(os.path.join(td, "never-made")) == [],
        )

    # EXEC'S ENVIRONMENT: every ref resolved, or a refusal naming which.
    conf = {
        "ZEN_API_KEY_REF": "keychain:zen-api-key",
        "MEMDB_URL_REF": "keychain:memdb-url",
        "REPO_PATH": "/x",
    }
    vals = {"zen-api-key": "k1", "memdb-url": "u1"}
    env, why = secret_env(conf, {"PATH": "/bin"}, vals.get)
    want(
        "exec resolves every _REF into the environment",
        why == ""
        and env is not None
        and env.get("ZEN_API_KEY") == "k1"
        and env.get("MEMDB_URL") == "u1"
        and env.get("PATH") == "/bin"
        and "REPO_PATH" not in env,
    )
    env, why = secret_env(conf, {"MEMDB_URL": "set"}, vals.get)
    want(
        "a name already in the environment is left alone",
        env is not None and env.get("MEMDB_URL") == "set",
    )
    env, why = secret_env(conf, {}, lambda s: None)
    want("an absent item refuses and names it", env is None and "_REF" in why)

    def locked(_s):
        raise KeystoreUnavailable("keychain could not be read, security exit 36")

    env, why = secret_env(conf, {}, locked)
    want(
        "a locked keychain refuses, distinctly from absent", env is None and "36" in why
    )
    want(
        "send refuses a host it has no declared remote for",
        send("MEMDB_URL", "nowhere-declared") == 2,
    )
    # With the host declared, so the NAME check is what refuses it.
    saved_remotes = os.environ.get("SECRET_REMOTES")
    os.environ["SECRET_REMOTES"] = '{"mac": {"python": "/nonexistent", "tool": "/x"}}'
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        rc = send("PATH", "mac")
    want(
        "send refuses a name that is not a declared secret",
        rc == 2 and "not a declared secret" in err.getvalue(),
    )
    if saved_remotes is None:
        os.environ.pop("SECRET_REMOTES", None)
    else:
        os.environ["SECRET_REMOTES"] = saved_remotes

    # resolve() must prefer the environment, and must return None (never a
    # stale value) when a ref points at nothing.
    os.environ["CLAUDE_SELFTEST_KEY"] = "from-env"
    want(
        "environment wins over the conf",
        resolve("CLAUDE_SELFTEST_KEY", {"CLAUDE_SELFTEST_KEY": "from-conf"})
        == "from-env",
    )
    del os.environ["CLAUDE_SELFTEST_KEY"]
    want(
        "conf plaintext is still resolved during migration",
        resolve("CLAUDE_SELFTEST_KEY", {"CLAUDE_SELFTEST_KEY": "from-conf"})
        == "from-conf",
    )
    if platform.system() == "Darwin":
        want(
            "a ref with no keystore item resolves to None, not to something plausible",
            resolve(
                "CLAUDE_SELFTEST_KEY",
                {"CLAUDE_SELFTEST_KEY_REF": "keychain:claude-selftest-absent-xyz"},
            )
            is None,
        )

    # SETTINGS: names and remotes come from the conf as well as the
    # environment, because a launchd agent and an ssh `receive` have no
    # environment of their own.
    conf_only = {
        "SECRET_NAMES": "ONE_KEY, TWO_KEY",
        "SECRET_REMOTES": '{"laptop": {"python": "$HOME/py", "tool": "$HOME/s.py"}}',
    }
    saved = {k: os.environ.pop(k, None) for k in conf_only}
    try:
        want(
            "SECRET_NAMES is read from the conf",
            secret_names(conf_only) == ("ONE_KEY", "TWO_KEY"),
        )
        want(
            "no SECRET_NAMES anywhere is the defaults",
            secret_names({}) == DEFAULT_SECRET_NAMES,
        )
        want(
            "SECRET_REMOTES maps an alias to its interpreter and tool",
            remotes(conf_only) == {"laptop": ("$HOME/py", "$HOME/s.py")},
        )
        want("no SECRET_REMOTES declares no remote", remotes({}) == {})
        for bad in ('["laptop"]', '{"a b": {"python": "p", "tool": "t"}}', "{x"):
            try:
                remotes({"SECRET_REMOTES": bad})
                want(f"a malformed SECRET_REMOTES {bad!r} is refused", False)
            except ValueError:
                want(f"a malformed SECRET_REMOTES {bad!r} is refused", True)
        try:
            secret_names({"SECRET_NAMES": "OK, rm -rf"})
            want("a SECRET_NAMES entry that is not a name is refused", False)
        except ValueError:
            want("a SECRET_NAMES entry that is not a name is refused", True)
        want(
            "a declared name has no refusal", name_refusal("TWO_KEY", conf_only) is None
        )
        want(
            "an undeclared name is refused",
            "not a declared secret" in (name_refusal("LD_PRELOAD", conf_only) or ""),
        )
        want(
            "a malformed SECRET_NAMES refuses every name",
            name_refusal("OK", {"SECRET_NAMES": "OK, rm -rf"}) is not None,
        )
        # `set` must check the allowlist too: `exec` injects every *_REF into
        # the child's environment, so an undeclared LD_PRELOAD_REF would load
        # a library into every agent the launcher starts.
        stored: list[str] = []
        real_set, real_ref, real_argv = keystore_set, _ensure_ref, sys.argv
        globals()["keystore_set"] = lambda service, value: stored.append(service)
        globals()["_ensure_ref"] = lambda *a, **k: stored.append("ref")
        sys.argv = ["secret.py", "set", "LD_PRELOAD"]
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                rc = main()
        finally:
            globals()["keystore_set"], globals()["_ensure_ref"] = real_set, real_ref
            sys.argv = real_argv
        want(
            "set refuses an undeclared name before reading or storing anything",
            rc == 2 and not stored and "not a declared secret" in err.getvalue(),
        )
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v

    print(f"\nassertions: {passed} passed, {failed} failed")
    return 1 if failed else 0


def send(name: str, host: str) -> int:
    """This machine's value of `name` -> `host`'s staging, on ssh's stdin."""
    try:
        declared = remotes()
    except ValueError as exc:
        print(f"[secret] {exc}", file=sys.stderr)
        return 2
    if host not in declared:
        print(
            f"[secret] no declared remote for {host!r}; add it to SECRET_REMOTES.",
            file=sys.stderr,
        )
        return 2
    why = name_refusal(name)
    if why:
        print(f"[secret] {why}", file=sys.stderr)
        return 2
    try:
        val = resolve(name)
    except (KeystoreUnavailable, NotImplementedError) as exc:
        print(f"[secret] {name}: {exc}", file=sys.stderr)
        return 3
    if not val:
        print(
            f"[secret] {name} is not set on this machine; nothing sent.",
            file=sys.stderr,
        )
        return 1
    py, tool = declared[host]
    proc = subprocess.run(
        ["ssh", host, py, tool, "receive", name],
        input=val,
        capture_output=True,
        text=True,
        timeout=120,
    )
    # `receive` prints only its own status line, never the value.
    sys.stdout.write(proc.stdout)
    sys.stderr.write(proc.stderr)
    return proc.returncode


def exec_with_secrets(argv: list[str]) -> int:
    """Import anything staged, resolve every ref, then exec argv. Never returns
    on success. argv[0] must be an absolute path: launchd gives no useful PATH."""
    if not argv or not os.path.isabs(argv[0]):
        print("[secret] exec needs an absolute command path.", file=sys.stderr)
        return 2
    try:
        for name in import_staged():
            print(
                f"[secret] exec: moved staged {name} into the keystore", file=sys.stderr
            )
    except (KeystoreUnavailable, RuntimeError, ValueError) as exc:
        print(
            f"[secret] exec: a staged secret could not be imported: {exc}",
            file=sys.stderr,
        )
        return 3
    env, why = secret_env(parse_conf(), dict(os.environ))
    if env is None:
        print(f"[secret] exec: refusing to start {argv[0]}: {why}", file=sys.stderr)
        return 3
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(argv[0], argv, env)
    return 0  # unreachable


def main() -> int:
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if args[0] == "--self-test":
        return self_test()
    if args[0] == "send" and len(args) == 3:
        return send(args[1], args[2])
    if args[0] == "receive" and len(args) == 2:
        if sys.stdin.isatty():
            print("[secret] receive reads the value from stdin.", file=sys.stderr)
            return 2
        why = name_refusal(args[1])
        if why:
            print(f"[secret] {why}", file=sys.stderr)
            return 2
        value = sys.stdin.read().strip()
        if not value:
            print("[secret] refusing to stage an empty value.", file=sys.stderr)
            return 2
        receive(args[1], value)
        print(
            f"[secret] staged {args[1]}; it moves into the keystore the next "
            f"time `secret.py exec` runs in this machine's login session."
        )
        return 0
    if args[0] == "exec" and len(args) >= 2:
        return exec_with_secrets(args[1:])
    if args[0] == "list":
        return cmd_list()
    if args[0] == "migrate":
        return migrate()
    if args[0] == "get" and len(args) == 2:
        try:
            val = resolve(args[1])
        except KeystoreUnavailable as exc:
            print(f"[secret] {args[1]}: {exc}", file=sys.stderr)
            return 3
        if val is None:
            print(f"[secret] {args[1]} is not configured.", file=sys.stderr)
            return 1
        print(val)
        return 0
    if args[0] == "set" and len(args) == 2:
        why = name_refusal(args[1])
        if why:
            print(f"[secret] {why}", file=sys.stderr)
            return 2
        if sys.stdin.isatty():
            print(
                "[secret] pipe the value in; never pass it in argv "
                "(ps and shell history both keep it).",
                file=sys.stderr,
            )
            return 2
        value = sys.stdin.read().strip()
        if not value:
            print("[secret] refusing to store an empty value.", file=sys.stderr)
            return 2
        service = args[1].lower().replace("_", "-")
        keystore_set(service, value)
        _ensure_ref(args[1], service)
        print(
            f"[secret] stored {args[1]} in the keystore and referenced it "
            f"from the config."
        )
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
