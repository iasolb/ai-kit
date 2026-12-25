#!/usr/bin/env python3
"""Copy one checked Python tool into a public checkout's tools directory.

    python tools/publish-tool.py example.py --target ~/dev/project
    python tools/publish-tool.py example.py --target ~/dev/project --dry-run
    python tools/publish-tool.py --self-test

The target is --target, else PUBLIC_WORKBENCH; with neither, nothing is
copied (there is no default checkout). The source is this file's tools
directory. Email and IP-address patterns are
refused before copying; review other project-specific information separately.
PUBLISH_BLOCKED_WORDS is a comma-separated list of private words (names,
logins, host names) that must never be published, read from config.

(2026-10-21: per-tool review avoids an all-at-once publication.)
"""

from __future__ import annotations

import argparse
import ast
import ipaddress
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

TOOLS = Path(os.path.abspath(__file__)).parent
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+[\x40][A-Za-z0-9.-]+\.[A-Za-z]{2,}")
OCTET = r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
IP_RE = re.compile(rf"(?<![\w.]){OCTET}(?:\.{OCTET}){{3}}(?![\w.])")
IPV6_CANDIDATE = re.compile(
    r"(?<![\w:])\[?([A-Fa-f0-9:]{2,})(?:%[A-Za-z0-9_.-]+)?\]?(?![\w:])"
)
_DOCUMENTATION_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
)
_HOME_USER = r"[A-Za-z0-9._-]+"
_PLACEHOLDER_USER = (
    r"(?!(?i:alice|bob|someone|x|user|username|you|me|example|name|shared|public"
    r"|\.+)(?![A-Za-z0-9._-]))"
)
HOME_PATH_RE = re.compile(
    rf"(?:[A-Za-z]:[\\/]+Users[\\/]+|/[a-z]/Users/|/(?:Users|home)/)"
    rf"{_PLACEHOLDER_USER}{_HOME_USER}"
)


def blocked_words() -> tuple[str, ...]:
    """The private words in PUBLISH_BLOCKED_WORDS, comma-separated in config."""
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    import machinelib

    raw = machinelib._optional_setting("PUBLISH_BLOCKED_WORDS")
    return tuple(word.strip() for word in raw.split(",") if word.strip())


