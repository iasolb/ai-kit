#!/usr/bin/env python3
"""Mechanical lint for a memory-bank checkout: catches config/doc failure classes
that used to be caught only by whoever remembered to look (docs/workflow-holes.md,
holes 5-7). Read-only: never writes or modifies any file.

Usage: python3 tools/lint.py [--quiet] [--json] [--changed] [--self-test]
Exit 1 if any ERROR is found, 0 otherwise. WARNs are reported and do
not fail the gate: a gate that cries wolf gets ignored, which is the failure
this tool exists to prevent.

--changed lints only the files this working tree changed relative to the
base branch (the merge-base with this machine's branch, MACHINE_BRANCH in
workbench.conf, plus anything uncommitted): a
lane's gate reports on what the lane touched, never on the whole repo. An
empty changed set is reported and exits 0, never a silent pass (order 26).
"""

import argparse
import ast
import builtins
import functools
import glob
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime

from machinelib import machine_branch

# Cards created on or after this date must carry model: and quoted evidence.
_CONVENTION_DATE = "2026-08-05"

ERROR = "ERROR"
WARN = "WARN"

# Order 55 (2026-09-04): the byte budget on the always-loaded surface. A
# session loads CLAUDE.md plus every file it pulls in with an `@` import
# line; that set may not exceed _CEILING_BYTES, because it is loaded into
# context on every session and its size is the headline KPI (output per
# always-loaded byte, docs/kpis.md). Over the ceiling the lint FAILS, so
# nothing that grows the always-loaded surface ships without cutting
# elsewhere. Raising this number is a deliberate act, ordered by the owner in a
# diff: order 54 does the cutting that brings the surface down to this.
#
# LOWERED 2026-09-14, 70000 -> 61000, by the owner in a form ("drop the ceiling to
# just above the new size"). The surface had reached 69,967 of 70,000, which is
# 33 bytes of headroom and effectively frozen, and it got there by creeping: a
# ceiling with room in it gets filled. Moving the lane, driver and handoff
# operating detail out to rules/shared/lanes.md took it to 60,471, so the
# ceiling follows it down and leaves about 500 bytes of margin ON PURPOSE.
# Adding anything to an always-loaded file now forces cutting something else,
# which is the whole point: the ratchet only turns one way.
_CEILING_BYTES = 61000


@dataclass
class Violation:
    severity: str
    path: str  # relative to repo root
    line: int
    message: str
    check: str


def repo_root() -> str:
    """Repo root is the parent of this file's directory (tools/.. )."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def relpath(root: str, path: str) -> str:
    return os.path.relpath(path, root).replace(os.sep, "/")


def read_lines(path: str):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().split("\n")


# ---------------------------------------------------------------------------
# Baseline helpers: frozen counts per (path, check) for pre-existing ERRORs.
# ---------------------------------------------------------------------------

_BASELINE_NOTE = (
    "Accepted pre-existing ERROR violations. Regenerate with --update-baseline."
)


def _baseline_path(root: str) -> str:
    return os.path.join(root, "tools", "lint-baseline.json")


def _load_baseline(root: str):
    path = _baseline_path(root)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        counts = data.get("counts", {})
        if isinstance(counts, dict):
            return {k: int(v) for k, v in counts.items()}
    except (json.JSONDecodeError, OSError, ValueError, TypeError):
        pass
    return {}


# ---------------------------------------------------------------------------
# Check 1-3: settings.json permission rules the product silently ignores or
# mismatches. Prevents the "four dead permission rules sat for a week"
# failure (docs/workflow-holes.md hole 7, rules/permission-loops.md).
# ---------------------------------------------------------------------------

_DEAD_PATH_TOOLS = ("Write", "NotebookEdit", "MultiEdit", "Glob")
_ENTRY_RE = re.compile(r"^(Write|NotebookEdit|MultiEdit|Glob|Edit|Read)\((.*)\)$")


def _iter_permission_strings(data):
    perms = data.get("permissions", {})
    for key in ("allow", "deny"):
        for entry in perms.get(key, []):
            if isinstance(entry, str):
                yield key, entry


def check_settings_permissions(root: str):
    violations = []
    path = os.path.join(root, "settings.json")
    if not os.path.isfile(path):
        return violations
    lines = read_lines(path)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return violations

    # track which line indices have already been claimed, so repeated
    # identical entries still get distinct line numbers
    used_lines = set()

    def find_line(entry_string: str) -> int:
        needle = json.dumps(entry_string)
        for i, line in enumerate(lines, start=1):
            if i in used_lines:
                continue
            if needle in line or entry_string in line:
                used_lines.add(i)
                return i
        return 0

    for _key, entry in _iter_permission_strings(data):
        m = _ENTRY_RE.match(entry)
        if not m:
            continue
        tool, arg = m.group(1), m.group(2)
        lineno = find_line(entry)

        # check 1: Write/NotebookEdit/MultiEdit/Glob path rules are never
        # consulted by Claude Code, only Edit(path) and Read(path) are.
        if tool in _DEAD_PATH_TOOLS and arg:
            violations.append(
                Violation(
                    ERROR,
                    "settings.json",
                    lineno,
                    f"{tool}({arg}) is a path rule the product never consults "
                    f"(only Edit(...) and Read(...) are). Use Edit(...) instead.",
                    "settings-dead-tool",
                )
            )

        if tool in ("Edit", "Read"):
            # check 2: backslash or drive-letter paths never match on
            # Windows, paths are normalized to POSIX before matching.
            if "\\" in arg or re.search(r"(^|/)[A-Za-z]:", arg):
                violations.append(
                    Violation(
                        ERROR,
                        "settings.json",
                        lineno,
                        f"{tool}({arg}) uses a Windows-style path that cannot "
                        f"match (paths normalize to POSIX first). Use "
                        f"//c/Users/... instead.",
                        "settings-windows-path",
                    )
                )
            # check 3: single leading slash anchors at the settings source,
            # not the filesystem root. Correct form is a double slash.
            if arg.startswith("/") and not arg.startswith("//"):
                violations.append(
                    Violation(
                        ERROR,
                        "settings.json",
                        lineno,
                        f"{tool}({arg}) has a single leading slash, which "
                        f"anchors at the settings source, not the filesystem "
                        f"root. Use // instead.",
                        "settings-single-slash",
                    )
                )

    return violations


# ---------------------------------------------------------------------------
# Check 4: acceptance-report confidence theatre. An unticked checkbox that
# still prints PASS is exactly the incident that produced
# reports/2026-08-04-framework-acceptance.md.
# ---------------------------------------------------------------------------

_UNCHECKED_RE = re.compile(r"^\s*-\s*\[\s\]")
_PASS_RE = re.compile(r"\bPASS\b")


def check_report_checkboxes(root: str):
    violations = []
    for path in sorted(glob.glob(os.path.join(root, "reports", "*.md"))):
        for i, line in enumerate(read_lines(path), start=1):
            if _UNCHECKED_RE.match(line) and _PASS_RE.search(line):
                violations.append(
                    Violation(
                        ERROR,
                        relpath(root, path),
                        i,
                        "unticked checkbox line contains PASS: unverified, "
                        "PASS goes on only when a person says they observed it.",
                        "report-false-pass",
                    )
                )
    return violations


# ---------------------------------------------------------------------------
# Check 6: job cards. A card is the durable record of what ran; missing
# frontmatter or a Report with no quoted evidence is the self-graded-homework
# failure (docs/workflow-holes.md hole 6).
# ---------------------------------------------------------------------------

_REQUIRED_FM_KEYS = ["job", "status", "mode", "commit", "created"]


def _parse_frontmatter(lines):
    """Return (fm_lines, fm_start, fm_end) for a --- delimited block at the
    top of the file, or (None, None, None) if there isn't one."""
    if not lines or lines[0].strip() != "---":
        return None, None, None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[1:i], 0, i
    return None, None, None


def check_job_cards(root: str):
    violations = []
    for path in sorted(glob.glob(os.path.join(root, "queue", "jobs", "*.md"))):
        if os.path.basename(path) == "_template.md":
            continue
        rel = relpath(root, path)
        lines = read_lines(path)
        fm_lines, _start, fm_end = _parse_frontmatter(lines)

        if fm_lines is None:
            violations.append(
                Violation(
                    ERROR,
                    rel,
                    1,
                    "no --- frontmatter block found.",
                    "card-no-frontmatter",
                )
            )
            continue

        present = {}
        for i, fline in enumerate(fm_lines, start=2):  # +2: after opening ---
            m = re.match(r"^(\w+):", fline)
            if m:
                present[m.group(1)] = i

        # Cards created before the convention landed cannot retroactively grow
        # quoted evidence, and 39 historical hits would drown the live ones.
        # Grandfathered by created: date, deliberately.
        created = ""
        for fline in fm_lines:
            m = re.match(r"^created:\s*(\d{4}-\d{2}-\d{2})", fline)
            if m:
                created = m.group(1)
                break
        grandfathered = bool(created) and created < _CONVENTION_DATE

        # The card-missing-model check was DELETED 2026-08-09. `model:` is
        # retired (2026-08-08 00:5x, "drop it from cards"), it is out of
        # _template.md, and rules/jobs.md now says to ignore it on old cards.
        # The rule it cited ordered a driver to run `/model` before its first
        # tool call, and no such tool call exists, so the check was failing
        # every correctly-written new card. Teardowns sweep the claims the
        # retired machinery backed: rules/memory-integrity.md rule 4.

        missing_required = [k for k in _REQUIRED_FM_KEYS if k not in present]
        if missing_required:
            violations.append(
                Violation(
                    ERROR,
                    rel,
                    1,
                    f"frontmatter missing required key(s): "
                    f"{', '.join(missing_required)}.",
                    "card-missing-frontmatter-key",
                )
            )

        status_line = present.get("status")
        is_done = False
        if status_line:
            fline = fm_lines[status_line - 2]
            is_done = re.match(r"^status:\s*done\b", fline) is not None

        if is_done and not grandfathered:
            report_idx, _ = _find_section(lines, "## Report")
            if report_idx is None:
                violations.append(
                    Violation(
                        ERROR,
                        rel,
                        fm_end + 1,
                        "status: done with no ## Report section.",
                        "card-done-no-report",
                    )
                )

            # Evidence is its own section (template updated 2026-08-05,
            # "Patch the workflow holes"): fenced real output lives there,
            # not in the narrative Report. This is what
            # docs/workflow-holes.md hole 6 and rules/jobs.md now require.
            ev_idx, ev_section = _find_section(lines, "## Evidence")
            if ev_idx is None:
                violations.append(
                    Violation(
                        ERROR,
                        rel,
                        fm_end + 1,
                        "status: done with no ## Evidence section: a "
                        "test-result claim needs its own quoted-output "
                        "section, not just narrative in ## Report.",
                        "card-done-no-evidence",
                    )
                )
            elif any("no captured output" in l.lower() for l in ev_section):  # noqa: E741
                # Explicit, visible admission beats a fake fenced block. Stays
                # a WARN so the card is never mistaken for evidence-backed.
                violations.append(
                    Violation(
                        WARN,
                        rel,
                        ev_idx + 1,
                        "status: done and ## Evidence says no output was "
                        "captured: the Report's numbers are self-reported and "
                        "unverified.",
                        "card-evidence-none-captured",
                    )
                )
            elif not any("```" in l for l in ev_section):  # noqa: E741
                violations.append(
                    Violation(
                        ERROR,
                        rel,
                        ev_idx + 1,
                        "status: done, ## Evidence section has no fenced code "
                        "block: a test-result claim needs quoted output.",
                        "card-evidence-no-block",
                    )
                )
    return violations


