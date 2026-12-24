#!/usr/bin/env python3
"""issue-job.py: a job becomes a store row, then a GitHub issue, then an agent's work.

    python tools/issue-job.py open --repo <owner>/<repo> --slug bins-read-unit \
        --name "Bins read their unit" --tier nano|luna --body-file spec.md [--gate "<cmd>"]
    python tools/issue-job.py open ... --issue 160   # adopt an issue already filed
    python tools/issue-job.py sync        # stamp landed/failed from each issue's state
    python tools/issue-job.py --self-test

WHY (2026-10-23: "keep writing jobs to the DB and then opening issues with
them in git and pointing agents at them"). GitHub agents are the executor
(store:facts/framework/github_agents_are_the_executor), and the jobs table is
still the one record of what work exists (golden rule A7), so every order is a
jobs row FIRST and an issue second. The row's order_path is the issue URL.

TIERS (docs/model-routing.md): nano posts `/oc` for literal edits; luna posts
`/oc-go` for writing and judgement. Default to nano. WHICH MODEL each comment
runs is decided by dev-kit's shared workflow (its cheap-model and smart-model
defaults), so this tool reads it from there for the store row and never keeps
its own copy: a copy said gpt-5-nano for weeks after the workflow moved on.

STORE FIRST, OR NOTHING. A store that cannot be reached stops `open` before an
issue exists (exit 3), so no issue is ever opened that the store does not know.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

TIERS = {
    "nano": ("/oc", "cheap-model"),
    "luna": ("/oc-go", "smart-model"),
}


def shared_workflow() -> str:
    """The `gh api` path of the shared agent workflow whose defaults name each
    tier's model: OPENCODE_SHARED_WORKFLOW (owner/repo/path/to/workflow.yml),
    in the environment or workbench.conf. '' when unset, which reads UNREAD."""
    import machinelib

    spec = machinelib._optional_setting("OPENCODE_SHARED_WORKFLOW").strip("/")
    parts = spec.split("/", 2)
    if len(parts) < 3:
        return ""
    return f"repos/{parts[0]}/{parts[1]}/contents/{parts[2]}"


UNREAD = "UNREAD (dev-kit workflow default could not be read)"
EXIT_STORE = 3
EXIT_GITHUB = 4


def model_default(workflow_yaml: str, inp: str) -> str | None:
    """The `default:` under input `inp` in the shared workflow, or None."""
    lines = workflow_yaml.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == f"{inp}:":
            for nxt in lines[i + 1 : i + 6]:
                s = nxt.strip()
                if s.startswith("default:"):
                    return s.split(":", 1)[1].strip().strip("\"'") or None
    return None


def tier_model(tier: str) -> str:
    """What the tier's comment runs, read from dev-kit. UNREAD, never a guess."""
    if not shared_workflow():
        return UNREAD
    rc, out = gh(["api", shared_workflow(), "-H", "Accept: application/vnd.github.raw"])
    if rc != 0:
        return UNREAD
    return model_default(out, TIERS[tier][1]) or UNREAD


def assign_comment(tier: str) -> str:
    return f"{TIERS[tier][0]} do this issue exactly as specified and open one pull request."


def status_from_issue(state: str, reason: str | None) -> str:
    """The jobs status an issue's state means. OPEN is still running; a merged
    fix closes its issue as COMPLETED; anything else closed is failed."""
    if state.upper() == "OPEN":
        return "running"
    return "landed" if (reason or "").upper() == "COMPLETED" else "failed"


def gh(args: list[str]) -> tuple[int, str]:
    p = subprocess.run(["gh", *args], capture_output=True, text=True)
    return p.returncode, (
        p.stdout if p.returncode == 0 else (p.stderr or p.stdout)
    ).strip()


def _memdb():
    import memdb  # the store's connection and its could-not-ask classification

    return memdb


def store_failure(what: str, rc: int, err: str) -> int:
    """Name the store failure and hand back its rc. Unreachable and refused
    never share a sentence."""
    if rc == _memdb().UNREACHABLE:
        print(f"issue-job: COULD NOT REACH the store. {err}", file=sys.stderr)
    else:
        print(f"issue-job: the store refused {what}. {err}", file=sys.stderr)
    return rc


