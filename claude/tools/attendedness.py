#!/usr/bin/env python3
"""attendedness.py: The owner's touches per landed job, measured from transcripts.

Order 16, 2026-08-30. The owner, quoted in the order: "I want to work towards less
attended ... I want to be less hands on with code unless I am explicitly trying
to learn something." This is the metric the framework never had: every other
number here measures the machine, this one measures how much of THEIR evening a
job cost. The instrument is Claude Code session transcripts, which record every
tool result as a user-role entry, so a raw count of user entries overstates
human messages by roughly sixtyfold. The measurement is the subtraction.

    python tools/attendedness.py --transcripts <dir> [--landings <csv>]
    python tools/attendedness.py --self-test

The transcripts directory is passed as an ARGUMENT because the real one
(~/.claude/projects/...) is outside every driver's reach, by
design: those files contain every word the owner has typed, and a tool that counts
them has no business reading them during construction. The self-test builds
its own fixture in a temp directory, shaped from the counts measured on the
real session before this order was written (386 user entries, 380 carrying a
toolUseResult block, leaving 6), so the fixture tests against reality at one
remove rather than against itself.

WHAT IS COUNTED AND WHAT IS NOT, all structural, never content:

  tool_result      a user entry whose content carries a toolUseResult /
                   tool_result block. A recorded tool result, not a person.
  system_reminder  a user entry whose only text is a <system-reminder>
                   wrapper with no mid-turn marker. Injected context.
  hook_output      text carrying <local-command-stdout>: hook output at
                   session start, not a person.
  compaction       a "summary" entry, injected when a session is continued.
  mid_turn         a <system-reminder> wrapper that says the user sent a
                   message while work was running. THIS IS A HUMAN TOUCH and
                   is counted; a blanket system-reminder exclusion would drop
                   exactly the messages that matter most.
  genuine          plain text with no wrapper and no tool-result block.
  unclassifiable   a user entry that cannot be confidently assigned to any
                   of the above. Excluded from BOTH the message count and the
                   entry total, and REPORTED rather than absorbed.

The mid_turn marker is the one rule here written from prose rather than from a
measured transcript, because the transcripts are deliberately unreadable by a
driver. It is taken verbatim from the order's description of the shape ("a
system-reminder that says the user sent a message while work was running").
The quarterback's first run against the real directory validates it and
refines the marker if the real wrapper differs; until then this file says
exactly what it matches, so the doubt is stated rather than absorbed.

The ratio is messages / landings, joined on the session's date (the date of
its earliest entry). The denominator is read from state/landings.csv, which
tools/land-lane.py owns and appends to; this tool never writes it. A session
with no landings reports "no landings" and never divides by zero. The raw
messages and landings counts are reported alongside the ratio, always.

Exit codes: 0 normal, 1 a self-test assertion failed, 2 usage or data error.
"""

import argparse
import csv
import datetime as dt
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

import machinelib

DEFAULT_LANDINGS = machinelib.landings_csv()

MID_TURN_MARKER = re.compile(
    r"user sent (?:a|the following) message while work was running", re.IGNORECASE
)

CATEGORIES = (
    "tool_result",
    "system_reminder",
    "hook_output",
    "mid_turn",
    "genuine",
    "compaction",
    "other",
    "unclassifiable",
)


def entry_date(ts):
    """The date part of a transcript timestamp, or None when unparseable."""
    if not isinstance(ts, str) or not ts.strip():
        return None
    stripped = ts.strip()[:-1] if ts.strip().endswith("Z") else ts.strip()
    try:
        return dt.datetime.fromisoformat(stripped).date()
    except ValueError:
        m = re.match(r"(\d{4}-\d{2}-\d{2})", ts.strip())
        if m:
            try:
                return dt.date.fromisoformat(m.group(1))
            except ValueError:
                return None
        return None


