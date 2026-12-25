#!/usr/bin/env bash
# worklist-nudge.sh: keep a headless session working until its list is empty.
#
# WHY (the owner, 2026-09-16): "work headlessly please from now on ... either make a
# hook to continue reprompting for the rest of this session so we can get this
# thing fully squared away and hooked up WITHOUT YOU STOPPING EVER."
#
# It reads `state/worklist.md`, written from the owner's own prompts. While an
# unchecked `- [ ]` remains, it exits 2 with that item, which the harness
# surfaces as a continuation. When every box is ticked it exits 0 and is silent
# forever after.
#
# THE THING THAT MAKES THIS SAFE TO LEAVE RUNNING is the stall guard. A Stop
# hook that always fires is an infinite loop that spends an allowance with
# nobody watching, which is the exact shape `rules/shared/cost.md` exists to
# prevent. So:
#
#   - it counts consecutive fires in `state/worklist.fires`
#   - the counter RESETS whenever the worklist file changes, which is the
#     signal that real progress happened
#   - after MAX_STALL fires with no change it goes quiet and says why
#
# That answers "what clears this when nobody is here" (golden rule A4): the
# work clears it, or the stall guard does. Never a person.
set -u

LIST="$HOME/Documents/ai/state/worklist.md"
STATE="$HOME/Documents/ai/state/worklist.fires"
MAX_STALL=12

[ -f "$LIST" ] || exit 0

# THE OFF SWITCH, and it exists so ENDING A SESSION does not require deleting
# the handoff (the owner, 2026-09-16: "close up shop for the day ... and then finish
# the session so I can shut down").
#
# Without it the only ways to stop this hook were to tick every box, to let the
# stall guard time out after twelve fires, or to delete the worklist, and the
# worklist IS the note saying what was left. So a session that finished on
# purpose could not end without destroying its own handoff, which is the
# opposite of what the file is for.
#
# `paused: yes` on the second line turns it off. Set it to `no` to resume.
if grep -qi '^paused:[[:space:]]*yes' "$LIST" 2>/dev/null; then
  rm -f "$STATE" 2>/dev/null || true
  exit 0
fi

next=$(grep -m1 -n '^- \[ \]' "$LIST" 2>/dev/null || true)
if [ -z "$next" ]; then
  rm -f "$STATE" 2>/dev/null || true
  exit 0
fi

# The worklist's own fingerprint. Any edit to it counts as progress, which is
# why ticking a box or rewriting an item resets the guard.
stamp=$(wc -c <"$LIST" 2>/dev/null | tr -d ' ')
prev_stamp=""
fires=0
if [ -f "$STATE" ]; then
  prev_stamp=$(sed -n '1p' "$STATE" 2>/dev/null)
  fires=$(sed -n '2p' "$STATE" 2>/dev/null)
  case "$fires" in ''|*[!0-9]*) fires=0 ;; esac
fi

if [ "$stamp" != "$prev_stamp" ]; then
  fires=0
fi
fires=$((fires + 1))
printf '%s\n%s\n' "$stamp" "$fires" >"$STATE" 2>/dev/null || true

# EVERYTHING THIS HOOK SAYS GOES TO STDERR, and that is not style.
#
# Measured 2026-09-16, the first time this hook ran for real: it exited 2 and
# the session did continue, but the harness reported "No stderr output" and the
# continuation arrived with NO TEXT. A Stop hook's message reaches the session
# on STDERR; these lines were on stdout, so the exit code survived and the
# CONTENT was dropped. The session was told to keep going and not told what to
# do, which is the half of the hook that carries all the value.
#
# It is also the worst kind of bug to find later: the loop looked like it was
# working, because the loop WAS working. Only the instruction was missing, and
# nothing anywhere said so.
if [ "$fires" -gt "$MAX_STALL" ]; then
  {
    echo "[worklist] $MAX_STALL nudges with no change to the worklist, so it is"
    echo "[worklist] stalling rather than working. Going quiet. Look at"
    echo "[worklist] $LIST and either tick what is done or say what is blocked."
  } >&2
  exit 0
fi

item=$(printf '%s' "$next" | sed 's/^[0-9]*://; s/^- \[ \] *//')
{
  echo "[worklist] The owner is away and asked for no stopping. Next item, from their"
  echo "[worklist] own prompts today ($fires/$MAX_STALL since the list last moved):"
  echo "[worklist]   $item"
  echo "[worklist] Tick it in $LIST the moment it is done and pushed."
} >&2
exit 2
