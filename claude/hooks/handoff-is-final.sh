#!/usr/bin/env bash
# handoff-is-final.sh , PreToolUse guard: a handoff ENDS the session.
# POSIX mirror of handoff-is-final.ps1. Same rules, same scope, same limits;
# that file carries the full rationale and is the one to read. Keep the two in
# step: a rule that fires on one platform and not the other is a hole that only
# shows up on the machine you are not using.
#
# WHY, in one line: on 2026-09-13 a quarterback wrote a reentry brief, handed
# off, and kept committing code and launching drivers for another five minutes,
# so the brief its successor was told to trust was stale before it was read.
# Nothing made it stop, because writing a handoff is just a file write.
#
# THE HANDOFF IS THE FINAL STEP, AND PREP COMES BEFORE IT (the owner, 2026-09-13).
# Once the handoff is written nothing else can act, so any commit, push or
# surface sync MUST happen before the file is written.
#
# DECLARED SCOPE, enumerated, never inferred:
#   reads   : stdin (the PreToolUse JSON payload); the marker directory;
#             `git status`/`git log` in the memory bank
#   writes  : ONE marker file per session id, under state/handoff-sessions/
#   decides : "deny" only, on (1) a handoff write with unpushed commits and
#             (2) any state-changing call after this session handed off.
# It can NEVER approve, allow, or suppress a prompt.
#
# FAIL-OPEN by construction: any parse error, missing field or unexpected
# failure exits 0 with no output, which is "no opinion".
#
# THIS FILE MUST STAY MODE 755. settings.json registers it by bare path, so a
# 644 copy is simply never executed and the guard silently does not exist on the
# Mac, while the .ps1 keeps working on the PC and everything looks fine. A .sh
# authored on Windows lands 644 by default; restore it with
# `git update-index --chmod=+x hooks/handoff-is-final.sh`.
#
# AND A PATHSPEC COMMIT DROPS THE BIT AGAIN. `git commit -- <path>` takes the
# WORKING TREE state of that path, and Windows has no exec bit to give, so
# including this file in an unrelated pathspec commit silently reverts it to
# 644. Measured twice on 2026-09-13. The mode only survives when the same
# commit also carries a content change, which is why this note exists here
# rather than in a commit message nobody will read again.
#
# RESOLVED 2026-09-13 by removing the dependency. Three attempts to land the
# exec bit failed, and the last one proved why: on Windows a PATHSPEC commit
# cannot carry a staged mode change at all, because it re-reads the working
# tree, where there is no exec bit to read. Adding a content change alongside
# the chmod does not help either; that appeared to work once and did not.
#
# So settings.json now registers this hook as `bash "<path>"` rather than by
# bare path, and the mode stops mattering on every platform. The general rule
# for this repo: a .sh authored on Windows should be invoked through `bash`,
# not made executable, because nothing here can reliably make it executable.

set -u

RAW="$(cat 2>/dev/null || true)"
[ -n "$RAW" ] || exit 0

# python is the parser here for the same reason drive-lane uses a real one:
# a regex over JSON is the prose-scraping fault this repo keeps paying for
# (rules/shared/memory-integrity.md rule 2). No python means no opinion. Each
# candidate is probed by RUNNING it: on this PC `python3` is the Microsoft Store
# stub, which `command -v` finds and which runs nothing.
PY=""
for _c in python3 python; do
    "$_c" -c "import sys" >/dev/null 2>&1 && { PY="$_c"; break; }
done
[ -n "$PY" ] || exit 0

CONF="${WORKBENCH_CONF:-$HOME/.claude/workbench.conf}"
[ -f "$CONF" ] || exit 0
REPO="$(sed -n 's/^REPO_PATH=//p' "$CONF" | tr -d '\r' | head -n 1)"
[ -n "$REPO" ] || exit 0
MARKER_DIR="$(dirname "$REPO")/state/handoff-sessions"

FIELDS="$(printf '%s' "$RAW" | "$PY" -c '
import json, re, sys
try:
    p = json.load(sys.stdin)
except Exception:
    sys.exit(0)
sid = str(p.get("session_id") or "")
if not sid:
    sys.exit(0)
tool = str(p.get("tool_name") or "")
tin = p.get("tool_input") or {}
path = str(tin.get("file_path") or "") if isinstance(tin, dict) else ""
safe = re.sub(r"[^A-Za-z0-9_.-]", "_", sid)
handoff = "1" if (tool in ("Write", "Edit", "NotebookEdit")
                  and re.search(r"[\\/]reentry-[^\\/]*\.md$", path, re.I)) else "0"
print(safe); print(tool); print(path); print(handoff)
' 2>/dev/null || true)"
[ -n "$FIELDS" ] || exit 0

SAFE_ID="$(printf '%s\n' "$FIELDS" | sed -n 1p)"
TOOL="$(printf '%s\n' "$FIELDS" | sed -n 2p)"
TARGET="$(printf '%s\n' "$FIELDS" | sed -n 3p)"
IS_HANDOFF="$(printf '%s\n' "$FIELDS" | sed -n 4p)"
[ -n "$SAFE_ID" ] || exit 0

MARKER="$MARKER_DIR/$SAFE_ID.done"

emit_deny() {
    printf '%s' "$1" | "$PY" -c '
import json, sys
print(json.dumps({"hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "deny",
    "permissionDecisionReason": sys.stdin.read()}}))
' 2>/dev/null || true
    exit 0
}

if [ "$IS_HANDOFF" = "1" ]; then
    # PREP FIRST. Only unpushed commits are checked: several sessions share this
    # checkout, so a dirty working tree is routinely somebody else's and
    # blocking on it would be a false positive every time.
    AHEAD=""
    BRANCH="$(git -C "$REPO" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
    if [ -n "$BRANCH" ]; then
        AHEAD="$(git -C "$REPO" log "origin/$BRANCH..HEAD" --oneline 2>/dev/null | wc -l | tr -d ' ')"
        [ "$AHEAD" = "0" ] && AHEAD=""
    fi
    if [ -n "$AHEAD" ]; then
        emit_deny "BLOCKED: the handoff is the FINAL step, and prep comes first. $AHEAD commit(s) on this branch are not pushed, so the next session would read a repo missing this work. RUN INSTEAD, in this order: 1. git -C $REPO push  2. then write the handoff file again, as the last act of the turn. Do not work around this by renaming the file: finish the prep."
    fi
    mkdir -p "$MARKER_DIR" 2>/dev/null || true
    printf '%s' "$TARGET" > "$MARKER" 2>/dev/null || true
    exit 0
fi

[ -f "$MARKER" ] || exit 0

# STATE-CHANGING ONLY. Read, Grep and Glob stay available on purpose: a finished
# session must still be able to answer a question the owner asks it.
case "$TOOL" in
    Write|Edit|NotebookEdit|Bash|PowerShell) ;;
    *) exit 0 ;;
esac

HANDED_TO="$(cat "$MARKER" 2>/dev/null || true)"
emit_deny "BLOCKED: this session already handed off and is finished. It wrote $HANDED_TO, and the handoff is the final step: nothing acts after it. A session that keeps working after its handoff makes that brief stale for whoever reads it, which is the exact fault this guard exists to stop (2026-09-13). DO INSTEAD: stop here and let the successor session pick the work up. Report what is left in plain words rather than doing it. Reading is still allowed: Read, Grep and Glob all work. If this session genuinely must continue, that is the owner's call: delete $MARKER and say out loud that you did."
