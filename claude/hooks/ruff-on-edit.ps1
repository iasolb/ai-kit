# ruff-on-edit.ps1: after Claude writes a Python file, lint-fix and format it
# with ruff, so its own edits never fail the required `lint / lint` check.
#
# PostToolUse on Write|Edit|NotebookEdit. Windows twin of ruff-on-edit.sh.
#
# SCOPE, by declaration: only .py and .ipynb files, and only when walking up
# from the file finds a ruff.toml at or below the git root. A repo that has not
# adopted ruff (dev-kit tools/adopt.py) is left untouched, or this hook
# would reformat whole unrelated files. A ruff.toml ABOVE the git root does not
# count.
#
# THE COMMANDS: `ruff check --fix --unfixable F401` then `ruff format`.
# F401 is never auto-fixed: it once deleted a re-export in EdgewaterDB and broke
# every integration test. --force-exclude makes the repo's own excludes apply to
# an explicitly named file.
#
# OUTCOMES:
#   clean, or fixed to clean     exit 0, silent
#   violations ruff cannot fix   exit 2, they go to stderr, which a PostToolUse
#                                hook feeds back to Claude (it cannot block)
#   ruff missing                 one line, exit 0: never blocks an edit
#
# Ruff comes from the workbench config's PYTHON_PATH (`python -m ruff`), else a
# ruff.exe on PATH.

$ErrorActionPreference = "Continue"

$target = $null
if ($args.Count -gt 0 -and $args[0]) {
    $target = $args[0]
}
else {
    $raw = [Console]::In.ReadToEnd()
    if ($raw) {
        try { $payload = $raw | ConvertFrom-Json } catch { $payload = $null }
        if ($payload -and $payload.tool_input.file_path) {
            $target = $payload.tool_input.file_path
        }
        elseif ($payload -and $payload.tool_input.notebook_path) {
            $target = $payload.tool_input.notebook_path
        }
    }
}
if (-not $target) { exit 0 }
$ext = [System.IO.Path]::GetExtension($target).ToLowerInvariant()
if ($ext -ne ".py" -and $ext -ne ".ipynb") { exit 0 }
if (-not (Test-Path -LiteralPath $target -PathType Leaf)) { exit 0 }
$target = [System.IO.Path]::GetFullPath($target)

# Walk up: a ruff.toml at or below the git root means the repo adopted ruff.
$adopted = $false
$dir = Split-Path -Parent $target
while ($dir) {
    if (Test-Path -LiteralPath (Join-Path $dir "ruff.toml") -PathType Leaf) { $adopted = $true; break }
    if (Test-Path -LiteralPath (Join-Path $dir ".git")) { break }
    $parent = Split-Path -Parent $dir
    if (-not $parent -or $parent -eq $dir) { break }
    $dir = $parent
}
if (-not $adopted) { exit 0 }

# Find ruff: PYTHON_PATH -m ruff first, else ruff.exe on PATH.
$conf = if ($env:WORKBENCH_CONF) { $env:WORKBENCH_CONF } else { Join-Path $HOME ".claude\workbench.conf" }
$py = $null
if (Test-Path -LiteralPath $conf) {
    foreach ($line in (Get-Content -LiteralPath $conf)) {
        if ($line -match '^PYTHON_PATH=(.+)$') { $py = $Matches[1].Trim() }
    }
}
$exe = $null
$pre = @()
if ($py -and (Test-Path -LiteralPath $py -PathType Leaf)) {
    $exe = $py
    $pre = @("-m", "ruff")
}
else {
    $cmd = Get-Command ruff -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { $exe = $cmd.Source }
}

function Invoke-Ruff([string[]]$rest) {
    $out = & $exe @($pre + $rest) 2>&1 | ForEach-Object { "$_" }
    return @{ code = $LASTEXITCODE; text = ($out -join "`n") }
}

$missing = "ruff-on-edit: ruff not found (no ruff module under PYTHON_PATH, no ruff on PATH), so $target was NOT linted or formatted."
if (-not $exe) { Write-Output $missing; exit 0 }

$check = Invoke-Ruff @("check", "--fix", "--unfixable", "F401", "--force-exclude", "--output-format", "concise", "--", $target)
if ($pre.Count -gt 0 -and $check.text -match "No module named ruff") { Write-Output $missing; exit 0 }
$fmt = Invoke-Ruff @("format", "--force-exclude", "--", $target)

$problems = @()
if ($check.code -ne 0) { $problems += $check.text }
if ($fmt.code -ne 0) { $problems += $fmt.text }
if ($problems.Count -gt 0) {
    foreach ($p in $problems) { [Console]::Error.WriteLine($p) }
    [Console]::Error.WriteLine("ruff-on-edit: the lines above would fail the lint check; fix them in this edit.")
    exit 2
}
exit 0
