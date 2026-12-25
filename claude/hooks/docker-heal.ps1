# Brings the automation service back when session-start-sync finds it down.
# Launched detached by session-start-sync.ps1 step 4c, so the hook never waits.
#
# A4, 2026-10-25: Docker Desktop was running but its engine answered every call
# with HTTP 500 (the docker-desktop WSL distro was Stopped), so n8n had been dead
# for three days. The old hook only printed "check docker ps" and a session fixed
# it by hand. This script is that fix: start or restart the engine, then bring
# the n8n compose project up. Result lands in state/docker-heal.log.

$ErrorActionPreference = 'Continue'
$repo    = Split-Path -Parent $PSScriptRoot
$compose = Join-Path (Split-Path -Parent $repo) 'n8n\compose.yml'
$log     = Join-Path (Split-Path -Parent $repo) 'state\docker-heal.log'

function Note($msg) {
    "$((Get-Date).ToString('s')) $msg" | Out-File -FilePath $log -Append -Encoding utf8
}

docker info *> $null
if ($LASTEXITCODE -ne 0) {
    if (Get-Process -Name 'Docker Desktop' -ErrorAction SilentlyContinue) {
        Note 'engine not answering with Docker Desktop running: docker desktop restart'
        docker desktop restart *> $null
    } else {
        Note 'Docker Desktop not running: docker desktop start'
        docker desktop start *> $null
    }
    docker info *> $null
    if ($LASTEXITCODE -ne 0) { Note 'FAILED: engine still not answering'; exit 1 }
}

docker compose -f $compose up -d *> $null
if ($LASTEXITCODE -ne 0) { Note "FAILED: compose up on $compose"; exit 1 }
Note "OK: engine up, compose up on $compose"
