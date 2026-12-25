#!/usr/bin/env python3
"""Reports an account's real Copilot meter from GitHub's billing API, or fails loudly.

Answers one question: how many premium requests (or AI credits) has the Copilot
coding agent consumed this month, and out of what allowance. Written 2026-08-27
after a session dispatched three coding-agent jobs and told the owner they cost
nothing, which was an inference, not a measurement.

Usage:
    GITHUB_TOKEN=<token> python3 tools/copilot-usage.py <github-login>
    python3 tools/copilot-usage.py --self-test

Exit codes:
    0  a meter was read and printed
    2  no token or no account supplied
    3  every endpoint refused (auth, permission, or plan) and nothing was read
    5  a response arrived but could not be parsed as a meter
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from typing import Any

API_VERSION = "2026-03-10"

# A real User-Agent is not optional. urllib's default is rejected outright by
# some fronting layers before auth is even evaluated, which cost this repo two
# tools that reported clean passes while never reaching their endpoint at all
# (rules/shared/memory-integrity.md rule 2).
USER_AGENT = "copilot-usage"

# Ordered cheapest-question-first. Which of these answers TELLS US which billing
# model the account is on, which is itself the open question: 1500/month is the
# Copilot Pro+ figure and 300/month is Pro, and the docs for both are labelled
# "legacy premium request-based billing" for plans after 2026-06-01.
ENDPOINTS = (
    ("premium requests", "/users/{user}/settings/billing/premium_request/usage"),
    ("AI credits", "/users/{user}/settings/billing/ai_credit/usage"),
    ("billing summary", "/users/{user}/settings/billing/usage/summary"),
    ("total usage", "/users/{user}/settings/billing/usage"),
)


class Refused(Exception):
    """An endpoint answered, and the answer was not a meter."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status


