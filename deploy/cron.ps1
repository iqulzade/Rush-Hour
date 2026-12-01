# Deploys cron-server/ to 10.13.2.4 (ssh alias "cron", user deploy) and runs install.sh.
# Run from the repo root:  powershell -File deploy/cron.ps1
# The SSH key must already be loaded in ssh-agent (ssh-add). This script never asks for it.
$ErrorActionPreference = 'Stop'

$repo = Split-Path -Parent $PSScriptRoot
$src  = Join-Path $repo 'cron-server'
$pkg  = Join-Path $env:TEMP 'rush-cron.tgz'

# Fail early if the agent has no key, instead of hanging on a passphrase prompt.
ssh -o BatchMode=yes cron true
if ($LASTEXITCODE -ne 0) { throw "ssh cron failed. Run ssh-add, then retry." }

# Package everything except the root-only setup script, local state, and project-jobs/ (copies of
# root's files on 10.13.2.4, kept for the record only).
tar -czf $pkg -C $src --exclude=setup-root.sh --exclude=state --exclude=project-jobs .
if ($LASTEXITCODE -ne 0) { throw "tar failed" }

scp -o BatchMode=yes $pkg cron:rush-cron.tgz
if ($LASTEXITCODE -ne 0) { throw "scp failed" }

ssh -o BatchMode=yes cron "mkdir -p ~/rush && tar -xzf ~/rush-cron.tgz -C ~/rush && rm ~/rush-cron.tgz && bash ~/rush/install.sh"
if ($LASTEXITCODE -ne 0) { throw "install.sh failed" }

Remove-Item $pkg
Write-Host "Deployed. Check with: ssh cron rush-status"
