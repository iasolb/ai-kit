#!/usr/bin/env bash
# Sourced by every hook that talks to a git REMOTE. Not a hook itself.
#
# WHY THIS EXISTS. A SessionStart hook that blocks does not just delay a
# message, it stops the session from starting, and Claude Code's default hook
# timeout is 600 seconds (https://code.claude.com/docs/en/hooks.md, "Defaults:
# 600 for command, http, and mcp_tool"). So one git call waiting on a
# credential prompt with no terminal to answer it costs ten minutes of a
# session that looks frozen and prints nothing.
#
# Every call site also sent stderr to /dev/null, so the prompt that caused the
# wait was invisible. Silence and success looked identical, which is
# rules/shared/memory-integrity.md rule 2 exactly.
#
# These make git FAIL FAST instead of WAIT. A stored credential that still
# works is unaffected: only the interactive fallbacks are disabled.
export GIT_TERMINAL_PROMPT=0        # never ask on the terminal
export GIT_ASKPASS=/usr/bin/true    # never invoke a helper or GUI prompt
export SSH_ASKPASS=/usr/bin/true
export SSH_ASKPASS_REQUIRE=never
export GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new"

# The other way to hang is a transfer that stalls mid-stream: no prompt, just a
# socket nobody closes. Abort a transfer moving under 1KB/s for 15 seconds.
#
# NOT the `timeout` command: macOS does not ship one, so a guard written that
# way is a guard that only works on the PC (docs/command-forms-mac.md).
GIT_NOHANG=(-c http.lowSpeedLimit=1000 -c http.lowSpeedTime=15)

# Run a git remote command, capturing what it said. Sets GIT_NOHANG_ERR to the
# combined output. Returns git's exit code, so a caller can branch on failure
# AND report the cause instead of guessing at "offline?".
git_remote() {
    GIT_NOHANG_ERR="$(git "${GIT_NOHANG[@]}" "$@" 2>&1)"
}

# GNU and BSD `stat` disagree, and the disagreement is NOT symmetric, which is
# why the usual "try one, fall back to the other" shape fails silently both
# ways round:
#   - on Linux, `stat -f` is FILESYSTEM status and SUCCEEDS, printing a block
#     that is not a timestamp, so a BSD-first probe never falls through
#     (session-start-sync's lock age, which then broke its own staleness check)
#   - on macOS, `stat -c` fails, so a GNU-only probe silently took its
#     fallback value, and brief-print's "this brief is stale" warning could
#     never fire on the Mac at all
# Select on the platform, never on an exit code.
file_mtime() {
    case "$(uname)" in
        Darwin|*BSD) stat -f %m "$1" 2>/dev/null || echo 0 ;;
        *)           stat -c %Y "$1" 2>/dev/null || echo 0 ;;
    esac
}
