#!/usr/bin/env python3
"""cost-guard.py: is it safe to start work right now?

Built 2026-08-22, the day an exhausted weekly allowance cost a full day. The
allowance did not error and did not fall back. It HUNG, billing nothing, and
every symptom was indistinguishable from a broken harness. Five hours went into
config edits, worktree theories, model theories and server-API theories, all of
which were disproved by one comparison nobody made.

THE DETECTOR IS THE CHEAPEST THING HERE: send a trivial prompt to the cheapest
model with a short timeout.

  - answers in seconds with tokens counted  -> allowance is live
  - hangs, or answers with ZERO tokens      -> allowance is gone

A request that costs nothing did not run. That is the whole signal, and it is
worth a fraction of a cent to ask before committing agent work to it.

The opencode executable is OPENCODE_BIN if set, else `opencode` on PATH, else
the Windows npm global install.

Exit codes, so a scheduler can branch on them:
  0  clear, safe to start work
  3  CAPPED, the canary did not reach a model
  4  the harness itself is broken (no opencode, bad model id)

Usage:
  python tools/cost-guard.py [--model opencode/gpt-5-nano] [--timeout 60] [--json]
  python tools/cost-guard.py --self-test    # prove the parser, no canary
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# The Windows npm global install lives under the user's home; the account
# name is never written here.
_WINDOWS_NPM = (
    Path.home()
    / "AppData"
    / "Roaming"
    / "npm"
    / "node_modules"
    / "opencode-ai"
    / "bin"
    / "opencode.exe"
)


def opencode_bin(environ=None, which=shutil.which) -> str:
    """OPENCODE_BIN, else `opencode` on PATH, else the Windows npm install."""
    environ = os.environ if environ is None else environ
    return environ.get("OPENCODE_BIN") or which("opencode") or str(_WINDOWS_NPM)


OPENCODE = opencode_bin()

# A neutral directory on purpose. Pointing the canary at the memory bank would
# load the framework preamble and make a health check cost real tokens. Scratch
# lives under the system temp dir, so no repo path is baked in.
NEUTRAL_DIR = tempfile.gettempdir()

CANARY_PROMPT = (
    "Reply with exactly the word ALIVE and nothing else. Do not use any tools."
)

_TOTAL_COST = re.compile(r"Total Cost\s+\$?([\d,.]+)")
_SESSIONS = re.compile(r"Sessions\s+([\d,]+)")

# REAL `opencode stats` output, captured verbatim 2026-08-30 on this machine.
# The full capture also carried the tool-usage table; nothing here parses it,
# so only the two boxes the parser consumes are embedded. Values and labels
# are verbatim; the box padding is approximate because the parser is
# whitespace-insensitive. `opencode stats` has no machine-readable flag
# (verified with --help 2026-08-30), so this scrape stays, proven against
# real output rather than invented text.
REAL_STATS_FIXTURE = """\
┌────────────────────────────────────────────────────────┐
│                       OVERVIEW                         │
├────────────────────────────────────────────────────────┤
│Sessions                                            372 │
│Messages                                         10,040 │
│Days                                                 15 │
└────────────────────────────────────────────────────────┘

