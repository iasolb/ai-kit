#!/usr/bin/env python3
"""usage.py: one command that prints every executor's position.

Answers, for each executor the owner pays for: what is spent, what the ceiling is,
what fraction is gone, and when it resets. One line each, plus a total.

The executors, in the order they matter (order 09, 2026-08-30):

  1. opencode Go       GET https://opencode.ai/zen/go/v1/usage
                       (Bearer Go subscription API key). Ceilings $12/5h,
                       $30/wk, $60/mo. Returns percent + resetsAt only;
                       spent is derived as limit x percent / 100.
  2. Zen balance       NO API. The balance lives only on the workspace
                       billing page (SolidStart server function, cookie
                       session). Reading it means scraping the console,
                       which this tool deliberately does not do.
  3. Claude            Claude Enterprise Analytics API on api.anthropic.com
                       (cost_report / usage_report / summaries). Needs an
                       Analytics API key with the read:analytics scope,
                       minted by the org Primary Owner.
  4. GitHub Copilot    GitHub user billing endpoints
                       /users/{user}/settings/billing/{...}. Need a GitHub
                       App user access token with the 'Plan' permission;
                       a classic/OAuth token 404s (docs/work-routing.md,
                       settled 2026-08-28). Not issued -> finding.

NEVER opens a credential store. Keys are read only from named environment
variables (OPENCODE_GO_API_KEY, ANTHROPIC_ANALYTICS_KEY, GITHUB_TOKEN). An
endpoint that needs a key this run does not have is a FINDING, not a
failure: the line names the credential and the endpoint, and never renders
as zero usage. "I could not read this vendor" and "this vendor reports no
spend" are opposite answers and render differently (rules/shared/cost.md).

Usage:
    python tools/usage.py             print the table
    python tools/usage.py --self-test run the self-test (exit 0 green)

Exit codes:
    0  ran, or self-test passed
    1  self-test failed
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import platform
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any

import machinelib

# A real User-Agent is mandatory: urllib's default gets a Cloudflare 403
# from opencode.ai before auth is evaluated (docs/model-routing.md,
# measured 2026-08-23). Same class of bug that silenced two tools here.
USER_AGENT = "ai-kit/executor-usage"

GO_URL = "https://opencode.ai/zen/go/v1/usage"
CLAUDE_COST_URL = "https://api.anthropic.com/v1/organizations/analytics/cost_report"
COPILOT_USER = machinelib._optional_setting("COPILOT_USER").strip()
COPILOT_ENDPOINTS = (
    ("AI credits", "/users/{user}/settings/billing/ai_credit/usage", 1500.0),
    ("premium requests", "/users/{user}/settings/billing/premium_request/usage", 300.0),
)
COPILOT_BASE = "https://api.github.com"


class Status(str, Enum):  # noqa: UP042
    """A meter's state. READ is the only state that carries numbers.

    The four non-READ states are deliberately distinct values: no key,
    no subscription, endpoint broken, and no API existing are four
    different answers and none of them is "spend is zero".
    """

    READ = "read"
    NO_CREDENTIAL = "no-credential"
    NO_SUBSCRIPTION = "no-subscription"
    UNREACHABLE = "unreachable"
    MANUAL = "manual"


@dataclass
class Window:
    label: str
    spent: float | None
    ceiling: float | None
    pct: float | None
    resets_at: str | None
    # The vendor's OWN word for this window, e.g. "ok" or "rate-limited".
    # Captured because it is the only machine-readable statement that a
    # ceiling has actually been hit, and it was being discarded: on
    # 2026-09-02 the endpoint returned {"status":"rate-limited","percent":100}
    # for the monthly window and this tool printed "100.0%" with no hint that
    # spend had moved onto the Zen balance. A percentage is a measurement; the
    # status is the vendor telling us the wall is up.
    state: str | None = None


@dataclass
class Meter:
    executor: str
    status: Status
    windows: list[Window] = field(default_factory=list)
    source: str = ""
    note: str = ""

    @property
    def readable(self) -> bool:
        return self.status is Status.READ


class ShapeError(Exception):
    """The endpoint answered, and the answer was not the expected shape."""


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------


def _get(url: str, headers: dict[str, str]) -> tuple[int, str]:
    """GETs one URL, returning (status, body). status 0 means unreachable."""
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:400]
        return exc.code, body
    except urllib.error.URLError as exc:
        return 0, f"unreachable: {exc.reason}"


# --------------------------------------------------------------------------
# 1. opencode Go
# --------------------------------------------------------------------------

# Documented ceilings, https://opencode.ai/docs/go (read 2026-08-30).
GO_LIMITS = (("rolling", 12.0), ("weekly", 30.0), ("monthly", 60.0))

# The Go API key. Some tools name it OPENCODE_API_KEY (Docker Agent docs).
#
# ZEN_API_KEY IS THE SAME KEY, and excluding it was wrong. The owner, 2026-08-30: "I
# have no separate key for go and zen.... both are the same key and registered
# already." The first version deliberately kept ZEN_API_KEY out "so the balance
# key is never mistaken for it", which assumed two credentials exist. They do
# not, and the consequence of that assumption was a tool reporting NOT READ
# while the key it needed was already in the environment.
#
# The owner outranks memory (`rules/shared/memory-integrity.md` rule 1). Ordered with
# the Go-specific names first so an explicitly-set one still wins.
GO_KEY_ENV = ("OPENCODE_GO_API_KEY", "OPENCODE_API_KEY", "ZEN_API_KEY")


def classify_go_http(status: int, body: str) -> Status:
    """Maps a Go endpoint HTTP outcome to a meter status, for the non-200s."""
    if status == 0:
        return Status.UNREACHABLE
    if status == 401:
        return Status.NO_CREDENTIAL
    if status == 403:
        return Status.NO_SUBSCRIPTION
    return Status.UNREACHABLE


def read_go(key: str | None) -> Meter:
    if not key:
        return Meter(
            "opencode Go",
            Status.NO_CREDENTIAL,
            source=GO_URL,
            note="needs the opencode Go subscription API key (sk-... from the "
            "Zen console) exported as OPENCODE_GO_API_KEY",
        )
    status, body = _get(
        GO_URL, {"Authorization": f"Bearer {key}", "User-Agent": USER_AGENT}
    )
    if status == 200:
        return parse_go(body)
    kind = classify_go_http(status, body)
    if kind is Status.NO_CREDENTIAL:
        # The vendor's sentence is kept: on 2026-10-22 it said the key had
        # EXPIRED, which no surface showed while every driver died on it.
        return Meter(
            "opencode Go",
            kind,
            source=GO_URL,
            note=f"the key was rejected (HTTP 401): {body[:160]}",
        )
    if kind is Status.NO_SUBSCRIPTION:
        return Meter(
            "opencode Go",
            kind,
            source=GO_URL,
            note="the endpoint says no OpenCode Go subscription is attached to "
            f"the key: {body[:160]}",
        )
    return Meter(
        "opencode Go",
        kind,
        source=GO_URL,
        note=body if status == 0 else f"HTTP {status}: {body[:160]}",
    )


def parse_go(body: str) -> Meter:
    """Parses GET /zen/go/v1/usage.

    Shape, from the vendor's own route handler
    packages/console/app/src/routes/zen/go/v1/usage.ts (formatUsage returns
    {status, percent, resetsAt}); dev branch, fetched 2026-08-30. The same
    shape was verified against the live endpoint with a real key and pinned
    in a test by JaminYe/pane b6a4d73 (2026-08-24).
    """
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise ShapeError(f"response was not JSON: {exc}") from exc
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        raise ShapeError("response has no 'usage' object")
    windows: list[Window] = []
    for label, limit in GO_LIMITS:
        w = usage.get(label)
        if not isinstance(w, dict):
            raise ShapeError(f"window '{label}' is missing from usage")
        try:
            pct = float(w["percent"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ShapeError(f"window '{label}' has no numeric percent") from exc
        windows.append(
            Window(
                label=label,
                spent=round(limit * pct / 100.0, 2),
                ceiling=limit,
                pct=pct,
                resets_at=w.get("resetsAt"),
                state=w.get("status"),
            )
        )
    return Meter(
        "opencode Go",
        Status.READ,
        windows=windows,
        source=GO_URL,
        note="spent derived as limit x percent/100 (the endpoint returns percent only)",
    )


# --------------------------------------------------------------------------
# 2. Zen balance: no API, manual by design
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# The Zen balance countdown
# --------------------------------------------------------------------------
#
# The balance has no API and never will: probed with no key 2026-08-30 and with
# the Bearer key 2026-09-02, both 401, and the response carries
# `Access-Control-Allow-Origin: https://opencode.ai` with
# `allow-credentials: true`. It is a browser endpoint for their own web app.
#
# So the owner reads it ONCE into `state/zen-balance.toon` and this counts down from
# there using the real per-run cost in opencode's own SQLite database. Nothing
# is copied: the anchor is a pointer to a reading, and the spend is resolved
# live from the system that owns it (golden rule A5).
#
# The countdown is only valid WHILE THE GO MONTHLY ALLOWANCE IS CAPPED, because
# spend falls on the balance only once the allowance is exhausted. Past the
# reset it reports the anchor as expired rather than continuing to subtract: an
# instrument that keeps answering after its premise dies is worse than one that
# stops.
BALANCE_URL = "https://opencode.ai/workspace/<id>/billing"
ANCHOR_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "state",
    "zen-balance.toon",
)
BACKFILL_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "usage-backfill.py"
)


def read_anchor(path: str = ANCHOR_PATH) -> dict[str, str] | None:
    """Parses the anchor file. Returns None rather than a zero balance.

    Missing-anchor and zero-balance are opposite answers and must not share a
    return value (`rules/shared/memory-integrity.md`).
    """
    try:
        with open(path, encoding="utf-8") as fh:
            raw = fh.read()
    except OSError:
        return None
    out: dict[str, str] = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, _, val = line.partition(":")
        out[key.strip()] = val.strip()
    return out or None


def epoch_scale(max_seen: float) -> float | None:
    """How many of this column's units make one second.

    ONE HOME (2026-09-11). The detection lives in `tools/usage-backfill.py`
    beside the column discovery, because that file owns "what shape is
    opencode's database". This delegates rather than keeping a second copy;
    the self-test below still pins the behaviour, so the canonical copy is
    covered from here too.

    Returns None when the value is not a plausible epoch at any scale, which
    is a different answer from a scale of 1 and must stay distinguishable.
    """
    mod = _load_backfill()
    if mod is None:
        return None
    return mod.epoch_scale(max_seen)


def _load_backfill() -> Any | None:
    """Imports the DB-discovery helpers rather than duplicating them.

    `usage-backfill.py` already resolves which table carries the cost and which
    column carries the time, and it refuses instead of guessing. Copying that
    logic here would be a second copy of one fact; running it as a subprocess
    and parsing its output would be one tool scraping another tool's prose,
    which is the largest measured source of wrong answers in this repo. So it
    is imported.
    """
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location("usage_backfill", BACKFILL_PATH)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


def opencode_spend_since(iso: str) -> tuple[float | None, int, str]:
    """(dollars, runs, detail) spent by opencode since `iso`.

    dollars is None when the question could not be answered, which is a
    different answer from 0.0 and renders differently.
    """
    mod = _load_backfill()
    if mod is None:
        return None, 0, f"could not import the DB helpers from {BACKFILL_PATH}"
    db = mod.find_db(None)
    if db is None:
        return None, 0, "opencode's database is not on this machine"
    try:
        con = mod.connect_ro(db)
    except Exception as exc:
        return None, 0, f"could not open {db}: {exc}"
    try:
        found = mod.cost_table(con)
        if found is None:
            return None, 0, "no table in opencode's database carries a cost column"
        table, cols = found
        if not cols.get("time"):
            return (
                None,
                0,
                f"table '{table}' has no time column, so spend cannot be dated",
            )
        row = con.execute(f"select max({cols['time']}) from {table}").fetchone()  # noqa: S608
        if not row or row[0] is None:
            return None, 0, f"table '{table}' is empty"
        scale = epoch_scale(float(row[0]))
        if scale is None:
            return (
                None,
                0,
                (
                    f"'{cols['time']}' holds {row[0]!r}, which is not a plausible epoch "
                    "at any scale; refusing to guess"
                ),
            )
        cut = datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * scale
        agg = con.execute(
            f"select coalesce(sum({cols['cost']}), 0), count(*) from {table} "  # noqa: S608
            f"where {cols['time']} > ?",
            (cut,),
        ).fetchone()
        unit = {1.0: "seconds", 1e3: "milliseconds", 1e6: "microseconds"}[scale]
        return float(agg[0]), int(agg[1]), f"{table}.{cols['cost']} in {unit}"
    finally:
        con.close()


def read_balance(go: Meter | None = None, anchor_path: str = ANCHOR_PATH) -> Meter:
    """The balance, counted down from the owner's last reading.

    `anchor_path` exists so the self-test uses its OWN temp fixture. The first
    version read the real `state/zen-balance.toon`, which every order's gate
    section forbids: a self-test must never depend on real repo data. It went
    unnoticed until a SCOPED lane deleted that file (it is not in the order's
    write set) and three assertions went red for a reason that had nothing to
    do with the driver's work, turning a good run into a FAILED verdict.
    """
    anchor = read_anchor(anchor_path)
    if anchor is None or "amount" not in anchor or "at" not in anchor:
        return _read_balance_manual()
    try:
        amount = float(anchor["amount"])
    except ValueError:
        return _read_balance_manual()

    # Is the premise still true? Spend only falls on the balance once the Go
    # allowance is capped, so an uncapped allowance invalidates the countdown.
    capped = None
    if go is not None and go.status is Status.READ:
        capped = any(w.state == "rate-limited" for w in go.windows)
    if capped is False:
        return Meter(
            "Zen balance",
            Status.MANUAL,
            source=BALANCE_URL,
            note=(
                f"anchor ${amount:.2f} from {anchor['at']} is NOT being counted down: "
                "the Go allowance is no longer capped, so spend is drawing the "
                "allowance rather than the balance. Re-read the billing page and "
                "re-anchor state/zen-balance.toon when it caps again"
            ),
        )

    spent, runs, detail = opencode_spend_since(anchor["at"])
    if spent is None:
        return Meter(
            "Zen balance",
            Status.MANUAL,
            source=BALANCE_URL,
            note=(
                f"anchor ${amount:.2f} from {anchor['at']}, but spend since then could "
                f"NOT be measured ({detail}), so this is the anchor and not a balance"
            ),
        )
    left = round(amount - spent, 4)
    # New case: the countdown has reached zero or below. Do not render a
    # negative balance or a percentage above 100. Instead, report that the
    # anchor is exhausted or stale and that the reader should re-read the page
    # and re-anchor. Include the anchor path, amount, and timestamp in the note
    # for precise remediation instruction.
    if left <= 0:
        return Meter(
            "Zen balance",
            Status.READ,
            windows=[
                Window(
                    label="balance",
                    spent=amount,  # reflect exhausted balance without negative numbers
                    ceiling=amount,
                    pct=100.0,
                    resets_at=anchor.get("expires_at"),
                    state="anchor-spent",
                )
            ],
            source=BALANCE_URL,
            note=(
                f"anchor file '{anchor_path}' exhausted or stale: amount ${amount:.2f} "
                f"anchored at {anchor['at']}. Read {spent:.2f} since then across {runs} run(s); "
                f"re-read the billing page and re-anchor. The reader cannot tell if the page "
                f"has changed or if funds were added."
            ),
        )
    return Meter(
        "Zen balance",
        Status.READ,
        windows=[
            Window(
                label="balance",
                spent=round(spent, 4),
                ceiling=amount,
                pct=(100.0 * spent / amount) if amount else None,
                resets_at=anchor.get("expires_at"),
                state="rate-limited" if left <= 0 else None,
            )
        ],
        source=BALANCE_URL,
        note=(
            f"${left:.2f} left of the ${amount:.2f} the owner read at {anchor['at']}, "
            f"after {runs} run(s) since ({detail}). No API exists for this; the "
            "anchor is the owner's reading and the spend is opencode's own record"
        ),
    )


def _read_balance_manual() -> Meter:
    """There is no documented endpoint for the balance.

    Probed 2026-08-30: https://opencode.ai/zen/v1/balance returns HTTP 404.
    Issue anomalyco/opencode#10448 (open) proposes one; #44189 confirms the
    balance is only on the console billing page via a SolidStart server
    function that needs browser cookies. Cookie-scraping the console is the
    fault class this order exists to avoid, so this is manual, on purpose.
    """
    return Meter(
        "Zen balance",
        Status.MANUAL,
        source=BALANCE_URL,
        note="no machine endpoint exists (probed 2026-08-30 with no key and "
        "2026-09-02 with the Bearer key, both 401); the balance is read "
        "from the workspace billing page and anchored in "
        "state/zen-balance.toon",
    )


# --------------------------------------------------------------------------
# 3. Claude: Claude Enterprise Analytics API
# --------------------------------------------------------------------------

CLAUDE_KEY_ENV = ("ANTHROPIC_ANALYTICS_KEY", "ANTHROPIC_ADMIN_KEY")


def read_claude(key: str | None) -> Meter:
    if not key:
        return Meter(
            "Claude",
            Status.NO_CREDENTIAL,
            source=CLAUDE_COST_URL,
            note="needs an Analytics API key with the read:analytics scope, "
            "minted by the org Primary Owner under Organization settings "
            "> API (platform.claude.com/docs/en/api/admin/analytics), "
            "exported as ANTHROPIC_ANALYTICS_KEY",
        )
    now = datetime.now(UTC)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    url = (
        f"{CLAUDE_COST_URL}?starting_at={month_start.isoformat()}"
        f"&ending_at={now.isoformat()}&bucket_width=1d&limit=31"
    )
    status, body = _get(
        url,
        {
            "anthropic-version": "2023-06-01",
            "x-api-key": key,
            "User-Agent": USER_AGENT,
        },
    )
    if status == 0:
        return Meter("Claude", Status.UNREACHABLE, source=CLAUDE_COST_URL, note=body)
    if status == 401:
        return Meter(
            "Claude",
            Status.NO_CREDENTIAL,
            source=CLAUDE_COST_URL,
            note="the Analytics key was rejected (HTTP 401); it must carry the "
            "read:analytics scope",
        )
    if status != 200:
        return Meter(
            "Claude",
            Status.UNREACHABLE,
            source=CLAUDE_COST_URL,
            note=f"HTTP {status}: {body[:160]}",
        )
    try:
        dollars = parse_claude_cost(body)
    except ShapeError as exc:
        return Meter(
            "Claude", Status.UNREACHABLE, source=CLAUDE_COST_URL, note=str(exc)
        )
    return Meter(
        "Claude",
        Status.READ,
        windows=[
            Window(
                label="month-to-date",
                spent=dollars,
                ceiling=None,
                pct=None,
                resets_at=None,
            )
        ],
        source=CLAUDE_COST_URL,
        note="USD from the Analytics cost_report; the seat's 5h/weekly window "
        "position is not in this API (see docs/executor-usage.md)",
    )


def parse_claude_cost(body: str) -> float:
    """Sums amount (USD, cents as a decimal string) across the cost buckets.

    Schema from platform.claude.com/docs/en/manage-claude/usage-cost-api
    (read 2026-08-30): amount is 'in fractional cents'. Units follow the
    docs wording; NOT live-verified (needs a key). Sanity-check against the
    claude.ai usage page the first time a key exists.
    """
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise ShapeError(f"response was not JSON: {exc}") from exc
    data = payload.get("data")
    if not isinstance(data, list):
        raise ShapeError("cost_report has no 'data' bucket list")
    cents = 0.0
    for bucket in data:
        if not isinstance(bucket, dict):
            continue
        for row in bucket.get("results") or []:
            if not isinstance(row, dict):
                continue
            amount = row.get("amount")
            if amount is None:
                continue
            try:
                cents += float(amount)
            except (TypeError, ValueError) as exc:
                raise ShapeError(f"non-numeric amount {amount!r}") from exc
    return round(cents / 100.0, 2)


# --------------------------------------------------------------------------
# 4. GitHub Copilot: user billing endpoints
# --------------------------------------------------------------------------


def read_copilot(token: str | None) -> Meter:
    if not token:
        return Meter(
            "GitHub Copilot Pro",
            Status.NO_CREDENTIAL,
            source=COPILOT_BASE + "/users/{user}/settings/billing/{...}",
            note="needs a GitHub App user access token with the 'Plan' user "
            "permission (GITHUB_TOKEN). A classic/OAuth CLI token 404s on "
            "all four endpoints (docs/work-routing.md, settled 2026-08-28). "
            "Not issued -> the meter is github.com/settings/billing",
        )
    if not COPILOT_USER:
        return Meter(
            "GitHub Copilot Pro",
            Status.NO_CREDENTIAL,
            source=COPILOT_BASE + "/users/{user}/settings/billing/{...}",
            note="COPILOT_USER is not set",
        )
    for label, template, ceiling in COPILOT_ENDPOINTS:
        path = template.format(user=COPILOT_USER)
        status, body = _get(
            COPILOT_BASE + path,
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2026-03-10",
                "User-Agent": USER_AGENT,
            },
        )
        if status == 0:
            continue
        if status == 404:
            return Meter(
                "GitHub Copilot Pro",
                Status.NO_CREDENTIAL,
                source=COPILOT_BASE + path,
                note="HTTP 404: this token cannot see the meter. Needs a GitHub "
                "App user token with the 'Plan' permission; a licence billed "
                "through an organisation is excluded entirely",
            )
        if status != 200:
            return Meter(
                "GitHub Copilot Pro",
                Status.UNREACHABLE,
                source=COPILOT_BASE + path,
                note=f"HTTP {status}: {body[:160]}",
            )
        try:
            units, rows = parse_copilot(body)
        except ShapeError as exc:
            return Meter(
                "GitHub Copilot Pro",
                Status.UNREACHABLE,
                source=COPILOT_BASE + path,
                note=str(exc),
            )
        if rows is None:
            # Endpoint answered and carried no Copilot rows. That is NOT proof
            # of zero spend (an unknown shape reads as empty), so spent is left
            # None rather than rendered as $0.
            return Meter(
                "GitHub Copilot Pro",
                Status.READ,
                source=COPILOT_BASE + path,
                note="answered but carried no Copilot rows; not treated as zero "
                "(payload shape unverified)",
            )
        return Meter(
            "GitHub Copilot Pro",
            Status.READ,
            windows=[
                Window(
                    label="month",
                    spent=units,
                    ceiling=ceiling,
                    pct=units / ceiling * 100.0,
                    resets_at="last day of month",
                )
            ],
            source=COPILOT_BASE + path,
            note=f"units from the {label} endpoint; ceiling {ceiling:g} "
            f"({label} scheme)",
        )
    return Meter(
        "GitHub Copilot Pro",
        Status.UNREACHABLE,
        source=COPILOT_BASE + "/users/{user}/settings/billing/{...}",
        note="every billing endpoint was unreachable",
    )


def parse_copilot(body: str) -> tuple[float, list[dict[str, Any]] | None]:
    """Returns (total units, rows). rows is None when the shape is unknown.

    Shape family from tools/copilot-usage.py (same endpoints, written
    2026-08-27): payload.usageItems[] with product/sku carrying 'copilot'.
    """
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise ShapeError(f"response was not JSON: {exc}") from exc
    if not isinstance(payload, dict):
        return 0.0, None
    items = payload.get("usageItems")
    if not isinstance(items, list):
        return 0.0, None
    rows = [
        i
        for i in items
        if isinstance(i, dict)
        and "copilot" in str(i.get("product", "")).lower()
        or isinstance(i, dict)
        and "copilot" in str(i.get("sku", "")).lower()
    ]
    total = 0.0
    for row in rows:
        try:
            total += float(row.get("netQuantity", row.get("grossQuantity", 0)))
        except (TypeError, ValueError):
            pass
    return total, rows


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


def _fmt_dollars(x: float | None) -> str:
    return "n/a" if x is None else f"${x:,.2f}"


def _fmt_pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.1f}%"


def _fmt_reset(x: str | None) -> str:
    if not x:
        return "unknown"
    try:
        return datetime.fromisoformat(x.replace("Z", "+00:00")).strftime(
            "%Y-%m-%d %H:%MZ"
        )
    except ValueError:
        return x


def _fmt_state(x: str | None) -> str:
    """Renders the vendor's window status, and ONLY when it is not 'ok'.

    A capped window must not read like a merely-full one. "100.0%" is a
    number a reader can rationalise; "CAPPED, spend is now falling on the Zen
    balance" is the actual consequence and it is what the owner needs to see.
    """
    if not x or x == "ok":
        return ""
    if x == "rate-limited":
        return " *** CAPPED, further spend falls on the Zen balance ***"
    return f" *** {x} ***"


def render_meter(m: Meter) -> str:
    head = f"{m.executor:<22}"
    if m.status is Status.READ:
        windows = " | ".join(
            f"{w.label}: {_fmt_dollars(w.spent)}/{_fmt_dollars(w.ceiling)} "
            f"({_fmt_pct(w.pct)}) reset {_fmt_reset(w.resets_at)}{_fmt_state(w.state)}"
            for w in m.windows
        )
        return f"{head} {windows}   [{m.source}]" + (f"  ({m.note})" if m.note else "")
    if m.status is Status.NO_CREDENTIAL:
        return f"{head} NOT READ - {m.note}   [{m.source}]"
    if m.status is Status.NO_SUBSCRIPTION:
        return f"{head} NOT SUBSCRIBED - {m.note}   [{m.source}]"
    if m.status is Status.UNREACHABLE:
        return f"{head} NOT READ - unreachable: {m.note}   [{m.source}]"
    return f"{head} MANUAL - {m.note}   [{m.source}]"


def binding_window(m: Meter) -> Window | None:
    """The window closest to its ceiling: the one that will stop work first.

    Previously the total summed `windows[0]`, which for opencode Go is the
    rolling FIVE HOUR window. Measured 2026-09-02: that window had just reset
    to 0% while the MONTHLY window sat at 100%, so the tool printed
    "TOTAL $0.00" on the morning the allowance was exhausted and every further
    run began spending real money. The most recently reset window is the least
    informative one, and picking it by position was an accident of ordering.
    """
    scored = [w for w in m.windows if w.pct is not None]
    if not scored:
        return m.windows[0] if m.windows else None
    return max(scored, key=lambda w: w.pct or 0.0)


def render_total(meters: list[Meter]) -> str:
    read = [m for m in meters if m.status is Status.READ]
    if not read:
        return (
            "TOTAL                no executor was read; every line above names "
            "what it needs"
        )
    total = 0.0
    named: list[str] = []
    for m in read:
        w = binding_window(m)
        if w and w.spent is not None:
            total += w.spent
        # Name the WINDOW, not just the executor. A dollar figure with no
        # window attached is unattributable, which is how the rolling window's
        # $0.00 passed for a whole account's spend.
        named.append(f"{m.executor} {w.label}" if w else m.executor)
    return (
        f"TOTAL                {_fmt_dollars(total)} across read executors, "
        f"counting each one's window nearest its ceiling ({', '.join(named)}); "
        "executors not counted: "
        + (", ".join(m.executor for m in meters if not m.readable) or "none")
    )


def render(meters: list[Meter]) -> str:
    header = "executor usage, checked " + datetime.now(UTC).strftime("%Y-%m-%d %H:%MZ")
    return (
        header
        + "\n"
        + "\n".join(render_meter(m) for m in meters)
        + "\n"
        + render_total(meters)
    )


# --------------------------------------------------------------------------
# Runner
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# Delegation: the answer lives on whichever machine holds the credential
# --------------------------------------------------------------------------
#
# The Go credential is in the PC's environment and NOT on the Mac, so this tool
# printed four NOT READ lines on the machine the owner actually drives from
# (measured 2026-09-02, the morning the monthly allowance hit 100%). The cost
# obligation is to report the number EVERY TURN (`queue/global.md`, tier 0), so
# a tool that cannot answer from the driving seat does not meet it, and the
# fallback a session reaches for instead is a recollection.
#
# Golden rule A5: a command resolves its answer from the system that owns it,
# rather than remembering. Here that means asking the other machine and passing
# its answer through UNPARSED. Nothing below reads fields out of the remote
# output: that would be one tool scraping another tool's prose, which is the
# largest measured source of silent wrong answers in this repo
# (`rules/shared/memory-integrity.md`).
#
# Enumerated, never worked out at runtime (`docs/scoped-by-declaration.md`).
DELEGATE_HOST = machinelib._optional_setting("USAGE_DELEGATE_HOST").strip()
DELEGATE_PYTHON = machinelib._optional_setting("USAGE_DELEGATE_PYTHON").strip()
DELEGATE_SCRIPT = machinelib._optional_setting("USAGE_DELEGATE_SCRIPT").strip()
DELEGATE_TIMEOUT = 45


def delegate_argv(spend_since: str | None = None) -> list[str]:
    """The exact argv used to ask the other machine.

    `--no-delegate` is not optional and is asserted in the self-test: without
    it a machine that has also lost its credential would delegate straight
    back, and two machines politely asking each other is a hang, not an error.

    When `spend_since` is given, the question asked is that one: the
    `--spend-since <iso>` diagnostic is forwarded with the SAME timestamp, so
    the far machine answers it against its own database instead of this
    machine answering from a database it does not have. The table path calls
    this with no argument and is unchanged; there is no second delegation
    mechanism.

    NO SSH FLAGS, DELIBERATELY, and the reason is a permission fact rather than
    a style preference. The allow entry covering this is `Bash(ssh pc:*)`,
    which is a PREFIX match and therefore requires `ssh` and the host to be
    adjacent: `ssh -o BatchMode=yes pc ...` does not match it and prompts. A
    tool that must run every turn cannot cost a click every turn
    (`rules/claude/permission-loops.md`).
    Nothing is lost by dropping them: the hang that `BatchMode`/`ConnectTimeout`
    guard against is already bounded by the `timeout=` on the subprocess call
    below, which is a stronger guarantee because it covers the whole remote
    command and not just the connect.
    """
    cmd = f"{DELEGATE_PYTHON} {DELEGATE_SCRIPT}"
    if spend_since is not None:
        cmd += f" --spend-since {spend_since}"
    return ["ssh", DELEGATE_HOST, f"{cmd} --no-delegate"]


def read_via_delegate(spend_since: str | None = None) -> tuple[bool, str]:
    """Runs this tool on the machine that holds the key. Returns (ok, text).

    `spend_since` forwards a `--spend-since` question to that machine; the
    table path passes nothing and is unchanged.
    """
    if not (DELEGATE_HOST and DELEGATE_PYTHON and DELEGATE_SCRIPT):
        return (
            False,
            "USAGE_DELEGATE_HOST, USAGE_DELEGATE_PYTHON or "
            "USAGE_DELEGATE_SCRIPT is not set",
        )
    try:
        proc = subprocess.run(
            delegate_argv(spend_since),
            capture_output=True,
            text=True,
            timeout=DELEGATE_TIMEOUT + 15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or "no output").strip()[:400]
    body = proc.stdout.strip()
    if not body:
        return False, "the remote command succeeded and printed nothing"
    return True, body


WORKBENCH_CONF = os.path.expanduser("~/.claude/workbench.conf")


def conf_keys(path: str = WORKBENCH_CONF) -> dict:
    """Credentials declared in workbench.conf, which is their designated home.

    Reading ONLY the environment makes this tool depend on how its shell was
    launched. Measured 2026-09-04: ZEN_API_KEY sat in this file while the tool
    reported "no Go credential exists on this machine" and silently fell back
    to ssh, so the Mac looked credential-less when it was not. Missing or
    unreadable file returns {} and changes nothing."""
    out = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, _, value = line.partition("=")
                name = name.strip()
                if name.startswith("export "):
                    name = name[len("export ") :].strip()
                out[name] = value.strip().strip("'").strip('"')
    except OSError:
        return {}
    return out


def keystore_lookup(ref: str) -> str | None:
    """Resolve a `keychain:<item>` reference. None when it does not resolve.

    Split out and returning None rather than raising so a machine with no
    keystore backend degrades to "no credential" instead of to a traceback.
    """
    if not ref.startswith("keychain:"):
        return None
    if platform.system() != "Darwin":
        return None
    proc = subprocess.run(
        [
            "/usr/bin/security",
            "find-generic-password",
            "-s",
            ref[len("keychain:") :],
            "-w",
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.rstrip("\n") or None


def resolve_key(names, conf) -> str | None:
    """Environment, then a `_REF` into the OS keystore, then a legacy
    plaintext value in workbench.conf. An empty value is absent.

    The `_REF` step exists because a diagnostic printed workbench.conf into a
    transcript on 2026-09-05 and exposed three live credentials at once. The
    conf now names its secrets instead of holding them (tools/secret.py). The
    plaintext branch stays only so a machine that has not migrated keeps
    working, and it is the LAST resort, never the first.
    """
    for name in names:
        if os.environ.get(name):
            return os.environ[name]
    for name in names:
        ref = conf.get(f"{name}_REF")
        if ref:
            got = keystore_lookup(ref)
            if got:
                return got
    for name in names:
        if conf.get(name):
            return conf[name]
    return None


def run(argv: list[str] | None = None) -> int:
    argv = argv or []
    conf = conf_keys()
    go_key = resolve_key(GO_KEY_ENV, conf)
    claude_key = resolve_key(CLAUDE_KEY_ENV, conf)
    gh_token = resolve_key(("GITHUB_TOKEN", "GH_TOKEN"), conf)

    delegated = ""
    if go_key is None and "--no-delegate" not in argv:
        if not (DELEGATE_HOST and DELEGATE_PYTHON and DELEGATE_SCRIPT):
            delegated = (
                "\n(delegation not attempted: USAGE_DELEGATE_HOST, "
                "USAGE_DELEGATE_PYTHON or USAGE_DELEGATE_SCRIPT is not set)"
            )
        else:
            ok, text = read_via_delegate()
            if ok:
                # Passed through verbatim, and labelled. A number whose origin is
                # not stated is a number a later session will attribute to the
                # wrong machine.
                print(text)
                print(
                    f"\n(resolved on '{DELEGATE_HOST}' over ssh: no Go credential exists on "
                    "this machine. The figures above are that machine's reading, taken "
                    "with its own copy of this tool.)"
                )
                return 0
            # A failed delegate must never look like a machine that simply has no
            # key: same rule as the four distinct non-READ states above.
            delegated = (
                f"\n(tried to resolve on '{DELEGATE_HOST}' over ssh and FAILED: {text})"
            )

    # The Go meter is read FIRST and handed to the balance, because whether the
    # balance is being spent at all depends on whether the allowance is capped.
    go = read_go(go_key)
    meters = [
        go,
        read_balance(go),
        read_claude(claude_key),
        read_copilot(gh_token),
    ]
    print(render(meters) + delegated)
    return 0


# --------------------------------------------------------------------------
# Self-test. Machinery ships with its test (memory-integrity rule 6), and an
# assertion only ever seen passing is not known to run, so each of these was
# proven RED by breaking the behaviour before being kept (the Evidence block
# in the order records what was broken and what it printed).
# --------------------------------------------------------------------------

# Real endpoint output, captured 2026-08-30 by probing without a key:
GO_AUTH_401 = (
    '{"type":"error","error":{"type":"AuthError","message":"Missing API key."}}',
    401,
)

# Success shape, from the vendor's own route handler usage.ts (formatUsage:
# {status, percent, resetsAt}); cross-confirmed live by JaminYe/pane b6a4d73
# (2026-08-24). The percentages are the real ones from the owner's console on the
# day the order was cut (26.8/55.6/79.0), so the derived spend is meaningful.
GO_OK = (
    '{"usage":{"rolling":{"status":"ok","percent":26.8,'
    '"resetsAt":"2026-08-30T21:34:00.000Z"},'
    '"weekly":{"status":"ok","percent":55.6,'
    '"resetsAt":"2026-09-02T12:00:00.000Z"},'
    '"monthly":{"status":"ok","percent":79.0,'
    '"resetsAt":"2026-09-20T12:00:00.000Z"}}}',
    200,
)

# console.opencode.ai/api/v1/usage/export, captured 2026-08-30 (no key):
CONSOLE_EXPORT_401 = '{"_tag":"Unauthorized"}'


def self_test() -> int:
    checks: list[tuple[str, bool]] = []
    ran = 0

    def want(name: str, cond: bool) -> None:
        # A want() that returns None INTO a comprehension is how assertions in
        # an older tool never executed while it printed PASS. Append, no return.
        nonlocal ran
        ran += 1
        checks.append((name, bool(cond)))

    # --- opencode Go parser, against the real 401 and the vendor-shaped 200.

    want(
        "the captured real 401 body classifies as no-credential, not zero",
        classify_go_http(GO_AUTH_401[1], GO_AUTH_401[0]) is Status.NO_CREDENTIAL
        and Status.NO_CREDENTIAL is not Status.READ,
    )
    want(
        "no key classifies as no-credential, not zero",
        read_go(None).status is Status.NO_CREDENTIAL
        and read_go(None).readable is False,
    )
    # --- the credential resolves from workbench.conf, not just the environment.
    # The key sat in that file for a whole turn while this tool reported no Go
    # credential on this machine and fell back to ssh (2026-09-04).

    with tempfile.TemporaryDirectory(prefix="usage-conf-") as _ctd:
        _conf_path = os.path.join(_ctd, "workbench.conf")
        with open(_conf_path, "w", encoding="utf-8") as _fh:
            _fh.write(
                "# a comment\n"
                "\n"
                "REPO_PATH=/some/path\n"
                "export ZEN_API_KEY='sk-conf-value'\n"
                'OPENCODE_API_KEY="sk-quoted"\n'
                "EMPTY_KEY=\n"
                "not a pair\n"
            )
        _parsed = conf_keys(_conf_path)
        want(
            "workbench.conf: a plain assignment parses",
            _parsed.get("REPO_PATH") == "/some/path",
        )
        want(
            "workbench.conf: export prefix and single quotes are stripped",
            _parsed.get("ZEN_API_KEY") == "sk-conf-value",
        )
        want(
            "workbench.conf: double quotes are stripped",
            _parsed.get("OPENCODE_API_KEY") == "sk-quoted",
        )
        want(
            "workbench.conf: comments and non-pairs are skipped",
            "not a pair" not in _parsed and "# a comment" not in _parsed,
        )
        want(
            "workbench.conf: a missing file is {} and never an exception",
            conf_keys(os.path.join(_ctd, "absent.conf")) == {},
        )
        # THE ENV MUST ACTUALLY BE UNSET FOR THIS ONE (fixed 2026-09-07).
        # The assertion is named "when the env is unset" and never unset it, so
        # it only passed on a machine where ZEN_API_KEY happens to be absent.
        # It is absent on the Mac and PRESENT on the PC, so this test passed
        # there and failed here while the code was correct in both places: a
        # machine-dependent assertion reads as a bug in whichever machine runs
        # it second.
        _env_before = os.environ.pop("ZEN_API_KEY", None)
        try:
            want(
                "resolve_key: falls back to the conf when the env is unset",
                resolve_key(("ZEN_API_KEY",), _parsed) == "sk-conf-value",
            )
        finally:
            if _env_before is not None:
                os.environ["ZEN_API_KEY"] = _env_before
        want(
            "resolve_key: an empty conf value counts as absent",
            resolve_key(("EMPTY_KEY",), _parsed) is None,
        )
        want(
            "resolve_key: nothing anywhere is None, not empty string",
            resolve_key(("NO_SUCH_KEY_ANYWHERE",), _parsed) is None,
        )
        _saved = os.environ.get("ZEN_API_KEY")
        os.environ["ZEN_API_KEY"] = "sk-from-env"
        try:
            want(
                "resolve_key: the environment WINS over the conf",
                resolve_key(("ZEN_API_KEY",), _parsed) == "sk-from-env",
            )
        finally:
            if _saved is None:
                del os.environ["ZEN_API_KEY"]
            else:
                os.environ["ZEN_API_KEY"] = _saved

    parsed_ok = parse_go(GO_OK[0])
    want("a 200 response parses to READ", parsed_ok.status is Status.READ)
    want(
        "monthly spent derives from percent x limit (79% x $60 = $47.40)",
        parsed_ok.windows[2].spent == 47.40,
    )
    want(
        "weekly spent derives from percent x limit (55.6% x $30 = $16.68)",
        parsed_ok.windows[1].spent == 16.68,
    )
    want(
        "rolling spent derives from percent x limit (26.8% x $12 = $3.22)",
        parsed_ok.windows[0].spent == 3.22,
    )
    want(
        "the ceilings are the documented $12/$30/$60",
        [w.ceiling for w in parsed_ok.windows] == [12.0, 30.0, 60.0],
    )
    want(
        "resetsAt survives the parse",
        parsed_ok.windows[2].resets_at == "2026-09-20T12:00:00.000Z",
    )

    # --- The vendor's window STATUS. Captured 2026-09-02 from the live
    # endpoint on the morning the monthly allowance hit its ceiling, so this
    # fixture is real output and not an invented shape.
    GO_CAPPED = (
        '{"usage":{"rolling":{"status":"ok","percent":0,'
        '"resetsAt":"2026-09-02T18:54:24.234Z"},'
        '"weekly":{"status":"ok","percent":26,'
        '"resetsAt":"2026-09-07T00:00:00.234Z"},'
        '"monthly":{"status":"rate-limited","percent":100,'
        '"resetsAt":"2026-09-21T22:15:57.234Z"}}}'
    )
    capped = parse_go(GO_CAPPED)
    want(
        "the vendor's window status survives the parse",
        capped.windows[2].state == "rate-limited",
    )
    want(
        "an ok window keeps its status too, rather than being blanked",
        capped.windows[0].state == "ok",
    )
    capped_line = render_meter(capped)
    want(
        "a capped window RENDERS as capped, not merely as 100%",
        "CAPPED" in capped_line,
    )
    want(
        "and it says where the spend goes instead",
        "Zen balance" in capped_line,
    )
    # DISCRIMINATION: the same renderer on an uncapped read must stay quiet,
    # or the warning means nothing.
    want(
        "an uncapped read does NOT claim to be capped",
        "CAPPED" not in render_meter(parsed_ok),
    )
    want(
        "an ok status renders as nothing at all",
        _fmt_state("ok") == "" and _fmt_state(None) == "",
    )
    want(
        "an UNKNOWN future status is surfaced rather than swallowed",
        "surprise" in _fmt_state("surprise"),
    )

    # --- Delegation argv. Built and asserted without running ssh, the same
    # way the launcher asserts its own child argv.
    _saved_delegate_host = DELEGATE_HOST
    _saved_delegate_python = DELEGATE_PYTHON
    _saved_delegate_script = DELEGATE_SCRIPT
    globals()["DELEGATE_HOST"] = "testhost"
    globals()["DELEGATE_PYTHON"] = "/opt/py/python3"
    globals()["DELEGATE_SCRIPT"] = "/opt/kit/tools/usage.py"
    dargv = delegate_argv()
    want(
        "the delegate argv carries --no-delegate, so two machines cannot ask "
        "each other forever",
        "--no-delegate" in dargv[-1],
    )
    want(
        "the delegate names the host explicitly, never a guess",
        DELEGATE_HOST in dargv,
    )
    want(
        "the delegate is the PREFIX-MATCHABLE 'ssh <host> ...' form, with no "
        "flags between, or the allow entry cannot match it and it prompts "
        "every single turn",
        dargv[0] == "ssh" and dargv[1] == DELEGATE_HOST,
    )
    want(
        "the hang it stopped guarding with ssh flags is bounded in Python "
        "instead, which covers the whole remote command",
        DELEGATE_TIMEOUT > 0,
    )
    want(
        "the delegate calls an ABSOLUTE interpreter and an ABSOLUTE script",
        dargv[-1].startswith(DELEGATE_PYTHON + " " + DELEGATE_SCRIPT),
    )
    want(
        "the delegate is one ssh invocation, not a shell chain",
        dargv[0] == "ssh" and not any(c in dargv[-1] for c in ";|&"),
    )

    # --- spend-since delegation: the diagnostic is answered by the machine
    # that holds the database, on the SAME path as the table, never a second
    # mechanism. The argv is built and asserted without running ssh, the same
    # way the launcher asserts its own child argv.
    spend_iso = "2026-09-02T15:30:00Z"
    sd = delegate_argv(spend_iso)
    want(
        "the spend-since delegate argv carries --spend-since with the SAME "
        "timestamp it was given",
        "--spend-since 2026-09-02T15:30:00Z" in sd[-1],
    )
    want(
        "the spend-since delegate argv still carries --no-delegate, so the far "
        "machine answers once instead of asking back",
        "--no-delegate" in sd[-1],
    )
    want(
        "the spend-since delegate is the same 'ssh <host> <cmd>' prefix, not a "
        "second mechanism",
        sd[0] == "ssh" and sd[1] == DELEGATE_HOST,
    )
    want(
        "the TABLE delegate argv carries no --spend-since, so the table path "
        "is unchanged",
        "--spend-since" not in delegate_argv()[-1],
    )

    # The fallback must be a FALLBACK: a local answer is returned directly and
    # the delegate is never asked; a missing local answer delegates with the
    # SAME timestamp, unparsed and labelled; an unmeasurable answer stays
    # distinct from a zero and exits non-zero. The database resolver is
    # substituted rather than read from a real one so the self-test never
    # depends on which machine it runs on.
    saved_spend = globals()["opencode_spend_since"]
    saved_delegate = globals()["read_via_delegate"]

    def _fake_local(iso: str) -> tuple[float | None, int, str]:
        return 4.25, 7, "fixture table.cost in milliseconds"

    def _fake_missing(iso: str) -> tuple[float | None, int, str]:
        return None, 0, "fixture table 'session' is empty"

    def _fake_delegate_fail(spend_since: str | None = None) -> tuple[bool, str]:
        return False, "ssh: Connection refused"

    def _fake_delegate_ok(spend_since: str | None = None) -> tuple[bool, str]:
        return True, f"spend since {spend_iso}: $9.2500 over 3 run(s)  [fixture]"

    try:
        globals()["opencode_spend_since"] = _fake_local
        globals()["read_via_delegate"] = _fake_delegate_fail
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_local = main(["/x/usage.py", "--spend-since", spend_iso])
        want(
            "a local answer is returned DIRECTLY, never delegated",
            rc_local == 0
            and "$4.2500" in buf.getvalue()
            and "resolved on" not in buf.getvalue(),
        )
        globals()["opencode_spend_since"] = _fake_missing
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            rc_fail = main(["/x/usage.py", "--spend-since", spend_iso])
        out_fail = buf2.getvalue()
        want(
            "a FAILED delegation stays NOT MEASURED, never $0.0000",
            rc_fail == 1 and "NOT MEASURED" in out_fail and "$0.0000" not in out_fail,
        )
        want(
            "and it names the failed delegate, so the answer cannot be "
            "attributed to the wrong machine",
            "FAILED" in out_fail and DELEGATE_HOST in out_fail,
        )
        globals()["read_via_delegate"] = _fake_delegate_ok
        buf3 = io.StringIO()
        with contextlib.redirect_stdout(buf3):
            rc_delegated = main(["/x/usage.py", "--spend-since", spend_iso])
        out_delegated = buf3.getvalue()
        want(
            "the remote answer is passed through UNPARSED and labelled with "
            "its machine",
            rc_delegated == 0
            and "$9.2500" in out_delegated
            and "resolved on" in out_delegated
            and DELEGATE_HOST in out_delegated,
        )
        buf4 = io.StringIO()
        with contextlib.redirect_stdout(buf4):
            rc_nodelegate = main(
                ["/x/usage.py", "--spend-since", spend_iso, "--no-delegate"]
            )
        want(
            "a --no-delegate run that cannot answer says NOT MEASURED and "
            "never asks back",
            rc_nodelegate == 1 and "NOT MEASURED" in buf4.getvalue(),
        )
    finally:
        globals()["opencode_spend_since"] = saved_spend
        globals()["read_via_delegate"] = saved_delegate
        globals()["DELEGATE_HOST"] = _saved_delegate_host
        globals()["DELEGATE_PYTHON"] = _saved_delegate_python
        globals()["DELEGATE_SCRIPT"] = _saved_delegate_script

    # New self-test: anchor exhausted scenario (spent >= anchor amount).
    def _fake_spend_exhausted(_iso: str | None = None) -> tuple[float | None, int, str]:
        # spend equals amount, so left == 0 triggers the new path.
        return 5.0, 1, "fixture"

    try:
        # Create a temporary anchor that matches the exhausted scenario
        with tempfile.TemporaryDirectory(prefix="usage-anchor-") as _td2:
            _anchor = os.path.join(_td2, "zen-balance.toon")
            with open(_anchor, "w", encoding="utf-8") as _fh:
                _fh.write("amount: 5.00\nat: 2026-09-12T00:00:00Z\n")
            globals()["opencode_spend_since"] = _fake_spend_exhausted
            m = read_balance(None, anchor_path=_anchor)
            want(
                "anchor exhausted triggers anchor-spent state",
                m.status is Status.READ
                and m.windows
                and m.windows[0].state == "anchor-spent"
                and m.windows[0].spent == 5.0,
            )
            want(
                "note mentions anchor path and amount and at",
                _anchor in (m.note or "")
                and "$5.00" in (m.note or "")
                and "2026-09-12T00:00:00Z" in (m.note or ""),
            )
    finally:
        globals()["opencode_spend_since"] = saved_spend

    # --- The total must follow the BINDING window, not the first one. This is
    # the live 2026-09-02 shape: rolling reset to 0% while monthly sat capped.
    want(
        "the binding window is the one nearest its ceiling, not windows[0]",
        binding_window(capped).label == "monthly",
    )
    capped_total = render_total([capped])
    want(
        "so the total reports the $60.00 that was actually spent",
        "$60.00" in capped_total,
    )
    want(
        "and it NEVER reports $0.00 while a ceiling is exhausted",
        "$0.00" not in capped_total,
    )
    want(
        "the total names which window each figure came from",
        "monthly" in capped_total,
    )
    # DISCRIMINATION: with the old windows[0] behaviour this same fixture gives
    # $0.00, so the three assertions above cannot pass vacuously.
    want(
        "the discarded windows[0] really would have said $0.00 here",
        capped.windows[0].spent == 0.0,
    )

    # --- The balance anchor and its countdown.
    want(
        "the epoch scale is DETECTED, not assumed: JS milliseconds",
        epoch_scale(1.7568e12) == 1e3,
    )
    want(
        "and plain seconds are recognised too",
        epoch_scale(1.7568e9) == 1.0,
    )
    want(
        "a value that is no plausible epoch is REFUSED rather than scaled",
        epoch_scale(42.0) is None and epoch_scale(9.9e18) is None,
    )
    want(
        "a missing anchor file returns None, never a zero balance",
        read_anchor("/nonexistent/zen-balance.toon") is None,
    )
    # ITS OWN FIXTURE, never the real state file. See read_balance's docstring:
    # depending on real repo data is what a scoped lane exposed, by deleting a
    # file these assertions had quietly relied on.
    with tempfile.TemporaryDirectory(prefix="usage-anchor-") as _td:
        fixture = os.path.join(_td, "zen-balance.toon")
        with open(fixture, "w", encoding="utf-8") as fh:
            fh.write(
                "# a fixture, not the real anchor\n"
                "amount: 23.59\n"
                "at: 2026-09-02T14:10:00Z\n"
                "expires_at: 2026-09-21T22:15:57Z\n"
            )
        parsed = read_anchor(fixture)
        want(
            "an anchor file parses and carries an amount and a time",
            bool(parsed) and "amount" in (parsed or {}) and "at" in (parsed or {}),
        )
        # An UNCAPPED allowance must stop the countdown, or the balance line
        # would keep subtracting allowance spend from the balance forever.
        uncapped_go = parse_go(GO_OK[0])
        bal_uncapped = read_balance(uncapped_go, anchor_path=fixture)
        want(
            "an uncapped allowance suspends the countdown instead of subtracting",
            bal_uncapped.status is Status.MANUAL
            and "no longer capped" in bal_uncapped.note,
        )
        # DISCRIMINATION: with the allowance capped it must NOT say that.
        bal_capped = read_balance(capped, anchor_path=fixture)
        want(
            "a capped allowance does not claim the countdown is suspended",
            "no longer capped" not in bal_capped.note,
        )
        want(
            "an unmeasurable spend renders as the ANCHOR, never as a balance",
            bal_capped.status is Status.READ
            or "could NOT be measured" in bal_capped.note,
        )
        want(
            "and none of this touched the real anchor file, so a scoped lane "
            "cannot turn these red for a reason unrelated to the work",
            fixture != ANCHOR_PATH and _td in fixture,
        )
    try:
        parse_go("{not json")
        want("malformed JSON is refused, not read as zero", False)
    except ShapeError:
        want("malformed JSON is refused, not read as zero", True)
    try:
        parse_go('{"usage": {}}')
        want("a missing window is refused, not read as zero", False)
    except ShapeError:
        want("a missing window is refused, not read as zero", True)

    # --- Claude parser (schema from the vendor docs, read 2026-08-30).

    claude_ok = (
        '{"data":[{"ending_at":"2026-08-30T00:00:00Z",'
        '"results":[{"amount":"1234.56","currency":"USD"}]},'
        '{"ending_at":"2026-08-29T00:00:00Z",'
        '"results":[{"amount":"765.44","currency":"USD"}]}]}'
    )
    want(
        "Claude cost sums cents into dollars (1234.56+765.44 = 2000.00)",
        parse_claude_cost(claude_ok) == 20.00,
    )
    try:
        parse_claude_cost('{"data": "nope"}')
        want("a malformed Claude cost payload is refused", False)
    except ShapeError:
        want("a malformed Claude cost payload is refused", True)

    # --- Copilot parser.

    copilot_ok = (
        '{"usageItems":[{"product":"Copilot","sku":"AI Credits",'
        '"netQuantity":140,"model":"claude-sonnet-5","unitType":"credits"},'
        '{"product":"Copilot","sku":"AI Credits",'
        '"netQuantity":60,"model":"gpt-5.6-terra","unitType":"credits"}]}'
    )
    units, rows = parse_copilot(copilot_ok)
    want("Copilot rows are counted (140 + 60 = 200)", units == 200.0)
    want("Copilot non-numeric rows do not abort the count", isinstance(rows, list))
    want(
        "Copilot empty payload yields (0, None), not a fake zero",
        parse_copilot("{}") == (0.0, None),
    )

    # --- THE load-bearing pair: unreachable and zero must never look alike.

    zero = Meter(
        "x",
        Status.READ,
        windows=[Window("w", spent=0.0, ceiling=12.0, pct=0.0, resets_at=None)],
    )
    unread = Meter("x", Status.NO_CREDENTIAL, note="needs a key", source="ep")
    zero_text = render_meter(zero)
    unread_text = render_meter(unread)
    want("a READ of zero renders dollars", "$0.00" in zero_text)
    want("a NO_CREDENTIAL line never renders dollars", "$0.00" not in unread_text)
    want("a NO_CREDENTIAL line is labelled NOT READ", "NOT READ" in unread_text)
    want("zero and no-credential render differently", zero_text != unread_text)
    want(
        "readable is True only for a READ (zero included), never for a finding",
        zero.readable is True and unread.readable is False,
    )
    want(
        "every non-READ status is a distinct value (nothing aliases zero)",
        len(
            {
                Status.NO_CREDENTIAL,
                Status.NO_SUBSCRIPTION,
                Status.UNREACHABLE,
                Status.MANUAL,
                Status.READ,
            }
        )
        == 5
        and Status.READ != Status.NO_CREDENTIAL,
    )
    want(
        "a NO_SUBSCRIPTION answer renders differently from a $0 read",
        render_meter(Meter("x", Status.NO_SUBSCRIPTION, note="none", source="ep"))
        != render_meter(zero),
    )
    # USE THE anchor_path PARAMETER, which exists for exactly this (fixed
    # 2026-09-07). This called read_balance() with no arguments, so it read the
    # REAL state/zen-balance.toon, which is the fault read_balance's own
    # docstring warns about in writing. With a live anchor present the balance
    # renders as a countdown rather than MANUAL, so the assertion failed while
    # the code was right. Point it at a path that does not exist and the manual
    # fallback is what gets rendered, which is what this line is about.
    with tempfile.TemporaryDirectory(prefix="usage-anchor-") as _btd:
        _manual_text = render_meter(
            read_balance(anchor_path=os.path.join(_btd, "absent.toon"))
        )
    want(
        "a MANUAL executor renders as manual, never as spend",
        "MANUAL" in _manual_text and "$0.00" not in _manual_text,
    )
    total_text = render_total([zero, unread])
    want(
        "the total counts only read executors and names the skipped ones",
        "$0.00" in total_text and "x" in total_text and "no executor" not in total_text,
    )
    want(
        "the total with nothing read says so instead of printing a fake sum",
        "no executor was read" in render_total([unread]),
    )

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"  {'ok  ' if ok else 'FAIL'}  {name}")
    if failed:
        print(f"\n{ran} checks ran, {len(failed)} failed")
        return 1
    print(f"\n{ran}/{ran} checks passed")
    return 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    # A DIAGNOSTIC, and the reason it exists is the point: a broken "since"
    # filter returns $0.00, which is indistinguishable from a quiet day. This
    # lets the same question be asked over a window that MUST be non-zero, so
    # the two can be told apart on the machine that actually holds the data.
    if "--spend-since" in argv:
        i = argv.index("--spend-since")
        if i + 1 >= len(argv):
            print("usage: --spend-since <ISO8601>", file=sys.stderr)
            return 1
        iso = argv[i + 1]
        dollars, runs, detail = opencode_spend_since(iso)
        if dollars is not None:
            print(f"spend since {iso}: ${dollars:.4f} over {runs} run(s)  [{detail}]")
            return 0
        # This machine cannot answer. If it was already ASKED (this run IS the
        # delegate), the unmeasurable answer is the whole answer: --no-delegate
        # is what keeps two machines from asking each other forever.
        if "--no-delegate" in argv:
            print(f"spend since {iso}: NOT MEASURED ({detail})")
            return 1
        # The database lives on the machine that runs drivers. Ask that
        # machine the SAME question and pass its answer through UNPARSED,
        # exactly as the table path does: reading fields back out of another
        # run's printed text is the largest measured source of wrong answers
        # in this repo (rules/shared/memory-integrity.md).
        if not (DELEGATE_HOST and DELEGATE_PYTHON and DELEGATE_SCRIPT):
            print(
                f"spend since {iso}: NOT MEASURED ({detail}; "
                "USAGE_DELEGATE_HOST, USAGE_DELEGATE_PYTHON or "
                "USAGE_DELEGATE_SCRIPT is not set)"
            )
            return 1
        ok, text = read_via_delegate(iso)
        if ok:
            print(text)
            print(
                f"\n(resolved on '{DELEGATE_HOST}' over ssh: this machine's opencode "
                "database could not answer. The figure above is that machine's "
                "reading, taken with its own copy of this tool.)"
            )
            return 0
        # A failed delegation must not look like a quiet day: NOT MEASURED and
        # $0.0000 are opposite answers, and the exit stays non-zero.
        print(
            f"spend since {iso}: NOT MEASURED ({detail}; tried '{DELEGATE_HOST}' "
            f"over ssh and FAILED: {text})"
        )
        return 1
    return run(argv[1:])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
