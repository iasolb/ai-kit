#!/usr/bin/env bash
# THE ONLY THING settings.json REGISTERS. Every hook runs through here.
#
# WHY THIS EXISTS. On 2026-09-05 the Claude desktop app on the Mac would not
# start at all: it sat on "Starting Claude Code..." forever. The cause was one
# SessionStart hook (session-start-sync.sh) spinning in an unbounded loop,
# because ai-memory-bank is a git SUBMODULE so its .git is a FILE, so the
# mkdir that takes the convergence lock could never succeed. Three copies were
# stuck at once. The 60s timeout in settings.json did not save the session.
#
# The lesson is not "fix that loop" (it is fixed). It is that a hook is
# ARBITRARY CODE RUNNING ON THE CRITICAL PATH OF EVERY SESSION, and nothing
# structural stopped one of them from taking the whole app down. This wrapper
# is that structure. It makes three whole classes of failure impossible
# regardless of what the hook underneath does:
#
#   1. BLOCKING ON STDIN. Twelve hooks do INPUT="$(cat)". SessionStart hooks
#      run in PARALLEL, so a payload that reaches only one reader leaves the
#      rest blocked on an open pipe forever, and no git guard touches that.
#      This drains stdin ONCE, under a bound, and hands the hook a FILE.
#   2. RUNNING FOREVER. The hook is killed by process GROUP at a wall clock,
#      so a spin, a stalled socket, or a credential prompt with nowhere to draw
#      itself all end the same way: bounded, and LOUD.
#   3. THE WRONG PLATFORM'S SCRIPT. settings.json used to register every hook
#      TWICE, a .sh and a `powershell -File ...ps1`, and each script guarded
#      itself. So every session on every machine launched nine guaranteed
#      failures. Selection happens ONCE, here.
#
# NEVER SILENT. A hook that is killed or exits nonzero prints a [hook] line
# naming itself and how it failed. Silence and success must never look alike
# (rules/shared/memory-integrity.md rule 2). This wrapper always exits 0: a
# broken check must never block a session, but it must never hide either.
#
# Usage, from settings.json:
#     $HOME/.claude/hooks/run-hook.sh <base-name> [--limit <seconds>]
# where <base-name> is the hook filename with no extension.
#
# NOT the `timeout` command: macOS does not ship one (docs/command-forms-mac.md).

HOOK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

NAME=""
LIMIT=25
while [[ $# -gt 0 ]]; do
    case "$1" in
        --limit) LIMIT="$2"; shift 2 ;;
        *)       NAME="$1";  shift   ;;
    esac
done

if [[ -z "$NAME" ]]; then
    echo "[hook] run-hook.sh called with no hook name. settings.json is wrong."
    exit 0
fi

# 1. Drain stdin under a bound, so no hook can ever block on `cat`.
# A FULL TEMPLATE, NOT `-t <prefix>`. BSD mktemp invents the suffix for you;
# GNU mktemp (Linux, and Git Bash here) REFUSES with "too few X's in template"
# and prints nothing, so PAYLOAD came back EMPTY and every redirect below failed
# with "No such file or directory". Found 2026-09-14 the first time this wrapper
# was actually run on Windows: the stdin drain, which is the whole reason the
# wrapper exists, has never worked anywhere but macOS.
PAYLOAD="$(mktemp "${TMPDIR:-/tmp}/claude-hook-payload.XXXXXX")"
cleanup() { rm -f "$PAYLOAD"; }
trap cleanup EXIT

# Job control gives each background subshell its own process group, so the
# watchdog can kill a whole tree (`kill -PGID`) instead of only the shell that
# spawned the thing that is actually stuck.
set -m

bounded() {
    # bounded <seconds> <command...>; returns the command's rc, or 137 if killed.
    local secs="$1"; shift
    ( "$@" ) &
    local pid=$!
    # THE WATCHDOG MUST HOLD NO INHERITED FD AND MUST DIE AS A GROUP.
    # Caught by hooks/session-start-sync.test.sh section 7, and it would have
    # been invisible in ordinary use: `kill $dog` kills the subshell but NOT
    # the `sleep` it is waiting on, and an orphan `sleep` keeps the write end
    # of the caller's stdout pipe open. The harness captures hook output, so
    # every hook would have blocked its reader for the FULL limit while
    # appearing to succeed. Redirect its fds away, and kill the process GROUP.
    ( sleep "$secs"; kill -9 -"$pid" 2>/dev/null || kill -9 "$pid" 2>/dev/null ) </dev/null >/dev/null 2>&1 &
    local dog=$!
    wait "$pid" 2>/dev/null
    local rc=$?
    kill -9 -"$dog" 2>/dev/null || kill -9 "$dog" 2>/dev/null
    wait "$dog" 2>/dev/null
    return $rc
}