def _find_section(lines, heading: str):
    """Return (start_index, section_lines) for a "## Heading" block, up to
    the next "## " heading or EOF. (None, None) if not found."""
    start = None
    for i, line in enumerate(lines):
        if line.strip() == heading:
            start = i
            break
    if start is None:
        return None, None
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].startswith("## "):
            end = i
            break
    return start, lines[start:end]


# ---------------------------------------------------------------------------
# Check 7: non-canonical command forms quoted in CARDS. These match no
# settings.json allowlist entry (rules/permission-loops.md), so a session that
# copies one verbatim prompts every time. WARN: this scans prose, not live
# commands, so a hit is "this string exists here", not "this ran".
#
# The command catalogue itself is exempt by scope (order 32): see
# _is_command_catalogue below.
# ---------------------------------------------------------------------------

_CD_AND_RE = re.compile(r"\bcd\b[^\n`]{0,60}&&")
_PYTEST_BT_RE = re.compile(r"`[^`]*\bpytest\b[^`]*`")
_PIP_BT_RE = re.compile(r"`[^`]*\bpip\b[^`]*`")
_VENV_RE = re.compile(r"(\./)?\.venv[/\\]Scripts")
_GITVAR_RE = re.compile(r"git -C \$\w+")


def _meta_negated(prev_line: str, line: str) -> bool:
    """Skip if the line (or line+prev) already labels this as the bad
    example, e.g. "NOT `.venv\\Scripts\\...`" or "never bare `pytest`":
    it's citing the anti-pattern, not prescribing it."""
    if re.search(r"\bNOT\b", line):
        return True
    if re.search(r"\bnever\b", prev_line + " " + line, re.IGNORECASE):
        return True
    return False


def _is_command_catalogue(rel: str) -> bool:
    """The files whose JOB is to spell out the forms they forbid: the standing
    rules and the allowed-commands table. Order 32, 2026-08-06: a line-at-a-time
    checker over hard-wrapped prose cannot tell an example from an instruction
    (it flagged the sentence documenting the `cd` deny as if a session had run
    it), so these are exempt by SCOPE rather than by smarter regex.

    Deliberately NOT exempt: `queue/jobs/*.md`. A bad form written into a card
    is an instruction to a driver, and that exact bug cost three permission
    clicks on the machine. This predicate governs the command-form checks only;
    the claim-word check is retired (2026-09-02, order 5), it scans nothing."""
    return rel.startswith("rules/") or rel.startswith("docs/command-forms")


def check_command_forms(root: str):
    violations = []
    candidates = [
        p
        for p in sorted(glob.glob(os.path.join(root, "queue", "jobs", "*.md")))
        if os.path.basename(p) != "_template.md"
    ]
    candidates += sorted(glob.glob(os.path.join(root, "rules", "*.md")))
    candidates += sorted(glob.glob(os.path.join(root, "docs", "command-forms*.md")))
    paths = [
        p
        for p in candidates
        if os.path.isfile(p) and not _is_command_catalogue(relpath(root, p))
    ]

    for path in paths:
        rel = relpath(root, path)
        lines = read_lines(path)
        for i, line in enumerate(lines, start=1):
            prev = lines[i - 2] if i >= 2 else ""

            for m in _CD_AND_RE.finditer(line):  # noqa: B007
                if _meta_negated(prev, line):
                    continue
                violations.append(
                    Violation(
                        WARN,
                        rel,
                        i,
                        "`cd X && ...` compound: pass absolute paths instead "
                        "(e.g. `git -C <absolute path> ...`), never cd into a "
                        "workdir.",
                        "cmd-cd-and",
                    )
                )

            for m in _PYTEST_BT_RE.finditer(line):
                content = m.group(0)
                if "-m pytest" in content or re.search(
                    r"pytest\s+suite", content, re.I
                ):
                    continue
                if _meta_negated(prev, line):
                    continue
                violations.append(
                    Violation(
                        WARN,
                        rel,
                        i,
                        "bare `pytest` invocation: use the absolute venv "
                        "interpreter with `-m pytest` instead.",
                        "cmd-bare-pytest",
                    )
                )

            for m in _PIP_BT_RE.finditer(line):
                content = m.group(0)
                if "-m pip" in content:
                    continue
                if _meta_negated(prev, line):
                    continue
                violations.append(
                    Violation(
                        WARN,
                        rel,
                        i,
                        "bare `pip` invocation: use the absolute venv "
                        "interpreter with `-m pip install` instead.",
                        "cmd-bare-pip",
                    )
                )

            for m in _VENV_RE.finditer(line):
                start = m.start()
                pre_char = line[start - 1] if start > 0 else ""
                if pre_char.isalnum() or pre_char in "/\\":
                    continue  # part of a longer, already-absolute path
                if _meta_negated(prev, line):
                    continue
                violations.append(
                    Violation(
                        WARN,
                        rel,
                        i,
                        "relative .venv/Scripts path: use the absolute venv "
                        "interpreter path instead.",
                        "cmd-relative-venv",
                    )
                )

            for m in _GITVAR_RE.finditer(line):  # noqa: B007
                violations.append(
                    Violation(
                        WARN,
                        rel,
                        i,
                        "git -C $VAR: a variable-expanded path can never "
                        "rematch an allowlist entry. Use `git -C <absolute "
                        "path>`.",
                        "cmd-git-c-var",
                    )
                )
    return violations


# ---------------------------------------------------------------------------
# Check 8: em dashes / en dashes. Forbidden outright (rules/style.md).
# ---------------------------------------------------------------------------

_DASH_EXTS = (".md", ".sh", ".ps1", ".py", ".json")
# chr() by codepoint on purpose: a literal dash character in this source
# file would make check 8 flag lint.py itself once committed.
_DASH_CHARS = (chr(0x2014), chr(0x2013))


def _tracked_files(root: str):
    try:
        out = subprocess.run(
            ["git", "-C", root, "ls-files"], capture_output=True, text=True, check=True
        )
        files = out.stdout.splitlines()
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            if ".git" in dirnames:
                dirnames.remove(".git")
            for name in filenames:
                files.append(relpath(root, os.path.join(dirpath, name)))
    return [f for f in files if f.endswith(_DASH_EXTS)]


def dash_lines(rel: str, lines: list[str]) -> list[int]:
    """Line numbers carrying a forbidden dash.

    ONE EXEMPTION: inside a fenced block of a GENERATED order (it carries
    `verified-sha256` markers), the text is a verbatim copy of another repo's
    file, and rewriting it would falsify the record. Measured 2026-09-27: orders
    180 and 184 copied the farm's own compose and Dockerfile headers. Prose
    outside the fences, and every hand-cut order, is still checked."""
    generated = rel.replace("\\", "/").startswith("queue/orders/") and any(
        "verified-sha256" in line for line in lines
    )
    hits, fenced = [], False
    for i, line in enumerate(lines, start=1):
        if generated and line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        if any(ch in line for ch in _DASH_CHARS):
            hits.append(i)
    return hits


def check_dashes(root: str):
    violations = []
    for rel in _tracked_files(root):
        path = os.path.join(root, rel)
        if not os.path.isfile(path):
            continue
        for i in dash_lines(rel, list(read_lines(path))):
            violations.append(
                Violation(
                    ERROR,
                    rel,
                    i,
                    "em dash or en dash: forbidden outright "
                    "(rules/style.md). Use a comma, period, parentheses, "
                    "or colon instead.",
                    "dash-forbidden",
                )
            )
    return violations


# ---------------------------------------------------------------------------
# Check 8b: unresolved conflict markers in a tracked file. Added 2026-08-12
# after one sat in reports/personas/fast-lane/INBOX.md for two days, STAGED in
# the index, flagged twice by personas who correctly refused to touch a file
# they did not own. Detection already existed (env-report prints it at
# SessionStart, git diff --check finds it) and it changed nothing, because
# nothing stood between a marker and a commit. The lint does: every card runs
# it before reporting, so a marker now makes the lint red and a done claim
# impossible.
#
# Deliberately NOT flagging the ======= marker: seven or more equals signs at
# line start is a legitimate setext heading underline in markdown. The two
# outer markers are unambiguous and a real conflict always has both.
# ---------------------------------------------------------------------------

_CONFLICT_RE = re.compile(r"^(<{7}|>{7})(\s|$)")


def check_conflict_markers(root: str):
    violations = []
    for rel in _tracked_files(root):
        path = os.path.join(root, rel)
        if not os.path.isfile(path):
            continue
        for i, line in enumerate(read_lines(path), start=1):
            if _CONFLICT_RE.match(line):
                violations.append(
                    Violation(
                        ERROR,
                        rel,
                        i,
                        "unresolved merge conflict marker at line start. Resolve "
                        "the file before committing. If it is not your file, "
                        "leave it and say so at wrap-up (rules/permission-loops.md, "
                        "several sessions share one working tree).",
                        "conflict-marker",
                    )
                )
    return violations


# ---------------------------------------------------------------------------
# Checks 9 to 11: per-environment read receipts. Added 2026-08-05: a
# SEEN box per machine on every card and urgent item, so the quarterback sees
# task context at a glance AND finds out when something that should have been
# read was not. Check 11 is the one that matters: it compares an unticked box
# against that machine's last SessionStart, so a broken read path (sync did
# not converge, urgent-print did not fire) becomes an error instead of a
# silence. That silence cost a full night on 2026-08-05.
# ---------------------------------------------------------------------------

ENVIRONMENTS = ("windows", "mac", "phone")
_TICK_RE = re.compile(
    r"^\s*-\s*\[(?P<box>[ xX])\]\s*(?P<env>windows|mac|phone)\b"
    r"(?:\s+(?P<when>\d{4}-\d{2}-\d{2}[^\n]*?))?"
    r"(?:\s+rev\s+(?P<rev>[0-9a-f]{7,40}))?\s*$"
)