# One issue job as one `jobs` row. Only the columns that moved are rewritten,
# so a re-run is a no-op. An issue job has no lane and no declared write set:
# lane_id stays NULL and writes an explicit empty array, never guessed.
UPSERT_JOB = (
    "INSERT INTO jobs (id, name, status, lane_id, order_path, body_sha, "
    "writes, gate, model, repo, updated_at) "
    "VALUES (%s, %s, %s, NULL, %s, %s, '{}'::text[], %s, %s, %s, now()) "
    "ON CONFLICT (id) DO UPDATE SET "
    "name = EXCLUDED.name, status = EXCLUDED.status, "
    "order_path = EXCLUDED.order_path, body_sha = EXCLUDED.body_sha, "
    "gate = EXCLUDED.gate, model = EXCLUDED.model, repo = EXCLUDED.repo, "
    "updated_at = now() "
    "WHERE jobs.name IS DISTINCT FROM EXCLUDED.name "
    "OR jobs.status IS DISTINCT FROM EXCLUDED.status "
    "OR jobs.order_path IS DISTINCT FROM EXCLUDED.order_path "
    "OR jobs.body_sha IS DISTINCT FROM EXCLUDED.body_sha "
    "OR jobs.gate IS DISTINCT FROM EXCLUDED.gate "
    "OR jobs.model IS DISTINCT FROM EXCLUDED.model "
    "OR jobs.repo IS DISTINCT FROM EXCLUDED.repo"
)


def upsert_job(
    slug: str,
    name: str,
    status: str,
    gate: str | None,
    model: str | None,
    order_path: str,
    body_sha: str,
    repo: str,
) -> int:
    """Write the job's row; 0, or the store's rc after naming the failure."""
    rc, _, err = _memdb().ask(
        UPSERT_JOB, (slug, name, status, order_path, body_sha, gate, model, repo)
    )
    if rc != 0:
        return store_failure(f"the job row for {slug}", rc, err)
    return 0


WORKFLOW = ".github/workflows/opencode.yml"


def missing_check(body: str) -> bool:
    """True when the body has no `## Check` section (docs/model-routing.md)."""
    return not any(line.strip().lower() == "## check" for line in body.splitlines())


# Folders outside the checkout. The agent must ask permission to touch one,
# nobody can answer in CI, and on 2026-12-23 two orders that said "/tmp/"
# waited 17 minutes for the time cap (dev-kit tools/opencode-run.sh now stops
# such a run; this stops the order being written).
OUTSIDE_CHECKOUT = ("/tmp/", "$RUNNER_TEMP", "${RUNNER_TEMP}", "/var/tmp/")


def outside_paths(body: str) -> list[str]:
    """The outside-the-checkout folders an order body names, in order."""
    return [p for p in OUTSIDE_CHECKOUT if p in body]


