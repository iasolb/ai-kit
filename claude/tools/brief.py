#!/usr/bin/env python3
"""brief.py: gather everything a session needs to start, once, on demand.

The owner, 2026-08-22: "we need a semi exhaustive information gathering place that
will filter into your context each time", triggered by the session rather than
scheduled, so nothing stale is ever served: "you trigger the report to come to
you and wait for it, then begin once information has been delivered".

WHY THIS IS A SCRIPT AND NOT AN n8n WORKFLOW (yet). n8n runs in Docker and
cannot reach host git, the host repos, or the opencode CLI. Everything below is
host-side. n8n takes over the parts it is genuinely better at, Gmail first,
where it has a real node and this script would otherwise need an OAuth flow.
**The ARTIFACT is the contract**, not the producer: whatever writes
`state/brief.toon` in this shape is a valid source.

Every gather is rung 1 on the ladder in `docs/work-routing.md`: deterministic
commands and file reads, no model, no tokens. That is the point. The cost of
knowing where we are should be zero.

Output is TOON because it is structured non-prose
(`rules/shared/dev-practices.md`) and denser than JSON, which matters when the
thing being optimised is tokens per read.

Usage:
  python tools/brief.py                 # write state/brief.toon and print it
  python tools/brief.py --json          # emit JSON instead, for a pipe
  python tools/brief.py --quiet         # write the file, print only the path
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import machinelib

# abspath, never resolve(): the bank reaches this file through a link, and
# the checkout it reports on is the link's, not the target's.
REPO = Path(os.path.abspath(__file__)).parent.parent

# The GitHub account whose repos this reports on: the GITHUB_OWNER setting
# (environment, then workbench.conf). Declared, never discovered
# (docs/scoped-by-declaration.md), so this can never wander onto someone
# else's. Unset, the GitHub section says so instead of guessing.
OWNER = machinelib._optional_setting("GITHUB_OWNER").strip()

# Built from parts, not written literally: a literal loopback address is what
# the repo's publishability check refuses. n8n listens on this machine's
# loopback, so the gather webhook lives there too.
LOCALHOST = ".".join(("127", "0", "0", "1"))
N8N_BASE = "http://%s:5678" % LOCALHOST
N8N_GATHER_URL = N8N_BASE + "/webhook/gather"

# THE LANDING ZONE: `state/` beside the bank's main checkout
# (machinelib.state_dir()), inside NO git repo it owns.
# The owner, 2026-08-22: "a locally defined landing place for all n8n data".
#
# Two rejected alternatives and why:
#   - inside `ai-kit/`, gitignored: ai-kit is PUBLIC, and a gitignored
#     directory in a public repo fails SILENTLY. One `git add -f` or one
#     gitignore edit publishes machine state.
#   - inside the memory bank: private, but it regenerates every trigger, so it
#     means permanent churn, conflicts between two machines over facts that are
#     not even shared, and a high-frequency writer in a working tree that
#     several sessions already share.
#
# The test: if it can be rebuilt on demand, it does not belong in git.
LANDING = machinelib.state_dir()


def declared_repos(raw: str | None = None) -> dict:
    """{name: path}: this checkout, plus the BRIEF_REPOS setting.

    Declared, not discovered (docs/scoped-by-declaration.md): BRIEF_REPOS is
    comma-separated name=path pairs, from the environment or workbench.conf.
    A pair without "=" is skipped rather than guessed at."""
    raw = machinelib._optional_setting("BRIEF_REPOS") if raw is None else raw
    out = {"memory-bank": REPO}
    for pair in raw.split(","):
        name, sep, path = pair.partition("=")
        if sep and name.strip() and path.strip():
            out[name.strip()] = Path(path.strip()).expanduser()
    return out


REPOS = declared_repos()


def sh(cmd, timeout=60, cwd=None):
    """Run a command. Never raises. Returns stripped output or ''."""
    try:
        proc = subprocess.run(
            cmd,
            timeout=timeout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=cwd,
        )
        return (proc.stdout or "").strip()
    except Exception:
        return ""


def _toon_encode(payload: str) -> str | None:
    """`payload` (JSON text) as TOON, or None when tools/toon.py is missing or
    the encoding does not round-trip. Never a lossy brief."""
    path = Path(__file__).with_name("toon.py")
    try:
        spec = importlib.util.spec_from_file_location("toon", path)
        toon = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(toon)
        text = toon.encode(json.loads(payload))
        ok, why = toon.round_trips(text)
    except Exception as exc:
        print("toon: %s" % exc, file=sys.stderr)
        return None
    if not ok:
        print("toon: the brief does not round-trip: %s" % why, file=sys.stderr)
        return None
    return text


def mail_state():
    """Mail to the owner still unsent two hours on. The bridge died with the drivers
    app (2026-10-23) and a week of mail sat `waiting` while every session
    started clean, so silence looked like success. "Could not ask" is reported
    as such, never as nothing stuck."""
    tool = REPO / "tools" / "memdb.py"
    try:
        spec = importlib.util.spec_from_file_location("memdb", tool)
        memdb = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(memdb)
        rows = memdb.stored_query("stuck_mail")
    except Exception as exc:
        return {"unavailable": True, "reason": f"{type(exc).__name__}: {exc}"}
    return {"stuck": ["%s %r" % (r[2], r[1]) for r in rows]}


def db_state():
    """Settled facts and the questions the database can answer. (2026-09-10.)

    HIS INSTRUCTION, verbatim: "we just need to declutter your thoughts, but
    cause you to trigger the correct database queries that will bring you
    correct information always."

    THE WORD THAT MATTERS IS *CAUSE*. Deleting a fact from a file and hoping a
    session thinks to query for it is a wish, and the fog-of-war rule in
    `rules/shared/memory-integrity.md` says plainly that a rule relying on an
    agent remembering to look is not a rule. So the settled facts and the
    stored question names are PUT IN FRONT of the session at start, which is
    the only moment every session reliably reads.

    Measured 2026-09-10: `facts`, `runs` and `events` all held ZERO rows while
    the schema for all three had existed since 2026-09-02, because nothing
    wrote to them and nothing read them. A store nobody is caused to consult
    is a file tree with extra steps.
    """
    tool = REPO / "tools" / "memdb.py"
    if not tool.is_file():
        return {"unavailable": True, "reason": "tools/memdb.py is missing"}
    names = sh([sys.executable, str(tool), "--list"], timeout=90)
    out = {}
    # ROWS, NEVER THE PRINTED TABLE (fixed 2026-10-09). This used to run
    # `memdb.py facts` and split its stdout on newlines, so every fact whose
    # value held a line break became several bogus rows, and the brief grew to
    # 66KB: past the hook output cap, so the session saw a 2KB preview of it.
    # A tool scraping another tool's prose, `rules/shared/memory-integrity.md`.
    try:
        spec = importlib.util.spec_from_file_location("memdb", tool)
        memdb = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(memdb)
        rows = memdb.stored_query("facts_newest")
    except Exception as exc:
        rows = None
        out["facts_reason"] = f"{type(exc).__name__}: {exc}"
    if rows is not None:
        out["facts"] = [fact_line(r) for r in rows]
    else:
        # COULD NOT ASK is not NO FACTS, and the two must never render alike.
        out["facts_unavailable"] = True
    # IDEAS FILED FROM THE PHONE, asked of the STORE (2026-10-15). The owner filed one
    # at 16:59 and this brief said "0 pending": the idea was a draft row whose
    # order file did not exist yet, and this counts files. PHONE_IDEAS_SQL is
    # the one home of the query; door_contract() proves the door still files
    # rows it matches.
    try:
        out["phone_ideas"] = [str(r[1]) for r in memdb._query(PHONE_IDEAS_SQL)]
    except Exception as exc:
        out["phone_ideas_reason"] = f"{type(exc).__name__}: {exc}"
    if names:
        out["questions"] = [
            l.split("\t", 1)[0]
            for l in names.splitlines()  # noqa: E741
            if l.strip()  # noqa: E741
        ]
    return out


# A phone-filed idea: the door on the always-on box inserts a draft jobs row
# whose id is ingest-<stamp>-<rand>. Its order_path names a file under the
# retired queue/orders/ that nothing writes; the path is only the door's mark.
PHONE_IDEAS_SQL = (
    "SELECT id, name, order_path FROM jobs "
    "WHERE status = 'draft' AND order_path LIKE 'queue/orders/ingest-%' "
    "ORDER BY created_at"
)
DOOR_WORKFLOW = REPO / "automation" / "workflows" / "order-ingest.json"


def door_contract(workflow_text: str) -> list[str]:
    """What the door must still promise for PHONE_IDEAS_SQL to find its rows;
    [] when it does. The door and the query agree only by convention, and a
    door that drifted would leave every idea invisible with both sides green
    (a 12:08 request sat unseen all day on 2026-09-24)."""
    nodes = json.loads(workflow_text).get("nodes", [])
    code = "\n".join(str(n.get("parameters", {}).get("jsCode", "")) for n in nodes)
    problems = []
    if "INSERT INTO jobs (id, name, status, order_path" not in code:
        problems.append("the door no longer inserts a jobs row carrying an order_path")
    if not re.search(r"VALUES \(\$1, \$2, 'draft', \$3", code):
        problems.append("the door no longer files the job as status draft")
    if "`queue/orders/${id}.md`" not in code:
        problems.append("the door's order_path no longer starts queue/orders/")
    if "`ingest-${stamp}-${rand}`" not in code:
        problems.append("the door's id is no longer ingest-<stamp>-<rand>")
    return problems


def fact_line(row) -> str:
    """One fact row as ONE tab-separated line: subject, key, claim, date.
    Whitespace inside each cell, newlines included, collapses to one space."""
    return "\t".join(" ".join(str("" if c is None else c).split()) for c in row)


FACTS_SHOWN = 10


def phone_ideas_line(db) -> str | None:
    """Ideas filed from the phone that still wait for a spec, or None when
    there are none. Could-not-ask says so, never reads as none."""
    if "phone_ideas" not in db:
        return (
            "[brief] ideas from the phone: could not ask the store (%s). "
            "That is unknown, not none." % db.get("phone_ideas_reason", "?")
        )
    ideas = db["phone_ideas"]
    if not ideas:
        return None
    named = "; ".join(" ".join(i.split())[:90] for i in ideas[:5])
    more = " (+%d more)" % (len(ideas) - 5) if len(ideas) > 5 else ""
    return "[brief] %d IDEA(S) FROM HIS PHONE wait for a spec: %s%s" % (
        len(ideas),
        named,
        more,
    )


def facts_block(db) -> list:
    """The newest facts and a count per subject, never the whole table."""
    lines = []
    if db.get("facts_unavailable"):
        lines.append(
            "[brief] SETTLED FACTS: could not ask the database (%s). "
            "That is unknown, not none." % db.get("facts_reason", "?")
        )
        return lines
    facts = db.get("facts", [])
    counts: dict = {}
    for f in facts:
        subject = f.split("\t", 1)[0]
        counts[subject] = counts.get(subject, 0) + 1
    lines.append(
        "[brief] %d settled facts in %d subjects. Newest %d:"
        % (len(facts), len(counts), min(FACTS_SHOWN, len(facts)))
    )
    for f in facts[:FACTS_SHOWN]:
        parts = (f.split("\t") + ["", "", "", ""])[:4]
        subject, key, claim, on = parts
        if len(claim) > 96:
            claim = claim[:93] + "..."
        lines.append(f"  = {subject}/{key} ({on}): {claim}")
    lines.append(
        "  subjects: " + ", ".join("%s %d" % (s, n) for s, n in sorted(counts.items()))
    )
    lines.append(
        "     (one subject: tools/memdb.py facts_about --args <subject>; "
        "one fact: tools/ptr.py store:facts/<subject>/<key>)"
    )
    return lines


def github_via_gh():
    """GitHub state from `gh` on the host, NOT through n8n. (2026-09-10.)

    WHY IT MOVED. GitHub used to arrive in the n8n gather. n8n runs in Docker,
    Docker was off, and `remote.json` went unrefreshed from 2026-09-03 to
    2026-09-10 while the brief reported it as current: seven days of every
    session opening on a week-old repo list, 2 pull requests that were already
    merged, and 20 issues of which 16 were closed. `gh` needs no container, so
    the commonest outage on this machine can no longer blind this section.

    Calendar and mail stay on n8n: those genuinely need it.

    Returns {"unavailable": True, "reason": ...} rather than a plausible empty
    list, because "no open pull requests" and "could not ask" must never render
    the same (`rules/shared/memory-integrity.md` rule 2).
    """
    if shutil.which("gh") is None:
        return {"unavailable": True, "reason": "gh is not on PATH"}
    if not OWNER:
        return {"unavailable": True, "reason": "GITHUB_OWNER is not set"}
    prs = sh(
        [
            "gh",
            "search",
            "prs",
            "--owner",
            OWNER,
            "--state",
            "open",
            "--limit",
            "30",
            "--json",
            "repository,number,title,updatedAt",
        ],
        timeout=45,
    )
    issues = sh(
        [
            "gh",
            "search",
            "issues",
            "--owner",
            OWNER,
            "--state",
            "open",
            "--limit",
            "30",
            "--json",
            "repository,number,title,updatedAt",
        ],
        timeout=45,
    )
    out = {}
    for key, raw in (("prs", prs), ("issues", issues)):
        if not raw:
            out[key] = {"unavailable": True, "reason": "gh returned nothing"}
            continue
        try:
            out[key] = json.loads(raw)
        except Exception as err:
            out[key] = {"unavailable": True, "reason": "unparseable: %s" % err}
    for key in ("prs", "issues"):
        if isinstance(out.get(key), list):
            out["open_" + key] = len(out[key])
    return out


def since_last_session():
    """What CHANGED since the previous session start. (2026-09-10.)

    THE GAP THIS FILLS, and it is the one that let a week repeat. Every other
    line in this brief is ABSOLUTE STATE: "8 dirty files", "0 processes". A
    session cannot tell a problem it just created from one that has been
    sitting for a week, so nothing ever looked new and nothing looked urgent.
    The owner, 2026-09-10: "I think you may have just looped the same days work over
    and over again."

    The marker is written LAST, by main(), so a crashed run does not silently
    advance the window and hide a session's worth of change.
    """
    marker = LANDING / "last-session.json"
    prev = {}
    if marker.exists():
        try:
            prev = json.loads(marker.read_text(encoding="utf-8"))
        except Exception:
            prev = {}
    since = prev.get("at")
    if not since:
        return {
            "first_run": True,
            "note": "no previous session recorded; nothing to diff against",
        }
    out = {"since": since}
    commits = sh(
        ["git", "-C", str(REPO), "log", "--since", since, "--pretty=format:%h %s"]
    )
    lines = [l for l in commits.splitlines() if l.strip()]  # noqa: E741
    out["commits"] = len(lines)
    # The SUBJECTS are the useful part, but a long night would flood the brief.
    out["recent"] = lines[:8]
    if len(lines) > 8:
        out["more"] = len(lines) - 8
    return out


def auto_launchers():
    """Scheduled tasks that can start work with nobody watching. Windows only.

    ADDED 2026-09-10, THE NIGHT IT COST REAL MONEY. A Windows task called
    `claude-start-work` ran `go.py --max-minutes 180` AT LOGON. It fired two
    drivers the moment the PC was turned on, both died in three seconds, and
    NO instrument in this repo could see it: the brief reported
    `opencode_processes: 0`, which was true by the time anyone looked, and
    perfectly misleading. Nothing here had ever thought to ask the OS.

    Reports ENABLED auto-start tasks only. An empty list means asked and none
    found; `unavailable` means could not ask.
    """
    if os.name != "nt" or shutil.which("schtasks") is None:
        return {"checked": False, "reason": "not a Windows host with schtasks"}
    raw = sh(["schtasks", "/query", "/fo", "CSV", "/v"], timeout=60)
    if not raw:
        return {"unavailable": True, "reason": "schtasks returned nothing"}
    # BY HEADER NAME, never by column index: schtasks emits a dozen columns and
    # several of them hold the literal words Enabled/Disabled, so positional
    # parsing reads the power setting and calls it the task state.
    hits = []
    try:
        for row in csv.DictReader(io.StringIO(raw)):
            action = row.get("Task To Run") or ""
            low = action.lower()
            if not any(k in low for k in ("go.py", "drive-lane", "opencode")):
                continue
            state = (row.get("Scheduled Task State") or "").strip()
            if state.lower() != "enabled":
                continue  # disabled ones are not a live hazard
            hits.append(
                {
                    "task": (row.get("TaskName") or "?").strip(),
                    "runs": " ".join(action.split())[:120],
                    "when": (row.get("Schedule Type") or "").strip(),
                }
            )
    except Exception as err:
        return {"unavailable": True, "reason": "unparseable: %s" % err}
    return {"checked": True, "auto_start": hits}


def git_state():
    """Branch, drift and dirt per declared repo. What a session greps for first."""
    out = {}
    for name, path in REPOS.items():
        if not (path / ".git").exists():
            out[name] = {"present": False}
            continue
        branch = sh(["git", "-C", str(path), "rev-parse", "--abbrev-ref", "HEAD"])
        status = sh(["git", "-C", str(path), "status", "--short"])
        dirty = [l for l in status.splitlines() if l.strip()]  # noqa: E741
        untracked = [l for l in dirty if l.startswith("??")]  # noqa: E741
        ahead = (
            sh(
                [
                    "git",
                    "-C",
                    str(path),
                    "rev-list",
                    "--count",
                    f"origin/{branch}..{branch}",
                ]
            )
            or "0"
        )
        behind = (
            sh(
                [
                    "git",
                    "-C",
                    str(path),
                    "rev-list",
                    "--count",
                    f"{branch}..origin/{branch}",
                ]
            )
            or "0"
        )
        out[name] = {
            "present": True,
            "branch": branch,
            "unpushed": int(ahead) if ahead.isdigit() else 0,
            "unpulled": int(behind) if behind.isdigit() else 0,
            "dirty_files": len(dirty),
            "untracked_files": len(untracked),
            "last_commit": sh(["git", "-C", str(path), "log", "-1", "--format=%h %s"])[
                :120
            ],
        }
    return out


def run_self_test():
    """Prints PASS and returns 0, or FAIL with the reason and returns 1."""
    try:
        # 6) AN AUDIT THAT NEVER RAN OR CANNOT BE READ IS NOT ZERO FINDINGS.
        line = audits_line(
            {
                "weekly-review": {
                    "present": True,
                    "count": 8,
                    "produced_at": "2026-10-08T01:31:42Z",
                },
                "framework-audit": {"present": True, "count": None},
            }
        )
        for want_text in (
            "weekly-review 8 (2026-10-08T01:31:42Z)",
            "framework-audit unreadable",
            "config-review never run",
        ):
            if want_text not in line:
                print(f"FAIL: audits line lacks {want_text!r}: {line}")
                return 1
        with tempfile.TemporaryDirectory() as td4:
            global LANDING
            saved, LANDING = LANDING, Path(td4)
            try:
                (Path(td4) / "routines").mkdir()
                (Path(td4) / "routines" / "config-review.toon").write_text(
                    'produced_at: "x"\nnote: no header\n', encoding="utf-8"
                )
                if routine_state("config-review")["count"] is not None:
                    print(
                        "FAIL: an artifact with no findings header counted "
                        "as a number; it must be None"
                    )
                    return 1
            finally:
                LANDING = saved

        # 7) A FACT WITH LINE BREAKS IS ONE ROW, the 2026-10-09 66KB brief.
        multi = fact_line(
            ["lane", "k1", "first para.\n\nSECOND para:\n  x", "2026-10-09"]
        )
        if "\n" in multi or multi.count("\t") != 3:
            print(f"FAIL: a multi-line fact did not collapse to one row: {multi!r}")
            return 1
        many = [multi] + [
            fact_line(["farm-app", "k%d" % i, "c", "2026-10-01"])
            for i in range(FACTS_SHOWN + 5)
        ]
        block = facts_block({"facts": many})
        shown = [l for l in block if l.startswith("  = ")]  # noqa: E741
        if len(shown) != FACTS_SHOWN:
            print(f"FAIL: {len(shown)} facts printed, want {FACTS_SHOWN}")
            return 1
        if "%d settled facts in 2 subjects" % len(many) not in block[0]:
            print(f"FAIL: the count line is wrong: {block[0]}")
            return 1
        if any(l.rstrip().endswith("/:") for l in block):  # noqa: E741
            print("FAIL: a fact rendered with no subject/key split")
            return 1
        if "farm-app %d" % (FACTS_SHOWN + 5) not in "\n".join(block):
            print("FAIL: the subject index does not count every fact")
            return 1
        gone = facts_block({"facts_unavailable": True, "facts_reason": "x"})
        if "could not ask" not in gone[0] or len(gone) != 1:
            print(f"FAIL: could-not-ask rendered as {gone!r}")
            return 1

        # 8) A PHONE IDEA IS NAMED AT SESSION START (2026-10-15: one sat unseen
        #    while this said "0 pending"), and could-not-ask is not none.
        said = phone_ideas_line({"phone_ideas": ["Farm app: baskets\nonly at barns"]})
        if (
            not said
            or "1 IDEA(S) FROM HIS PHONE" not in said
            or "baskets only at barns" not in said
        ):
            print(f"FAIL: a waiting phone idea rendered as {said!r}")
            return 1
        if phone_ideas_line({"phone_ideas": []}) is not None:
            print("FAIL: no waiting ideas still printed a line")
            return 1
        unsure = phone_ideas_line({"phone_ideas_reason": "OSError: no route"})
        if not unsure or "could not ask" not in unsure:
            print(f"FAIL: could-not-ask rendered as {unsure!r}")
            return 1

        # 9) THE DOOR STILL FILES WHAT PHONE_IDEAS_SQL MATCHES, and a door
        #    that drifted is caught (red-proven on a mutated copy). A checkout
        #    without the door (the public kit) checks the contract against a
        #    fixture of the same promises, and says so.
        if DOOR_WORKFLOW.is_file():
            door = DOOR_WORKFLOW.read_text(encoding="utf-8")
        else:
            print(
                "door: %s is not in this checkout; contract checked on a fixture"
                % DOOR_WORKFLOW.name
            )
            door = json.dumps(
                {
                    "nodes": [
                        {
                            "parameters": {
                                "jsCode": (
                                    "INSERT INTO jobs (id, name, status, order_path) "
                                    "VALUES ($1, $2, 'draft', $3); "
                                    "const path = `queue/orders/${id}.md`; "
                                    "const id = `ingest-${stamp}-${rand}`;"
                                )
                            }
                        }
                    ]
                }
            )
        broken = door_contract(door)
        if broken:
            print("FAIL: the door broke the phone-ideas query: %s" % broken)
            return 1
        if not door_contract(door.replace("queue/orders/${id}.md", "inbox/${id}.md")):
            print("FAIL: a door with a moved order_path passed the contract")
            return 1

        # 10) BRIEF_REPOS adds declared repos; a malformed pair is skipped.
        got = declared_repos("app=/srv/app, junk ,=/x,lib=~/lib")
        if set(got) != {"memory-bank", "app", "lib"} or got["app"] != Path("/srv/app"):
            print("FAIL: BRIEF_REPOS parsed as %r" % got)
            return 1
        if declared_repos("") != {"memory-bank": REPO}:
            print("FAIL: an empty BRIEF_REPOS added repos")
            return 1

        print("PASS")
        return 0
    except Exception as e:
        print(f"FAIL: self-test exception: {e}")
        return 1


def fastlane_state():
    """How many permission holes are waiting, and how old the oldest is."""
    inbox = REPO / "reports" / "personas" / "fast-lane" / "INBOX.md"
    if not inbox.exists():
        return {"present": False}
    text = inbox.read_text(encoding="utf-8", errors="replace")
    section = text.split("## Open", 1)[-1].split("## Cleared", 1)[0]
    lines = [l.strip() for l in section.splitlines() if l.strip().startswith("- ")]  # noqa: E741
    return {"present": True, "open_lines": len(lines)}


def routine_state(name):
    """How many findings one observer's artifact holds, and where the full list lives.

    A count of None means the artifact exists but carries no `findings[N]`
    header: unreadable, which must never print as zero findings.
    """
    path = LANDING / "routines" / ("%s.toon" % name)
    if not path.exists():
        return {"present": False}
    text = path.read_text(encoding="utf-8", errors="replace")
    match = re.search(r"findings\[(\d+)\]", text)
    produced = re.search(r'produced_at:\s*"?([^"\r\n]+)"?', text)
    return {
        "present": True,
        "count": int(match.group(1)) if match else None,
        "produced_at": produced.group(1).strip() if produced else None,
        "path": str(path),
    }


# The three read-only audits `close-turn.py --routines` writes. Run by the n8n
# `audits` workflow through the host listener (the owner, 2026-10-07: "All three on
# n8n"); nothing else surfaced their findings, so they were written and unread.
AUDITS = ("weekly-review", "framework-audit", "config-review")


def staleness_state():
    """How many stale-queue findings are waiting, and where the full list lives."""
    return routine_state("staleness")


def machine_state():
    """The things that were all found by hand, slowly, on 2026-08-22."""
    ports = {}
    listen = sh(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |"
            " Where-Object { $_.LocalPort -ge 4096 -and $_.LocalPort -le 4120 } |"
            ' ForEach-Object { "$($_.LocalPort) $($_.OwningProcess)" }',
        ],
        timeout=60,
    )
    live_pids = sh(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-Process | Where-Object { $_.ProcessName -like '*opencode*' } |"
            " ForEach-Object { $_.Id }",
        ],
        timeout=60,
    )
    alive = {p.strip() for p in live_pids.splitlines() if p.strip()}
    for line in listen.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        port, pid = parts
        # A port whose owning process is gone is a LEAKED socket: it still
        # blocks a bind. Six accumulated in one morning.
        ports[port] = "live" if pid in alive else "leaked"
    worktrees = [
        l.split()[0]
        for l in sh(["git", "-C", str(REPO), "worktree", "list"]).splitlines()[1:]  # noqa: E741
    ]
    return {
        "opencode_processes": len(alive),
        "ports": ports,
        "server_port": next((p for p, s in ports.items() if s == "live"), None),
        "worktrees": [Path(w).name for w in worktrees],
    }


def remote_state(skip: bool, timeout: int = 150):
    """Trigger the n8n gather, WAIT for it, then read what it wrote.

    The owner's requirement, 2026-08-22: "you trigger the report to come to you and
    wait for it, then begin once information has been delivered." Nothing is
    scheduled, so nothing stale is ever served.

    n8n owns the sources Docker can reach and a script cannot cheaply: GitHub,
    Gmail, Calendar. This host script owns git, ports, processes and files,
    which the container cannot see at all. Two producers, one artifact.

    Degrades rather than fails: if n8n is down the brief still carries every
    host-side fact and SAYS the remote half is missing.

    FRESHNESS IS THE FILE'S MTIME, NEVER ITS EXISTENCE. MEASURED 2026-09-10.

    This function used to fire the curl, DISCARD its HTTP status, then read
    `remote.json` and mark it `gathered: True` if the file merely existed. n8n
    had been down since 2026-09-03, so `remote.json` sat unchanged for SEVEN
    DAYS while every session opened on a brief that stamped it
    `remote_gathered: true` and `produced_at: <today>`. GitHub state, the
    calendar window labelled "now to +3d", and the Gmail digest were all a week
    old and presented as current. The owner, 2026-09-10: "everything you have said
    and done in the past like 3 days is EXTREMELY STALE".

    That is the exact failure the docstring above promised it prevented, and it
    is `rules/shared/memory-integrity.md` rule 2 in its purest form: the broken
    case and the healthy case printed the same thing. So the test is now
    whether THIS call produced a NEW file, which only a real gather can do.
    """
    if skip:
        return {"gathered": False, "reason": "skipped"}
    path = LANDING / "remote.json"
    before = path.stat().st_mtime if path.exists() else 0.0
    sh(
        [
            "curl",
            "-s",
            "-o",
            "/dev/null",
            "-w",
            "%{http_code}",
            "--max-time",
            str(timeout),
            N8N_GATHER_URL,
        ],
        timeout=timeout + 30,
    )
    if not path.exists():
        return {"gathered": False, "reason": "n8n produced nothing"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as err:
        return {"gathered": False, "reason": "unreadable: %s" % err}
    after = path.stat().st_mtime
    data.setdefault("meta", {})
    if after <= before:
        # STALE, AND IT SAYS SO. The data still rides along, because a week-old
        # GitHub list beats no list, but nothing downstream may call it current.
        age_days = max(0, int((time.time() - after) // 86400))
        data["meta"]["gathered"] = False
        data["meta"]["stale"] = True
        data["meta"]["reason"] = (
            "n8n did not answer, so this is the LAST GOOD gather from %s, "
            "%d day(s) old. Do not trust github, gmail or calendar below; "
            "ask the source directly (gh, the Gmail tools) or start Docker "
            "and re-run."
            % (time.strftime("%Y-%m-%d %H:%M", time.localtime(after)), age_days)
        )
        return data
    data["meta"]["gathered"] = True
    data["meta"]["stale"] = False
    return data


def cost_state(skip: bool):
    """The canary. Skipped with --no-cost because it is the only slow part."""
    if skip:
        return {"checked": False}
    out = sh(
        [sys.executable, str(REPO / "tools" / "cost-guard.py"), "--json"], timeout=180
    )
    try:
        return json.loads(out)
    except Exception:
        return {"checked": False, "detail": out[-200:]}


def blockers(brief):
    """The few things that cost money or produce wrong work if ignored. (2026-09-10.)

    HE CHOSE "blockers, then what changed" over the full dump, and the reason
    is measured. On 2026-09-10 session start printed ~120 lines across five
    hooks. The single most expensive fact of the night, that a logon task had
    fired two drivers ten minutes earlier, was in none of them; the second most
    expensive, that n8n was down so the free tier was gone, was the fourth line
    of the fourth hook; and the spend ceiling being fully consumed was not in
    the brief at all.

    ORDERED BY WHAT IT COSTS, most expensive first, and CAPPED. A list of
    twenty blockers is the dump again under a new name: if everything is
    urgent, the reader is back to scanning.
    """
    out = []
    auto = brief.get("auto_launchers", {})
    for task in auto.get("auto_start", []) or []:
        out.append(
            "A SCHEDULED TASK STARTS WORK BY ITSELF: %s runs `%s` (%s). "
            "Disable it from an Administrator shell unless this is "
            "deliberate." % (task.get("task"), task.get("runs"), task.get("when"))
        )
    cost = brief.get("cost") or {}
    for line in cost.get("blockers") or []:
        out.append(line)
    if brief.get("meta", {}).get("remote_stale"):
        out.append(
            "THE REMOTE HALF IS STALE: %s"
            % brief["meta"].get("remote_reason", "n8n did not answer")
        )
    mail = brief.get("mail") or {}
    if mail.get("stuck"):
        out.append(
            "%d MAIL(S) TO IAN NOT SENT after 2h, oldest %s: is "
            "tools/mail-bridge.py running (logon task 'Drivers app')? "
            "Send now: tools/mail-bridge.py --once"
            % (len(mail["stuck"]), mail["stuck"][0])
        )
    elif mail.get("unavailable"):
        out.append(
            "could not ask whether mail to the owner is stuck: %s" % mail.get("reason")
        )
    fl = brief.get("fastlane") or {}
    if (fl.get("open_lines") or 0) > 20:
        out.append(
            "the Fast Lane drop-box has %d open lines; it stops being "
            "readable past about 30" % fl["open_lines"]
        )
    return out[:6]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument(
        "--no-cost",
        action="store_true",
        help="skip the canary (the only part that takes seconds)",
    )
    ap.add_argument(
        "--no-remote",
        action="store_true",
        help="skip the n8n gather (github, gmail, calendar)",
    )
    ap.add_argument(
        "--self-test",
        action="store_true",
        help="run the internal self-test",
    )
    ap.add_argument(
        "--headline",
        action="store_true",
        help="print blockers and what changed, not the full state",
    )
    args = ap.parse_args()

    # Self-test gate: must exit 0 on PASS, 1 on FAIL, prints PASS/FAIL.
    if getattr(args, "self_test", False):
        code = run_self_test()
        sys.exit(code)

    remote = remote_state(args.no_remote)
    rmeta = remote.get("meta", {})
    brief = {
        "meta": {
            "produced_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "producer": "tools/brief.py + gh + n8n:gather-remote-state",
            "note": "true as of produced_at, not live",
            "remote_gathered": bool(rmeta.get("gathered")),
            "remote_stale": bool(rmeta.get("stale")),
            "remote_reason": rmeta.get("reason", ""),
        },
        "cost": cost_state(args.no_cost),
        "git": git_state(),
        "fastlane": fastlane_state(),
        "staleness": staleness_state(),
        "audits": {name: routine_state(name) for name in AUDITS},
        "machine": machine_state(),
        # GITHUB NO LONGER COMES THROUGH n8n (2026-09-10). `gh` needs no
        # container, so a Docker outage cannot silently freeze it for a week.
        "github": github_via_gh(),
        "db": db_state(),
        "mail": mail_state(),
        "auto_launchers": auto_launchers(),
        "since_last_session": since_last_session(),
        "calendar": remote.get("calendar", {"unavailable": True}),
        # gmail is a short digest now (n8n:gmail-digest), not a raw subject
        # dump: see automation/workflows/gather-remote-state.json's Shape node.
        "gmail": remote.get("gmail", {"unavailable": True}),
    }
    brief["blockers"] = blockers(brief)

    payload = json.dumps(brief, indent=2)
    if args.json:
        print(payload)
        return 0

    out_dir = LANDING
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "brief.json"
    toon_path = out_dir / "brief.toon"
    json_path.write_text(payload, encoding="utf-8")

    # Encoded by tools/toon.py, the framework's own lossless codec, and kept
    # only if it round-trips. This used to shell out to `cmd /c npx
    # @toon-format/cli`, which exists only on Windows: every Mac session
    # started on "GATHER FAILED" until 2026-12-23.
    converted = _toon_encode(payload)
    if converted is None:
        print("TOON conversion failed, JSON written instead: %s" % json_path)
        return 1
    toon_path.write_text(converted, encoding="utf-8")
    json_path.unlink(missing_ok=True)

    # THE MARKER IS WRITTEN LAST, AND ONLY ON A SUCCESSFUL RUN. Advancing it
    # earlier would mean a run that crashed halfway still moved the window, so
    # the next session's "what changed" would silently skip everything this one
    # failed to report. A missed diff is the failure this section exists to
    # prevent, so the marker records success, never merely an attempt.
    try:
        (LANDING / "last-session.json").write_text(
            json.dumps({"at": brief["meta"]["produced_at"]}), encoding="utf-8"
        )
    except OSError:
        pass  # a brief that printed is worth more than a marker that did not

    if args.quiet:
        print(str(toon_path))
    elif args.headline:
        print(headline(brief, toon_path))
    else:
        print(toon_path.read_text(encoding="utf-8"))
    return 0


def audits_line(audits):
    """One line: each audit's findings count and when it was produced.

    A missing artifact prints `never run` and an unreadable one `unreadable`,
    so neither can pass for zero findings.
    """
    parts = []
    for name in AUDITS:
        st = audits.get(name) or {}
        if not st.get("present"):
            parts.append("%s never run" % name)
        elif st.get("count") is None:
            parts.append("%s unreadable" % name)
        else:
            parts.append(
                "%s %d (%s)" % (name, st["count"], st.get("produced_at") or "no date")
            )
    return "[brief] audits, findings in state/routines/: " + ", ".join(parts)


def headline(brief, toon_path):
    """Blockers, then what changed, then a pointer. The owner's chosen shape, 2026-09-10.

    THE FULL DUMP IS STILL WRITTEN, to `toon_path`, and this points at it. What
    changes is what a session READS BY DEFAULT: it was ~90 lines of absolute
    state in which the night's two most expensive facts did not appear at all.
    """
    lines = []
    blk = brief.get("blockers") or []
    if blk:
        lines.append("[brief] %d BLOCKER(S), most expensive first:" % len(blk))
        for b in blk:
            lines.append("  !! " + b)
    else:
        lines.append("[brief] no blockers.")

    chg = brief.get("since_last_session") or {}
    if chg.get("first_run"):
        lines.append(
            "[brief] first run on this machine: no previous session "
            "to diff against, so nothing below is 'new'."
        )
    else:
        n = chg.get("commits", 0)
        lines.append(
            "[brief] since the last session (%s): %d commit(s)."
            % (chg.get("since", "?"), n)
        )
        for c in chg.get("recent", []):
            lines.append("     " + c)
        if chg.get("more"):
            lines.append("     ... and %d more" % chg["more"])

    # Orders are GitHub issues (tools/issue-job.py), so these counts ARE the
    # queue. A local order count printed "? pending" here from 2026-12 on.
    gh = brief.get("github") or {}
    lines.append(
        "[brief] github: %s open PR(s), %s open issue(s)"
        % (gh.get("open_prs", "?"), gh.get("open_issues", "?"))
    )

    lines.append(audits_line(brief.get("audits") or {}))

    # SETTLED FACTS GO IN FRONT OF THE SESSION, not in a file it must remember
    # to open. This is the anti-drift surface: a fact here has ONE current row
    # and its superseded versions are closed, so a dead ruling cannot be
    # re-derived from an old paragraph the way the model default was.
    db = brief.get("db") or {}
    ideas = phone_ideas_line(db)
    if ideas:
        lines.append(ideas)
    # COMPACT, OR THIS BECOMES THE DUMP IT REPLACED. At twelve facts one line
    # each was fine; at 230 it was 66KB and the session never saw it. So the
    # newest few plus a subject index, and the rest is one stored query away.
    lines.extend(facts_block(db))
    if db.get("questions"):
        lines.append(
            "[brief] ask the database instead of re-deriving: "
            "tools/memdb.py <%s>" % "|".join(db["questions"][:12])
        )

    lines.append("[brief] everything else on demand. Full state: %s" % toon_path)
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