def _git(root: str, *args):
    """Run git read-only, return stripped stdout or None if git is unusable."""
    # encoding/errors are NOT optional on Windows. With a bare `text=True` the
    # locale codec (cp1252) decodes git output, and one non-cp1252 byte in a
    # diff raises UnicodeDecodeError inside subprocess's reader THREAD, where
    # the except below cannot see it: the call then returns with stdout None and
    # the caller crashes on .strip(). Observed 2026-08-09 the moment a commit
    # with such a byte entered history, which turned every lint run into a
    # traceback. Decode as utf-8 and never fail on a byte.
    try:
        out = subprocess.run(
            ("git", "-C", root) + args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except Exception:
        return None
    if out.returncode != 0 or out.stdout is None:
        return None
    return out.stdout.strip()


def _seen_items(root: str):
    paths = [
        p
        for p in sorted(glob.glob(os.path.join(root, "queue", "jobs", "*.md")))
        if os.path.basename(p) != "_template.md"
    ]
    paths += [
        p
        for p in sorted(glob.glob(os.path.join(root, "urgent", "*.md")))
        if os.path.basename(p) != "README.md"
    ]
    return paths


def _env_last_session(root: str, env: str):
    """(datetime, note) for an environment's last SessionStart, from its state
    file. Missing file is UNKNOWN, never a pass."""
    path = os.path.join(root, "state", f"{env}.toon")
    if not os.path.isfile(path):
        return (
            None,
            f"state/{env}.toon is absent, so that machine's last session is UNKNOWN",
        )
    for line in read_lines(path):
        m = re.match(r"^\s*when:\s*(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})", line)
        if m:
            try:
                return datetime.strptime(
                    f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M"
                ), None
            except ValueError:
                break
    return None, f"state/{env}.toon has no parseable 'when:' line"


def _landed_at(root: str, rel: str):
    """When the item first appeared, from git; file mtime as a flagged fallback."""
    iso = _git(root, "log", "--diff-filter=A", "--format=%cI", "-1", "--", rel)
    if iso:
        try:
            return datetime.strptime(iso.strip()[:16], "%Y-%m-%dT%H:%M"), None
        except ValueError:
            pass
    path = os.path.join(root, rel)
    if os.path.isfile(path):
        return (
            datetime.fromtimestamp(os.path.getmtime(path)),
            "landing time is the file mtime, git had no add-commit for it",
        )
    return None, "cannot establish when this item landed"


# What the executing session writes INTO a card as it works it: the read
# receipts, its own report, its own quoted output, and the lifecycle stamps.
# All of it records what happened TO the card, never what the card asks for, so
# none of it can invalidate anyone's read of it. Everything else is the ask.
_WRITTEN_SECTIONS = ("## Seen", "## Report", "## Evidence")
_STAMP_RE = re.compile(r"^(status|emailed|claimed-by|claimed-at)\s*:")


@functools.cache
def _rev_known(root: str, rev: str) -> bool:
    return _git(root, "rev-parse", "--verify", "--quiet", rev + "^{commit}") is not None


@functools.cache
def _is_ancestor(root: str, sha: str, rev: str):
    """0 = sha is in rev's history, 1 = it is not, None = git cannot tell."""
    out = subprocess.run(
        ("git", "-C", root, "merge-base", "--is-ancestor", sha, rev),
        capture_output=True,
        text=True,
    )
    return None if out.returncode == 128 else out.returncode


def _ask_only(text: str):
    """A card stripped to its ask: no written-in sections, no stamps."""
    lines = text.split("\n")
    written = set()
    for heading in _WRITTEN_SECTIONS:
        idx, section = _find_section(lines, heading)
        if idx is not None:
            written.update(range(idx, idx + len(section)))
    return [
        line
        for i, line in enumerate(lines)
        if i not in written and not _STAMP_RE.match(line.strip())
    ]


@functools.cache
def _ask_unchanged(root: str, sha: str, rel: str) -> bool:
    """True when a commit left the card's ask untouched, comparing the two whole
    versions rather than reading the diff: a session ticking its box, stamping
    `emailed:` or pasting its own Evidence is not a change a reader must re-read,
    and counting those made every freshly ticked card warn."""
    after = _git(root, "show", f"{sha}:{rel}")
    before = _git(root, "show", f"{sha}^:{rel}")
    if after is None or before is None:
        return False  # added, removed, or unreadable: treat as a real change
    return _ask_only(after) == _ask_only(before)


@functools.cache
def _tick_written_at(root: str, rel: str, env: str, rev: str):
    """The newest commit that ADDED this exact tick line, None if the tick is
    still uncommitted. A commit cannot invalidate a tick it wrote itself, and a
    card usually ships with its own tick in its creation commit."""
    log = _git(root, "log", "--format=%h", "--", rel)
    if not log:
        return None
    for sha in (s.strip() for s in log.split("\n")):
        if not sha:
            continue
        diff = _git(root, "show", sha, "--format=", "--unified=0", "--", rel)
        for line in (diff or "").split("\n"):
            if not line.startswith("+") or line.startswith("+++"):
                continue
            m = _TICK_RE.match(line[1:])
            if (
                m
                and m.group("env") == env
                and m.group("rev") == rev
                and m.group("box").lower() == "x"
            ):
                return sha
    return None


@functools.cache
def _substantive_change_since(root: str, rel: str, rev: str, skip):
    """Newest commit touching rel that postdates the read AND changes the card's
    ask, or None when the tick is still current. `skip` is the commit that wrote
    the tick, which is never judged against itself."""
    log = _git(root, "log", "--format=%h", "--", rel)
    if not log:
        return None
    for sha in (s.strip() for s in log.split("\n")):
        if not sha:
            continue
        if _is_ancestor(root, sha, rev) != 1:
            # In rev's history (so the read covered it), or unknowable: from
            # here down every commit predates the read.
            break
        if sha == skip:
            continue
        if not _ask_unchanged(root, sha, rel):
            return sha
    return None


def check_read_receipts(root: str):
    violations = []
    for path in _seen_items(root):
        rel = relpath(root, path)
        lines = read_lines(path)
        idx, section = _find_section(lines, "## Seen")
        if idx is None:
            violations.append(
                Violation(
                    ERROR,
                    rel,
                    1,
                    "no ## Seen section: every card and urgent item carries one "
                    "read-receipt line per environment (rules/jobs.md).",
                    "seen-missing-section",
                )
            )
            continue

        ticks = {}
        for offset, line in enumerate(section):
            m = _TICK_RE.match(line)
            if m:
                ticks[m.group("env")] = (
                    idx + offset + 1,
                    m.group("box").lower() == "x",
                    m.group("rev"),
                )
        for env in ENVIRONMENTS:
            if env not in ticks:
                violations.append(
                    Violation(
                        ERROR,
                        rel,
                        idx + 1,
                        f"## Seen has no line for '{env}': all of "
                        f"{', '.join(ENVIRONMENTS)} get a line, ticked or not.",
                        "seen-missing-env",
                    )
                )

        last_change = _git(root, "log", "-1", "--format=%h", "--", rel)
        for env, (lineno, ticked, rev) in sorted(ticks.items()):
            if ticked and rev and last_change:
                # A tick means "read at this rev". If the file moved on, the
                # tick no longer means what it says, EXCEPT for commits that
                # only touch the ## Seen block: writing a tick is itself one
                # of those, so counting them made every fresh tick stale.
                if not _rev_known(root, rev):
                    violations.append(
                        Violation(
                            WARN,
                            rel,
                            lineno,
                            f"{env} recorded rev {rev}, which this repo does not "
                            f"contain: UNKNOWN whether the tick is current.",
                            "seen-rev-unknown",
                        )
                    )
                    continue
                changed = _substantive_change_since(
                    root, rel, rev, _tick_written_at(root, rel, env, rev)
                )
                if changed:
                    violations.append(
                        Violation(
                            WARN,
                            rel,
                            lineno,
                            f"{env} read rev {rev}, file has changed since "
                            f"(now {changed}): the tick is stale, re-read and "
                            f"re-tick.",
                            "seen-tick-stale",
                        )
                    )
            elif ticked and not rev:
                violations.append(
                    Violation(
                        WARN,
                        rel,
                        lineno,
                        f"{env} is ticked with no 'rev <sha>': a tick without the "
                        f"rev it was read at cannot be checked for staleness.",
                        "seen-tick-no-rev",
                    )
                )
            elif not ticked and rel.startswith("urgent/"):
                # "Supposed to be read" is exact: urgent/ is mandatory reading
                # for EVERY session (CLAUDE.md, first line). An unticked box
                # there, on a machine that has since run, is a broken read
                # path. Cards are different: they are read when picked up, so
                # an unticked card box is context, not a fault.
                landed, landed_note = _landed_at(root, rel)
                seen_at, state_note = _env_last_session(root, env)
                if seen_at is None:
                    violations.append(
                        Violation(
                            WARN,
                            rel,
                            lineno,
                            f"{env} unticked and {state_note}.",
                            "seen-unread-unknown",
                        )
                    )
                elif landed is None:
                    violations.append(
                        Violation(
                            WARN,
                            rel,
                            lineno,
                            f"{env} unticked and {landed_note}.",
                            "seen-unread-unknown",
                        )
                    )
                elif seen_at > landed:
                    note = f" ({landed_note})" if landed_note else ""
                    violations.append(
                        Violation(
                            ERROR,
                            rel,
                            lineno,
                            f"{env} started a session at "
                            f"{seen_at:%Y-%m-%d %H:%M}, after this item landed at "
                            f"{landed:%Y-%m-%d %H:%M}, and did not tick it{note}: "
                            f"that machine's read path is broken (session-start-sync "
                            f"did not converge, or urgent-print/queue-print did not "
                            f"fire).",
                            "seen-unread-but-session-ran",
                        )
                    )
    return violations


# ---------------------------------------------------------------------------
# Checks 12-13 (order 71): launcher hygiene. A forbidden or retired value can
# survive in a LAUNCHER's default or flag, where no rule and no order ever
# looks, because rules and orders only govern what a *driver* is told to type.
# Found by hand 2026-08-23 in three launchers; these checks make the class
# impossible to reintroduce silently.
#
# Scope: every *.py and *.ps1 under tools/ and automation/, recursively.
# Comment lines (stripped text starting with '#') are skipped in both
# languages: launchers legitimately EXPLAIN the bans in
# comments, and a lint that fires on its own explanations gets ignored.
#
# The --auto token below is built from fragments so lint.py's own source
# never contains the exact pattern it looks for: a lint that flags itself is
# ignored, and the self-test fixtures need a real quoted --auto to exist.
# ---------------------------------------------------------------------------

_LAUNCHER_DIRS = ("tools", "automation")
_LAUNCHER_EXTS = (".py", ".ps1")
_AUTO_STR = "--" + "auto"
_AUTO_FLAG_RE = re.compile(r'["\']--auto["\']')


def _launcher_files(root: str):
    """(rel, abs) pairs for every *.py / *.ps1 under tools/ and automation/."""
    out = []
    for d in _LAUNCHER_DIRS:
        for ext in _LAUNCHER_EXTS:
            for path in sorted(
                glob.glob(os.path.join(root, d, "**", "*" + ext), recursive=True)
            ):
                if os.path.isfile(path):
                    out.append((relpath(root, path), path))
    return out


def _is_comment(line: str) -> bool:
    return line.strip().startswith("#")


def check_launcher_auto_flag(root: str):
    """A live, quoted --auto token in a launcher. The --auto flag is
    permanently forbidden (rules/opencode/permission-block.md); a comment
    explaining the ban is fine, an argv element is not."""
    violations = []
    for rel, path in _launcher_files(root):
        for i, line in enumerate(read_lines(path), start=1):
            if _is_comment(line):
                continue
            if _AUTO_FLAG_RE.search(line):
                violations.append(
                    Violation(
                        ERROR,
                        rel,
                        i,
                        "live --auto token in a launcher script: the --auto flag "
                        "is permanently forbidden "
                        "(rules/opencode/permission-block.md) and no opt-in makes "
                        "it allowed.",
                        "launcher-auto-flag",
                    )
                )
    return violations


# The retired roster's one home since 2026-12-23, when tools/bench-lane.py (its
# old home, the retired local-driver bench) was deleted: lint is the only
# reader. Why each is retired, and which models train on prompts:
# docs/model-routing.md.
RETIRED_MODELS = ("kimi-k3", "glm-5.3", "kimi-k2.7-code", "deepseek-v4-flash")


def _load_retired_models(root: str):
    """The retired roster. `root` is unused; kept so callers need not change."""
    return RETIRED_MODELS


def _provider_model(model: str) -> str:
    """'opencode-go/<model>' built from parts: the self-test fixtures must
    contain a real retired default, but lint.py's own source must never hold
    the quoted '/<retired>' pattern its own check looks for."""
    return "opencode-go/" + model


def check_launcher_retired_model(root: str):
    """A quoted string literal ending in '/<retired-model>'. Retired names come
    from RETIRED_MODELS above, never re-declared."""
    retired = _load_retired_models(root)
    if not retired:
        return []
    model_alt = "|".join(re.escape(m) for m in retired)
    pat = re.compile(r'(["\'])[^"\']*/(' + model_alt + r")\1")
    roster = ", ".join(retired)
    violations = []
    for rel, path in _launcher_files(root):
        for i, line in enumerate(read_lines(path), start=1):
            if _is_comment(line):
                continue
            # A SELF-TEST FIXTURE MAY NAME A RETIRED MODEL ON PURPOSE, and two
            # kinds genuinely must: a parser fixture pasted verbatim from real
            # past output (rules/shared/memory-integrity.md requires the real
            # string, dated), and this check's own MUST-FIRE case. The marker is
            # explicit and greppable so the exemption is declared, never
            # inferred (docs/scoped-by-declaration.md). Added 2026-09-10 with
            # the deepseek ban, which made three legitimate fixtures go red.
            if "lint: retired-model-fixture" in line:
                continue
            m = pat.search(line)
            if m:
                violations.append(
                    Violation(
                        ERROR,
                        rel,
                        i,
                        f"{m.group(0)} names a retired model ({roster}, "
                        f"RETIRED_MODELS in tools/lint.py); only live-roster "
                        f"models may be a launcher default.",
                        "launcher-retired-model",
                    )
                )
    return violations


def check_workflow_retired_model(root: str):
    """An n8n workflow naming a retired model id as a whole token. WHY (2026-10-06: "why did you attempt deepseek?"): the morning digest still
    called deepseek-v4-flash, refused 403 by the provider, because the ban
    above covers launcher files only. `-free` variants are a different id."""
    retired = _load_retired_models(root)
    wdir = os.path.join(root, "automation", "workflows")
    if not retired or not os.path.isdir(wdir):
        return []
    pat = re.compile(
        r"(?<![\w.-])(" + "|".join(re.escape(m) for m in retired) + r")(?![\w.-])"
    )
    violations = []
    for name in sorted(os.listdir(wdir)):
        if not name.endswith(".json"):
            continue
        rel = "automation/workflows/" + name
        for i, line in enumerate(read_lines(os.path.join(wdir, name)), start=1):
            m = pat.search(line)
            if m:
                violations.append(
                    Violation(
                        ERROR,
                        rel,
                        i,
                        f"names the retired model {m.group(1)} (RETIRED_MODELS in "
                        f"tools/lint.py); a workflow calls gpt-5-nano.",
                        "workflow-retired-model",
                    )
                )
    return violations


# ---------------------------------------------------------------------------
# Check 14 (order 76): work is named, never numbered (rules/shared/style.md).
# The rule is always loaded and was violated anyway because the tooling
# PRINTED the number and every session repeated what it read. This is the
# mechanical half: a WARN when live queue prose names work by number as a
# subject.
# ---------------------------------------------------------------------------

_ORDER_NUM_RE = re.compile(r"\borders?\b\s*(\d+(?:\s*-\s*\d+)?)", re.IGNORECASE)
_ORDER_BT_RE = re.compile(r"`[^`]*`")
_ORDER_PAREN_RE = re.compile(r"\([^)]*\)")
_BARE_ORDER_FILES = ("queue/inbox.md", "queue/current.md", "queue/global.md")


def _is_subject_position(line, mstart):
    """Does an `order N` token start a sentence, a clause after a colon or a
    spaced dash, a list bullet, or a heading? That is the position where the
    work is being NAMED by its number alone (order 76), which is what the
    check flags. Markdown structure does not count as prose: a leading list
    bullet, heading marker, or bold/italic run is stripped before judging, so
    `- **Order 70**, ...` still reads as a bullet subject. A bare hyphen glued
    to a word ('well-order') is hyphenation, not a clause break."""
    head = re.match(r"\s*(?:[-*+]\s+|#{1,6}\s+|\*\*)*", line)
    if head:
        line = line[head.end() :]
        mstart = max(0, mstart - head.end())
    prefix = line[:mstart].rstrip()
    if not prefix:
        return True
    last = prefix[-1]
    if last in ".:;":
        return True
    if last == "-":
        return len(prefix) == 1 or prefix[-2].isspace()
    return False


def check_bare_order_number(root: str):
    """WARN: a live queue file names work by its order number as the SUBJECT
    of a sentence or clause, e.g. 'Order 72 handles the repo descriptions'.
    The number must never stand in for the meaning. A parenthetical reference
    after a plain description ('(order 72)'), a number inside a backticked
    path, and anything inside a fenced code block never fire. Parentheticals
    are tracked across lines, so a reference opened on one line and closed on
    the next does not leak.

    WARN, not ERROR, so existing prose in the live queue files (which other
    sessions write constantly) never fails a gate: fixing that prose is a
    separate later pass, not this check's job. Read-only by construction."""
    violations = []
    for rel in _BARE_ORDER_FILES:
        path = os.path.join(root, rel)
        if not os.path.isfile(path):
            continue
        lines = read_lines(path)
        in_fence = False
        depth = 0
        for i, line in enumerate(lines, start=1):
            stripped = line.strip()
            if stripped.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            spanless = _ORDER_BT_RE.sub("", line)
            if depth > 0:
                # Inside a parenthetical opened on an earlier line: the whole
                # line is a reference, and nothing in it fires.
                depth += spanless.count("(") - spanless.count(")")
                continue
            if spanless.count("(") > spanless.count(")"):
                # A parenthetical opens here and closes on a later line: cut
                # the scan before the first '(' and remember we are inside it.
                scan = spanless[: spanless.find("(")]
                depth = spanless.count("(") - spanless.count(")")
            else:
                scan = _ORDER_PAREN_RE.sub("", spanless)
            for m in _ORDER_NUM_RE.finditer(scan):
                if _is_subject_position(scan, m.start()):
                    violations.append(
                        Violation(
                            WARN,
                            rel,
                            i,
                            f"'{m.group(0).strip()}' names the work by its order "
                            "number as a subject; give the plain-words description "
                            "first, with any number in parentheses afterwards "
                            "(rules/shared/style.md).",
                            "order-bare-number",
                        )
                    )
                    break  # one flag per line is enough
    return violations


# ---------------------------------------------------------------------------
# Order 26: a --changed gate. The lane gate must report on what the lane
# touched, not the whole repo: four orders went red on 2026-08-30 because an
# em dash in somebody else's file sat in their gate. The changed set comes
# from git in the CURRENT working tree (a worktree is the normal case, never
# assume the main checkout): everything differing from the merge-base with
# the base branch, plus anything uncommitted.
# ---------------------------------------------------------------------------

_BASE_BRANCH = machine_branch()


def changed_files(root: str, base: str = _BASE_BRANCH):
    """The files this working tree changed relative to the base branch:
    committed differences from the merge-base with `base`, plus uncommitted
    work (worktree, index, untracked). Relative POSIX paths, sorted, existing
    files only: a file that no longer exists cannot be linted. None when git
    is unusable, so a caller can refuse to guess rather than pass silently."""
    files = set()
    git_ok = False
    merge_base = _git(root, "merge-base", "HEAD", base)
    if merge_base:
        git_ok = True
        diff = _git(root, "diff", "--name-only", merge_base, "HEAD")
        if diff:
            files.update(diff.split("\n"))
    for args in (
        ("diff", "--name-only"),
        ("diff", "--cached", "--name-only"),
        ("ls-files", "--others", "--exclude-standard"),
    ):
        out = _git(root, *args)
        if out is not None:
            git_ok = True
            files.update(out.split("\n"))
    if not git_ok:
        return None
    return sorted(f for f in files if f and os.path.isfile(os.path.join(root, f)))


def filter_to_changed(violations, changed):
    """Drop every violation whose file is not in the changed set. The lane
    gate checks only what the lane touched; a file the lane did not touch is
    not checked and its pre-existing problems are not reported (order 26)."""
    keep = set(changed)
    return [v for v in violations if v.path in keep]


# ---------------------------------------------------------------------------
# Order 55 (2026-09-04): the byte budget on the always-loaded surface. A
# session reads CLAUDE.md plus every file it pulls in with an `@` import
# line, and that set may not exceed _CEILING_BYTES. The import list is
# resolved by READING the files, never a hardcoded list, or the check goes
# stale the first time an import changes. rules/claude/* and
# rules/opencode/* are read on demand, not always loaded, so they are
# excluded from the count: measuring them would punish the right structure.
# ---------------------------------------------------------------------------

_EXCLUDED_LOADED_DIRS = ("rules/claude/", "rules/opencode/")
_IMPORT_RE = re.compile(r"^\s*@(\S+)")
_MAX_IMPORT_DEPTH = 20


def _is_excluded_loaded(rel: str) -> bool:
    return rel.startswith(_EXCLUDED_LOADED_DIRS)


def _import_targets(path: str):
    """Yield (token, resolved_abs) for each `@path` import line in `path`.
    A token with no `/` is prose ('@imported rules are ...'), not a path,
    so it is skipped: a real import always contains a path separator."""
    base = os.path.dirname(path)
    for line in read_lines(path):
        m = _IMPORT_RE.match(line)
        if not m:
            continue
        token = m.group(1)
        if "/" not in token:
            continue
        yield token, os.path.normpath(os.path.join(base, token))


def _walk_loaded(root: str, rel: str, seen, sizes, broken, depth: int):
    """Measure `rel` (a repo-relative path) and everything it imports,
    recursively. `seen` guards cycles; `broken` collects import tokens that
    resolve to no file; an excluded or already-seen path is not re-walked."""
    if depth > _MAX_IMPORT_DEPTH or rel in seen:
        return
    seen.add(rel)
    abs_path = os.path.join(root, rel)
    if not os.path.isfile(abs_path):
        broken.append(rel)
        return
    try:
        sizes[rel] = os.path.getsize(abs_path)
    except OSError:
        return
    for token, target in _import_targets(abs_path):
        trel = relpath(root, target)
        if _is_excluded_loaded(trel):
            continue
        if not os.path.isfile(target):
            broken.append(token)
            continue
        _walk_loaded(root, trel, seen, sizes, broken, depth + 1)


def measure_always_loaded(root: str):
    """(sizes, broken, present) for the always-loaded set under `root`:
    CLAUDE.md plus every resolved `@` import, sizes keyed by repo-relative
    path. `broken` holds unresolved import tokens; `present` is False when
    there is no CLAUDE.md at the root to measure (a partial worktree), which
    the caller must report rather than pass silently."""
    sizes = {}
    broken = []
    if not os.path.isfile(os.path.join(root, "CLAUDE.md")):
        return sizes, broken, False
    _walk_loaded(root, "CLAUDE.md", set(), sizes, broken, 0)
    return sizes, broken, True


def check_byte_budget(root: str):
    """The hard ceiling (order 55). Over _CEILING_BYTES is an ERROR, the
    same severity as any other lint error, and the message names the total,
    the ceiling, the overage and the largest files so whoever hit it can see
    where to cut. The total is printed even when passing, so the trend is
    visible on every run rather than only at the failure. Missing CLAUDE.md
    is a WARN: the budget cannot be enforced there, and a WARN is the honest
    way to say a partial worktree has no surface to measure."""
    violations = []
    sizes, broken, present = measure_always_loaded(root)
    if not present:
        violations.append(
            Violation(
                WARN,
                "CLAUDE.md",
                1,
                "no CLAUDE.md at the repo root: the always-loaded byte budget "
                "cannot be measured here, so nothing is enforced (a partial "
                "worktree has no CLAUDE.md to load).",
                "budget-no-claude",
            )
        )
        return violations
    for token in broken:
        violations.append(
            Violation(
                ERROR,
                "CLAUDE.md",
                1,
                f"broken @ import: '{token}' resolves to no file; counted as a "
                "broken import, never silently as zero bytes.",
                "budget-broken-import",
            )
        )
    total = sum(sizes.values())
    over = total - _CEILING_BYTES
    ordered = sorted(sizes.items(), key=lambda kv: -kv[1])
    if total > _CEILING_BYTES:
        detail = ", ".join(f"{r} ({n} bytes)" for r, n in ordered)
        violations.append(
            Violation(
                ERROR,
                "CLAUDE.md",
                1,
                f"always-loaded surface is {total} bytes, {over} over the "
                f"{_CEILING_BYTES} ceiling: cut {over} bytes or raise the "
                f"ceiling deliberately (order 54 does the cutting). Per file, "
                f"largest first: {detail}",
                "budget-over-ceiling",
            )
        )
    print(
        f"byte-budget: always-loaded = {total} bytes "
        f"(ceiling {_CEILING_BYTES})"
        + (f", OVER by {over}" if total > _CEILING_BYTES else ""),
        file=sys.stderr,
    )
    return violations


def check_user_rules_autoload(root: str, claude_dir=None):
    """THE BUDGET ABOVE ASSUMES ONLY THE IMPORTS LOAD (2026-10-09). Claude Code
    also loads every .md under ~/.claude/rules, which was a link to the whole
    rules/ folder, so ~150KB the budget never counted loaded every session.
    Checked on any machine that has ~/.claude/rules; link targets are not
    compared, since a lane worktree is not the checkout the links point into."""
    Path = pathlib.Path
    target = Path(claude_dir or Path.home() / ".claude") / "rules"
    if not (target.exists() or target.is_symlink()):
        return []
    # The folder is filled for the CLAUDE.md the machine loads. When that is
    # another repo's (ai-kit beside a private layer), its own lint checks it.
    loaded = target.parent / "CLAUDE.md"
    if loaded.exists() and os.path.realpath(loaded) != os.path.realpath(
        os.path.join(root, "CLAUDE.md")
    ):
        return []
    tool = os.path.join(root, "tools", "claude-rules-link.py")
    if not os.path.isfile(tool):
        return []
    try:
        spec = importlib.util.spec_from_file_location("claude_rules_link", tool)
        mod = importlib.util.module_from_spec(spec)  # type: ignore
        spec.loader.exec_module(mod)  # type: ignore
        want = mod.wanted(Path(root))
        found = (
            []
            if want is None
            else mod.problems(Path(root), target, want, check_targets=False)
        )
    except Exception as exc:
        return [
            Violation(
                ERROR,
                "CLAUDE.md",
                1,
                f"could not check {target}: {type(exc).__name__}: {exc}",
                "budget-user-rules",
            )
        ]
    return [
        Violation(
            ERROR,
            "CLAUDE.md",
            1,
            f"{p}. Auto-loaded every session, outside the byte budget. "
            f"Fix: python tools/claude-rules-link.py --apply",
            "budget-user-rules",
        )
        for p in found
    ]


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def run_all(root: str):
    violations = []
    violations += check_settings_permissions(root)
    violations += check_report_checkboxes(root)
    violations += check_job_cards(root)
    violations += check_command_forms(root)
    violations += check_dashes(root)
    violations += check_conflict_markers(root)
    violations += check_read_receipts(root)
    violations += check_launcher_auto_flag(root)
    violations += check_launcher_retired_model(root)
    violations += check_workflow_retired_model(root)
    violations += check_bare_order_number(root)
    violations += check_byte_budget(root)
    violations += check_user_rules_autoload(root)
    violations += check_rotten_pointers(root)
    violations += check_tool_index(root)
    violations += check_portability(root)
    violations += check_split_orphan_calls(root)
    violations += check_missing_stdlib_import(root)
    violations.sort(key=lambda v: (v.path, v.line, v.check))
    return violations


def _all_bound_names(tree):
    """Every name bound ANYWHERE in the module. Over-approximated on purpose.

    Scope is deliberately FLATTENED: a name bound in any function counts as
    bound everywhere. That under-reports (a genuine undefined name in one
    function is missed if another function happens to bind it), and that is the
    safe direction for a lint. Over-reporting would turn the lint red on
    correct code and block every close-turn, which is the failure
    `check_portability` above describes avoiding.
    """
    bound = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                bound.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                bound.add(a.asname or a.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            bound.add(node.name)
            args = node.args
            for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
                bound.add(a.arg)
            if args.vararg:
                bound.add(args.vararg.arg)
            if args.kwarg:
                bound.add(args.kwarg.arg)
        elif isinstance(node, ast.ClassDef):
            bound.add(node.name)
        elif isinstance(node, ast.Lambda):
            # Every kind of parameter, like a def: `lambda *h: ...` binds `h`,
            # and missing it reported a correct self-test as a NameError
            # (tools/n8n-drift.py, 2026-10-04).
            args = node.args
            for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
                bound.add(a.arg)
            if args.vararg:
                bound.add(args.vararg.arg)
            if args.kwarg:
                bound.add(args.kwarg.arg)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            # Covers assignment, `for` targets, `with ... as`, comprehension
            # targets and the walrus, all of which are Name/Store.
            bound.add(node.id)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
    return bound


def check_split_orphan_calls(root: str):
    """A function moved into a sibling module, and a call site was left bare.

    THE HAZARD THIS EXISTS FOR, and it is the third instance of the class.
    Splitting an oversized tool moves functions into a new module and imports
    it back under the original names. When ONE call site keeps calling the moved
    function UNQUALIFIED, Python raises `NameError` only when that line actually
    executes, so nothing catches it: `tools/self-test-all.py` read PASS=123
    REFUSED=1 with FIVE such calls live in the windowed-launch path.

    MEASURED 2026-09-17, and it had been broken since the split on 2026-09-16:
    `tools/lanewindow.py` called `quadrant`, `place_window` (twice), `layout`
    and `grid_for` bare after all four moved to `tools/windowgrid.py`. Every
    windowed driver launch died on the first of them, which means NO DRIVER
    COULD LAUNCH AT ALL for a day, and it was invisible because the executor
    was reserved so nothing tried. The first real launch attempt found it.

    THE SPLIT LEFT THREE DIFFERENT SHAPES BEHIND, and fixing them one launch
    at a time cost three launches. The narrow first version of this check found
    only the first shape:

      1. `quadrant`, `place_window` x2, `layout`, `grid_for`, bare, all moved
         to `windowgrid.py`, which the file DOES import as a module.
      2. `shutil`, `shlex`, `signal` never imported at all, which
         `check_missing_stdlib_import` below owns.
      3. `resolve_shell_pid`, bare, defined in `lanelib_liveness.py`, which
         the file does NOT import at all, so shape 1's logic could not see it.

    NOW GENERAL, but biased to UNDER-report: a call is flagged only when its
    name is bound NOWHERE in the file (`_all_bound_names` flattens scope on
    purpose) and is not a builtin. Where a sibling tool defines the name, the
    message says which, because that is the actual fix. A false negative here
    is acceptable; a false ERROR blocks every close-turn, which is the mistake
    `check_portability` above describes avoiding.
    """
    violations = []
    tools_dir = os.path.join(root, "tools")
    if not os.path.isdir(tools_dir):
        return violations
    trees, defined_in = {}, {}
    for name in sorted(os.listdir(tools_dir)):
        if not name.endswith(".py"):
            continue
        try:
            with open(
                os.path.join(tools_dir, name), encoding="utf-8", errors="replace"
            ) as fh:
                tree = ast.parse(fh.read(), filename=name)
        except (OSError, SyntaxError):
            continue
        trees[name] = tree
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defined_in.setdefault(node.name, set()).add(name[:-3])
    # The module dunders Python binds implicitly. They are NOT in
    # `dir(builtins)`, so without this every tool in the repo reported
    # `__file__` as undefined: 100+ false ERRORs, which would have blocked
    # every close-turn. Caught by running the check before shipping it.
    implicit = {
        "__file__",
        "__name__",
        "__doc__",
        "__spec__",
        "__package__",
        "__loader__",
        "__builtins__",
        "__debug__",
        "__path__",
        "__annotations__",
        "__class__",
        "__dict__",
        "__module__",
        "__qualname__",
    }
    builtin_names = set(dir(builtins)) | implicit
    for name, tree in trees.items():
        bound = _all_bound_names(tree) | builtin_names
        # EVERY NAME LOAD, not just call targets. The first version of this
        # checked `ast.Call` funcs only, so it found the four bare FUNCTION
        # calls the split left and missed `SWP_NOZORDER` / `SWP_NOACTIVATE`,
        # two bare CONSTANTS that moved to windowgrid.py with the tiling. The
        # reflow therefore still died on a NameError at its SetWindowPos call,
        # which is exactly the "driver windows are in the wrong place"
        # complaint the owner had been reporting: the reflow never ran at all.
        seen = {}
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Name)
                and isinstance(node.ctx, ast.Load)
                and node.id not in bound
            ):
                seen.setdefault(node.id, getattr(node, "lineno", 1))
        for called, line in sorted(seen.items()):
            homes = sorted(defined_in.get(called, set()) - {name[:-3]})
            if homes:
                where = (
                    f" It is defined in `tools/{homes[0]}.py`"
                    + (f" (and {len(homes) - 1} other)" if len(homes) > 1 else "")
                    + ", so import it or qualify it."
                )
            else:
                where = (
                    " Nothing in tools/ defines it, so the name is "
                    "simply wrong or its import was dropped."
                )
            violations.append(
                Violation(
                    ERROR,
                    f"tools/{name}",
                    line,
                    f"uses `{called}`, which is not defined, imported or "
                    f"qualified anywhere in this file. That is a NameError the "
                    f"moment the line runs, and no self-test catches it if the "
                    f"line needs a real desktop, another platform or a live lane "
                    f"to reach.{where}",
                    "split-orphan",
                )
            )
    return violations