bounded 5 cat >"$PAYLOAD" 2>/dev/null

# 2. Select the platform's script ONCE.
case "$(uname 2>/dev/null)" in
    MINGW*|MSYS*|CYGWIN*)
        # THE END STATE, REACHED 2026-09-14. This branch used to `exit 0` as a
        # staged no-op, because dispatching here while settings.json ALSO
        # carried a `powershell -File ...ps1` entry would have run every hook
        # twice on the PC.
        #
        # The fact that was blocking it is now measured: Windows really does
        # execute a bare `.sh` registered as a hook command
        # (`hooks/windows_runs_both_variants`, falsified from live PreToolUse
        # stderr naming shell-form-guard.sh by line). So the wrapper reaches
        # this branch for real, and platform selection can finally happen ONCE
        # here as the rule in `rules/shared/dev-practices.md` always said.
        #
        # THE SessionStart POWERSHELL ENTRIES ARE REMOVED IN THE SAME COMMIT.
        # Leaving them would be the double-run this branch was written to avoid.
        # The Stop, Notification, SessionEnd and PreToolUse hooks are NOT routed
        # through here and keep both registrations: their EXIT CODE decides
        # something, and this wrapper always exits 0, so wrapping them would
        # silently disable the guard and the nudges.
        # STILL A NO-OP, DELIBERATELY. The dispatch below is WRITTEN AND PROVEN
        # (2026-09-14: the wrapper ran time-print.ps1 and printed the correct
        # parenthesised timezone), and it is commented out rather than live for
        # ONE reason: settings.json still registers a `powershell -File ...ps1`
        # entry for every SessionStart hook, so turning this on without removing
        # those in the SAME commit makes the PC run every hook TWICE.
        #
        # WHAT IS LEFT TO CHECK BEFORE FLIPPING IT, and it is not the dispatch:
        # the wrapper's limits are 20s for four hooks that currently get 60s
        # from the harness, and `brief-print` and `env-report` both cross the
        # tailnet to Postgres. A kill is LOUD, not silent, but a session that
        # loses its brief to a 20s bound has lost something real. Raise those
        # limits to 60 in the same pass, then delete the eight powershell
        # entries and uncomment the three lines below.
        #
        #   SCRIPT="$HOOK_DIR/$NAME.ps1"
        #   [[ -f "$SCRIPT" ]] || { echo "[hook] $NAME: no PowerShell script at $SCRIPT."; exit 0; }
        #   set -- powershell -NoProfile -ExecutionPolicy Bypass -File "$SCRIPT"
        exit 0
        ;;
    *)
        SCRIPT="$HOOK_DIR/$NAME.sh"
        if [[ ! -f "$SCRIPT" ]]; then
            echo "[hook] $NAME: no POSIX script at $SCRIPT, so this hook did not run on this machine."
            exit 0
        fi
        set -- bash "$SCRIPT"
        ;;
esac

# 3. Run it bounded, feeding the captured payload from a FILE.
bounded "$LIMIT" "$@" <"$PAYLOAD"
RC=$?

# THE REPRODUCE LINE MUST NAME THE COMMAND THAT ACTUALLY RAN. It said `bash
# $SCRIPT` unconditionally, so on Windows it told you to run a .ps1 through
# bash, which fails for a different reason than the hook did and sends the
# reader chasing the wrong fault. A logger can never lie (golden rule 2).
REPRO="$* </dev/null"
if [[ "$RC" -eq 137 || "$RC" -eq 143 ]]; then
    echo "[hook] $NAME WAS KILLED after ${LIMIT}s. It did not finish, so whatever it checks was NOT checked this session. Reproduce it directly: $REPRO"
elif [[ "$RC" -ne 0 ]]; then
    echo "[hook] $NAME exited $RC. Reproduce it directly: $REPRO"
fi

exit 0
