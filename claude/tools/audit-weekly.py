#!/usr/bin/env python3
"""Deterministic weekly-review audit. Zero model calls, stdlib only.

Counts and lists; never summarises or judges the week's work. Anything
needing judgement is a finding for a person, not a sentence written here.
Observer, never a gate: writes state/routines/weekly-review.toon and exits 0
even with findings. --self-test proves the checks against its own temporary
fixture (a real throwaway git repo, so tick revs have a HEAD to resolve
against) and is the only mode permitted to exit nonzero.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

CHECKS = [
    "queue_truth",
    "stale_claims",
    "unlanded_lanes",
    "stale_seen_ticks",
    "report_freshness",
]
ARTIFACT_REL = "state/routines/weekly-review.toon"


def default_out(root):
    """The artifact goes to the LANDING ZONE beside the repo (`state/`),
    which is what n8n mounts as /state and brief.py reads. Fixed 2026-10-11: it
    was <repo>/state, a folder nothing reads, so the review ran unseen."""
    return Path(root).parent / ARTIFACT_REL


MAX_SCAN_BYTES = 2 * 1024 * 1024
CLAIM_MAX_AGE = timedelta(hours=24)
FM_KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*):\s*(.*)$")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
CLAIM_TS_FORMATS = (
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
)
TICK_RE = re.compile(r"^-\s*\[[xX ]\].*?\brev\s+([0-9a-fA-F]{7,40})\b")


def utc_now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_frontmatter(text):
    """Returns {key_lower: (value, lineno)} for the leading --- block."""
    fm = {}
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return fm
    for lineno, line in enumerate(lines[1:], 2):
        if line.strip() in ("---", "..."):
            break
        m = FM_KEY_RE.match(line)
        if m:
            fm[m.group(1).lower()] = (m.group(2).strip(), lineno)
    return fm


def load_cards(root):
    """Top-level queue/jobs/*.md cards only; _template.md skipped."""
    cards = []
    jobs_dir = Path(root) / "queue" / "jobs"
    if not jobs_dir.is_dir():
        return cards
    root_resolved = Path(root).resolve()
    for path in sorted(jobs_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".md":
            continue
        if path.name.lower() == "_template.md":
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        cards.append(
            {
                "path": path.resolve().relative_to(root_resolved).as_posix(),
                "fm": parse_frontmatter(text),
            }
        )
    return cards


def _field(fm, key):
    return fm.get(key, ("", 0))


def _status_word(fm):
    value, _ = _field(fm, "status")
    parts = value.split(None, 1)
    return parts[0].lower() if parts else ""


def check_queue_truth(cards):
    findings = []
    statuses = {}
    for card in cards:
        word = _status_word(card["fm"])
        key = word or "(none)"
        statuses[key] = statuses.get(key, 0) + 1
        _, status_line = _field(card["fm"], "status")
        emailed, _ = _field(card["fm"], "emailed")
        m = DATE_RE.search(emailed)
        if word == "done" and m:
            findings.append(
                {
                    "check": "queue_truth",
                    "path": card["path"],
                    "line": status_line,
                    "detail": "done+emailed (%s) card still at queue/jobs "
                    "top level; archiving deletes it (git keeps it)" % m.group(0),
                }
            )
    return findings, statuses


def check_stale_claims(cards, now):
    findings = []
    for card in cards:
        if _status_word(card["fm"]) != "active":
            continue
        raw, lineno = _field(card["fm"], "claimed-at")
        if not raw:
            continue
        claimed = None
        for fmt in CLAIM_TS_FORMATS:
            try:
                claimed = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
        if claimed is None or now - claimed <= CLAIM_MAX_AGE:
            continue
        findings.append(
            {
                "check": "stale_claims",
                "path": card["path"],
                "line": lineno,
                "detail": "active claim from %s is older than 24h; dead "
                "session's lock" % claimed.strftime("%Y-%m-%d %H:%M"),
            }
        )
    return findings


def check_unlanded_lanes(root):
    findings = []
    orders_dir = Path(root) / "queue" / "orders"
    if not orders_dir.is_dir():
        return findings
    root_resolved = Path(root).resolve()
    for path in sorted(orders_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".md":
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lane, lineno = parse_frontmatter(text).get("lane", ("", 0))
        lane = lane.strip()
        if not lane:
            continue
        target = Path(os.path.normpath(os.path.join(str(root_resolved), lane)))
        if target.is_dir():
            findings.append(
                {
                    "check": "unlanded_lanes",
                    "path": path.resolve().relative_to(root_resolved).as_posix(),
                    "line": lineno,
                    "detail": "order lane %s still exists; lane never landed "
                    "and its worktree is unfinished work that looks "
                    "finished" % target.as_posix(),
                }
            )
    return findings


def markdown_files(root):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for fn in filenames:
            p = Path(dirpath) / fn
            if p.suffix.lower() != ".md":
                continue
            try:
                if p.stat().st_size > MAX_SCAN_BYTES:
                    continue
            except OSError:
                continue
            out.append(p)
    return sorted(out)


def git_head_ok(root):
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            timeout=60,
        )
        return proc.returncode == 0
    except Exception:
        return False


def tick_is_ancestor(root, rev):
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "merge-base", "--is-ancestor", rev, "HEAD"],
            capture_output=True,
            timeout=60,
        )
        return proc.returncode == 0
    except Exception:
        return False


def check_stale_seen_ticks(root, git_ok):
    findings = []
    if not git_ok:
        return findings
    cache = {}
    for path in markdown_files(root):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        section = None
        rel = path.relative_to(Path(root)).as_posix()
        # A finished card under done/ is history: its old ticks are not a
        # live claim, and all 8 findings on 2026-10-11 were those.
        if "/done/" in "/" + rel:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if line.startswith("#"):
                section = line.lstrip("#").strip().lower()
                continue
            if section != "seen":
                continue
            m = TICK_RE.match(line.strip())
            if not m:
                continue
            rev = m.group(1).lower()
            if rev not in cache:
                cache[rev] = tick_is_ancestor(root, rev)
            if not cache[rev]:
                findings.append(
                    {
                        "check": "stale_seen_ticks",
                        "path": rel,
                        "line": lineno,
                        "detail": "tick rev %s is not an ancestor of HEAD" % rev,
                    }
                )
    return findings


def check_report_freshness(root, now):
    reports_dir = Path(root) / "reports"
    newest_path = None
    newest_mtime = None
    if reports_dir.is_dir():
        for dirpath, dirnames, filenames in os.walk(reports_dir):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            for fn in filenames:
                p = Path(dirpath) / fn
                try:
                    mtime = p.stat().st_mtime
                except OSError:
                    continue
                if newest_mtime is None or mtime > newest_mtime:
                    newest_mtime = mtime
                    newest_path = p
    if newest_path is None:
        return (
            [
                {
                    "check": "report_freshness",
                    "path": "reports",
                    "line": 0,
                    "detail": "no report files found under reports/",
                }
            ],
            None,
            None,
        )
    age_days = int(max(0.0, now.timestamp() - newest_mtime) // 86400)
    rel = newest_path.relative_to(Path(root)).as_posix()
    return [], rel, age_days


def run_audit(root, cards=None, now=None):
    root = Path(root)
    now = now or datetime.now()
    if cards is None:
        cards = load_cards(root)
    truth_findings, statuses = check_queue_truth(cards)
    fresh_findings, newest_report, newest_age = check_report_freshness(root, now)
    findings = []
    findings += truth_findings
    findings += check_stale_claims(cards, now)
    findings += check_unlanded_lanes(root)
    findings += check_stale_seen_ticks(root, git_head_ok(root))
    findings += fresh_findings
    counts = {c: sum(1 for f in findings if f["check"] == c) for c in CHECKS}
    return {
        "produced_at": utc_now(),
        "counts": counts,
        "findings": findings,
        "statuses": statuses,
        "cards_scanned": len(cards),
        "newest_report": newest_report,
        "newest_report_age_days": newest_age,
    }


def render_toon(report):
    """The report as TOON, encoded by the one sanctioned encoder.

    CONVERTED 2026-09-16 off a hand-built version that joined tabular rows with
    commas, so any `detail` containing a comma split its own row silently.
    Rule: `rules/shared/dev-practices.md`, "NEVER HAND-BUILD A .toon FILE".
    """
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from toon import encode

    data = {
        "produced_at": report["produced_at"],
        "newest_report": report["newest_report"],
    }
    if report["newest_report"] is not None:
        data["newest_report_age_days"] = report["newest_report_age_days"]
    data["cards_scanned"] = report["cards_scanned"]
    data["cards_by_status"] = [
        {"status": s, "total": n} for s, n in sorted(report["statuses"].items())
    ]
    data["total_findings"] = len(report["findings"])
    data["counts"] = [{"check": c, "total": report["counts"][c]} for c in CHECKS]
    data["findings"] = [
        {
            "check": f["check"],
            "path": f["path"],
            "line": f["line"],
            "detail": f["detail"],
        }
        for f in report["findings"]
    ]
    return encode(data) + "\n"


def summarize(report):
    lines = ["audit-weekly: %d finding(s)" % len(report["findings"])]
    for c in CHECKS:
        lines.append("  %-18s %d" % (c, report["counts"][c]))
    if report["newest_report"] is not None:
        lines.append(
            "  %-18s %s (%d days old)"
            % (
                "newest_report",
                report["newest_report"],
                report["newest_report_age_days"],
            )
        )
    for f in report["findings"]:
        lines.append("  %s %s:%d %s" % (f["check"], f["path"], f["line"], f["detail"]))
    return "\n".join(lines)


def self_test():
    base = Path(tempfile.mkdtemp(prefix="audit-weekly-selftest-"))
    fx = base / "repo"
    unknown_rev = "deadbeefcafe123"
    try:
        (fx / "queue" / "jobs" / "done").mkdir(parents=True)
        (fx / "queue" / "orders").mkdir(parents=True)
        (fx / "state" / "routines").mkdir(parents=True)
        (fx / "reports").mkdir(parents=True)
        (base / "worktrees" / "selftest-lane").mkdir(parents=True)

        def git(*args):
            return subprocess.run(
                ["git", "-C", str(fx)] + list(args), capture_output=True
            )

        git("init", "-q")
        git("config", "user.name", "selftest")
        git("config", "user.email", "selftest@example.com")
        (fx / "README.md").write_text("fixture\n", encoding="utf-8")
        git("add", "README.md")
        git("commit", "-q", "-m", "init")
        head = git("rev-parse", "HEAD").stdout.decode().strip()

        def card(name, body):
            (fx / "queue" / "jobs" / name).write_text(body, encoding="utf-8")

        now = datetime.now()
        stale_ts = (now - timedelta(days=2)).strftime("%Y-%m-%d %H:%M")
        fresh_ts = (now - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M")

        card(
            "_template.md",
            "---\norder: 89\nstatus: done\nemailed: 2026-08-21\n---\nt\n",
        )
        card(
            "card-done-emailed.md",
            "---\norder: 90\nstatus: done\nemailed: 2026-08-21\n---\nb\n",
        )
        card(
            "card-done-unmailed.md",
            "---\norder: 91\nstatus: done\nemailed: no\n---\nb\n",
        )
        card(
            "card-active-stale.md",
            "---\norder: 92\nstatus: active\nclaimed-at: %s\n---\nb\n" % stale_ts,
        )
        card(
            "card-active-fresh.md",
            "---\norder: 93\nstatus: active\nclaimed-at: %s\n---\nb\n" % fresh_ts,
        )
        (fx / "queue" / "orders" / "order-lane-exists.md").write_text(
            "---\norder: 94\nlane: ../worktrees/selftest-lane\n---\nb\n",
            encoding="utf-8",
        )
        (fx / "queue" / "orders" / "order-lane-gone.md").write_text(
            "---\norder: 95\nlane: ../worktrees/selftest-gone\n---\nb\n",
            encoding="utf-8",
        )
        (fx / "notes.md").write_text(
            "# fixture notes\n\n## Seen\n"
            "- [x] pc 2026-08-22 06:00 rev %s\n"
            "- [x] mac 2026-08-22 06:00 rev %s\n" % (unknown_rev, head[:12]),
            encoding="utf-8",
        )
        (fx / "queue" / "jobs" / "done" / "old-card.md").write_text(
            "# old card\n\n## Seen\n- [x] pc 2026-08-01 06:00 rev %s\n" % unknown_rev,
            encoding="utf-8",
        )
        (fx / "reports" / "fresh-report.md").write_text("# r\n", encoding="utf-8")

        report = run_audit(fx)
        artifact = render_toon(report)
        failures = []

        def expect(cond, label):
            if not cond:
                failures.append(label)

        expect(
            report["counts"]["queue_truth"] == 1,
            "expected 1 done+emailed card outside done/, got %d"
            % report["counts"]["queue_truth"],
        )
        expect(
            any(f["path"].endswith("card-done-emailed.md") for f in report["findings"]),
            "planted done+emailed card not named",
        )
        expect(
            not any("_template.md" in f["path"] for f in report["findings"]),
            "_template.md was scanned despite the skip rule",
        )
        expect(
            not any("card-done-unmailed.md" in f["path"] for f in report["findings"]),
            "done-without-email card was flagged",
        )
        expect(
            report["statuses"].get("done") == 2
            and report["statuses"].get("active") == 2,
            "frontmatter status counts wrong: %r" % report["statuses"],
        )
        expect(
            report["counts"]["stale_claims"] == 1,
            "expected 1 stale claim, got %d" % report["counts"]["stale_claims"],
        )
        expect(
            any(f["path"].endswith("card-active-stale.md") for f in report["findings"]),
            "planted stale active claim not named",
        )
        expect(
            not any("card-active-fresh.md" in f["path"] for f in report["findings"]),
            "fresh claim was flagged",
        )
        expect(
            report["counts"]["unlanded_lanes"] == 1,
            "expected 1 unlanded lane, got %d" % report["counts"]["unlanded_lanes"],
        )
        expect(
            any(
                "selftest-lane" in f["detail"] and "selftest-gone" not in f["detail"]
                for f in report["findings"]
            ),
            "existing lane dir not flagged",
        )
        expect(
            not any("selftest-gone" in f["detail"] for f in report["findings"]),
            "nonexistent lane dir was flagged",
        )
        expect(
            report["counts"]["stale_seen_ticks"] == 1,
            "expected 1 stale Seen tick, got %d" % report["counts"]["stale_seen_ticks"],
        )
        expect(
            any(unknown_rev in f["detail"] for f in report["findings"]),
            "unknown-rev tick not flagged",
        )
        expect(
            not any(head[:12] in f["detail"] for f in report["findings"]),
            "HEAD-rev tick was flagged as stale",
        )
        expect(
            report["counts"]["report_freshness"] == 0,
            "fresh report was flagged: %r" % report["findings"],
        )
        expect(
            report["newest_report"] == "reports/fresh-report.md"
            and report["newest_report_age_days"] == 0,
            "newest report data wrong: %r/%r"
            % (report["newest_report"], report["newest_report_age_days"]),
        )
        expect(
            "produced_at:" in artifact and "findings[4]" in artifact,
            "artifact missing required TOON keys",
        )

        empty = {
            "produced_at": utc_now(),
            "counts": {c: 0 for c in CHECKS},
            "findings": [],
            "statuses": {},
            "cards_scanned": 0,
            "newest_report": None,
            "newest_report_age_days": None,
        }
        expect(
            render_toon(empty).startswith("produced_at:"),
            "zero-findings artifact does not render",
        )
        expect(
            default_out(Path("/x/ai-memory-bank"))
            == Path("/x/state/routines/weekly-review.toon"),
            "default artifact is not in the landing zone beside the repo",
        )

        if failures:
            print("SELF-TEST FAILED:")
            for f in failures:
                print("  - %s" % f)
            return 1
        print(
            "self-test PASS: 5 checks, planted findings found, "
            "controls clean, zero-findings artifact renders, "
            "artifact lands in the landing zone"
        )
        return 0
    finally:
        shutil.rmtree(base, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", help="repository root (default: this repo)")
    ap.add_argument(
        "--out",
        help="artifact path (default: <root>/../state/routines/weekly-review.toon)",
    )
    ap.add_argument(
        "--self-test",
        action="store_true",
        help="run the throwaway-fixture self-test and exit",
    )
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    root = (
        Path(args.root).resolve()
        if args.root
        else Path(os.path.abspath(__file__)).parents[1]
    )
    report = run_audit(root)
    out = Path(args.out) if args.out else default_out(root)
    out.parent.mkdir(parents=True, exist_ok=True)
    artifact = render_toon(report)
    out.write_text(artifact, encoding="utf-8")
    print(summarize(report))
    print("artifact: %s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