# The stdlib modules a tool here actually reaches for. Enumerated, not guessed:
# an unknown name is skipped rather than reported, because a local variable
# called `json` is legal and a false ERROR blocks every close-turn.
STDLIB_USED = frozenset(
    {
        "argparse",
        "ast",
        "base64",
        "collections",
        "csv",
        "ctypes",
        "datetime",
        "difflib",
        "functools",
        "getpass",
        "glob",
        "hashlib",
        "hmac",
        "html",
        "http",
        "importlib",
        "io",
        "itertools",
        "json",
        "math",
        "os",
        "pathlib",
        "platform",
        "plistlib",
        "random",
        "re",
        "shlex",
        "shutil",
        "signal",
        "socket",
        "sqlite3",
        "string",
        "struct",
        "subprocess",
        "sys",
        "tempfile",
        "textwrap",
        "threading",
        "time",
        "tomllib",
        "traceback",
        "types",
        "unicodedata",
        "urllib",
        "uuid",
        "warnings",
        "zipfile",
        "zoneinfo",
    }
)


def check_missing_stdlib_import(root: str):
    """A tool uses `shutil.which(...)` and never imports shutil.

    THE SECOND HALF OF THE SPLIT HAZARD, and it cost a launch each to find
    one at a time. `check_split_orphan_calls` above catches a moved SIBLING
    function left unqualified; this catches a moved stdlib DEPENDENCY left
    behind entirely. Same root cause, different shape, and the narrow check
    could not see it.

    MEASURED 2026-09-17 on `tools/lanewindow.py`: the 2026-09-16 split left
    THREE missing, `shutil` on the Windows launch path, `shlex` on the
    macOS/Linux path and `signal` in `kill_process_group`. Only the first was
    reachable on this machine, so the other two would have surfaced days later
    looking like unrelated bugs. One grep found all three; two wasted driver
    launches found one.

    An import ANYWHERE in the file counts, including inside a function or a
    try/except: `ctypes` is imported locally in two Win32 functions on purpose
    and must not be reported. Only names in STDLIB_USED are considered, so an
    unrecognised attribute access is never guessed about.
    """
    violations = []
    tools_dir = os.path.join(root, "tools")
    if not os.path.isdir(tools_dir):
        return violations
    for name in sorted(os.listdir(tools_dir)):
        if not name.endswith(".py"):
            continue
        try:
            with open(
                os.path.join(tools_dir, name), encoding="utf-8", errors="replace"
            ) as fh:
                tree = ast.parse(fh.read(), filename=name)
        except (OSError, SyntaxError):
            continue
        bound = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    bound.add((a.asname or a.name).split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                for a in node.names:
                    bound.add(a.asname or a.name)
            # A name assigned anywhere is a local shadow, not a missing import.
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                for t in targets:
                    for sub in ast.walk(t):
                        if isinstance(sub, ast.Name):
                            bound.add(sub.id)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for a in node.args.args + node.args.kwonlyargs:
                    bound.add(a.arg)
        seen = {}
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in STDLIB_USED
                and node.value.id not in bound
            ):
                seen.setdefault(node.value.id, getattr(node, "lineno", 1))
        for mod, line in sorted(seen.items()):
            violations.append(
                Violation(
                    ERROR,
                    f"tools/{name}",
                    line,
                    f"uses `{mod}.` but never imports {mod}, anywhere in the file. "
                    f"That is a NameError the moment this line runs, and no "
                    f"self-test catches it if the line needs a real desktop, "
                    f"another platform, or a live lane to reach. Add `import "
                    f"{mod}`.",
                    "missing-import",
                )
            )
    return violations