def cmd_open(a) -> int:
    # NO CHECK, NO ORDER (2026-10-25: "make sure your prompts cannot be
    # misunderstood"): nano faked a byte copy that a stated hash would have caught.
    body = Path(a.body_file).read_text(encoding="utf-8")
    if missing_check(body):
        print(
            "issue-job: the body has no '## Check' section: commands plus the output "
            "they must print, which the PR pastes and the session re-runs "
            "(docs/model-routing.md)",
            file=sys.stderr,
        )
        return 2
    outside = outside_paths(body)
    if outside:
        print(
            "issue-job: the body sends the agent outside its checkout (%s). It "
            "would ask permission, nobody can answer in CI, and the run waits "
            "for the time cap. Keep scratch files inside the checkout, e.g. "
            "under .git/ (never committed)." % ", ".join(outside),
            file=sys.stderr,
        )
        return 2
    # NO AGENT, NO ORDER (2026-10-25): two orders sat assigned in repos that had
    # never had the workflow, so the comment ran nothing and sync read them as
    # running forever. Ask GitHub before the store row exists.
    rc, out = gh(["api", f"repos/{a.repo}/contents/{WORKFLOW}", "--jq", ".path"])
    if rc != 0:
        print(
            f"issue-job: {a.repo} has no {WORKFLOW}, so no agent would run. Copy it "
            f"from a repo that has one, merge, then open: {out}",
            file=sys.stderr,
        )
        return EXIT_GITHUB
    body = Path(a.body_file).read_text(encoding="utf-8")
    sha = hashlib.sha256(body.encode()).hexdigest()[:12]
    model = tier_model(a.tier)
    rc = upsert_job(
        a.slug, a.name, "draft", a.gate, model, "(issue not opened yet)", sha, a.repo
    )
    if rc != 0:
        print(
            "issue-job: the store did not take the job row, so no issue was opened",
            file=sys.stderr,
        )
        if not os.environ.get("MEMDB_URL") and sys.platform == "darwin":
            # The Mac keeps MEMDB_URL in the keychain, never the environment
            # (docs/command-forms-mac.md), so a bare run always lands here.
            print(
                "issue-job: on the Mac, run it through the keychain: "
                f"{sys.executable} tools/secret.py exec {sys.executable} "
                "tools/issue-job.py open ...",
                file=sys.stderr,
            )
        return EXIT_STORE
    if a.issue:
        # ADOPT, never duplicate (2026-12-07): an issue already filed in the repo
        # (the owner's ask, written up before it was an order) gets the row and the
        # assignment; opening a second copy splits its history in two.
        rc, url = gh(
            [
                "issue",
                "view",
                a.issue,
                "--repo",
                a.repo,
                "--json",
                "url",
                "--jq",
                ".url",
            ]
        )
    else:
        rc, url = gh(
            [
                "issue",
                "create",
                "--repo",
                a.repo,
                "--title",
                a.name,
                "--body-file",
                a.body_file,
            ]
        )
    if rc != 0:
        print(
            f"issue-job: gh could not {'find' if a.issue else 'open'} the issue "
            f"(job {a.slug} stays draft): {url}",
            file=sys.stderr,
        )
        return EXIT_GITHUB
    url = url.splitlines()[-1]
    upsert_job(a.slug, a.name, "running", a.gate, model, url, sha, a.repo)
    rc, out = gh(["issue", "comment", url, "--body", assign_comment(a.tier)])
    if rc != 0:
        print(
            f"issue-job: opened {url} but could not assign it: {out}", file=sys.stderr
        )
        return EXIT_GITHUB
    # "luna" and "nano" are tier names, not models: say what runs (the
    # workflow's first pick, then its fallback ranking), read from dev-kit.
    rc, wf = (
        gh(["api", shared_workflow(), "-H", "Accept: application/vnd.github.raw"])
        if shared_workflow()
        else (1, "")
    )
    then = (model_default(wf, "fallback-models") if rc == 0 else None) or UNREAD
    comment, _ = TIERS[a.tier]
    print(f"{a.slug}: {url} assigned with {comment}: {model} first, then {then}")
    return 0


def cmd_sync() -> int:
    db = _memdb()
    rc, rows, err = db.ask(
        "SELECT id, order_path FROM jobs WHERE status = 'running' "
        "AND order_path LIKE 'https://github.com/%/issues/%'"
    )
    if rc != 0:
        return store_failure("the running-jobs query", rc, err)
    changed = unknown = 0
    for job_id, url in rows:
        rc, out = gh(["issue", "view", url, "--json", "state,stateReason"])
        if rc != 0:
            print(
                f"issue-job: COULD NOT ASK GitHub about {job_id} ({url}): {out}",
                file=sys.stderr,
            )
            unknown += 1
            continue
        info = json.loads(out)
        status = status_from_issue(info.get("state", ""), info.get("stateReason"))
        if status != "running":
            urc, _, uerr = db.ask(
                "UPDATE jobs SET status = %s, updated_at = now() WHERE id = %s",
                (status, job_id),
            )
            if urc != 0:
                print(
                    f"issue-job: COULD NOT STAMP {job_id} {status} in the store: {uerr}",
                    file=sys.stderr,
                )
                unknown += 1
                continue
            changed += 1
            print(f"{job_id}: {status} ({url})")
    # 2026-10-26: this printed len(rows) as "running" AFTER stamping, so
    # "2 running, 2 stamped" meant nothing was still running.
    print(
        f"issue-job sync: {len(rows)} checked, {changed} stamped, "
        f"{len(rows) - changed - unknown} still running, {unknown} unknown"
    )
    return 4 if unknown else 0


