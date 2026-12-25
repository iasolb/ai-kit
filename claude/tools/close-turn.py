#!/usr/bin/env python3
"""close-turn.py: mechanical end of a turn. Reports the judgement half.

Design: docs/n8n-config-design.md surface 2. Host-side.
Steps in order: converge, conflict-marker check, queue drift,
archive candidates, lint, read-only observers, branch check, commit by
pathspec, push check, report.

Standard library only. No .venv dependency.
"""

from __future__ import annotations

import argparse
import glob as globmod
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from machinelib import interpreter, machine_branch, state_dir

# abspath, never resolve(): reached through a link, the checkout is the link's.
REPO = Path(os.path.abspath(__file__)).parent.parent

# The interpreter that is running THIS script, so the lint step works on every
# machine. One definition lives in tools/machinelib.py; this file imports it
# rather than carrying a second copy (rules/shared/memory-integrity.md rule 3).
PYTHON = interpreter()

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def sh(cmd, cwd=None, timeout=60):
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=cwd,
        )
        return proc.returncode, (proc.stdout or ""), (proc.stderr or "")
    except Exception as e:
        return 1, "", str(e)


def repo_branch(repo: Path) -> str:
    rc, out, _ = sh(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"])
    return out.strip() if rc == 0 else ""


def parse_frontmatter_status(path: Path):
    """Return (status, emailed) from frontmatter only. None if no frontmatter."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, None
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return None, None
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return None, None
    fm = "\n".join(lines[1:end])
    m = re.search(r"^status:\s*(\w+)", fm, re.MULTILINE | re.IGNORECASE)
    status = m.group(1).lower().strip() if m else None
    m2 = re.search(r"^emailed:\s*(.+)", fm, re.MULTILINE | re.IGNORECASE)
    emailed = m2.group(1).strip() if m2 else ""
    # strip quotes
    emailed = emailed.strip('"').strip("'").strip()
    return status, emailed


def discover_cards(root: Path):
    """Glob queue/jobs/*.md and queue/orders/*.md, skip _template.md and README.md."""
    cards = []
    for sub in ("queue/jobs", "queue/orders"):
        pattern = str(root / sub / "*.md")
        for p in globmod.glob(pattern):
            if os.path.basename(p) in ("_template.md", "README.md"):
                continue
            cards.append(Path(p))
    return sorted(cards)


def load_inbox_claims(root: Path):
    """Return inbox text or empty string."""
    inbox = root / "queue" / "inbox.md"
    if not inbox.is_file():
        return ""
    try:
        return inbox.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def drift_check(root: Path):
    """Compare frontmatter status vs inbox claims. Returns list of mismatch lines.

    Discovery, never enumeration: glob the directories.
    For each card, if inbox mentions the card's basename or job slug and
    contains a status word on the same line, that is the claimed status.
    Mismatch when claimed != real.
    """
    inbox_text = load_inbox_claims(root)
    inbox_lines = inbox_text.split("\n")
    mismatches = []
    for card in discover_cards(root):
        real, _ = parse_frontmatter_status(card)
        if real is None:
            continue
        # identifiers to search for in inbox: filename and job slug
        candidates = [card.name, card.stem]
        # also try job: value from frontmatter
        try:
            txt = card.read_text(encoding="utf-8", errors="replace")[:800]
            m = re.search(r"^job:\s*(\S+)", txt, re.MULTILINE)
            if m:
                candidates.append(m.group(1).strip())
        except OSError:
            pass
        claimed = None
        # search inbox lines for any candidate
        for line in inbox_lines:
            low = line.lower()
            for cand in candidates:
                cl = cand.lower()
                if cl in low:
                    # status is the word *after* the card identifier, not inside it
                    pos = low.find(cl)
                    rest = low[pos + len(cl) :]
                    sm = re.search(r"\b(pending|blocked|done|active)\b", rest)
                    if sm:
                        claimed = sm.group(1).lower()
                    else:
                        # fallback: if no status after, check whole line but skip the candidate occurrence
                        # e.g. inbox lists "pending: card-blocked" (status before name)
                        before = low[:pos]
                        sm2 = re.search(r"\b(pending|blocked|done|active)\b", before)
                        if sm2:
                            claimed = sm2.group(1).lower()
                    break
            if claimed is not None:
                break
        # Fallback: if inbox contains status words near card names with simpler heuristic
        # For fixture self-test, inbox may contain lines like "card-c.md: pending"
        # which above already catches because card name is in line.
        if claimed is not None and claimed != real:
            mismatches.append(f"{card.name}: inbox claims {claimed}, card is {real}")
    return mismatches


def archive_candidates(root: Path):
    """List cards status: done AND emailed: date (not 'no')."""
    cands = []
    for card in discover_cards(root):
        status, emailed = parse_frontmatter_status(card)
        if status != "done":
            continue
        if not emailed or emailed.lower() == "no":
            continue
        # emailed is a date-like value; consider any value with digit as real date
        if re.search(r"\d", emailed):
            cands.append(card)
    return sorted(cands)


def conflict_markers_in_file(path: Path):
    """Return list of (lineno, line) for conflict markers at line start."""
    hits = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return hits
    for i, line in enumerate(text.split("\n"), start=1):
        # Match lint's outer markers plus middle marker, but require boundary
        # to avoid flagging ================ test output or markdown underlines.
        # Spec says <<<<<<<, =======, >>>>>>> at line start; lint excludes
        # ======= for same reason. We include it but with strict boundary.
        if re.match(r"^(<{7}|>{7}|={7})(\s|$)", line):
            hits.append((i, line))
    return hits


def scan_conflict_markers(root: Path):
    """Scan tracked files (or all files in fixture). Returns list of (rel, lineno, line)."""
    results = []
    # Prefer git ls-files if repo has .git
    tracked = None
    if (root / ".git").exists():
        rc, out, _ = sh(["git", "-C", str(root), "ls-files"])
        if rc == 0 and out.strip():
            tracked = [root / p for p in out.splitlines() if p.strip()]
    if tracked is None:
        # fixture or non-git: walk filesystem
        tracked = []
        for dirpath, dirnames, filenames in os.walk(root):
            # skip .git
            if ".git" in dirnames:
                dirnames.remove(".git")
            # skip hidden dirs? not needed
            for fn in filenames:
                tracked.append(Path(dirpath) / fn)
    for p in tracked:
        # only text-like files; skip binary by extension filter but still check .md/.txt
        # spec says tracked text files; check all but limit to readable text
        if p.is_dir():
            continue
        # skip large binaries by extension
        if p.suffix.lower() in (
            ".png",
            ".jpg",
            ".jpeg",
            ".gif",
            ".webp",
            ".pdf",
            ".zip",
            ".exe",
            ".dll",
        ):
            continue
        hits = conflict_markers_in_file(p)
        for lineno, line in hits:
            try:
                rel = p.relative_to(root)
            except ValueError:
                rel = p
            results.append((str(rel).replace(os.sep, "/"), lineno, line))
    return results


def lint_check():
    """Run tools/lint.py with absolute interpreter, return exit code."""
    lint = REPO / "tools" / "lint.py"
    if not lint.is_file():
        return None, "tools/lint.py not found"
    rc, out, err = sh([PYTHON, str(lint)], timeout=120)
    combined = (out + "\n" + err).strip()
    return rc, combined


def branch_check(repo: Path):
    branch = repo_branch(repo)
    if not branch:
        return False, "cannot determine branch"
    expected = machine_branch()
    if branch != expected:
        return False, branch
    return True, branch


def do_converge(repo: Path, dry_run: bool):
    """Fetch and merge sibling machine branches. Returns report lines."""
    lines = []
    if dry_run:
        lines.append("converge: dry-run, would fetch and merge sibling branches")
        return lines, False
    rc, out, err = sh(["git", "-C", str(repo), "fetch"], timeout=60)
    if rc != 0:
        lines.append(f"converge: fetch failed rc={rc} {err.strip()[:200]}")
        return lines, False
    lines.append("converge: fetch ok")
    # sibling branches: windows, mac, phone (machine branches)
    # Also consider origin/<name> remotes
    current = repo_branch(repo)
    siblings = ["windows", "mac", "phone"]
    for sib in siblings:
        if sib == current:
            continue
        # check if origin/<sib> exists
        rc2, out2, _ = sh(
            ["git", "-C", str(repo), "rev-parse", "--verify", f"origin/{sib}"],
            timeout=15,
        )
        if rc2 != 0:
            continue
        # check if already merged (ancesto)
        rc3, _, _ = sh(
            [
                "git",
                "-C",
                str(repo),
                "merge-base",
                "--is-ancestor",
                f"origin/{sib}",
                "HEAD",
            ],
            timeout=15,
        )
        if rc3 == 0:
            lines.append(f"converge: origin/{sib} already merged")
            continue
        # attempt merge
        rc4, out4, err4 = sh(
            ["git", "-C", str(repo), "merge", "--no-edit", f"origin/{sib}"], timeout=60
        )
        combined = (out4 + err4).lower()
        if rc4 != 0 or "conflict" in combined:
            lines.append(f"converge: merge origin/{sib} produced conflict, STOP")
            # check markers
            markers = scan_conflict_markers(repo)
            if markers:
                for rel, ln, txt in markers[:5]:
                    lines.append(f"  marker {rel}:{ln} {txt[:60]}")
            return lines, True
        else:
            lines.append(f"converge: merged origin/{sib}")
    return lines, False


def do_commit(repo: Path, subject: str, paths, dry_run: bool, branch_ok: bool):
    lines = []
    if not subject:
        return lines
    if dry_run:
        lines.append(
            f'commit: dry-run, would commit -m "{subject}" -- {" ".join(paths) if paths else "(no paths)"}'
        )
        return lines
    if not branch_ok:
        lines.append(
            f"commit: REFUSED branch is not this machine's ({machine_branch()})"
        )
        return lines
    if not paths:
        # LOUD, because this was silent until 2026-08-31 and the silence cost
        # every session that trusted the documented invocation. Paths arrive
        # only after a literal `--`, which neither --help nor the quarterback
        # wrap-up mentioned, so `--commit "subject"` on its own printed a calm
        # "nothing to commit" and exited 0 with the work still uncommitted. A
        # session then either hand-committed (a manual intervention inside the
        # most normal routine there is, golden rule A3) or left it.
        #
        # It REFUSES rather than committing everything on purpose: several
        # sessions share this working tree, so a pathless commit would sweep up
        # whatever another one had staged. That is the exact thing pathspec
        # commits exist to prevent.
        lines.append(
            "commit: REFUSED, --commit was given no paths. Nothing was "
            "committed and the work is still in the working tree."
        )
        lines.append("  Paths go AFTER a literal `--`, which is easy to miss:")
        lines.append(
            f'    close-turn.py --commit "{subject}" -- queue/current.md tools/foo.py'
        )
        lines.append(
            '  Never widen this to "commit everything": another session shares '
            "this tree."
        )
        return lines
    # add untracked files
    for p in paths:
        full = repo / p if not os.path.isabs(p) else Path(p)
        # git ls-files --error-unmatch fails if untracked; use check
        rc, _, _ = sh(
            ["git", "-C", str(repo), "ls-files", "--error-unmatch", p], timeout=15
        )
        # A path gone from disk is the old side of a staged rename (an archived
        # order): the commit pathspec carries it, but there is nothing to add.
        if rc != 0 and full.exists():
            # untracked, add it
            rc2, out2, err2 = sh(["git", "-C", str(repo), "add", p], timeout=30)
            if rc2 != 0:
                lines.append(f"commit: git add {p} failed: {err2.strip()[:200]}")
            else:
                lines.append(f"commit: added untracked {p}")
    rc, out, err = sh(
        ["git", "-C", str(repo), "commit", "-m", subject, "--"] + list(paths),
        timeout=30,
    )
    if rc != 0:
        lines.append(f"commit: failed rc={rc} {err.strip()[:300]} {out.strip()[:300]}")
    else:
        lines.append(f"commit: ok {out.strip()[:200]}")
    return lines


def do_push_check(repo: Path, dry_run: bool):
    lines = []
    branch = repo_branch(repo)
    if not branch:
        lines.append("push: cannot determine branch")
        return lines
    # A branch with no origin/<branch> is NOT an error: it is unpublished, so a
    # push would CREATE it and publish every commit on it. The first version read
    # rc!=0 as "skip the check", which fired on every lane branch and turned the
    # one guard here into a no-op precisely when it mattered most.
    rc0, _, _ = sh(
        [
            "git",
            "-C",
            str(repo),
            "rev-parse",
            "--verify",
            "--quiet",
            f"refs/remotes/origin/{branch}",
        ],
        timeout=15,
    )
    upstream = rc0 == 0
    rng = f"origin/{branch}..{branch}" if upstream else f"origin/windows..{branch}"
    rc, out, err = sh(["git", "-C", str(repo), "log", rng, "--format=%an"], timeout=30)
    if rc != 0:
        # A check that cannot run REFUSES. Reporting "skip" here is under-reach:
        # nothing errors, nothing is verified, and the output reads as clearance.
        lines.append(f"push: REFUSED cannot compare {rng} rc={rc} {err.strip()[:160]}")
        return lines
    if not upstream:
        lines.append(
            f"push: branch '{branch}' has no upstream, a push would create it "
            f"and publish everything it carries beyond origin/windows"
        )
    authors = [a.strip() for a in out.splitlines() if a.strip()]
    if not authors:
        lines.append("push: no unpushed commits, nothing to publish")
        return lines
    # who is current user?
    rc2, out2, _ = sh(["git", "-C", str(repo), "config", "user.name"], timeout=15)
    me = out2.strip()
    foreign = [a for a in authors if me and a != me]
    # If no me configured, treat any multiple authors as foreign?
    # Spec: if any commit has an author this run did not create, report count and DO NOT push
    # We approximate by comparing to current user.name; if no user.name, be conservative
    if me and foreign:
        lines.append(
            f"push: REFUSED {len(foreign)} foreign commit(s) would be published (authors: {', '.join(sorted(set(foreign)))[:120]})"
        )
        lines.append("push: not pushing because git push has no pathspec")
        return lines
    if not me and len(set(authors)) > 1:
        lines.append(
            f"push: REFUSED multiple authors in unpushed commits: {', '.join(sorted(set(authors)))[:120]}"
        )
        return lines
    lines.append(
        f"push: {len(authors)} unpushed commit(s) by {', '.join(sorted(set(authors)))[:120]}, would push"
    )
    if dry_run:
        lines.append("push: dry-run, not pushing")
    else:
        lines.append(
            "push: dry-run check passed (real push is caller's later act; not pushing now)"
        )
    return lines


def do_archive(root: Path, do_move: bool, dry_run: bool):
    cands = archive_candidates(root)
    lines = []
    for c in cands:
        lines.append(f"archive: candidate {c.relative_to(root).as_posix()}")
    if not cands:
        return lines, cands
    if do_move and not dry_run:
        # ARCHIVING DELETES THE FILE (2026-10-15): git keeps a finished
        # card's text, and no done/ folder is made. Superseded, dated dead:
        # "a done card moves to queue/jobs/done/".
        has_git = (root / ".git").exists()
        for c in cands:
            # only queue/jobs cards
            if "queue/jobs" not in c.as_posix():
                lines.append(f"archive: skip {c.name} not in queue/jobs")
                continue
            try:
                if has_git:
                    rc, out, err = sh(
                        ["git", "-C", str(root), "rm", "-q", "--", str(c)]
                    )
                    if rc != 0:
                        lines.append(
                            f"archive: git rm failed for {c.name}: {err.strip()}"
                        )
                        continue
                else:
                    c.unlink()
                lines.append(f"archive: deleted {c.name} (git keeps it)")
            except OSError as e:
                lines.append(f"archive: failed to delete {c.name}: {e}")
    elif do_move and dry_run:
        lines.append("archive: dry-run, would delete candidates")
    else:
        lines.append("archive: list only (use --archive to delete)")
    return lines, cands


# ---------------------------------------------------------------------------
# routines: read-only observers (order 45)
# ---------------------------------------------------------------------------

# The landing zone beside the bank (machinelib.state_dir()), where the audits
# write and n8n reads. Was REPO / "state" until 2026-10-11, so `refreshed=`
# was always measured against a folder nothing wrote.
ROUTINES_DIR = state_dir() / "routines"


def build_routine_commands():
    """Observer commands in fixed order.

    Every one runs report-only: this pass must NEVER act, so no caller may
    append --apply here.
    """
    tools = REPO / "tools"
    # NO `--self-test` on the audits. Order 45 listed the scripts with their
    # self-test flag beside them, meaning "these have one", and the driver read
    # it as the arguments to pass. So the first real run took 0.2s per audit,
    # wrote no artifact, and reported exit 0: a runner that looked perfect while
    # running nothing. Measured 2026-08-22, fixed the same evening.
    #
    # Each observer takes no arguments, writes its own artifact under
    # state/routines/, and exits 0 whatever it finds.
    return [
        [PYTHON, str(tools / "audit-config.py")],
        [PYTHON, str(tools / "audit-framework.py")],
        [PYTHON, str(tools / "audit-weekly.py")],
        [PYTHON, str(tools / "audit-staleness.py")],
        # THE SIEVE, report-only like the rest (the owner, 2026-09-07: "we need
        # to start making an automated system to clear and clean the reports
        # and memory as they come, always drop stuff we wont use again, its
        # like a sieve"). It runs EVERY turn chunk so litter is caught the week
        # it appears, instead of accumulating into a 2.2 MB archaeology session
        # like the one on 2026-09-07. `--apply` is a deliberate human act and
        # must never be appended here.
        [PYTHON, str(tools / "sieve.py"), "--quiet"],
    ]


def routines_mtime_snapshot(artifacts_dir: Path):
    snap = {}
    if artifacts_dir.is_dir():
        for p in artifacts_dir.iterdir():
            try:
                if p.is_file():
                    snap[p.name] = p.stat().st_mtime
            except OSError:
                continue
    return snap


def run_routines(commands, artifacts_dir: Path, timeout: int = 300):
    """Run observers one by one; a failing one never stops the rest.

    Returns (summary_lines, [(script_name, exit_code, refreshed), ...]).
    """
    lines = []
    results = []
    for cmd in commands:
        name = Path(cmd[1]).name
        t0 = time.time()
        before = routines_mtime_snapshot(artifacts_dir)
        rc, _, _err = sh(cmd, cwd=str(REPO), timeout=timeout)
        elapsed = time.time() - t0
        after = routines_mtime_snapshot(artifacts_dir)
        refreshed = any(n not in before or before[n] < m for n, m in after.items())
        lines.append(
            f"routines: {name} exit={rc} {elapsed:.1f}s "
            f"refreshed={'yes' if refreshed else 'no'}"
        )
        results.append((name, rc, refreshed))
    return lines, results


# ---------------------------------------------------------------------------
# self-test
# ---------------------------------------------------------------------------


def self_test():
    """Gate: temporary fixture with 3 cards, inbox claim mismatch, archive, conflict."""
    start = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="close-turn-test-"))
    try:
        # lay out fixture
        (tmp / "queue" / "jobs").mkdir(parents=True)
        (tmp / "queue" / "orders").mkdir(parents=True)
        # card pending
        (tmp / "queue" / "jobs" / "card-pending.md").write_text(
            "---\njob: card-pending\nstatus: pending\nemailed: no\ncreated: 2026-08-22\n---\n\n# Pending\n",
            encoding="utf-8",
        )
        # card done with emailed
        (tmp / "queue" / "jobs" / "card-done.md").write_text(
            "---\njob: card-done\nstatus: done\nemailed: 2026-08-22\ncreated: 2026-08-22\n---\n\n# Done\n",
            encoding="utf-8",
        )
        # card blocked
        (tmp / "queue" / "jobs" / "card-blocked.md").write_text(
            "---\njob: card-blocked\nstatus: blocked\nemailed: no\ncreated: 2026-08-22\n---\n\n# Blocked\n",
            encoding="utf-8",
        )
        # card done but emailed: no (not an archive candidate)
        (tmp / "queue" / "jobs" / "card-done-no.md").write_text(
            "---\njob: card-done-no\nstatus: done\nemailed: no\ncreated: 2026-08-22\n---\n\n# Done but not emailed\n",
            encoding="utf-8",
        )
        # order landed at top level: stale, should be flagged
        (tmp / "queue" / "orders" / "10-order-landed.md").write_text(
            "---\nstatus: landed\norder: 10\n---\n\n# Landed order\n", encoding="utf-8"
        )
        # order still pending at top level: not stale
        (tmp / "queue" / "orders" / "11-order-pending.md").write_text(
            "---\nstatus: pending\norder: 11\n---\n\n# Pending order\n",
            encoding="utf-8",
        )
        # order landed and already archived: not flagged again
        (tmp / "queue" / "orders" / "done").mkdir(parents=True)
        (tmp / "queue" / "orders" / "done" / "12-order-archived.md").write_text(
            "---\nstatus: landed\norder: 12\n---\n\n# Already archived\n",
            encoding="utf-8",
        )
        # inbox claims blocked as pending (mismatch), others correctly
        (tmp / "queue" / "inbox.md").write_text(
            "# Inbox\n\n- card-pending: pending\n- card-done: done\n- card-blocked: pending\n- card-done-no: done\n",
            encoding="utf-8",
        )
        # conflict fixture files
        (tmp / "has-marker.md").write_text(
            "line1\n<<<<<<< HEAD\nconflicted\n=======\nother\n>>>>>>> branch\n",
            encoding="utf-8",
        )
        (tmp / "no-marker.md").write_text(
            "This file mentions conflict in prose but has no marker.\n",
            encoding="utf-8",
        )

        # make fixture a git repo so archive uses git mv
        sh(["git", "init"], cwd=str(tmp))
        sh(["git", "config", "user.email", "test@example.com"], cwd=str(tmp))
        sh(["git", "config", "user.name", "Test User"], cwd=str(tmp))
        sh(["git", "add", "."], cwd=str(tmp))
        sh(["git", "commit", "-m", "fixture"], cwd=str(tmp))

        # 1. drift: exactly one mismatch, names blocked card
        mismatches = drift_check(tmp)
        if len(mismatches) != 1:
            print(
                f"FAIL drift: expected 1 mismatch, got {len(mismatches)}: {mismatches}"
            )
            return 1
        if "card-blocked" not in mismatches[0]:
            print(f"FAIL drift: mismatch should name card-blocked, got {mismatches[0]}")
            return 1
        print(f"drift: ok {mismatches[0]}")

        # 2. archive: exactly one done-and-emailed
        cands = archive_candidates(tmp)
        if len(cands) != 1:
            print(
                f"FAIL archive: expected 1 candidate, got {len(cands)}: {[c.name for c in cands]}"
            )
            return 1
        if cands[0].name != "card-done.md":
            print(f"FAIL archive: expected card-done.md, got {cands[0].name}")
            return 1
        print(f"archive: ok {cands[0].name}")

        # 3. conflict marker detected, prose not
        markers = scan_conflict_markers(tmp)
        # markers should include has-marker.md, not no-marker.md
        has = [r for r in markers if "has-marker" in r[0]]
        no = [r for r in markers if "no-marker" in r[0]]
        if not has:
            print(f"FAIL conflict: has-marker.md not detected, markers={markers}")
            return 1
        if no:
            print(f"FAIL conflict: no-marker.md falsely flagged, markers={markers}")
            return 1
        print(
            f"conflict: ok detected {has[0][0]}:{has[0][1]}, not flagged no-marker.md"
        )

        # 4. archive mode: exactly one card is DELETED (the done+emailed one);
        #    archiving deletes the file since 2026-10-15, and makes no done/.
        card_text = (tmp / "queue" / "jobs" / "card-done.md").read_text(
            encoding="utf-8"
        )
        arch_lines, _ = do_archive(tmp, do_move=True, dry_run=False)
        jobs = tmp / "queue" / "jobs"
        if (jobs / "card-done.md").is_file():
            print("FAIL archive: card-done.md was not deleted")
            return 1
        if (jobs / "done").exists():
            print("FAIL archive: a done/ folder was made; archiving deletes now")
            return 1
        for kept in ("card-done-no.md", "card-pending.md", "card-blocked.md"):
            if not (jobs / kept).is_file():
                print(f"FAIL archive: {kept} should have been left alone")
                return 1
        print("archive: ok deleted card-done.md only")

        # 5. list-only mode deletes nothing: restore the card first
        (tmp / "queue" / "jobs" / "card-done.md").write_text(
            card_text, encoding="utf-8"
        )
        # re-stage so git state is clean-ish for a second do_archive call
        sh(["git", "add", "."], cwd=str(tmp))
        list_lines, _ = do_archive(tmp, do_move=False, dry_run=False)
        if not (tmp / "queue" / "jobs" / "card-done.md").is_file():
            print("FAIL archive list-only: card-done.md disappeared in list-only mode")
            return 1
        print("archive list-only: ok moved nothing")

        # 7. routines runner: fake scripts only, never the real observers
        fake = tmp / "fake-routines"
        fake.mkdir()
        (fake / "fails.py").write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
        (fake / "oks.py").write_text(
            "import pathlib, sys\n"
            "(pathlib.Path(sys.argv[1]) / 'oks-artifact.toon').write_text('ran')\n"
            "sys.exit(0)\n",
            encoding="utf-8",
        )
        art = tmp / "state" / "routines"
        art.mkdir(parents=True)
        fake_cmds = [
            [PYTHON, str(fake / "fails.py")],
            [PYTHON, str(fake / "oks.py"), str(art)],
        ]
        r_lines, r_results = run_routines(fake_cmds, art, timeout=60)
        if r_results != [("fails.py", 3, False), ("oks.py", 0, True)]:
            print(
                f"FAIL routines: both scripts must be attempted with codes "
                f"recorded, got {r_results}"
            )
            return 1
        print(
            f"routines runner: ok failure did not abort the second "
            f"{[(n, rc) for n, rc, _ in r_results]}"
        )

        # 8. no built observer command carries --apply: the pass never acts
        acting = [c for c in build_routine_commands() if "--apply" in c]
        if acting:
            print(f"FAIL routines: an observer command carries --apply: {acting}")
            return 1
        print("routines report-only: ok no observer command carries --apply")

        # Inspect constructed argv, not source text, so a future edit cannot
        # silently reintroduce a bare interpreter or relative script path.
        forbidden = {"python", "python3", "pytest", "pip"}
        for command in build_routine_commands():
            if command[0].lower() in forbidden:
                print(f"FAIL invocation forms: bare interpreter in argv {command}")
                return 1
            if not Path(command[0]).is_absolute() or not Path(command[1]).is_absolute():
                print(f"FAIL invocation forms: non-absolute script argv {command}")
                return 1
        print("invocation forms: ok routine interpreters and scripts are absolute")

        elapsed = time.time() - start
        print(f"self-test: all assertions passed in {elapsed:.2f}s")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main():
    t0 = time.time()
    # manual parse for -- separator
    raw = sys.argv[1:]
    # detect --self-test early
    if "--self-test" in raw:
        sys.exit(self_test())

    # split on -- for paths
    if "--" in raw:
        idx = raw.index("--")
        flag_part = raw[:idx]
        paths = raw[idx + 1 :]
    else:
        flag_part = raw
        paths = []

    parser = argparse.ArgumentParser(
        description="close-turn: mechanical end of turn",
        epilog="PATHS GO AFTER A LITERAL `--`, and without them nothing is "
        'committed: close-turn.py --commit "subject" -- path/one.md '
        "path/two.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--dry-run", action="store_true", help="report only")
    parser.add_argument("--commit", type=str, default=None, help="commit subject")
    parser.add_argument(
        "--archive", action="store_true", help="also move done+emailed cards"
    )
    parser.add_argument(
        "--routines",
        action="store_true",
        help="run the read-only observers",
    )
    args = parser.parse_args(flag_part)

    if args.routines:
        r_lines, _ = run_routines(build_routine_commands(), ROUTINES_DIR)
        for line in r_lines:
            print(line)
        return 0

    # default is dry-run unless --commit is given with subject
    # Spec: --dry-run is the DEFAULT. Running with no arguments must not modify anything.
    # So if no --commit and no --archive and --dry-run not explicitly set, treat as dry-run.
    dry_run = True
    if args.commit is not None:
        dry_run = (
            args.dry_run
        )  # if they passed --commit without --dry-run, allow commit
        # if they passed --commit --dry-run, stay dry
        if not args.dry_run:
            # commit mode: not dry unless explicitly dry-run
            dry_run = False
    else:
        # no commit: always dry-run regardless of flag? but honour --archive
        if args.archive and not args.dry_run:
            # archive with no commit: dry-run logic still applies?
            # spec says --archive also move eligible cards; default is report only
            # So --archive alone should still respect dry-run default? But spec lists
            # close-turn.py --archive as also move eligible done cards (implies not dry)
            # We treat --archive without --dry-run as not dry for archive step only,
            # but commit/push still dry. Simpler: if --archive and not --dry-run, allow archive move
            dry_run = False
        else:
            dry_run = True
        if args.dry_run:
            dry_run = True

    # If --archive and dry_run both true (default), archive will list only

    report = []
    report.append(f"close-turn report (dry_run={dry_run}) repo={REPO}")
    report.append(f"branch: {repo_branch(REPO)}")

    # 1. Converge
    conv_lines, had_conflict = do_converge(REPO, dry_run)
    report.extend(conv_lines)
    if had_conflict:
        report.append(
            "STOP: conflict markers after merge, not proceeding to stash/merge"
        )
        # still run conflict check for visibility

    # 2. Conflict-marker check
    markers = scan_conflict_markers(REPO)
    if markers:
        report.append(f"conflict-marker: FOUND {len(markers)} marker(s)")
        for rel, ln, txt in markers[:20]:
            report.append(f"  {rel}:{ln} {txt[:80]}")
        if had_conflict:
            report.append("conflict-marker: merge produced conflict markers, STOP")
    else:
        report.append(
            "conflict-marker: clean (no <<<<<<< / ======= / >>>>>>> at line start)"
        )

    # 3. Queue drift
    mismatches = drift_check(REPO)
    if mismatches:
        report.append(f"queue drift: {len(mismatches)} mismatch(s)")
        for m in mismatches:
            report.append(f"  {m}")
    else:
        report.append("queue drift: no mismatches")

    # 4. Archive candidates
    arch_lines, _ = do_archive(REPO, do_move=args.archive, dry_run=dry_run)
    report.extend(arch_lines)

    # 5. Lint
    rc, lint_out = lint_check()
    if rc is None:
        report.append(f"lint: {lint_out}")
    else:
        # truncate
        report.append(f"lint: exit {rc}")
        # show first few lines if not clean
        if rc != 0 or "ERROR" in lint_out or "WARN" in lint_out:
            for line in lint_out.splitlines()[:30]:
                report.append(f"  {line}")
        else:
            report.append("  clean")

    # 6. Branch check
    ok, branch_info = branch_check(REPO)
    if ok:
        report.append(f"branch check: ok on {branch_info}")
    else:
        report.append(
            f"branch check: REFUSE not on {machine_branch()} (is {branch_info})"
        )

    # 7. Commit by pathspec
    if args.commit:
        c_lines = do_commit(REPO, args.commit, paths, dry_run, ok)
        report.extend(c_lines)
    else:
        report.append("commit: no --commit subject, skipping (dry-run default)")

    # 8. Push check
    push_lines = do_push_check(REPO, dry_run)
    report.extend(push_lines)

    elapsed = time.time() - t0
    report.append(f"elapsed: {elapsed:.2f}s")

    for line in report:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