def check_tool_index(root: str):
    """Does `tools/README.md` still list every tool?

    The owner, 2026-09-16: "make sure to add the tool index for faster matching too."
    An index of 123 tools is wrong within a week if a person maintains it, so
    it is generated from each tool's own docstring and this check is what keeps
    it honest: a new tool that skips the index turns the lint RED rather than
    going quietly unlisted. Regenerate with
    `python tools/toolbox.py --write`.
    """
    violations = []
    box = os.path.join(root, "tools", "toolbox.py")
    if not os.path.isfile(box):
        return violations
    try:
        spec = importlib.util.spec_from_file_location("toolbox", box)
        if spec is None or spec.loader is None:
            return violations
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # type: ignore
        want = module.render(module.survey(pathlib.Path(root) / "tools"))
    except Exception:
        print("lint: could NOT build the tool index, so it is UNCHECKED")
        return violations
    # READ IT THE WAY THE TOOL DOES. The first version compared via
    # `read_lines`, which normalises differently, so the lint called the index
    # stale while `toolbox.py --check` called it current: two implementations
    # of one comparison, disagreeing, which is the fault this repo keeps
    # relearning (`rules/shared/memory-integrity.md`, one tool must never
    # reimplement another's answer).
    readme = pathlib.Path(root) / "tools" / "README.md"
    have = readme.read_text(encoding="utf-8") if readme.is_file() else ""
    if have != want:
        violations.append(
            Violation(
                ERROR,
                "tools/README.md",
                0,
                "the tool index no longer matches tools/. Regenerate it with "
                "`python tools/toolbox.py --write`; it is generated, never "
                "hand-edited",
                "tool-index",
            )
        )
    return violations