def personal_pattern(path: Path, words: tuple[str, ...] | None = None) -> str | None:
    """Return a generic PII category when a source contains a known pattern."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return "unreadable source"
    if EMAIL_RE.search(text):
        return "email-shaped value"
    for match in IP_RE.finditer(text):
        try:
            address = ipaddress.ip_address(match.group(0))
        except ValueError:
            return "IP-address-shaped value"
        if address.is_loopback or address.is_unspecified:
            continue
        if any(address in network for network in _DOCUMENTATION_NETWORKS):
            continue
        return "IP-address-shaped value"
    for match in IPV6_CANDIDATE.finditer(text):
        try:
            parsed = ipaddress.ip_address(match.group(1))
        except ValueError:
            continue
        if parsed.version != 6:
            continue
        if parsed.is_loopback or parsed.is_unspecified:
            continue
        return "IP-address-shaped value"
    if HOME_PATH_RE.search(text):
        return "home-folder path"
    blocked = blocked_words() if words is None else words
    for word in blocked:
        if word and re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.IGNORECASE):
            return "a word listed in PUBLISH_BLOCKED_WORDS"
    return None


def publish(
    name: str, target: Path, dry_run: bool = False, tools: Path = TOOLS
) -> tuple[int, str]:
    if "/" in name or "\\" in name or name.startswith(".") or not name.endswith(".py"):
        return 2, f"give a bare Python filename, not {name}"
    source = tools / name
    if not source.is_file():
        return 2, f"no such tool: {source}"
    try:
        ast.parse(source.read_text(encoding="utf-8"), filename=name)
    except (OSError, UnicodeError, SyntaxError) as error:
        return 2, f"cannot parse {name}: {error}"
    issue = personal_pattern(source)
    if issue:
        return 1, f"REFUSED {name}: contains {issue}; nothing was copied"
    if not target.is_dir():
        return 2, f"public checkout is unavailable at {target}; nothing was copied"
    destination = target / "tools" / name
    if dry_run:
        return 0, f"WOULD publish {name} to {destination} (source is clean)"
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    except OSError as error:
        return 2, f"could not copy {name} to {destination}: {error}"
    return (
        0,
        f"published {name} to {destination}; review and commit the target checkout",
    )


def self_test() -> int:
    failures = []
    checks = 0

    def want(condition: bool, label: str) -> None:
        nonlocal checks
        checks += 1
        if not condition:
            failures.append(label)

    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        tools, target = root / "source", root / "target"
        tools.mkdir()
        (target / "tools").mkdir(parents=True)
        clean = tools / "clean.py"
        clean.write_text("VALUE = 1\n", encoding="utf-8")
        code, message = publish("clean.py", target, tools=tools)
        want(
            code == 0 and (target / "tools" / "clean.py").read_text() == "VALUE = 1\n",
            "a clean Python tool is copied",
        )
        want("review and commit" in message, "the result names the review step")
        code, _message = publish("clean.py", target, dry_run=True, tools=tools)
        want(code == 0, "a dry run succeeds")
        want(
            publish("../outside.py", target, tools=tools)[0] == 2,
            "a path instead of a bare filename is refused",
        )
        want(
            publish("missing.py", target, tools=tools)[0] == 2,
            "a missing source is refused",
        )
        dirty = tools / "dirty.py"
        sample_ip = ".".join(("192", "168", "1", "4"))
        dirty.write_text(f"VALUE = {sample_ip!r}\n", encoding="utf-8")
        want(
            personal_pattern(dirty) == "IP-address-shaped value",
            "an IP-address pattern is detected",
        )
        sample_ipv6 = ":".join(("2001", "db8", "", "1"))
        dirty.write_text(f"VALUE = {sample_ipv6!r}\n", encoding="utf-8")
        want(
            personal_pattern(dirty) == "IP-address-shaped value",
            "an IPv6-address pattern is detected",
        )
        dirty.write_text('VALUE = "http://127.0.0.1:5678"\n', encoding="utf-8")
        want(
            personal_pattern(dirty, words=()) is None,
            "a loopback URL is not detected",
        )
        dirty.write_text('VALUE = "0.0.0.0"\n', encoding="utf-8")
        want(
            personal_pattern(dirty, words=()) is None,
            "an unspecified address is not detected",
        )
        dirty.write_text('VALUE = "192.0.2.10"\n', encoding="utf-8")
        want(
            personal_pattern(dirty, words=()) is None,
            "a documentation-range address is not detected",
        )
        dirty.write_text('VALUE = "http://[::1]:8080"\n', encoding="utf-8")
        want(
            personal_pattern(dirty, words=()) is None,
            "a loopback IPv6 URL is not detected",
        )
        private_ip = ".".join(("10", "0", "0", "186"))
        dirty.write_text(f"VALUE = {private_ip!r}\n", encoding="utf-8")
        want(
            personal_pattern(dirty) == "IP-address-shaped value",
            "a private IP-address pattern is detected",
        )
        loopback_ip = ".".join(("127", "0", "0", "1"))
        other_private_ip = ".".join(("192", "168", "1", "20"))
        dirty.write_text(
            f"VALUE = ({loopback_ip!r}, {other_private_ip!r})\n", encoding="utf-8"
        )
        want(
            personal_pattern(dirty) == "IP-address-shaped value",
            "a private address alongside a loopback address is detected",
        )
        address = "person" + chr(64) + "example" + "." + "invalid"
        dirty.write_text(f"VALUE = {address!r}\n", encoding="utf-8")
        want(
            personal_pattern(dirty) == "email-shaped value",
            "an email-shaped value is detected",
        )
        want(
            publish("dirty.py", target, tools=tools)[0] == 1,
            "a source with personal data is refused",
        )
        windows_path = "C:" + "/Users/" + "carol/AppData/x.exe"
        dirty.write_text(f"VALUE = {windows_path!r}\n", encoding="utf-8")
        want(
            personal_pattern(dirty, words=()) == "home-folder path",
            "a Windows home-folder path is detected",
        )
        escaped_path = "C:" + "\\" * 2 + "Users" + "\\" * 2 + "carol" + "\\" * 2 + "x"
        dirty.write_text(f"VALUE = {escaped_path!r}\n", encoding="utf-8")
        want(
            personal_pattern(dirty, words=()) == "home-folder path",
            "an escaped Windows home-folder path is detected",
        )
        git_bash_path = "/c/Users/" + "carol/x"
        dirty.write_text(f"VALUE = {git_bash_path!r}\n", encoding="utf-8")
        want(
            personal_pattern(dirty, words=()) == "home-folder path",
            "a Git Bash home-folder path is detected",
        )
        mac_path = "/Users/" + "carol/dev"
        dirty.write_text(f"VALUE = {mac_path!r}\n", encoding="utf-8")
        want(
            personal_pattern(dirty, words=()) == "home-folder path",
            "a macOS home-folder path is detected",
        )
        linux_path = "/home/" + "carol/bin"
        dirty.write_text(f"VALUE = {linux_path!r}\n", encoding="utf-8")
        want(
            personal_pattern(dirty, words=()) == "home-folder path",
            "a Linux home-folder path is detected",
        )
        placeholder_path = "/home/" + "bob/fixture.txt"
        dirty.write_text(f"VALUE = {placeholder_path!r}\n", encoding="utf-8")
        want(
            personal_pattern(dirty, words=()) is None,
            "a placeholder home-folder path is not detected",
        )
        dotted_path = "C:\\Users\\" + "...\\AppData /c/Users/" + ".../x"
        dirty.write_text(f"VALUE = {dotted_path!r}\n", encoding="utf-8")
        want(
            personal_pattern(dirty, words=()) is None,
            "an elided home-folder path (Users/...) is not detected",
        )
        dotted_name = "/Users/" + "...carol/dev"
        dirty.write_text(f"VALUE = {dotted_name!r}\n", encoding="utf-8")
        want(
            personal_pattern(dirty, words=()) == "home-folder path",
            "a name that merely starts with dots is still detected",
        )
        template_path = "/Users/" + "<name>/dev"
        dirty.write_text(f"VALUE = {template_path!r}\n", encoding="utf-8")
        want(
            personal_pattern(dirty, words=()) is None,
            "a template home-folder path is not detected",
        )
        dirty.write_text("# Carol said so\n", encoding="utf-8")
        refusal = personal_pattern(dirty, words=("carol",))
        want(
            refusal == "a word listed in PUBLISH_BLOCKED_WORDS"
            and "carol" not in refusal.lower(),
            "a blocked word is detected without naming it",
        )
        dirty.write_text("caroline = 1\n", encoding="utf-8")
        want(
            personal_pattern(dirty, words=("carol",)) is None,
            "a blocked word is detected only as a whole word",
        )
    for failure in failures:
        print(f"FAIL {failure}")
    print(f"publish-tool self-test: {checks - len(failures)}/{checks} checks passed")
    return 1 if failures else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="publish-tool")
    parser.add_argument("name", nargs="?")
    parser.add_argument(
        "--target",
        default=None,
        help="public checkout (default: PUBLIC_WORKBENCH; required when that is unset)",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if not args.name:
        parser.error("name a Python tool or pass --self-test")
    configured = args.target or os.environ.get("PUBLIC_WORKBENCH")
    if not configured:
        print(
            "no public checkout named: pass --target or set PUBLIC_WORKBENCH; nothing was copied",
            file=sys.stderr,
        )
        return 2
    code, message = publish(args.name, Path(configured).expanduser(), args.dry_run)
    print(message, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