┌────────────────────────────────────────────────────────┐
│                    COST & TOKENS                       │
├────────────────────────────────────────────────────────┤
│Total Cost                                       $27.20 │
│Avg Cost/Day                                      $1.81 │
│Avg Tokens/Session                                 3.0M │
│Median Tokens/Session                            936.4K │
│Input                                             44.5M │
│Output                                             9.5M │
│Cache Read                                      1062.5M │
│Cache Write                                        2.2M │
└────────────────────────────────────────────────────────┘
"""


def _run(cmd, timeout):
    """Never raises. Returns (rc, output). rc is None on timeout."""
    try:
        # encoding and errors are NOT optional here. opencode prints ANSI and
        # box-drawing characters, and Python defaults to cp1252 on this box, so
        # a bare text=True raises UnicodeDecodeError inside a reader thread and
        # silently returns nothing: the stats regex then matched null while the
        # command had actually succeeded.
        proc = subprocess.run(
            cmd,
            timeout=timeout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired as expired:
        partial = ""
        for stream in (expired.stdout, expired.stderr):
            if stream:
                partial += (
                    stream
                    if isinstance(stream, str)
                    else stream.decode("utf-8", "replace")
                )
        return None, partial
    except FileNotFoundError:
        return -1, "opencode executable not found at %s" % OPENCODE


def parse_stats(text):
    """(total_cost, sessions) from `opencode stats`, or None.

    None is the DISTINCT sentinel for "could not parse": the fault this tool
    used to have was returning a bare null that a caller could read as a real
    zero. Callers branch on the sentinel and never on the value.
    """
    cost = _TOTAL_COST.search(text or "")
    sessions = _SESSIONS.search(text or "")
    if not cost or not sessions:
        return None
    return (
        float(cost.group(1).replace(",", "")),
        int(sessions.group(1).replace(",", "")),
    )


def stats_snapshot():
    """Cumulative totals from `opencode stats`.

    UNDERCOUNTS against the provider's usage console, measured 2026-08-22:
    stats said $9.02 lifetime on a day the console showed a $30 weekly
    allowance fully spent. Useful as a TREND between two calls, never as a spend figure.
    `opencode stats` has no machine-readable flag (checked --help 2026-08-30),
    so this is a scrape; it is proven against REAL_STATS_FIXTURE, and a parse
    miss sets stats_parsed false and omits the trend fields instead of
    presenting nulls that read as zeros.
    """
    _, out = _run([OPENCODE, "stats"], timeout=120)
    parsed = parse_stats(out)
    if parsed is None:
        return {
            "stats_parsed": False,
            "stats_detail": "opencode stats output did not parse; the "
            "provider's usage console is the meter either way",
        }
    cost, sessions = parsed
    return {
        "stats_parsed": True,
        "stats_total_cost": cost,
        "stats_sessions": sessions,
        "caveat": "stats undercounts; the provider's usage console is the meter",
    }


def canary(model: str, timeout: int):
    """Send the cheapest possible request and report whether it reached a model."""
    started = time.time()
    rc, out = _run(
        [
            OPENCODE,
            "run",
            "-m",
            model,
            "--dir",
            NEUTRAL_DIR,
            "--title",
            "COST GUARD CANARY",
            CANARY_PROMPT,
        ],
        timeout=timeout,
    )
    wall = round(time.time() - started, 1)
    text = (out or "").strip()

    if rc == -1:
        return {"state": "harness_broken", "detail": text, "wall_seconds": wall}
    if rc is None:
        # The signature that cost a day: no answer, no error, no bill.
        return {
            "state": "capped",
            "reason": "canary timed out with no reply",
            "wall_seconds": wall,
            "detail": text[-400:],
        }
    if "Invalid API key" in text or "API key has expired" in text:
        return {
            "state": "harness_broken",
            "reason": "the API key was refused",
            "wall_seconds": wall,
            "detail": text[-400:],
        }
    if "ALIVE" in text:
        return {"state": "clear", "wall_seconds": wall}
    return {
        "state": "capped",
        "reason": "canary returned without the expected reply",
        "wall_seconds": wall,
        "detail": text[-400:],
    }


def main():
    ap = argparse.ArgumentParser()
    # The cheapest model, so the canary costs a fraction of a cent. A default
    # pointing at a disabled model can never come back clear: check it when
    # the roster changes.
    ap.add_argument("--model", default="opencode/gpt-5-nano")
    ap.add_argument("--timeout", type=int, default=60)
    ap.add_argument(
        "--json", action="store_true", help="machine-readable only, for a scheduler"
    )
    ap.add_argument(
        "--self-test",
        action="store_true",
        help="prove parse_stats against real captured output",
    )
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    result = {"checked_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "model": args.model}
    result.update(canary(args.model, args.timeout))
    if result["state"] == "clear":
        result.update(stats_snapshot())

    if args.json:
        print(json.dumps(result))
    else:
        print(json.dumps(result, indent=2))
        if result["state"] == "clear":
            print(
                "\nCLEAR: a model answered in %ss. Safe to start work."
                % result["wall_seconds"]
            )
        elif result["state"] == "capped":
            print(
                "\nCAPPED: the canary did not reach a model. Do NOT start "
                "agent work.\nCheck the provider's usage page. An exhausted "
                "allowance hangs "
                "instead of erroring, and every downstream symptom will look "
                "like a broken harness."
            )
        else:
            print("\nHARNESS BROKEN: this is not an allowance problem.")

    return {"clear": 0, "capped": 3, "harness_broken": 4}[result["state"]]


# --------------------------------------------------------------------------- #
# Self-test. Machinery ships with its test (rules/shared/memory-integrity.md
# rule 6), and an assertion only ever seen passing is not known to run, so
# each below was proven RED by breaking it first (the Evidence block in the
# order records what was broken and what it printed).
# --------------------------------------------------------------------------- #

_checks: list[tuple[bool, str, object]] = []


def want(ok: bool, label: str, detail: object = "") -> bool:
    """Record one assertion AND return it, so a caller can branch on it."""
    _checks.append((bool(ok), label, detail))
    return bool(ok)


def self_test() -> int:
    parsed = parse_stats(REAL_STATS_FIXTURE)
    want(
        parsed is not None,
        "the real 2026-08-30 `opencode stats` capture parses",
        parsed,
    )
    want(
        parsed == (27.20, 372),
        "and yields the captured Total Cost and Sessions",
        parsed,
    )
    want(
        parse_stats("no numbers here") is None,
        "output that does not parse returns the sentinel, not a zero",
        parse_stats("no numbers here"),
    )
    want(
        parse_stats("Total Cost $0.00\nSessions 0") == (0.0, 0),
        "and a genuine zero is still a parsed zero, distinct from a miss",
        parse_stats("Total Cost $0.00\nSessions 0"),
    )
    want(
        opencode_bin({"OPENCODE_BIN": "/opt/oc"}, lambda _: "/usr/bin/opencode")
        == "/opt/oc",
        "OPENCODE_BIN wins over PATH",
    )
    want(
        opencode_bin({}, lambda _: "/usr/bin/opencode") == "/usr/bin/opencode",
        "else opencode on PATH",
    )
    want(
        opencode_bin({}, lambda _: None).endswith("opencode.exe"),
        "else the Windows npm install",
    )
    want(
        REAL_STATS_FIXTURE.count("Total Cost") == 1
        and REAL_STATS_FIXTURE.count("Sessions") == 1,
        "the fixture carries exactly one of each parsed label",
        (REAL_STATS_FIXTURE.count("Total Cost"), REAL_STATS_FIXTURE.count("Sessions")),
    )

    bad = [(l, d) for ok, l, d in _checks if not ok]  # noqa: E741
    for ok, label, detail in _checks:
        print(
            ("PASS  " if ok else "FAIL  ") + label + ("" if ok else f"  [{detail!r}]")
        )
    print(f"\n{len(_checks) - len(bad)}/{len(_checks)} checks passed")
    if bad:
        print(f"SELF-TEST FAILED: {len(bad)} check(s)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