def check_rotten_pointers(root: str):
    """Broken FILE pointers: a markdown link to a missing file, or a `[[slug]]`
    whose target git shows was deleted.

    WHY THIS IS IN THE LINT. The owner, 2026-09-16: the repo should hold mostly
    pointers to the real stores, and "this makes the linking mechanism the main
    focus here". A repo of pointers is only better than a repo of copies if a
    rotten pointer is LOUD; otherwise it is strictly worse, because a dead
    reference reads exactly like a live one. `tools/lint.py` runs on every
    close-turn, so this is where a link check cannot quietly stop being run.

    **THE STORE HALF IS DELIBERATELY NOT HERE.** `store:` pointers need the
    tailnet, and the lint sits on the commit path: a flaky link must never
    block a commit. Run `python tools/ptr.py --check` for both halves, which
    exits 3 when it could not ask rather than rendering a verdict.

    A DANGLING `[[slug]]` WITH NO GIT HISTORY IS NOT REPORTED, on purpose: the
    owner's memory instructions say an unwritten `[[name]]` "marks something worth
    writing later, not an error". `ptr.py` draws that line, not this.
    """
    violations = []
    ptr_path = os.path.join(root, "tools", "ptr.py")
    if not os.path.isfile(ptr_path):
        return violations
    try:
        spec = importlib.util.spec_from_file_location("ptr", ptr_path)
        if spec is None or spec.loader is None:
            return violations
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # type: ignore
        broken, _todo = module.check_files(pathlib.Path(root))
    except Exception:
        # A check that cannot run is UNCHECKED, not clean, and it says so
        # rather than passing silently or failing the whole lint.
        print("lint: could NOT run the pointer check, so links are UNCHECKED")
        return violations
    for line in broken:
        where, _, message = line.partition("  ")
        rel, _, lineno = where.partition(":")
        violations.append(
            Violation(
                ERROR,
                rel,
                int(lineno) if lineno.isdigit() else 0,
                message.strip() + ". A pointer nobody can follow is worse than the "
                "copy it replaced (rules/shared/memory-integrity.md rule 3)",
                "rotten-pointer",
            )
        )
    return violations