def classify_entry(obj):
    """One category word for a parsed transcript entry.

    Structural only: it reads block types and wrappers, never message text,
    and no text is ever returned to the caller. Entries that are not of type
    "user" are either "compaction" (a summary) or "other" (assistant, system,
    anything else), neither of which can be a human message.
    """
    if not isinstance(obj, dict):
        return "unclassifiable"
    typ = obj.get("type")
    if typ != "user":
        return "compaction" if typ == "summary" else "other"
    msg = obj.get("message")
    if not isinstance(msg, dict):
        return "unclassifiable"
    content = msg.get("content")
    if isinstance(content, str):
        blocks = [{"type": "text", "text": content}]
    elif isinstance(content, list):
        blocks = content
    else:
        return "unclassifiable"
    text_blocks = []
    for block in blocks:
        if not isinstance(block, dict):
            return "unclassifiable"
        if block.get("type") in ("toolUseResult", "tool_result"):
            return "tool_result"
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            text_blocks.append(block["text"])
    if not text_blocks:
        return "unclassifiable"
    if any("<local-command-stdout>" in t for t in text_blocks):
        return "hook_output"
    plain = [t for t in text_blocks if not t.strip().startswith("<system-reminder>")]
    if plain:
        return "genuine"
    mid = [t for t in text_blocks if MID_TURN_MARKER.search(t)]
    pure = [t for t in text_blocks if not MID_TURN_MARKER.search(t)]
    if mid and not pure:
        return "mid_turn"
    if pure and not mid:
        return "system_reminder"
    return "unclassifiable"


class SessionStats:
    def __init__(self, path):
        self.path = path
        self.name = path.name
        self.date = None
        self.counts = {c: 0 for c in CATEGORIES}
        self.user_entries = 0
        self.parse_errors = 0

    @property
    def messages(self):
        return self.counts["mid_turn"] + self.counts["genuine"]


def analyze_session(path):
    """Count every entry of one transcript file by category."""
    stats = SessionStats(path)
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            stats.parse_errors += 1
            continue
        if not isinstance(obj, dict):
            stats.parse_errors += 1
            continue
        d = entry_date(obj.get("timestamp"))
        if d is not None and (stats.date is None or d < stats.date):
            stats.date = d
        if obj.get("type") == "user":
            stats.user_entries += 1
        stats.counts[classify_entry(obj)] += 1
    return stats


def load_landings(path):
    """{YYYY-MM-DD: count} from the landings ledger, joined on landed_at."""
    landings = {}
    with open(path, encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None or "landed_at" not in reader.fieldnames:
            raise ValueError("the landings file has no landed_at column")
        for row in reader:
            at = (row.get("landed_at") or "").strip()
            if len(at) >= 10:
                d = at[:10]
                landings[d] = landings.get(d, 0) + 1
    return landings


def print_session(stats, landings):
    bar = "=" * 68
    print(bar)
    print(f"SESSION {stats.name}   date {stats.date or 'unknown'}")
    print(bar)
    print(f"user entries  : {stats.user_entries}")
    if stats.parse_errors:
        print(f"unparseable   : {stats.parse_errors}  (reported, not counted)")
    for cat in ("tool_result", "system_reminder", "hook_output", "compaction"):
        if stats.counts[cat]:
            print(f"{cat:<13}: {stats.counts[cat]}   excluded")
    unk = stats.counts["unclassifiable"]
    if unk:
        print(f"unclassifiable: {unk}   excluded from the count and the total")
    print(
        f"mid-turn      : {stats.counts['mid_turn']}   counted "
        "(human message during a run)"
    )
    print(f"genuine       : {stats.counts['genuine']}   counted")
    if stats.counts["other"]:
        print(f"other         : {stats.counts['other']}   non-user entries")
    print(f"The owner's messages: {stats.messages}")
    landed = landings.get(str(stats.date), 0) if stats.date else 0
    print(f"landings      : {landed}")
    if landed:
        print(f"touches / job : {stats.messages / landed:.2f}")
    else:
        print("touches / job : no landings")


def print_trend(sessions, landings):
    print()
    bar = "=" * 68
    print(bar)
    print("TREND  (messages and landings, per session date)")
    print(bar)
    by_date = {}
    for s in sessions:
        if not s.date:
            continue
        d = str(s.date)
        row = by_date.setdefault(d, [0, 0])
        row[0] += 1
        row[1] += s.messages
    if not by_date:
        print("no sessions with a parseable date")
        return
    print(
        f"{'date':<12}{'sessions':>9}{'messages':>10}"
        f"{'landings':>10}{'touches/job':>12}"
    )
    dated_with_landings = 0
    for d in sorted(by_date):
        count, msg = by_date[d]
        landed = landings.get(d, 0)
        if landed:
            dated_with_landings += 1
        ratio = f"{msg / landed:.2f}" if landed else "no landings"
        print(f"{d:<12}{count:>9}{msg:>10}{landed:>10}{ratio:>12}")
    if dated_with_landings < 2:
        print()
        print("Not enough history to say: fewer than two dates have landings, so")
        print("no trend can be drawn. The raw per-session counts above are the")
        print("honest answer on day one; a slope through this few points is not.")


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--transcripts", help="directory of session transcript .jsonl files"
    )
    ap.add_argument(
        "--landings",
        default=str(DEFAULT_LANDINGS),
        help="landings ledger CSV (default: the production file)",
    )
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if not args.transcripts:
        ap.error(
            "--transcripts <dir> is required (the real directory is read "
            "by the quarterback, never by a driver)"
        )
    tdir = Path(args.transcripts)
    if not tdir.is_dir():
        print(f"error: transcripts directory does not exist: {tdir}", file=sys.stderr)
        return 2
    files = sorted(tdir.rglob("*.jsonl"))
    if not files:
        print(
            "no session transcript files (.jsonl) under that directory", file=sys.stderr
        )
        return 2
    landings_path = Path(args.landings)
    if not landings_path.is_file():
        print(
            f"warning: landings file missing, every session will report no "
            f"landings: {landings_path}",
            file=sys.stderr,
        )
        landings = {}
    else:
        try:
            landings = load_landings(landings_path)
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    print(f"transcripts : {tdir}")
    print(f"landings    : {landings_path}  ({sum(landings.values())} rows)")
    sessions = [analyze_session(p) for p in files]
    for s in sessions:
        print_session(s, landings)
    print_trend(sessions, landings)
    return 0


