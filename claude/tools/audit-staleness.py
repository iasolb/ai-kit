#!/usr/bin/env python3
"""audit-staleness.py: flag queue claims the repository already contradicts.

Read-only reconciler. Reads queue/global.md, queue/inbox.md, queue/current.md
and queue/jobs/*.md cards (status pending/blocked/active), extracts every
claim, builds the small evidence bundle each claim already points at (its
memory-file citations, inbox.md's ## Done section, queue/current.md), and asks
a free model one bounded question per (claim, evidence) pair: does this
evidence show the claim is now stale? Writes a TOON report of only the flagged
pairs. Never edits anything it reads.

Standard library only.
"""

import argparse
import io
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

ZEN_URL = "https://opencode.ai/zen/v1/chat/completions"
# Zen sits behind Cloudflare, which answers urllib's default User-Agent with
# 403 "error code: 1010" before it ever looks at the key (measured
# 2026-08-23). Any explicit agent string clears it.
USER_AGENT = "curl/8.4.0"
# Read from the live /v1/models catalogue 2026-08-23: `ox-alpha-free` is not
# in it, and every id that IS free either trains on input or forbids
# confidential data, which this repo is. So the default is the paid
# zero-retention model, at fractions of a cent per pass.
# UNVERIFIED which provider prefix this path needs; left on a bare id that has
# a real run history rather than guessing a prefix here.
DEFAULT_MODEL = "gpt-5.6-luna"
EVIDENCE_CAP = 4000

# abspath, never resolve(): reached through a link, the checkout is the link's.
REPO = Path(os.path.abspath(__file__)).parents[1]
ARTIFACT_REL = "state/routines/staleness.toon"
LANDING = REPO.parent / "state"

STATUS_RE = re.compile(
    r"^status:\s*(pending|blocked|active)\s*$", re.MULTILINE | re.IGNORECASE
)
MEMORY_REF_RE = re.compile(r"\[\[([a-zA-Z0-9_-]+)\]\]|(memory/[a-zA-Z0-9_/-]+\.md)")
NUMBERED_RE = re.compile(r"^\d+\.\s")

SYSTEM_PROMPT = """You check whether a queue item's claim about being open, blocked, or waiting on the owner is still true, given a piece of evidence from the same repository. Reply with ONLY a JSON object, no markdown fence, exactly these keys: "stale" (boolean: true if the evidence shows the claim has since been answered, shipped, resolved, or superseded), "evidence" (one short quote or close paraphrase from the evidence text, empty string if stale is false), "date" (the date the evidence is dated, in YYYY-MM-DD form, or null if no date is present in the evidence). Never invent a date or quote that is not in the evidence text. If you are uncertain whether the claim is still open, answer stale=true: a wrong flag costs a human ten seconds to dismiss, a missed one costs a repeated question that has already been answered."""

USER_MESSAGE = (
    "Queue claim (%s):\n<claim>\n%s\n</claim>\n\nEvidence:\n<evidence>\n%s\n</evidence>"
)