def check_portability(root: str):
    """Do the tools still assume they run on the PC? Runs portability-check.py.

    WIRED IN 2026-09-16, AND THAT IS THE POINT OF THIS CHECK. `portability-check.py`
    was written for order 25, shipped with its own red-proven self-test, and
    then NOTHING EVER RAN IT: no hook, no lint, no gate. It sat at 14 findings
    for two weeks, meaning fourteen tools could not run on the Mac and no
    instrument in this repo said so. A gate nobody runs is indistinguishable
    from a gate that does not exist, which is the suite-nobody-runs fault in
    `tools/self-test-all.py`'s own docstring, one level up.

    So the fix was two halves and the order mattered: clear the 14 first (five
    real, resolved through machinelib; nine added to that tool's named
    exemption lists with a reason each), THEN wire it here. Wiring first would
    only have turned the lint red and blocked every close-turn.

    CALLED AS A FUNCTION, not scraped as a subprocess: `findings()` returns a
    list, so there is no prose to parse and a miss cannot read as clean
    (`rules/shared/memory-integrity.md`, one tool must never scrape another's
    prose). A module that cannot be loaded is REPORTED, never skipped quietly,
    because "the checker is broken" and "the code is clean" must not print the
    same way.
    """
    violations = []
    path = os.path.join(root, "tools", "portability-check.py")
    if not os.path.isfile(path):
        return [
            Violation(
                ERROR,
                "tools/portability-check.py",
                1,
                "the portability check is missing, so nothing is "
                "stopping the tools assuming they run on the PC",
                "portability",
            )
        ]
    try:
        spec = importlib.util.spec_from_file_location("portability_check", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # type: ignore
        found = module.findings(os.path.join(root, "tools"))
    except Exception as exc:  # noqa: BLE001
        return [
            Violation(
                ERROR,
                "tools/portability-check.py",
                1,
                f"the portability check could not run ({exc}); that "
                f"is a broken instrument, not a clean repo",
                "portability",
            )
        ]
    for line in found:
        name = str(line).split(":", 1)[0].strip()
        violations.append(
            Violation(
                ERROR,
                f"tools/{name}",
                1,
                f"{line}. Resolve it through machinelib, or add the file to the "
                f"matching exemption list in tools/portability-check.py with the "
                f"reason it is legitimate.",
                "portability",
            )
        )
    return violations


def self_test():
    """Order 71's proof: the two launcher checks, run against fixtures built
    in a temp tree, plus one READ-ONLY pass over the real repo to prove the
    hand-fixed launchers stay silent. Never writes to the real repo, queue or
    data: the temp directory owns every fixture."""
    failures = []
    assertions = 0

    def check(name, cond):
        nonlocal assertions
        assertions += 1
        if not cond:
            failures.append(name)

    # A lambda binds its *args and **kwargs too (2026-10-04: `lambda *h:` was
    # reported as an undefined name). Red-proven by restoring the old branch.
    check(
        "a lambda's *args and **kwargs are bound names",
        {"h", "k", "p"}
        <= _all_bound_names(ast.parse("f = lambda p, *h, **k: (p, h, k)")),
    )

    with tempfile.TemporaryDirectory(prefix="lint-selftest-") as td:
        fixtures = {
            # Bare names, no provider prefix: must not fire.
            "tools/bare_names.py": 'RETIRED_MODELS = ("kimi-k3", "glm-5.3", "kimi-k2.7-code")\n',
            # A workflow naming a retired model MUST fire; its -free sibling
            # and a live model must not (2026-10-06, the morning digest).
            "automation/workflows/retired_wf.json": '{"jsonBody": "={{ JSON.stringify({ model: \'kimi-k3\' }) }}"}\n',
            "automation/workflows/live_wf.json": '{"model": "gpt-5-nano", "alt": "kimi-k3-free"}\n',
            # --auto, MUST fire
            "tools/auto_fire.py": 'cmd = [OPENCODE, "run", "-m", model, "%s"]\n'
            % _AUTO_STR,
            "automation/auto_fire.ps1": '$opencodeArgs += "%s"\n' % _AUTO_STR,
            # --auto, MUST NOT fire: the exact real explanatory comments
            "tools/auto_comment_py.py": "# --agent bench, never --auto: the bench agent's wide-open "
            "bash is\n"
            "# declared and reviewable in opencode.jsonc, --auto is not.\n"
            'cmd_used = [OPENCODE, "run", "-m", f"{args.provider}/{model}",\n'
            '            "--agent", "bench", "--dir", str(model_root),\n'
            '            "--title", f"BENCH {model}", task_prompt]\n',
            "automation/auto_comment_ps1.ps1": "# REMOVED 2026-08-23: a -Unsafe switch that appended --auto. "
            "That flag is\n"
            "# permanently forbidden (rules/opencode/permission-block.md) "
            "and no opt-in\n"
            "# makes it allowed. Wider permission comes from -Agent, never "
            "from the flag.\n",
            # --auto, MUST NOT fire: outside tools/ and automation/, so scope
            # alone excludes it
            "rules/out_of_scope.py": 'cmd = [OPENCODE, "run", "%s"]\n' % _AUTO_STR,
            # retired model, MUST fire
            "tools/retired_fire.py": 'ap.add_argument("--model", default="%s")\n'
            % _provider_model("kimi-k3"),
            "automation/retired_fire.ps1": '[string]$Model = "%s"\n'
            % _provider_model("kimi-k2.7-code"),
            # retired model, MUST NOT fire
            "tools/retired_live.py": 'ap.add_argument("--model", '
            'default="opencode/gpt-5-nano")\n',
            "tools/retired_comment.py": "# kimi-k3 is RETIRED (2026-08-23)\n",
            # ORDER 76, check_bare_order_number: two WARN lines must fire,
            # the parenthetical and the backticked-path line must not, and the
            # fenced block must be skipped whole.
            "queue/inbox.md": "Order 72 handles the repo descriptions.\n"
            "Orders 68-71: see queue/current.md.\n"
            "the public repo descriptions and README rewrites (order 72).\n"
            "Order written, not launched: "
            "`queue/orders/73-gmail-summarizer.md`.\n"
            "```\n"
            "Order 72 handles the repo descriptions.\n"
            "Orders 68-71: see queue/current.md.\n"
            "```\n",
            "queue/current.md": "nothing here yet.\n",
            "queue/global.md": "nothing here yet.\n",
        }
        for rel, text in fixtures.items():
            path = os.path.join(td, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)

        auto_by = {}
        for v in check_launcher_auto_flag(td):
            auto_by.setdefault(v.path, []).append(v)
        retired_by = {}
        for v in check_launcher_retired_model(td):
            retired_by.setdefault(v.path, []).append(v)

        def fires(bucket, rel):
            return any(v.severity == ERROR for v in bucket.get(rel, []))

        # MUST fire
        check(
            "--auto fires on a python argv list item",
            fires(auto_by, "tools/auto_fire.py"),
        )
        check(
            "--auto fires on a ps1 += assignment",
            fires(auto_by, "automation/auto_fire.ps1"),
        )
        check(
            "retired model fires on a python argparse default",
            fires(retired_by, "tools/retired_fire.py"),
        )
        check(
            "retired model fires on a ps1 [string] default",
            fires(retired_by, "automation/retired_fire.ps1"),
        )
        wf_by = {v.path for v in check_workflow_retired_model(td)}
        check(
            "a workflow naming a retired model fires",
            "automation/workflows/retired_wf.json" in wf_by,
        )
        check(
            "a workflow on a live model, or the -free sibling id, does not",
            "automation/workflows/live_wf.json" not in wf_by,
        )

        # MUST NOT fire (either check)
        for rel in (
            "tools/auto_comment_py.py",
            "automation/auto_comment_ps1.ps1",
            "rules/out_of_scope.py",
            "tools/retired_live.py",
            "tools/retired_comment.py",
            "tools/bare_names.py",
        ):
            check(
                "no violation on " + rel, rel not in auto_by and rel not in retired_by
            )

        # ORDER 76: bare order number as a prose subject is a WARN. Exactly
        # lines 1 and 2 of the fixture fire; the parenthetical, the backticked
        # path, and the whole fenced block do not.
        bare_by = {}
        for v in check_bare_order_number(td):
            bare_by.setdefault(v.path, []).append(v)
        inbox_bare = {v.line for v in bare_by.get("queue/inbox.md", [])}
        check("bare-order: exactly the two subject lines fire", inbox_bare == {1, 2})
        check(
            "bare-order: fenced lines never fire",
            not any(n in inbox_bare for n in (6, 7)),
        )
        check(
            "bare-order: current.md and global.md are clean",
            not bare_by.get("queue/current.md") and not bare_by.get("queue/global.md"),
        )

        # ORDER 26: --changed. The changed set comes from REAL git in a
        # throwaway repo, so the assertion is against git's actual output,
        # not a mock. A base commit on windows, then a lane branch that
        # commits one file, edits another uncommitted, and leaves a third
        # untracked: exactly those three belong in the set, and a file only
        # ever on the base branch does not.
        def gitrun(root, *cmd):
            r = subprocess.run(
                ("git", "-C", root) + cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            return r.returncode == 0

        git_root = os.path.join(td, "gitrepo")
        os.makedirs(git_root)
        if not (
            gitrun(git_root, "init", "-b", "windows")
            and gitrun(git_root, "config", "user.email", "selftest@example.com")
            and gitrun(git_root, "config", "user.name", "self-test")
        ):
            check("changed: git init and config worked in the temp repo", False)
        else:
            for name in ("base.txt", "only_on_windows.txt"):
                with open(os.path.join(git_root, name), "w", encoding="utf-8") as fh:
                    fh.write("base content\n")
            gitrun(git_root, "add", ".")
            gitrun(git_root, "commit", "-m", "base")
            gitrun(git_root, "checkout", "-b", "lane")
            with open(os.path.join(git_root, "lane.txt"), "w", encoding="utf-8") as fh:
                fh.write("lane\n")
            with open(os.path.join(git_root, "base.txt"), "a", encoding="utf-8") as fh:
                fh.write("edited by the lane\n")
            with open(
                os.path.join(git_root, "untracked.txt"), "w", encoding="utf-8"
            ) as fh:
                fh.write("new\n")
            gitrun(git_root, "add", "lane.txt")
            gitrun(git_root, "commit", "-m", "lane file")
            changed = changed_files(git_root, "windows")
            check(
                "changed: set holds the lane commit, the uncommitted edit "
                "and the untracked file",
                changed == ["base.txt", "lane.txt", "untracked.txt"],
            )
            check(
                "changed: a file only ever on the base branch is excluded",
                "only_on_windows.txt" not in changed,
            )

        # --changed with an empty set: a clean tree sitting exactly at the
        # base reports no changes, which is what makes the distinct empty-set
        # message possible instead of a silent pass.
        empty_root = os.path.join(td, "emptyrepo")
        os.makedirs(empty_root)
        if not (
            gitrun(empty_root, "init", "-b", "windows")
            and gitrun(empty_root, "config", "user.email", "selftest@example.com")
            and gitrun(empty_root, "config", "user.name", "self-test")
        ):
            check("changed: git init and config worked for the empty-set repo", False)
        else:
            with open(
                os.path.join(empty_root, "empty.txt"), "w", encoding="utf-8"
            ) as fh:
                fh.write("nothing\n")
            gitrun(empty_root, "add", "empty.txt")
            gitrun(empty_root, "commit", "-m", "base")
            gitrun(empty_root, "checkout", "-b", "lane")
            check(
                "changed: a clean tree at the base reports an empty set",
                changed_files(empty_root, "windows") == [],
            )

        # The scoping rule itself, on the real filter main() uses: a violation
        # on a file the lane did not change is dropped, one on a changed file
        # survives.
        scoped = filter_to_changed(
            [
                Violation(ERROR, "docs/untouched.md", 1, "m", "dash-forbidden"),
                Violation(ERROR, "tools/lint.py", 3, "m", "dash-forbidden"),
            ],
            ["tools/lint.py"],
        )
        check(
            "changed: violations outside the changed set are dropped",
            [v.path for v in scoped] == ["tools/lint.py"],
        )

        # Dashes: verbatim copies inside a generated order are exempt, prose is not.
        dash = chr(0x2014)
        gen = [
            "# Order",
            "<!-- verified-sha256 a.yaml abc -->",
            "```yaml",
            f"# a.yaml {dash} copied",
            "```",
            f"prose {dash} here",
        ]
        check(
            "dashes: a dash in a generated order's fenced copy is exempt, "
            "its prose is not",
            dash_lines("queue/orders/1-x.md", gen) == [6],
        )
        check(
            "dashes: a hand-cut order (no verified hashes) is checked inside fences too",
            dash_lines("queue/orders/1-x.md", gen[:1] + gen[2:]) == [3, 5],
        )
        check(
            "dashes: a fence outside queue/orders/ exempts nothing",
            dash_lines("docs/x.md", gen) == [4, 6],
        )

        # ORDER 55 (byte budget): each scenario is its own temp subdir so
        # its CLAUDE.md can differ. Assertions are against the measured
        # totals, never the real repo.
        def mk(rel, text, root=td):
            path = os.path.join(root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            # newline="" disables Windows CRLF translation, so the on-disk
            # byte count equals len(text): the byte-budget assertions must
            # be exact on every platform.
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)

        # PASS: a set under the ceiling produces no error and still reports
        # the total.
        pass_root = os.path.join(td, "budget-pass")
        mk(
            "CLAUDE.md",
            "@rules/shared/small-a.md\n@rules/shared/small-b.md\n",
            pass_root,
        )
        mk("rules/shared/small-a.md", "a" * 100, pass_root)
        mk("rules/shared/small-b.md", "b" * 200, pass_root)
        pass_claude = "@rules/shared/small-a.md\n@rules/shared/small-b.md\n"
        pass_total = len(pass_claude) + 100 + 200
        pass_v = check_byte_budget(pass_root)
        check(
            "budget: a set under the ceiling passes with no error",
            not any(v.severity == ERROR for v in pass_v),
        )
        pass_sizes, pass_broken, pass_present = measure_always_loaded(pass_root)
        check(
            "budget: the total is CLAUDE.md plus every resolved import",
            sum(pass_sizes.values()) == pass_total and pass_present and not pass_broken,
        )

        # FAIL: a set over the ceiling errors, and the message names the
        # total, the ceiling, the overage and the largest files.
        fail_root = os.path.join(td, "budget-fail")
        fail_claude = "@rules/shared/big.md\n"
        mk("CLAUDE.md", fail_claude, fail_root)
        mk("rules/shared/big.md", "x" * (_CEILING_BYTES + 1000), fail_root)
        fail_total = len(fail_claude) + _CEILING_BYTES + 1000
        fail_over = fail_total - _CEILING_BYTES
        fail_v = check_byte_budget(fail_root)
        over_msgs = [
            v.message
            for v in fail_v
            if v.severity == ERROR and v.check == "budget-over-ceiling"
        ]
        check(
            "budget: over the ceiling is an ERROR with the total, ceiling, "
            "overage and largest files named",
            bool(over_msgs)
            and str(fail_total) in over_msgs[0]
            and str(_CEILING_BYTES) in over_msgs[0]
            and str(fail_over) in over_msgs[0]
            and "rules/shared/big.md" in over_msgs[0],
        )

        # The import list is resolved by READING the `@` lines, so adding an
        # import to the fixture changes the measured total. A hardcoded list
        # is the failure mode that makes the whole check decorative.
        add_root = os.path.join(td, "budget-add")
        mk("CLAUDE.md", "@rules/shared/base.md\n", add_root)
        mk("rules/shared/base.md", "z" * 50, add_root)
        before, _b1, _p1 = measure_always_loaded(add_root)
        add_claude = "@rules/shared/base.md\n@rules/shared/extra.md\n"
        mk("CLAUDE.md", add_claude, add_root)
        mk("rules/shared/extra.md", "y" * 60, add_root)
        after, _b2, _p2 = measure_always_loaded(add_root)
        check(
            "budget: adding an @ import line raises the measured total by that file",
            sum(after.values())
            == sum(before.values()) + 60 + len("@rules/shared/extra.md\n"),
        )

        # A broken import is reported, never silently counted as zero bytes.
        broken_root = os.path.join(td, "budget-broken")
        mk("CLAUDE.md", "@rules/shared/gone.md\n", broken_root)
        broken_v = check_byte_budget(broken_root)
        check(
            "budget: an @ line at a missing file is a broken import, "
            "never a silent zero",
            any(
                v.severity == ERROR and v.check == "budget-broken-import"
                for v in broken_v
            ),
        )

        # The count excludes the read-on-demand rule directories.
        excl_root = os.path.join(td, "budget-excl")
        excl_claude = (
            "@rules/shared/a.md\n@rules/claude/huge.md\n@rules/opencode/huge.md\n"
        )
        mk("CLAUDE.md", excl_claude, excl_root)
        mk("rules/shared/a.md", "a" * 10, excl_root)
        mk("rules/claude/huge.md", "c" * 999999, excl_root)
        mk("rules/opencode/huge.md", "d" * 999999, excl_root)
        excl_sizes, _eb, _ep = measure_always_loaded(excl_root)
        check(
            "budget: rules/claude/* and rules/opencode/* are excluded",
            "rules/claude/huge.md" not in excl_sizes
            and "rules/opencode/huge.md" not in excl_sizes
            and sum(excl_sizes.values()) == len(excl_claude) + 10,
        )

        # REAL REPO, READ-ONLY. The bare-order-number WARN must NOT be
        # asserted empty (existing live prose like "Orders 68-71" is
        # expected and out of scope to fix).
        real = repo_root()

        real_bare = check_bare_order_number(real)
        for v in real_bare:
            print(
                f"self-test: real repo WARN {v.path}:{v.line} {v.message}",
                file=sys.stderr,
            )
        print(
            f"self-test: real repo: {len(real_bare)} bare-order-number WARN line(s) in live "
            "queue prose (expected, not blocking)",
            file=sys.stderr,
        )

        # ORDER 55: the real-repo budget is evidence, not an assertion. In
        # the main checkout CLAUDE.md exists and the total is measured and
        # printed; a lane worktree without CLAUDE.md reports the WARN. The
        # acceptance evidence is the printed total against the ceiling.
        # The user-rules guard: a whole-folder link is an error, the imports
        # alone are not. Red-proven 2026-10-09 against the PC's real old link.
        ur_root = os.path.join(td, "user-rules")
        mk("CLAUDE.md", "@rules/shared/small-a.md\n", ur_root)
        mk("rules/shared/small-a.md", "a", ur_root)
        mk("rules/claude/jobs.md", "j", ur_root)
        mk(
            "tools/claude-rules-link.py",
            open(
                os.path.join(real, "tools", "claude-rules-link.py"), encoding="utf-8"
            ).read(),
            ur_root,
        )
        ur_home = os.path.join(td, "user-rules-home")
        os.makedirs(ur_home)
        os.symlink(
            os.path.join(ur_root, "rules"),
            os.path.join(ur_home, "rules"),
            target_is_directory=True,
        )
        check(
            "user rules: a link to the whole rules folder is an error",
            any(
                v.check == "budget-user-rules"
                for v in check_user_rules_autoload(ur_root, ur_home)
            ),
        )
        # A directory link is removed with rmdir on Windows, unlink elsewhere
        # (macOS raised NotADirectoryError here, 2026-12-23).
        ur_link = os.path.join(ur_home, "rules")
        os.rmdir(ur_link) if os.name == "nt" else os.unlink(ur_link)
        os.makedirs(os.path.join(ur_home, "rules", "shared"))
        os.symlink(
            os.path.join(ur_root, "rules", "shared", "small-a.md"),
            os.path.join(ur_home, "rules", "shared", "small-a.md"),
        )
        check(
            "user rules: only the imported files, as links, is clean",
            check_user_rules_autoload(ur_root, ur_home) == [],
        )
        # A stray rule is an error while this repo's CLAUDE.md is the one
        # loaded, and none of its business when another repo's is.
        mk("rules/shared/stray.md", "s", ur_home)
        os.symlink(
            os.path.join(ur_root, "CLAUDE.md"), os.path.join(ur_home, "CLAUDE.md")
        )
        check(
            "user rules: a stray rule is an error when this CLAUDE.md is loaded",
            any(
                v.check == "budget-user-rules"
                for v in check_user_rules_autoload(ur_root, ur_home)
            ),
        )
        os.unlink(os.path.join(ur_home, "CLAUDE.md"))
        mk("CLAUDE.md", "# another repo's layer\n", ur_home)
        check(
            "user rules: skipped when the machine loads another repo's CLAUDE.md",
            check_user_rules_autoload(ur_root, ur_home) == [],
        )

        real_budget = check_byte_budget(real)
        for v in real_budget:
            print(
                f"self-test: real repo byte-budget {v.severity} {v.check}: {v.message}",
                file=sys.stderr,
            )

    # Removed 2026-09-19: a second, lower floor at 39 sat here, left behind by
    # the two-step order that introduced the real floor below. Its comment
    # still said it "will force a red gate until an additional assertion is
    # incorporated (Step 2)", which had already happened, and 39 can never fire
    # while the real floor demands 40. Dead scaffolding that reads as a live
    # guard is worse than no guard: the next reader has to work out which of
    # two floors is the real one.

    # THE FLOOR IS THE GATE, and it is the only thing that catches an order
    # whose ASSERTIONS were quietly dropped. Measured 2026-09-17: an order
    # added a check, skipped the four assertions it was asked for, and this
    # self-test read "all 38 checks passed" both before and after, so the
    # gate could not tell. A floor makes the COUNT itself go red. It runs
    # BEFORE the failure report: until 2026-12-24 it ran after the early
    # return, so it could never fail, and five checks' worth of assertions
    # went missing against a floor of 42 with the self-test still green.
    #
    # RAISE THIS NUMBER whenever assertions are added. It counts itself, so the
    # floor equals the real total: 32 today.
    check(
        "the self-test runs at least 32 checks, so assertions an order asked "
        "for cannot be dropped without this going red",
        assertions + 1 >= 32,
    )
    if failures:
        for name in failures:
            print("FAIL: " + name, file=sys.stderr)
        print("self-test: %d failure(s)" % len(failures), file=sys.stderr)
        return 1

    print("self-test: all %d checks passed" % assertions)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--quiet", action="store_true", help="print only a one-line summary"
    )
    parser.add_argument(
        "--json", action="store_true", help="print violations as a JSON array"
    )
    # Added 2026-08-09. A driver could not READ its own red lint: the gate is
    # the ERROR lines, hundreds of WARN lines are printed alongside them, and
    # the tool-output view truncates the MIDDLE, so the one ERROR was invisible.
    # It reached for `> <file> 2>&1`, which cost two permission clicks and
    # is now denied by shell-form-guard rule 18. This flag removes the reason
    # for the workaround rather than permitting it. The existing `lint.py:*`
    # entries cover it, so it needs no new permission.
    parser.add_argument(
        "--errors-only",
        action="store_true",
        help="print only ERROR lines (the exit-1 gate), not WARNs",
    )
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument(
        "--changed",
        action="store_true",
        help="lint only files this working tree changed relative "
        "to the base branch (merge-base with this machine's branch, "
        "plus anything uncommitted); an empty changed set "
        "is reported, never a silent pass",
    )
    flags.add_argument(
        "--update-baseline",
        action="store_true",
        help="regenerate tools/lint-baseline.json from current ERROR counts and exit 0",
    )
    parser.add_argument(
        "--no-baseline",
        action="store_true",
        help="ignore the baseline and report all violations",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="run the offline self-test against temp fixtures "
        "plus one read-only pass over the repo, and exit",
    )
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    root = repo_root()
    changed = None
    if args.changed:
        changed = changed_files(root)
        if changed is None:
            print(
                "--changed: cannot determine the changed set because git "
                "is unusable here; refusing to guess. Use the default "
                "repo-wide run instead.",
                file=sys.stderr,
            )
            return 1
        if not changed:
            print(
                "--changed: no files changed relative to the base branch: "
                "nothing to check"
            )
            return 0

    violations = run_all(root)

    if changed is not None:
        violations = filter_to_changed(violations, changed)
        print(
            f"--changed: linting {len(changed)} file(s) changed relative "
            "to the base branch",
            file=sys.stderr,
        )

    # --update-baseline: write counts and exit 0 without failing
    if args.update_baseline:
        counts = {}
        for v in violations:
            if v.severity == ERROR:
                key = f"{v.path}::{v.check}"
                counts[key] = counts.get(key, 0) + 1
        sorted_counts = dict(sorted(counts.items()))
        baseline_data = {
            "generated": datetime.now().strftime("%Y-%m-%d"),
            "note": _BASELINE_NOTE,
            "counts": sorted_counts,
        }
        path = _baseline_path(root)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(baseline_data, f, indent=2)
            f.write("\n")
        total = sum(sorted_counts.values())
        keys = len(sorted_counts)
        print(
            f"Baseline written: {keys} keys, {total} violations to tools/lint-baseline.json"
        )
        return 0

    # Baseline filtering for normal runs
    baseline = {} if args.no_baseline else _load_baseline(root)
    baselined_flags = {}
    if baseline:
        seen = {}
        for idx, v in enumerate(violations):
            if v.severity != ERROR:
                baselined_flags[idx] = False
                continue
            key = f"{v.path}::{v.check}"
            n = seen.get(key, 0)
            allowed = baseline.get(key, 0)
            if n < allowed:
                baselined_flags[idx] = True
            else:
                baselined_flags[idx] = False
            seen[key] = n + 1
    else:
        for idx in range(len(violations)):
            baselined_flags[idx] = False

    accepted = sum(1 for f in baselined_flags.values() if f)
    # For --json, include raw view with baselined flag per violation
    if args.json:
        out = []
        for idx, v in enumerate(violations):
            d = asdict(v)
            d["baselined"] = baselined_flags[idx]
            out.append(d)
        print(json.dumps(out, indent=2))
        has_new_error = any(
            v.severity == ERROR and not baselined_flags[i]
            for i, v in enumerate(violations)
        )
        if not args.no_baseline and accepted:
            print(
                f"{accepted} pre-existing violations accepted from baseline",
                file=sys.stderr,
            )
        return 1 if has_new_error else 0
    elif args.quiet:
        errors = sum(
            1
            for i, v in enumerate(violations)
            if v.severity == ERROR and not baselined_flags[i]
        )
        warns = sum(1 for v in violations if v.severity == WARN)
        shown_count = sum(
            1
            for i, v in enumerate(violations)
            if not (v.severity == ERROR and baselined_flags[i])
        )
        print(f"{shown_count} violations ({errors} errors, {warns} warnings)")
        if not args.no_baseline and accepted:
            print(f"{accepted} pre-existing violations accepted from baseline")
        has_new_error = errors > 0
        return 1 if has_new_error else 0
    elif args.errors_only:
        shown = [
            v
            for i, v in enumerate(violations)
            if v.severity == ERROR and not baselined_flags[i]
        ]
        for v in shown:
            print(f"{v.severity} {v.path}:{v.line} {v.message}")
        warns = sum(1 for v in violations if v.severity == WARN)
        print(f"{len(shown)} errors ({warns} warnings hidden by --errors-only)")
        if not args.no_baseline and accepted:
            print(f"{accepted} pre-existing violations accepted from baseline")
        return 1 if shown else 0
    else:
        shown = [
            v
            for i, v in enumerate(violations)
            if not (v.severity == ERROR and baselined_flags[i])
        ]
        for v in shown:
            print(f"{v.severity} {v.path}:{v.line} {v.message}")
        if not shown:
            print("clean")
        if not args.no_baseline and accepted:
            print(f"{accepted} pre-existing violations accepted from baseline")
        has_new_error = any(
            v.severity == ERROR and not baselined_flags[i]
            for i, v in enumerate(violations)
        )
        return 1 if has_new_error else 0


if __name__ == "__main__":
    sys.exit(main())
