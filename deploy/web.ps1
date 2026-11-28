# Installs or updates the app on 10.13.2.3 as the Windows service rush-app. Run by a human, in
# a PowerShell opened as administrator, from the repo root, while no game is running:
#   powershell -File deploy\web.ps1
# It puts exactly the committed state into C:\rush-app (git must be clean): the app, its pages
# and the models, its own Python 3.12, the packages of requirements-service.txt (checked by SHA-256)
# and WinSW 2.12.0 (checked by SHA-256), which runs the app. The service runs as LocalService
# with its own ID, one right and a locked folder and registry key (service-lock.ps1). Its
# three secrets are copied from web-server\secrets\dev.env; nothing is typed or shown.
# Safe to re-run: it is also how the app gets updated.
#
# To try it out without administrator rights and without a service:
#   powershell -File deploy\web.ps1 -FilesOnly -Root DIR
param([string]$Root = 'C:\rush-app', [switch]$FilesOnly)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'service-lock.ps1')

$name      = 'rush-app'
$public    = 'rush.baysarb.com'
$admin     = '127.0.0.1'                # admin routes: only on this server, never through Cloudflare
$writable  = 'data', 'logs', 'unpack'
$repo      = Split-Path -Parent $PSScriptRoot
$secrets   = Join-Path $repo 'web-server\secrets\dev.env'
$packages  = Join-Path $repo 'web-server\requirements-service.txt'
$pymanager = 'C:\Program Files\PyManager\pymanager.exe'
$curl      = Join-Path $env:SystemRoot 'System32\curl.exe'
$tar       = Join-Path $env:SystemRoot 'System32\tar.exe'
$winswUrl  = 'https://github.com/winsw/winsw/releases/download/v2.12.0/WinSW-x64.exe'
$winswSha  = '05B82D46AD331CC16BDC00DE5C6332C1EF818DF8CEEFCD49C726553209B3A0DA'
$python    = Join-Path $Root 'python\python.exe'
$exe       = Join-Path $Root "$name.exe"

# The app's answer to a name (and one more header, if given): the HTTP code, or 000 if it does
# not answer.
function Get-Code([string]$hostName, [string]$path, [string]$header = '') {
    $more = @(); if ($header) { $more = '-H', $header }
    return (& $curl -s -m 5 -o NUL -w '%{http_code}' -H "Host: $hostName" @more "http://127.0.0.1:8000$path")
}

function Get-Answer([string]$path) {
    $json = & $curl -s -m 5 -H "Host: $public" "http://127.0.0.1:8000$path"
    if (-not $json) { return $null }
    try { return ($json | ConvertFrom-Json) } catch { return $null }
}

# ---- may it run now? ------------------------------------------------------------------

$service = $null
if ($FilesOnly) {
    if ($Root -eq 'C:\rush-app') { throw "-FilesOnly needs a -Root of its own." }
} else {
    Assert-Administrator
    if (git -C $repo status --porcelain) { throw "The git tree has changes: commit first, so that what runs is a known commit." }
    if (-not (Test-Path $secrets)) { throw "$secrets is missing: run web-server\tools\make_dev_secrets.py first." }
    $service = Get-Service $name -ErrorAction SilentlyContinue
    if (-not $service -and (Test-Path $Root)) { throw "$Root exists, but not the service $name. Look at it and remove it first." }
    if ($service -and $service.Status -eq 'Running') {
        $state = (Get-Answer '/api/state').state
        if ($state -in 'running', 'guessing', 'locked') { throw "A game is ${state}: finish or discard it first." }
        Stop-Service $name
    }
    if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) { throw "Port 8000 is in use: stop the local run (run_app.py) first." }
}
$commit = git -C $repo rev-parse --short HEAD
if ($LASTEXITCODE -ne 0) { throw "git failed" }

# ---- the folder: locked before anything goes in ----------------------------------------

New-Item -ItemType Directory -Force $Root | Out-Null
if (-not $FilesOnly) { Grant-ServiceFolder $Root $name $writable }
else { $writable | ForEach-Object { New-Item -ItemType Directory -Force (Join-Path $Root $_) | Out-Null } }

# A new list of packages starts from a fresh Python, so nothing old stays behind.
$listed = Join-Path $Root 'requirements-service.txt'
if (-not (Test-Path $listed) -or (Get-FileHash $listed).Hash -ne (Get-FileHash $packages).Hash) {
    if (Test-Path (Join-Path $Root 'python')) { Remove-Item -Recurse -Force (Join-Path $Root 'python') }
    Write-Host "Installing Python 3.12 and the packages ..."
    Invoke-Checked 'pymanager' { & $pymanager install --yes "--target=$(Join-Path $Root 'python')" 3.12 }
    Invoke-Checked 'pip' {
        & $python -I -m pip install --quiet --disable-pip-version-check --no-input --no-warn-script-location --require-hashes --only-binary ':all:' --no-deps -r $packages
    }
    Copy-Item $packages $listed -Force
}

# The app, its pages and the models as they are in the commit.
$package = Join-Path $env:TEMP "rush-web-$commit.tar"
Invoke-Checked 'git archive' { git -C $repo archive --format=tar -o $package HEAD web-server/app web-server/static web-server/admin shared }
foreach ($old in 'web-server', 'shared') {
    if (Test-Path (Join-Path $Root $old)) { Remove-Item -Recurse -Force (Join-Path $Root $old) }
}
Invoke-Checked 'tar' { & $tar -xf $package -C $Root }
Remove-Item $package