def utc_now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_text(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def cap_text(text):
    if len(text) > EVIDENCE_CAP:
        return text[:EVIDENCE_CAP] + "\n...[truncated]"
    return text


def read_capped(path):
    return cap_text(read_text(path))


def extract_numbered_items(text):
    """Numbered items: a line matching ^\\d+\\.\\s starts one; each item is its
    headline line plus everything up to the next match or end of file."""
    lines = text.split("\n")
    starts = [i for i, ln in enumerate(lines) if NUMBERED_RE.match(ln)]
    items = []
    for n, start in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(lines)
        block = "\n".join(lines[start:end])
        items.append((lines[start], block))
    return items


def extract_section(text, heading):
    """Everything after the '## <heading>' line (prefix match, so a heading
    with a trailing annotation still resolves) up to the next '## ' line."""
    marker = "## " + heading
    lines = text.split("\n")
    start = None
    for i, ln in enumerate(lines):
        if ln.rstrip().startswith(marker):
            start = i + 1
            break
    if start is None:
        return ""
    end = len(lines)
    for i in range(start, len(lines)):
        if lines[i].startswith("## "):
            end = i
            break
    return "\n".join(lines[start:end])


def extract_all_sections(text):
    """(heading, body) for every '## ' subsection, split like extract_section."""
    lines = text.split("\n")
    sections = []
    heading = None
    start = None
    for i, ln in enumerate(lines):
        if ln.startswith("## "):
            if start is not None:
                sections.append((heading, "\n".join(lines[start:i])))
            heading = ln[3:].strip()
            start = i + 1
    if start is not None:
        sections.append((heading, "\n".join(lines[start:])))
    return sections


def extract_top_level_bullets(text):
    """Top-level bullets: lines starting '- ' at column 0, each taking its
    indented continuation lines with it."""
    claims = []
    cur = None
    for ln in text.split("\n"):
        if ln.startswith("- "):
            if cur is not None:
                claims.append("\n".join(cur).rstrip())
            cur = [ln]
        elif cur is not None:
            if ln.startswith(" ") or ln.startswith("\t") or not ln.strip():
                cur.append(ln)
            else:
                claims.append("\n".join(cur).rstrip())
                cur = None
    if cur is not None:
        claims.append("\n".join(cur).rstrip())
    return claims


def extract_memory_refs(text):
    """Deduplicated memory-file references in citation order: [[name]] and
    bare memory/... paths."""
    refs = []
    seen = set()
    for m in MEMORY_REF_RE.finditer(text):
        ref = "memory/%s.md" % m.group(1) if m.group(1) else m.group(2)
        if ref not in seen:
            seen.add(ref)
            refs.append(ref)
    return refs


def build_evidence(memory_refs, memory_dir, inbox_done, current_text):
    """Concatenated, each piece capped: cited memory files, inbox ## Done,
    then queue/current.md."""
    parts = []
    for ref in memory_refs:
        parts.append(read_capped(memory_dir / ref))
    parts.append(cap_text(inbox_done))
    parts.append(cap_text(current_text))
    return "\n".join(p for p in parts if p)


def collect_claims(args):
    """(source_label, headline, claim_text) triples, in source order."""
    claims = []
    for idx, (headline, full) in enumerate(
        extract_numbered_items(read_text(args.global_md)), start=1
    ):
        claims.append(("global.md item %d" % idx, headline, full))

    # Prefix match: any '## Waiting on <someone>' heading.
    waiting = extract_section(read_text(args.inbox_md), "Waiting on")
    for bullet in extract_top_level_bullets(waiting):
        claims.append(
            ("inbox.md Waiting on: %s" % bullet[:60], bullet.split("\n")[0], bullet)
        )

    for heading, body in extract_all_sections(read_text(args.current_md)):
        claims.append(("current.md: %s" % heading, heading, body))

    jobs_dir = Path(args.jobs_dir)
    if jobs_dir.is_dir():
        for card in sorted(jobs_dir.glob("*.md")):
            if card.name.startswith("_"):
                continue
            text = read_text(card)
            if STATUS_RE.search(text):
                claims.append((card.name, "", text))
    return claims


def load_key(args):
    if args.key_file:
        with open(args.key_file, encoding="utf-8") as fh:
            return fh.read().strip()
    return os.environ.get("ZEN_API_KEY")


def parse_verdict(content):
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in model reply")
    obj = json.loads(text[start : end + 1])
    stale = bool(obj.get("stale"))
    evidence = str(obj.get("evidence") or "").strip()
    date = obj.get("date")
    if isinstance(date, str):
        date = date.strip() or None
    else:
        date = None
    return {"stale": stale, "evidence": evidence, "date": date}


def request_staleness(key, model, source_label, claim_text, evidence_bundle):
    body = json.dumps(
        {
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": USER_MESSAGE
                    % (source_label, claim_text, evidence_bundle),
                },
            ],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        ZEN_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + key,
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return parse_verdict(data["choices"][0]["message"]["content"])


def build_finding(source_label, headline, claim_text, verdict):
    head = re.sub(r"\s+", " ", (headline or claim_text)).strip()[:80]
    date_str = verdict["date"] or "undated"
    line = "%s claims: %s -- contradicted by evidence dated %s: %s" % (
        source_label,
        head,
        date_str,
        verdict["evidence"],
    )
    return re.sub(r"\s+", " ", line).strip()


def render_report(
    checked, flagged, findings, model, produced_at, errors=(), unsupported=()
):
    errors = list(errors)
    unsupported = list(unsupported)
    rows = [
        'produced_at: "%s"' % produced_at,
        'producer: "tools/audit-staleness.py"',
        'model: "%s"' % model,
        'verdict: "%s"' % ("UNVERIFIED" if errors else "checked"),
        "counts:",
        "  checked: %d" % checked,
        "  flagged: %d" % flagged,
        "  unanswered: %d" % len(errors),
        "  discarded_no_evidence: %d" % len(unsupported),
        "findings[%d]:" % len(findings),
    ]
    rows += ["  " + f for f in findings]
    rows.append("unanswered[%d]:" % len(errors))
    rows += ["  " + e for e in errors]
    rows.append("discarded_no_evidence[%d]:" % len(unsupported))
    rows += ["  " + u for u in unsupported]
    if errors:
        rows.append(
            'note: "%d pair(s) never got an answer, so this pass proves '
            "nothing about them. flagged=0 here does NOT mean nothing is "
            'stale."' % len(errors)
        )
    return "\n".join(rows) + "\n"


def write_artifacts(args, text):
    for path_str in (args.out, args.landing_out):
        path = Path(path_str)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def run_pass(args, key):
    claims = collect_claims(args)
    inbox_done = extract_section(read_text(args.inbox_md), "Done")
    current_text = read_text(args.current_md)
    memory_dir = Path(args.memory_dir)
    checked = 0
    flagged = 0
    findings = []
    errors = []
    unsupported = []
    for source_label, headline, claim_text in claims:
        bundle = build_evidence(
            extract_memory_refs(claim_text), memory_dir, inbox_done, current_text
        )
        try:
            verdict = request_staleness(
                key, args.model, source_label, claim_text, bundle
            )
        except Exception as exc:
            # A pair that never got an answer was NOT checked. Counting it as
            # checked is what let a run where every single call failed print
            # "checked: 9, flagged: 0" and exit 0 (measured 2026-08-23).
            print("pair %s: %s" % (source_label, exc), file=sys.stderr)
            errors.append("%s: %s" % (source_label, exc))
            continue
        checked += 1
        if not verdict["stale"]:
            continue
        if not verdict["evidence"]:
            # "stale, because" with no because. Measured 2026-08-23: given a
            # thin bundle the model returned stale=true with an empty evidence
            # string for 7 of 9 claims, which is a rubber stamp, not a
            # finding. memory-integrity rule 2 applies to the instrument's own
            # output: a claim with no evidence carries no weight.
            print(
                "pair %s: stale with no evidence, discarded" % source_label,
                file=sys.stderr,
            )
            unsupported.append(source_label)
            continue
        flagged += 1
        findings.append(build_finding(source_label, headline, claim_text, verdict))
    return checked, flagged, findings, errors, unsupported


def self_test():
    failures = []
    checks_run = 0

    def check(name, cond):
        nonlocal checks_run
        checks_run += 1
        if not cond:
            failures.append(name)

    calls = []
    fail_mode = []
    bare_mode = []

    def fake_urlopen(req, timeout=None):
        calls.append(req)
        if fail_mode:
            raise urllib.error.HTTPError(
                ZEN_URL, 403, "Forbidden", {}, io.BytesIO(b"error code: 1010")
            )
        if bare_mode:
            resp = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"stale": True, "evidence": "", "date": None}
                            )
                        }
                    }
                ]
            }
            return io.BytesIO(json.dumps(resp).encode("utf-8"))
        payload = json.loads(req.data.decode("utf-8"))
        user = payload["messages"][1]["content"]
        if "global.md item 1" in user:
            verdict = {
                "stale": True,
                "evidence": "settled, ship it",
                "date": "2026-08-19",
            }
        elif "pending-card.md" in user:
            verdict = {
                "stale": True,
                "evidence": "dated resolution",
                "date": "2026-08-20",
            }
        else:
            verdict = {"stale": False, "evidence": "", "date": None}
        resp = {"choices": [{"message": {"content": json.dumps(verdict)}}]}
        return io.BytesIO(json.dumps(resp).encode("utf-8"))

    real_urlopen = urllib.request.urlopen
    urllib.request.urlopen = fake_urlopen
    old_env = os.environ.get("ZEN_API_KEY")
    os.environ["ZEN_API_KEY"] = "self-test-key"
    try:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            memory = tmp / "memory"
            memory.mkdir()
            jobs = tmp / "jobs"
            jobs.mkdir()
            (memory / "testarc.md").write_text(
                "The owner answered 2026-08-19: settled, ship it.\n", encoding="utf-8"
            )
            (memory / "testarc2.md").write_text(
                "Still being designed; nothing settled.\n", encoding="utf-8"
            )
            (tmp / "inbox.md").write_text(
                "# Inbox\n\n## Done\n\n- DONE 2026-08-19: testarc is settled.\n",
                encoding="utf-8",
            )
            (tmp / "current.md").write_text(
                "# Current\n\nNothing in flight.\n", encoding="utf-8"
            )

            out1 = tmp / "out1.toon"
            out2 = tmp / "landing1.toon"
            common = [
                "--inbox-md",
                str(tmp / "inbox.md"),
                "--current-md",
                str(tmp / "current.md"),
                "--jobs-dir",
                str(jobs),
                "--memory-dir",
                str(memory),
                "--out",
                str(out1),
                "--landing-out",
                str(out2),
                "--model",
                "test-model",
            ]

            (tmp / "global.md").write_text(
                "# Global\n\n"
                "1. Decision on testarc is still open. See [[testarc]].\n"
                "2. Decision on testarc2 is still open. See [[testarc2]].\n",
                encoding="utf-8",
            )
            calls.clear()
            rc = main(common + ["--global-md", str(tmp / "global.md")])
            check("run 1 exits 0", rc == 0)
            check("run 1 sent exactly two pairs", len(calls) == 2)
            text1 = out1.read_text(encoding="utf-8")
            check("run 1 checked == 2", re.search(r"checked: 2", text1) is not None)
            check("run 1 flagged == 1", re.search(r"flagged: 1", text1) is not None)
            check("testarc finding present", "global.md item 1 claims:" in text1)
            check("finding carries dated evidence", "dated 2026-08-19" in text1)
            check("testarc2 pair not flagged", "global.md item 2 claims:" not in text1)

            (tmp / "global.md").write_text(
                "# Global\n\n"
                "1. Decision on testarc is still open. See [[testarc]].\n"
                "2. Decision on testarc2 is still open. See [[testarc2]].\n"
                "3. A claim with no memory file behind it.\n",
                encoding="utf-8",
            )
            calls.clear()
            rc = main(common + ["--global-md", str(tmp / "global.md")])
            check("run 2 exits 0", rc == 0)
            item3_reqs = [r for r in calls if b"global.md item 3" in r.data]
            check("no-ref claim produces exactly one model call", len(item3_reqs) == 1)
            if item3_reqs:
                user3 = json.loads(item3_reqs[0].data.decode("utf-8"))["messages"][1][
                    "content"
                ]
                check(
                    "no-ref claim bundle omits memory files",
                    "settled, ship it" not in user3,
                )
                check(
                    "no-ref claim bundle includes inbox Done piece",
                    "testarc is settled" in user3,
                )
                check(
                    "no-ref claim bundle includes current.md piece",
                    "Nothing in flight" in user3,
                )
            text2 = out1.read_text(encoding="utf-8")
            check("run 2 checked == 3", re.search(r"checked: 3", text2) is not None)

            (jobs / "done-card.md").write_text(
                "---\njob: done-card\nstatus: done\nmode: direct\n"
                "commit: allowed\ncreated: 2026-08-19\n---\n# Done\n",
                encoding="utf-8",
            )
            (jobs / "pending-card.md").write_text(
                "---\njob: pending-card\nstatus: pending\nmode: direct\n"
                "commit: allowed\ncreated: 2026-08-19\n---\n# Pending\n",
                encoding="utf-8",
            )
            calls.clear()
            rc = main(common + ["--global-md", str(tmp / "global.md")])
            check("run 3 exits 0", rc == 0)
            done_reqs = [r for r in calls if b"Queue claim (done-card.md)" in r.data]
            check("done-status card produces zero model calls", len(done_reqs) == 0)
            text3 = out1.read_text(encoding="utf-8")
            check("run 3 checked == 4", re.search(r"checked: 4", text3) is not None)
            check("run 3 flagged == 2", re.search(r"flagged: 2", text3) is not None)
            check(
                "pending card flagged under its filename",
                "pending-card.md claims:" in text3,
            )
            check(
                "--out and --landing-out byte-identical",
                out1.read_bytes() == out2.read_bytes(),
            )
            check(
                "every request carries a User-Agent",
                all(any(k.lower() == "user-agent" for k in r.headers) for r in calls),
            )

            # A pass where the model never answered must not read like a clean
            # pass. This is the 2026-08-23 fault: nine 403s, "flagged: 0",
            # exit 0.
            out4 = tmp / "out4.toon"
            fail_mode.append(True)
            calls.clear()
            rc = main(
                common[: common.index("--out")]
                + [
                    "--out",
                    str(out4),
                    "--landing-out",
                    str(tmp / "landing4.toon"),
                    "--model",
                    "test-model",
                    "--global-md",
                    str(tmp / "global.md"),
                ]
            )
            fail_mode.clear()
            text4 = out4.read_text(encoding="utf-8")
            check("all-failed run exits non-zero", rc != 0)
            check("all-failed run exits 5", rc == 5)
            check(
                "all-failed run checked == 0",
                re.search(r"checked: 0", text4) is not None,
            )
            check(
                "all-failed run reports unanswered pairs",
                re.search(r"unanswered: [1-9]", text4) is not None,
            )
            check(
                "all-failed run verdict is UNVERIFIED", 'verdict: "UNVERIFIED"' in text4
            )
            check(
                "all-failed run says flagged=0 proves nothing",
                "does NOT mean nothing is stale" in text4,
            )
            check("all-failed run records the transport error", "403" in text4)

            # A "stale" verdict carrying no evidence is a rubber stamp, and it
            # must never reach the findings list.
            out5 = tmp / "out5.toon"
            bare_mode.append(True)
            calls.clear()
            rc = main(
                common[: common.index("--out")]
                + [
                    "--out",
                    str(out5),
                    "--landing-out",
                    str(tmp / "landing5.toon"),
                    "--model",
                    "test-model",
                    "--global-md",
                    str(tmp / "global.md"),
                ]
            )
            bare_mode.clear()
            text5 = out5.read_text(encoding="utf-8")
            check(
                "evidence-free stale verdicts flag nothing",
                re.search(r"flagged: 0", text5) is not None,
            )
            check(
                "evidence-free stale verdicts are counted as discarded",
                re.search(r"discarded_no_evidence: [1-9]", text5) is not None,
            )
            check("evidence-free run still exits 0", rc == 0)
            check("evidence-free run writes no findings", "findings[0]:" in text5)

            os.environ.pop("ZEN_API_KEY", None)
            calls.clear()
            rc = main(
                [
                    "--global-md",
                    str(tmp / "global.md"),
                    "--inbox-md",
                    str(tmp / "inbox.md"),
                    "--current-md",
                    str(tmp / "current.md"),
                    "--jobs-dir",
                    str(jobs),
                    "--memory-dir",
                    str(memory),
                    "--out",
                    str(tmp / "x1.toon"),
                    "--landing-out",
                    str(tmp / "x2.toon"),
                ]
            )
            check("missing key exits 4", rc == 4)
            check("no network on missing key", len(calls) == 0)
            check(
                "missing key wrote no artifacts",
                not (tmp / "x1.toon").exists() and not (tmp / "x2.toon").exists(),
            )
    finally:
        urllib.request.urlopen = real_urlopen
        if old_env is None:
            os.environ.pop("ZEN_API_KEY", None)
        else:
            os.environ["ZEN_API_KEY"] = old_env

    if failures:
        for name in failures:
            print("FAIL: " + name, file=sys.stderr)
        print(
            "self-test: %d checks ran, %d failure(s)" % (checks_run, len(failures)),
            file=sys.stderr,
        )
        return 1
    print("self-test: %d checks passed" % checks_run)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--global-md", default=str(REPO / "queue" / "global.md"))
    parser.add_argument("--inbox-md", default=str(REPO / "queue" / "inbox.md"))
    parser.add_argument("--current-md", default=str(REPO / "queue" / "current.md"))
    parser.add_argument("--jobs-dir", default=str(REPO / "queue" / "jobs"))
    parser.add_argument("--memory-dir", default=str(REPO / "memory"))
    parser.add_argument("--out", default=str(REPO / ARTIFACT_REL))
    parser.add_argument(
        "--landing-out", default=str(LANDING / "routines" / "staleness.toon")
    )
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--key-file")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()

    key = load_key(args)
    if not key:
        print("no key configured: set ZEN_API_KEY or pass --key-file", file=sys.stderr)
        return 4

    checked, flagged, findings, errors, unsupported = run_pass(args, key)
    text = render_report(
        checked, flagged, findings, args.model, utc_now(), errors, unsupported
    )
    write_artifacts(args, text)
    print("counts:")
    print("  checked: %d" % checked)
    print("  flagged: %d" % flagged)
    print("  unanswered: %d" % len(errors))
    print("  discarded_no_evidence: %d" % len(unsupported))
    for f in findings:
        print("  " + f)
    print("artifact: %s" % args.out)
    if errors:
        # Silence and success must never look alike: a pass that could not
        # reach the model is UNVERIFIED, not clean.
        print("UNVERIFIED: %d pair(s) never answered" % len(errors), file=sys.stderr)
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main())
