#!/usr/bin/env bash
# Stop hook: a turn may not end while a GitHub opencode agent is running or an
# agent pull request is waiting for review (the owner, 2026-10-23: "we need a hook to
# make you watch these agents work"). The answer comes from GitHub on every
# call, through tools/agents-in-flight.py; exit 2 blocks the stop.
input="$(cat)"
repo="$HOME/Documents/ai/ai-memory-bank"
PY="$HOME/AppData/Local/Programs/Python/Python313/python.exe"
[ -x "$PY" ] || PY="$(command -v python3)"
out="$("$PY" "$repo/tools/agents-in-flight.py" 2>&1)"
rc=$?
active=no
case "$input" in *'"stop_hook_active":true'*|*'"stop_hook_active": true'*) active=yes ;; esac
case "$rc" in
  0) # NOTHING IN FLIGHT is the other half (the owner, 2026-10-22: "you ran no drivers
     # and no work got completed - fix this shit for the 10th time"; six such
     # complaints 2026-10-10..26). A quarterback turn that would end idle is
     # blocked ONCE to run the pathfinder arithmetic; the second stop passes.
     [ "$active" = yes ] && exit 0
     tp="$(printf '%s' "$input" | sed -n 's/.*"transcript_path"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)"
     tp="${tp//\\\\//}"
     [ -f "$tp" ] && grep -q '<command-name>/quarterback</command-name>' "$tp" || exit 0
     # Once per CHANGE to the goals, not once per turn: a pass over an
     # unchanged queue/global.md repeats the last answer and costs a turn
     # (2026-10-26, it re-fired on a one-line issue close).
     sid="$(printf '%s' "$input" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)"
     goals="$repo/queue/global.md"
     mark="${TMPDIR:-/tmp}/aif-pathfinder-${sid:-nosession}"
     sum="$(cksum < "$goals" 2>/dev/null)"
     [ -n "$sum" ] && [ -f "$mark" ] && [ "$(cat "$mark")" = "$sum" ] && exit 0
     printf '%s' "$sum" > "$mark" 2>/dev/null
     printf '%s\n' "NOTHING IS IN FLIGHT and this is a quarterback turn (golden rule A11: idle capacity with work in the backlog is the defect). Before ending: for each Tier 1-4 goal in queue/global.md, state it in ONE line as actionable, needs the owner, parked, or done. Every actionable goal gets an order NOW (tools/issue-job.py open). Only then end the turn, naming what blocks each goal that got none." >&2
     exit 2 ;;
  3) printf '%s\n%s\n' "AGENT WORK IS IN FLIGHT. Do not end the turn: watch each run, review each PR (diff plus checks), merge it or send it back with an /oc comment, then assign the next issue." "$out" >&2 ;;
  *) # Blocks ONCE. While GitHub cannot answer, a second block would loop the
     # session forever on a question nothing in it can fix (2026-10-26).
     [ "$active" = yes ] && exit 0
     printf '%s\n%s\n' "COULD NOT CHECK the GitHub agents (exit $rc), so in-flight work is unknown, not absent:" "$out" >&2 ;;
esac
exit 2