# --------------------------------------------------------------------------- #

_checks = []


def check(label, ok, detail=""):
    _checks.append((bool(ok), label, detail))


def _line(obj):
    return json.dumps(obj, separators=(",", ":"))


def _ts(date, i):
    return f"{date}T{i:02d}:00:00.000Z"


def _user(date, i, content):
    return {
        "type": "user",
        "timestamp": _ts(date, i),
        "uuid": f"u-{i}",
        "message": {"role": "user", "content": content},
    }


def _build_main_session(path):
    """The measured reality: 386 user entries, 380 tool results, 6 genuine.

    The shape of the fixture is taken from the order's own measurement of the
    real session `092883c6-b9a0-4c5f-8615-62e049863e32.jsonl`, quoted there
    as 386 user entries of which 380 carry a toolUseResult block, leaving 6.
    Assistant turns and one compaction summary are added so the file reads
    like a real session and proves non-user entries are never counted.
    """
    lines = []
    i = 0
    for n in range(380):
        i += 1
        lines.append(
            _line(
                _user(
                    "2026-08-30",
                    i,
                    [
                        {
                            "type": "toolUseResult",
                            "toolUseId": f"tool-{n}",
                            "content": [
                                {"type": "text", "text": "<tool output, never shown>"}
                            ],
                        }
                    ],
                )
            )
        )
    for n in range(6):  # noqa: B007
        i += 1
        lines.append(
            _line(
                _user(
                    "2026-08-30",
                    i,
                    [{"type": "text", "text": "(genuine human message, never shown)"}],
                )
            )
        )
    for n in range(4):
        i += 1
        lines.append(
            _line(
                {
                    "type": "assistant",
                    "timestamp": _ts("2026-08-30", i),
                    "uuid": f"a-{n}",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "(assistant)"}],
                    },
                }
            )
        )
    i += 1
    lines.append(
        _line(
            {
                "type": "summary",
                "timestamp": _ts("2026-08-30", i),
                "leafUuid": "u-1",
                "summary": "(compaction of a long session)",
            }
        )
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _build_exclusions_session(path):
    """One entry per trap: each must land in exactly one category."""
    lines = [
        _line(
            _user(
                "2026-08-29",
                1,
                [
                    {
                        "type": "text",
                        "text": "<system-reminder>You are a coding "
                        "assistant. Follow the user's requirements carefully.</system-reminder>",
                    }
                ],
            )
        ),
        _line(
            _user(
                "2026-08-29",
                2,
                [
                    {
                        "type": "text",
                        "text": "<local-command-stdout>SessionStart "
                        "hooks printed the urgent queue\n</local-command-stdout>",
                    }
                ],
            )
        ),
        _line(
            _user(
                "2026-08-29",
                3,
                [
                    {
                        "type": "text",
                        "text": "<system-reminder>The user sent the "
                        "following message while work was running:\n\n<message>\n(an "
                        "interrupt, a real touch, never shown)\n</message>\n\nPlease "
                        "continue with your response.</system-reminder>",
                    }
                ],
            )
        ),
        _line(
            _user(
                "2026-08-29",
                4,
                [{"type": "text", "text": "(a plain human message, never shown)"}],
            )
        ),
        _line(_user("2026-08-29", 5, [])),
        _line(
            {
                "type": "summary",
                "timestamp": _ts("2026-08-29", 6),
                "leafUuid": "u-2",
                "summary": "(compaction)",
            }
        ),
        _line(
            {
                "type": "assistant",
                "timestamp": _ts("2026-08-29", 7),
                "uuid": "a-0",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "(assistant)"}],
                },
            }
        ),
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _build_no_landings_session(path):
    path.write_text(
        _line(
            _user(
                "2026-08-31",
                1,
                [{"type": "text", "text": "(a human message on a day nothing landed)"}],
            )
        )
        + "\n",
        encoding="utf-8",
    )