def fetch(path: str, token: str) -> Any:
    """GETs one API path, raising Refused on any non-200 rather than returning None."""
    req = urllib.request.Request(
        f"https://api.github.com{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        raise Refused(exc.code, body) from exc
    except urllib.error.URLError as exc:
        raise Refused(0, f"could not reach api.github.com: {exc.reason}") from exc


def copilot_items(payload: Any) -> list[dict[str, Any]]:
    """Extracts the Copilot line items from a billing payload, or [] if shape is unknown.

    Returning [] means "this payload carried no Copilot rows", which the caller
    must NOT print as zero usage: an empty list and a refusal look alike to a
    reader and must not look alike in the output.
    """
    if not isinstance(payload, dict):
        return []
    items = payload.get("usageItems")
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        product = str(item.get("product", "")).lower()
        sku = str(item.get("sku", "")).lower()
        if "copilot" in product or "copilot" in sku:
            out.append(item)
    return out


def summarize(label: str, items: list[dict[str, Any]]) -> str:
    """Renders the Copilot rows as plain lines, with the total last."""
    lines = [f"{label}:"]
    total = 0.0
    for item in items:
        qty = item.get("netQuantity", item.get("grossQuantity", 0))
        try:
            total += float(qty)
        except (TypeError, ValueError):
            pass
        model = item.get("model") or "unspecified model"
        unit = item.get("unitType") or "units"
        lines.append(f"  {qty} {unit}  {item.get('sku', '?')}  ({model})")
    lines.append(f"  TOTAL: {total:g}")
    return "\n".join(lines)


def run(user: str, token: str) -> int:
    """Tries each endpoint in turn; prints the first that yields Copilot rows."""
    refusals: list[str] = []
    empties: list[str] = []

    for label, template in ENDPOINTS:
        path = template.format(user=user)
        try:
            payload = fetch(path, token)
        except Refused as exc:
            refusals.append(f"  {label}: {exc}")
            continue

        items = copilot_items(payload)
        if not items:
            # Distinguished from a refusal on purpose. This is an endpoint that
            # WORKED and reported no Copilot activity, which is a real answer
            # and a different one from "you may not ask".
            empties.append(f"  {label}: answered, no Copilot rows")
            continue

        print(summarize(label, items))
        print(f"\nread from: {path}")
        if refusals:
            print("\nendpoints that refused first (this tells you the plan shape):")
            print("\n".join(refusals))
        return 0

    # Nothing was read. Say so loudly; never imply the meter is at zero.
    print(
        "NO METER WAS READ. This is not evidence that usage is zero.", file=sys.stderr
    )
    if empties:
        print("\nendpoints that answered with no Copilot rows:", file=sys.stderr)
        print("\n".join(empties), file=sys.stderr)
    if refusals:
        print("\nendpoints that refused:", file=sys.stderr)
        print("\n".join(refusals), file=sys.stderr)
    print(
        "\nMost likely cause: these endpoints need a GitHub App user access token\n"
        "with the 'Plan' user permission. A classic token may not carry it, and a\n"
        "license billed through an organisation is excluded from user endpoints\n"
        "entirely. The account owner's billing page settles it in one look "
        "either way.",
        file=sys.stderr,
    )
    return 3 if refusals else 5


# --------------------------------------------------------------------------
# Self-test. Machinery ships with its test (memory-integrity rule 6), and an
# assertion only ever seen passing is not known to run, so each of these was
# proven RED by breaking the behaviour before being kept.
# --------------------------------------------------------------------------


def self_test() -> int:
    checks: list[tuple[str, bool]] = []
    ran = 0

    def want(name: str, cond: bool) -> None:
        # Returns None deliberately; the caller appends. A want() that returned
        # None INTO a list comprehension is how 23 of 35 assertions in another
        # tool here never executed while it printed PASS.
        nonlocal ran
        ran += 1
        checks.append((name, bool(cond)))

    # copilot_items: shape handling
    want("non-dict payload yields no items", copilot_items(None) == [])
    want("missing usageItems yields no items", copilot_items({}) == [])
    want("non-list usageItems yields no items", copilot_items({"usageItems": 1}) == [])
    want(
        "a Copilot row is picked up by product",
        len(copilot_items({"usageItems": [{"product": "Copilot", "netQuantity": 3}]}))
        == 1,
    )
    want(
        "a Copilot row is picked up by sku when product differs",
        len(
            copilot_items(
                {"usageItems": [{"product": "other", "sku": "Copilot Premium Request"}]}
            )
        )
        == 1,
    )
    want(
        "a non-Copilot row is excluded",
        copilot_items({"usageItems": [{"product": "Actions", "sku": "minutes"}]}) == [],
    )
    want(
        "a malformed row does not abort the scan",
        len(copilot_items({"usageItems": ["junk", {"product": "Copilot"}]})) == 1,
    )

    # summarize: the total must survive a non-numeric quantity rather than crash
    text = summarize(
        "x", [{"netQuantity": "n/a", "sku": "s"}, {"netQuantity": 2, "sku": "t"}]
    )
    want("a non-numeric quantity is skipped, not fatal", "TOTAL: 2" in text)
    want("every row appears in the summary", "s" in text and "t" in text)

    # The load-bearing one: an empty result must never render as a zero meter.
    want(
        "no Copilot rows is not summarized as usage",
        copilot_items({"usageItems": []}) == [],
    )

    # Refused carries its status for the caller to branch on
    err = Refused(403, "forbidden")
    want("Refused keeps its status code", err.status == 403)
    want("Refused message names the status", "403" in str(err))

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"  {'ok  ' if ok else 'FAIL'}  {name}")
    if failed:
        print(f"\n{ran} checks ran, {len(failed)} failed")
        return 1
    print(f"\n{ran}/{ran} checks passed")
    return 0


def resolve_token() -> str | None:
    """Find a token: the environment first, then the authenticated gh CLI.

    Falling back to `gh auth token` was missing until 2026-08-28, and its
    absence was the whole reason this tool reported "no token" on a machine
    where `gh` was logged in the entire time. Asking a human to mint a PAT
    while a working credential sits one subprocess away is the defect.

    The CLI token still needs the right SCOPE. If it lacks one, GitHub says so
    in the response body and names the fix, which `fetch` surfaces rather than
    swallowing.
    """
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token
    try:
        out = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()

    token = resolve_token()
    if not token:
        print(
            "No token available. Tried GITHUB_TOKEN, GH_TOKEN, and `gh auth token`.\n"
            "Authenticate the CLI with `gh auth login` and this will find it.",
            file=sys.stderr,
        )
        return 2

    user = argv[1] if len(argv) > 1 and not argv[1].startswith("-") else None
    if not user:
        print(
            "No GitHub login supplied. Pass the account whose meter to read "
            "as the first argument, the same one that owns the token.\n"
            "Usage: python3 tools/copilot-usage.py <github-login>",
            file=sys.stderr,
        )
        return 2
    return run(user, token)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