if (-not (Test-Path $exe)) {
    Write-Host "Downloading WinSW 2.12.0 ..."
    Invoke-Checked 'download of WinSW' { & $curl -sSL --fail -o "$exe.download" $winswUrl }
    $sha = (Get-FileHash "$exe.download" -Algorithm SHA256).Hash
    if ($sha -ne $winswSha) { Remove-Item "$exe.download"; throw "WinSW has the wrong SHA-256 ($sha): not used." }
    Move-Item "$exe.download" $exe
}
if ((Get-FileHash $exe -Algorithm SHA256).Hash -ne $winswSha) { throw "$exe has the wrong SHA-256." }
Copy-Item (Join-Path $PSScriptRoot "$name.xml") (Join-Path $Root "$name.xml") -Force
Set-Content -Path (Join-Path $Root 'COMMIT') -Value $commit -Encoding ascii
if (-not $FilesOnly) {       # a file that was unpacked elsewhere and moved keeps its old permissions
    foreach ($item in 'python', 'web-server', 'shared', "$name.exe", "$name.xml", 'COMMIT', 'requirements-service.txt') {
        Invoke-Checked "icacls $item" { icacls (Join-Path $Root $item) /reset /T /C /Q }
    }
}
Write-Host "$Root holds commit $commit."
if ($FilesOnly) { return }

# ---- the service --------------------------------------------------------------------------

if (-not $service) {
    # LocalService has no password; Windows expects an empty one.
    $cred = New-Object System.Management.Automation.PSCredential('NT AUTHORITY\LocalService', (New-Object System.Security.SecureString))
    New-Service -Name $name -DisplayName 'Rush Hour app' -Description 'Rush Hour game and graphs on 127.0.0.1:8000 (deploy\web.ps1)' -BinaryPathName "`"$exe`"" -StartupType Automatic -DependsOn 'nats-server' -Credential $cred | Out-Null
    Invoke-Checked 'sc config' { sc.exe config $name start= delayed-auto }
}
# After a crash Windows starts the app again in 1 s, the second time too, then in 30 s; the count
# starts over after an hour without one. Set on every run, so that a change here reaches the service.
Invoke-Checked 'sc failure' { sc.exe failure $name reset= 3600 actions= restart/1000/restart/1000/restart/30000 }
Invoke-Checked 'sc failureflag' { sc.exe failureflag $name 1 }
Set-OwnIdentity $name
Lock-ServiceKey $name            # before the secrets go in

$values = @{}
foreach ($line in [System.IO.File]::ReadAllLines($secrets)) {
    if ($line -match '^\s*([A-Z_]+)\s*=\s*(.+?)\s*$') { $values[$Matches[1]] = $Matches[2] }
}
foreach ($key in 'NATS_APP_PASSWORD', 'RUSH_ADMIN_TOKEN', 'RUSH_COOKIE_KEY') {
    if (-not $values[$key]) { throw "$key is missing in dev.env: run web-server\tools\make_dev_secrets.py." }
}
Set-ItemProperty -Path (Get-ServiceKey $name) -Name Environment -Type MultiString -Value @(
    "NATS_APP_PASSWORD=$($values['NATS_APP_PASSWORD'])",
    "RUSH_ADMIN_TOKEN=$($values['RUSH_ADMIN_TOKEN'])",
    "RUSH_COOKIE_KEY=$($values['RUSH_COOKIE_KEY'])",
    'RUSH_COOKIE_SECURE=1', "RUSH_PUBLIC_HOST=$public", "RUSH_ADMIN_HOST=$admin",
    'RUSH_DURABLE=rush-service', "RUSH_DB=$(Join-Path $Root 'data\rush.db')",
    "DOTNET_BUNDLE_EXTRACT_BASE_DIR=$(Join-Path $Root 'unpack')")
Remove-Variable values, line

Start-Service $name
$health = $null
for ($i = 0; $i -lt 40 -and -not $health.ingest; $i++) {
    Start-Sleep -Seconds 1
    $health = Get-Answer '/api/health'
}

# ---- checks (settings and permissions only, never a secret) ----------------------------------

Show-ServiceLock $name $Root $writable
Show-Check ((Get-Service $name).Status -eq 'Running') "${name}: running"
Show-Check ([bool]$health.ingest) "the app answers and is connected to NATS"
$listen = @(Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue)
Show-Check ($listen.Count -gt 0 -and -not ($listen | Where-Object { $_.LocalAddress -ne '127.0.0.1' })) "it listens on 127.0.0.1:8000 only"
$owners = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' or Name='$name.exe'" | Where-Object { $_.ExecutablePath -like "$Root\*" } | ForEach-Object { (Invoke-CimMethod $_ -MethodName GetOwner).User } | Sort-Object -Unique)
Show-Check (($owners -join ',') -eq 'LOCAL SERVICE') "its processes run as LocalService"
Show-Check ((Get-Code $public '/api/state') -eq '200') "it answers as $public"
Show-Check ((Get-Code 'rush-admin.baysarb.com' '/api/state') -eq '400') "it answers no other name"
Show-Check ((Get-Code $public '/api/admin/status') -eq '404') "no admin routes as $public"
Show-Check ((Get-Code $admin '/api/admin/status') -eq '401') "admin routes as $admin ask for the token"
Show-Check ((Get-Code $admin '/api/admin/status' 'CF-Connecting-IP: 203.0.113.9') -eq '404') "none for a request that came through Cloudflare"
Show-Check ((Get-Content (Join-Path $Root 'COMMIT')) -eq $commit) "it is commit $commit"
if ($script:failures) {
    Write-Host "$($script:failures) check(s) FAILED. The last lines of the app's log:"
    Get-ChildItem (Join-Path $Root 'logs') -Filter '*.log' | ForEach-Object { "--- $($_.Name)"; Get-Content $_.FullName -Tail 12 }
    exit 1
}
Write-Host "All checks passed."