def self_test() -> int:
    bad = 0

    def want(cond: bool, what: str) -> None:
        nonlocal bad
        bad += not cond
        print(("PASS  " if cond else "FAIL  ") + what)

    # The job row: what reaches the store, and how a refusal comes back.
    db = _memdb()
    real_ask, sent = db.ask, []
    try:
        db.ask = lambda sql, params=(): sent.append((sql, params)) or (0, [], "")
        rc = upsert_job("s", "n", "draft", "g", "m", "(not yet)", "abc", "o/r")
        sql, params = sent[-1]
        want(
            rc == 0
            and params == ("s", "n", "draft", "(not yet)", "abc", "g", "m", "o/r"),
            "upsert_job sends the slug, status, path, hash, gate, model and repo",
        )
        want(
            "lane_id" in sql and "NULL" in sql and "'{}'::text[]" in sql,
            "an issue job's lane is NULL and its write set an empty array, never guessed",
        )
        want(
            sql.count("%s") == len(params),
            "every placeholder has exactly one parameter",
        )
        err = io.StringIO()
        for rc_in, said in ((db.UNREACHABLE, "COULD NOT REACH"), (1, "refused")):
            db.ask = lambda sql, params=(), r=rc_in: (r, [], "why")
            with contextlib.redirect_stderr(err):
                rc = upsert_job("s", "n", "draft", None, None, "p", "h", "o/r")
            want(
                rc == rc_in and said in err.getvalue(),
                f"a store rc {rc_in} comes back as {rc_in}, saying {said!r}",
            )
    finally:
        db.ask = real_ask

    want(
        assign_comment("nano").startswith("/oc ")
        and "/oc-go" not in assign_comment("nano"),
        "nano posts /oc, the shared workflow's cheap tier",
    )
    want(
        assign_comment("luna").startswith("/oc-go "),
        "luna posts /oc-go, the shared workflow's smart tier",
    )
    # A slice of dev-kit's opencode-agent.yml as it read on 2026-12-23.
    fixture = (
        "    inputs:\n"
        "      # Free, and Zen lists it as not used for training.\n"
        "      cheap-model:\n"
        "        type: string\n"
        "        default: opencode/muse-ember-1.1-free\n"
        "      smart-model:\n"
        "        type: string\n"
        "        default: opencode/gpt-6-luna\n"
    )
    want(
        model_default(fixture, "cheap-model") == "opencode/muse-ember-1.1-free",
        "the cheap tier's model is read from the workflow's default",
    )
    want(
        model_default(fixture, "smart-model") == "opencode/gpt-6-luna",
        "the smart tier's model is read from the workflow's default",
    )
    want(
        model_default("jobs:\n  agent:\n", "cheap-model") is None,
        "a workflow with no such input reads as None, never a guessed model",
    )
    saved = os.environ.get("OPENCODE_SHARED_WORKFLOW")
    try:
        os.environ["OPENCODE_SHARED_WORKFLOW"] = "o/kit/.github/workflows/agent.yml"
        want(
            shared_workflow() == "repos/o/kit/contents/.github/workflows/agent.yml",
            "the shared workflow setting becomes the gh api contents path",
        )
        os.environ["OPENCODE_SHARED_WORKFLOW"] = "o/kit"
        want(
            shared_workflow() == "" and tier_model("nano") == UNREAD,
            "a setting with no file path reads UNREAD, never a guessed model",
        )
    finally:
        if saved is None:
            os.environ.pop("OPENCODE_SHARED_WORKFLOW", None)
        else:
            os.environ["OPENCODE_SHARED_WORKFLOW"] = saved
    want(status_from_issue("OPEN", None) == "running", "an open issue is still running")
    want(
        status_from_issue("CLOSED", "COMPLETED") == "landed",
        "an issue closed as completed is landed",
    )
    want(
        status_from_issue("CLOSED", "NOT_PLANNED") == "failed",
        "an issue closed as not planned is failed",
    )
    want(
        status_from_issue("closed", "") == "failed",
        "a closed issue with no reason is failed, never landed",
    )
    want(
        missing_check("## What to do\ncopy it byte for byte"),
        "an order with no check section is refused",
    )
    want(
        not missing_check("## What\nx\n## Check\n    git hash-object a.py  ->  2a92"),
        "an order with a check section passes",
    )
    want(
        outside_paths("curl -o /tmp/pl.py && python /tmp/pl.py") == ["/tmp/"],
        "an order that sends the agent to /tmp is refused",
    )
    want(
        not outside_paths("curl -o .git/pl.py && python .git/pl.py --root ."),
        "an order that keeps its files inside the checkout passes",
    )
    print(f"\n{'PASS' if not bad else 'FAIL'}: {bad} failing")
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    o = sub.add_parser("open")
    o.add_argument("--repo", required=True)
    o.add_argument("--slug", required=True)
    o.add_argument("--name", required=True)
    o.add_argument("--tier", choices=sorted(TIERS), default="nano")
    o.add_argument("--body-file", required=True)
    o.add_argument("--gate")
    o.add_argument(
        "--issue",
        help="adopt this existing issue number instead of opening one; "
        "--body-file must still hold its text (with ## Check)",
    )
    sub.add_parser("sync")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.cmd == "open":
        return cmd_open(a)
    if a.cmd == "sync":
        return cmd_sync()
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