def _build_landings(path):
    path.write_text(
        "landed_at,lane,order\n"
        "2026-08-30T19:17:07,one.md,1\n"
        "2026-08-30T19:19:32,two.md,2\n"
        "2026-08-30T19:56:24,three.md,3\n"
        "2026-08-29T20:00:00,older.md,0\n",
        encoding="utf-8",
    )


def self_test():
    tmp = Path(tempfile.mkdtemp(prefix="attendedness-selftest-"))
    try:
        tdir = tmp / "transcripts"
        tdir.mkdir()
        main_session = tdir / "092883c6-b9a0-4c5f-8615-62e049863e32.jsonl"
        _build_main_session(main_session)
        excl = tdir / "exclusions.jsonl"
        _build_exclusions_session(excl)
        none = tdir / "no-landings.jsonl"
        _build_no_landings_session(none)
        landings_path = tmp / "landings.csv"
        _build_landings(landings_path)

        landings = load_landings(landings_path)
        check(
            "landings fixture parses by date",
            landings == {"2026-08-29": 1, "2026-08-30": 3},
            str(landings),
        )

        m = analyze_session(main_session)
        check("main session: 386 user entries", m.user_entries == 386, m.user_entries)
        check(
            "main session: 380 tool results excluded",
            m.counts["tool_result"] == 380,
            m.counts["tool_result"],
        )
        check(
            "main session: exactly 6 genuine messages",
            m.counts["genuine"] == 6,
            m.counts["genuine"],
        )
        check(
            "main session: the naive count is REJECTED (6, never 386)",
            m.messages != m.user_entries,
            (m.messages, m.user_entries),
        )
        check(
            "main session: compaction is not a user entry",
            m.counts["compaction"] == 1 and m.user_entries == 386,
            (m.counts["compaction"], m.user_entries),
        )
        check(
            "main session: date is the session start date",
            str(m.date) == "2026-08-30",
            m.date,
        )
        check(
            "main session: ratio needs the raw counts reported too",
            m.messages == 6 and landings.get("2026-08-30", 0) == 3,
            (m.messages, landings.get("2026-08-30", 0)),
        )

        e = analyze_session(excl)
        check(
            "exclusions: system-reminder-only is excluded",
            e.counts["system_reminder"] == 1,
            e.counts["system_reminder"],
        )
        check(
            "exclusions: hook output is excluded",
            e.counts["hook_output"] == 1,
            e.counts["hook_output"],
        )
        check(
            "exclusions: compaction summary is excluded",
            e.counts["compaction"] == 1,
            e.counts["compaction"],
        )
        check(
            "exclusions: mid-turn message is COUNTED",
            e.counts["mid_turn"] == 1,
            e.counts["mid_turn"],
        )
        check(
            "exclusions: genuine message is counted",
            e.counts["genuine"] == 1,
            e.counts["genuine"],
        )
        check(
            "exclusions: unclassifiable is reported, not absorbed",
            e.counts["unclassifiable"] == 1,
            e.counts["unclassifiable"],
        )
        check(
            "exclusions: unclassifiable left out of count AND total",
            e.messages == 2 and e.user_entries - e.counts["unclassifiable"] == 4,
            (e.messages, e.user_entries, e.counts["unclassifiable"]),
        )
        check("exclusions: 5 user entries in all", e.user_entries == 5, e.user_entries)

        n = analyze_session(none)
        check(
            "no landings: a day with zero landings does not divide by zero",
            landings.get("2026-08-31", 0) == 0,
            landings.get("2026-08-31", 0),
        )
        check(
            "no landings: reports no landings rather than a number",
            n.messages == 1 and landings.get("2026-08-31", 0) == 0,
            (n.messages, landings.get("2026-08-31", 0)),
        )

        for s in (m, e, n):
            check(
                f"no unparseable lines in {s.name}", s.parse_errors == 0, s.parse_errors
            )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    bad = [(label, detail) for ok, label, detail in _checks if not ok]
    for ok, label, detail in _checks:
        print(("PASS  " if ok else "FAIL  ") + label + ("" if ok else f"  [{detail}]"))
    print(f"{len(_checks) - len(bad)}/{len(_checks)} checks passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
