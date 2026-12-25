"""Refuse a shell command that no allow entry covers, before it becomes a dialog.

The owner, 2026-10-25: "stop doing this and guardrail it" and "I keep getting the
permission prompts we have a pretty defined flow - make sure it will work".
shell-form-guard refuses known-bad FORMS, one rule per past prompt, so any
command nobody allowlisted (a new script, a guessed path) still reached them as a
dialog. This checks the command against the allow list itself: unmatched means
DENY with a rewrite instruction, so the session does the work, not the owner.

DECLARED SCOPE, enumerated:
  reads   : stdin (the PreToolUse payload); the four settings files in
            settings_files(); in --corpus mode, the transcripts and the prompt
            log named on the command line.
  writes  : NOTHING.
  decides : "deny" only. It can never allow, approve or suppress a prompt; a
            matched command gets no opinion and the normal rules apply.
FAIL-OPEN: any error prints nothing and exits 0.

Called from shell-form-guard.ps1 after its form rules pass.
--corpus <prompts.tsv> <jsonl...> replays past commands and reports false
blocks (ran silent, would be refused) and catches (prompted, would be refused).
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

TOOLS = ("Bash", "PowerShell")

# Commands Claude Code runs without a rule, measured by --corpus on 2026-10-25:
# each ran silent in past sessions with no allow entry covering it. A first word
# here is never refused. Grow it only from corpus false blocks, never by guess.
# The file verbs are what acceptEdits mode (settings.json defaultMode) runs
# silently. Classes the corpus showed as "silent" but that DID prompt the owner
# (a script or exe by absolute path: docker-heal.ps1 on 2026-10-25,
# agents-in-flight.sh on 2026-10-23) stay refused: the prompt log misses rows.
FREE_FIRST_WORDS = {
    "Bash": {"rm", "rmdir", "mkdir", "touch", "mv", "cp", "sleep"},
    "PowerShell": {"set-location", "stop-process", "start-sleep", "sleep"},
}


def settings_files(cwd: str | None) -> list[Path]:
    home = Path.home() / ".claude"
    files = [home / "settings.json", home / "settings.local.json"]
    if cwd:
        files += [
            Path(cwd) / ".claude" / "settings.json",
            Path(cwd) / ".claude" / "settings.local.json",
        ]
    return files


def load_rules(cwd: str | None) -> dict[str, dict[str, list[str]]]:
    rules: dict[str, dict[str, list[str]]] = {
        t: {"allow": [], "deny": [], "ask": []} for t in TOOLS
    }
    for f in settings_files(cwd):
        try:
            perms = json.loads(f.read_text(encoding="utf-8")).get("permissions", {})
        except (OSError, ValueError):
            continue
        for kind in ("allow", "deny", "ask"):
            for entry in perms.get(kind, []) or []:
                for tool in TOOLS:
                    if entry == tool:
                        rules[tool][kind].append("*")
                    elif entry.startswith(tool + "(") and entry.endswith(")"):
                        rules[tool][kind].append(entry[len(tool) + 1 : -1])
    return rules


def _glob(pattern: str, cmd: str) -> bool:
    rx = ".*".join(re.escape(p) for p in pattern.split("*"))
    return re.fullmatch(rx, cmd, flags=re.DOTALL) is not None


def rule_matches(pattern: str, cmd: str) -> bool:
    if pattern == "*":
        return True
    if pattern.endswith(":*"):
        prefix = pattern[:-2]
        return cmd == prefix or _glob(prefix + "*", cmd)
    if "*" in pattern:
        if pattern.endswith(" *") and _glob(pattern[:-2], cmd):
            return True
        return _glob(pattern, cmd)
    return cmd == pattern


def split_segments(cmd: str) -> list[str]:
    """Split on | && || ; outside quotes. shell-form-guard refuses chains, so
    in practice this splits pipes."""
    segs, cur, quote, i = [], [], None, 0
    while i < len(cmd):
        c = cmd[i]
        if quote:
            cur.append(c)
            if c == "\\" and quote == '"' and i + 1 < len(cmd):
                cur.append(cmd[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
            cur.append(c)
        elif c in "|;&":
            two = cmd[i : i + 2]
            if two in ("||", "&&"):
                i += 1
            elif c == "&" and (
                i + 1 < len(cmd) and cmd[i + 1] == ">" or i > 0 and cmd[i - 1] in "<>"
            ):
                cur.append(c)
                i += 1
                continue
            elif c == "&":
                cur.append(c)
                i += 1
                continue
            segs.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    segs.append("".join(cur))
    return [s.strip() for s in segs if s.strip()]


REDIRECT = re.compile(r"\s+(\d?>>?|&>|\d>&\d)\s*(\S+)?(?=\s|$)")


def unmatched_segments(tool: str, cmd: str, rules) -> list[str]:
    allow, deny, ask = rules[tool]["allow"], rules[tool]["deny"], rules[tool]["ask"]
    missing = []
    for seg in split_segments(cmd.strip()):
        seg = REDIRECT.sub("", seg).strip()
        first = seg.split()[0] if seg.split() else ""
        if first == "cd" or first.lower() in FREE_FIRST_WORDS[tool]:
            continue
        # A PowerShell segment that is only a string literal is a value fed to
        # the next segment, not a command.
        if tool == "PowerShell" and seg[:1] in "'\"" and seg[-1:] == seg[:1]:
            continue
        if any(rule_matches(p, seg) for p in allow + deny + ask):
            continue
        missing.append(seg)
    return missing


def hook() -> None:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        tool = payload.get("tool_name", "")
        cmd = (payload.get("tool_input") or {}).get("command", "")
        if tool not in TOOLS or not cmd.strip():
            return
        rules = load_rules(payload.get("cwd"))
        missing = unmatched_segments(tool, cmd, rules)
        if not missing:
            return
        other = "Bash" if tool == "PowerShell" else "PowerShell"
        if not unmatched_segments(other, cmd, rules):
            missing = [
                m
                + f" (THE SAME COMMAND IS ALLOWED ON THE {other.upper()} TOOL: run it there)"
                for m in missing
            ]
        reason = (
            "BLOCKED by allowlist-guard: NO ALLOW ENTRY COVERS "
            + " AND ".join(repr(m[:160]) for m in missing)
            + ", so it would stop and ask the owner. Do NOT retry it and do NOT ask them. Rewrite it into a form the allow list "
            "already covers (docs/command-forms.md and the machine table; a script under tools/ runs through the "
            "absolute Python313 interpreter, which is allowed with any arguments on the Bash tool). If no allowed form "
            "can do it, append one line to reports/personas/fast-lane/INBOX.md naming the exact command, and carry on "
            "with other work."
        )
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": reason,
                    }
                }
            )
        )
    except Exception:
        return


def corpus(tsv: str, transcripts: list[str]) -> int:
    prompted = set()
    for line in Path(tsv).read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split("\t")
        # count, first seen, last seen, match kind, tool, input
        if len(parts) >= 6 and parts[4] in TOOLS:
            prompted.add((parts[4], parts[5].strip()))
    rules = load_rules(os.getcwd())
    uses, blocked_by_hook = {}, set()
    for t in transcripts:
        for raw in Path(t).read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                msg = json.loads(raw).get("message") or {}
            except ValueError:
                continue
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for item in content:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "tool_use" and item.get("name") in TOOLS:
                    cmd = (item.get("input") or {}).get("command", "")
                    if cmd:
                        uses[item["id"]] = (item["name"], cmd.strip())
                elif item.get("type") == "tool_result":
                    text = json.dumps(item.get("content"))
                    if "hook error" in text or "BLOCKED by" in text:
                        blocked_by_hook.add(item.get("tool_use_id"))
    seen, false_blocks, catches, misses = set(), [], [], []
    for uid, (tool, cmd) in uses.items():
        if uid in blocked_by_hook or (tool, cmd) in seen:
            continue
        seen.add((tool, cmd))
        refused = bool(unmatched_segments(tool, cmd, rules))
        if (tool, cmd) in prompted:
            (catches if refused else misses).append((tool, cmd))
        elif refused:
            false_blocks.append((tool, cmd, unmatched_segments(tool, cmd, rules)))
    print(
        f"commands {len(seen)}  prompted {len(catches) + len(misses)}  caught {len(catches)}  "
        f"missed {len(misses)}  false_blocks {len(false_blocks)}"
    )
    for tool, cmd, segs in false_blocks:  # noqa: B007
        print(f"FALSE\t{tool}\t{segs[0][:140]}")
    for tool, cmd in misses:
        print(f"MISS\t{tool}\t{cmd[:140]}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--corpus":
        sys.exit(corpus(sys.argv[2], sys.argv[3:]))
    hook()
