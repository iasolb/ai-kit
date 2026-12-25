#!/usr/bin/env bash
# ruff-on-edit.sh: after Claude writes a Python file, lint-fix and format it
# with ruff, so its own edits never fail the required `lint / lint` check.
#
# POSIX twin of ruff-on-edit.ps1; the .ps1 header carries the full reasoning.
# Short version:
#   - only .py/.ipynb, and only when a ruff.toml sits at or below the git root
#     on the walk up from the file (an un-adopted repo is never touched)
#   - `ruff check --fix --unfixable F401` then `ruff format`; F401 is never
#     auto-fixed (it deleted a re-export in EdgewaterDB once)
#   - unfixable violations go to stderr with exit 2 (fed back to Claude,
#     never blocking); ruff missing prints one line and exits 0
#
# Ruff: `ruff` on PATH, else ~/.local/bin/ruff (uv tool install; hooks do not
# load the shell profile), else the workbench config's PYTHON_PATH -m ruff.
#
# Windows runs the .ps1 twin, so this exits under MINGW/MSYS unless
# RUFF_ON_EDIT_ANY_OS=1 (set only by hooks/ruff-on-edit.test.py, so the PC can
# drive this exact file end to end).

set -u

if [ "${RUFF_ON_EDIT_ANY_OS:-}" != "1" ]; then
    case "$(uname)" in
        MINGW*|MSYS*|CYGWIN*) exit 0 ;;
    esac
fi

target=""
if [ "$#" -ge 1 ] && [ -n "$1" ]; then
    target="$1"
else
    raw="$(cat)"
    target="$(printf '%s' "$raw" | sed -n 's/.*"file_path"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)"
    [ -n "$target" ] || target="$(printf '%s' "$raw" | sed -n 's/.*"notebook_path"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)"
    target="$(printf '%s' "$target" | sed 's/\\\\/\\/g')"
fi
[ -n "$target" ] || exit 0
case "$target" in
    *.py|*.ipynb|*.PY|*.IPYNB) ;;
    *) exit 0 ;;
esac
[ -f "$target" ] || exit 0

# Walk up: a ruff.toml at or below the git root means the repo adopted ruff.
dir="$(cd "$(dirname "$target")" && pwd)" || exit 0
adopted=0
while :; do
    if [ -f "$dir/ruff.toml" ]; then adopted=1; break; fi
    [ -e "$dir/.git" ] && break
    parent="$(dirname "$dir")"
    [ "$parent" = "$dir" ] && break
    dir="$parent"
done
[ "$adopted" -eq 1 ] || exit 0

missing="ruff-on-edit: ruff not found (not on PATH, not in ~/.local/bin, no ruff module under PYTHON_PATH), so $target was NOT linted or formatted."
ruff_cmd=""
if command -v ruff >/dev/null 2>&1; then
    ruff_cmd="ruff"
elif [ -x "$HOME/.local/bin/ruff" ]; then
    ruff_cmd="$HOME/.local/bin/ruff"
else
    CONF="${WORKBENCH_CONF:-$HOME/.claude/workbench.conf}"
    PY=""
    [ -f "$CONF" ] && PY="$(sed -n 's/^PYTHON_PATH=//p' "$CONF" | tr -d '\r' | head -n 1)"
    if [ -n "$PY" ] && [ -f "$PY" ] && "$PY" -m ruff --version >/dev/null 2>&1; then
        ruff_cmd="py"
    fi
fi
if [ -z "$ruff_cmd" ]; then
    printf '%s\n' "$missing"
    exit 0
fi

run_ruff() {
    if [ "$ruff_cmd" = "py" ]; then "$PY" -m ruff "$@"; else "$ruff_cmd" "$@"; fi
}

check_out="$(run_ruff check --fix --unfixable F401 --force-exclude --output-format concise -- "$target" 2>&1)"
check_rc=$?
fmt_out="$(run_ruff format --force-exclude -- "$target" 2>&1)"
fmt_rc=$?

if [ "$check_rc" -ne 0 ] || [ "$fmt_rc" -ne 0 ]; then
    [ "$check_rc" -ne 0 ] && printf '%s\n' "$check_out" >&2
    [ "$fmt_rc" -ne 0 ] && printf '%s\n' "$fmt_out" >&2
    printf '%s\n' "ruff-on-edit: the lines above would fail the lint check; fix them in this edit." >&2
    exit 2
fi
exit 0
