# Installs or updates the Cloudflare Tunnel on 10.13.2.3 as the Windows service rush-tunnel. Run
# by a human, in a PowerShell opened as administrator, from the repo root, after the dashboard
# steps in docs\setup.md:
#   powershell -File deploy\tunnel.ps1 -Team TEAM -Aud TAG
# TEAM is the Cloudflare team name and TAG the Access application's AUD tag (neither is secret).
# Later runs, for an update, need neither.
#
# - cloudflared 2026.11.2, checked by SHA-256 and by Cloudflare's signature, in C:\rush-tunnel.
# - The first run logs in to Cloudflare once (a link in the browser, on any computer), creates
#   the tunnel rush-hour and the DNS records of the two names. It never overwrites a record.
#   The login's certificate could change every tunnel of the account: it exists only in a folder
#   that SYSTEM and Administrators can open, and is deleted before the script ends.
# - The service runs as LocalService with its own ID, one right and a locked folder and registry
#   key (service-lock.ps1). It is Manual: it runs only when somebody starts it.
# - The service "Cloudflared" of another project is not touched; the script checks that.
#
# AT THE END THE TUNNEL RUNS AND THE SITE IS ONLINE. Stop-Service rush-tunnel takes it offline.
# Safe to re-run. To try out the files without administrator rights and without Cloudflare:
#   powershell -File deploy\tunnel.ps1 -FilesOnly -Root DIR -Team example -Aud (64 x "a")
param([string]$Team, [string]$Aud, [string]$Root = 'C:\rush-tunnel', [switch]$FilesOnly)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'service-lock.ps1')

$name     = 'rush-tunnel'
$tunnel   = 'rush-hour'
$names    = 'rush.baysarb.com', 'rush-admin.baysarb.com'
$other    = 'Cloudflared'
$metrics  = 20250
$repo     = Split-Path -Parent $PSScriptRoot
$curl     = Join-Path $env:SystemRoot 'System32\curl.exe'
$url      = 'https://github.com/cloudflare/cloudflared/releases/download/2026.11.2/cloudflared-windows-amd64.exe'
$sha      = '555B46C85582461D189CAC30D14AD05480D612613801BE9F110B8CE08C5B2113'
$exe      = Join-Path $Root 'cloudflared.exe'
$config   = Join-Path $Root 'config.yml'
$secret   = Join-Path $Root 'credentials.json'
$setup    = Join-Path $Root 'setup'          # cloudflared's home folder during the login only

# Run cloudflared and return what it wrote; stop if it failed.
function Invoke-Cloudflared([string[]]$arguments) {
    $ErrorActionPreference = 'Continue'      # its messages come on stderr, which is no error
    $out = @(& $exe @arguments 2>&1 | ForEach-Object { "$_" })
    if ($LASTEXITCODE -ne 0) { throw "cloudflared $($arguments[0..1] -join ' ') failed: $($out -join ' ')" }
    return $out -join "`n"
}

# Everything about the other project's service that a mistake here could change. Only compared,
# never shown: its command line may hold a token.
function Get-OtherService {
    $s = Get-CimInstance Win32_Service -Filter "Name='$other'"
    if (-not $s) { return 'none' }
    return ($s.State, $s.StartMode, $s.ProcessId, $s.StartName, $s.PathName) -join '|'
}

# Does the name exist in public DNS? Asked at the zone's own name servers: this server answers for
# baysarb.com itself, and a public resolver may remember a missing name for half an hour.
function Test-PublicName([string]$hostName) {
    $server = Resolve-DnsName -Name 'baysarb.com' -Type NS -Server 1.1.1.1 -DnsOnly | Where-Object { $_.Type -eq 'NS' } | Select-Object -First 1
    return [bool](Resolve-DnsName -Name $hostName -Type A -Server $server.NameHost -DnsOnly -ErrorAction SilentlyContinue | Where-Object { $_.Type -eq 'A' })
}

# How many connections to Cloudflare the running tunnel has.
function Get-Connections {
    $json = & $curl -s -m 5 "http://127.0.0.1:$metrics/ready"
    if (-not $json) { return 0 }
    try { return [int]($json | ConvertFrom-Json).readyConnections } catch { return 0 }
}

# ---- may it run now? ------------------------------------------------------------------

$service = $null
if ($FilesOnly) {
    if ($Root -eq 'C:\rush-tunnel') { throw "-FilesOnly needs a -Root of its own." }
} else {
    Assert-Administrator
    if (git -C $repo status --porcelain) { throw "The git tree has changes: commit first, so that what runs is a known commit." }
    if ((Get-Service 'rush-app' -ErrorAction SilentlyContinue).Status -ne 'Running') { throw "The service rush-app does not run: deploy\web.ps1 first." }
    $service = Get-Service $name -ErrorAction SilentlyContinue
    if (-not $service -and (Test-Path $Root)) { throw "$Root exists, but not the service $name. Look at it and remove it first." }
}
if ((Test-Path $config) -and -not ($Team -and $Aud)) {
    $text = Get-Content $config -Raw
    if ($text -match 'teamName: (\S+)') { $Team = $Matches[1] }
    if ($text -match 'audTag:\s+- (\S+)') { $Aud = $Matches[1] }
}
if ($Team -notmatch '^[a-z0-9-]+$') { throw "-Team: the team name only, as in https://TEAM.cloudflareaccess.com (docs\setup.md)." }
if ($Aud -notmatch '^[0-9a-f]{64}$') { throw "-Aud: the Application Audience (AUD) tag, 64 characters 0-9 and a-f (docs\setup.md)." }
$otherBefore = Get-OtherService
if ($service -and $service.Status -eq 'Running') { Stop-Service $name }

# ---- the folder and the program ---------------------------------------------------------

New-Item -ItemType Directory -Force $Root | Out-Null
if (-not $FilesOnly) { Grant-ServiceFolder $Root $name 'logs' } else { New-Item -ItemType Directory -Force (Join-Path $Root 'logs') | Out-Null }

if (-not (Test-Path $exe) -or (Get-FileHash $exe -Algorithm SHA256).Hash -ne $sha) {
    Write-Host "Downloading cloudflared 2026.11.2 ..."
    Invoke-Checked 'download of cloudflared' { & $curl -sSL --fail -o "$exe.download" $url }
    $got = (Get-FileHash "$exe.download" -Algorithm SHA256).Hash
    if ($got -ne $sha) { Remove-Item "$exe.download"; throw "cloudflared has the wrong SHA-256 ($got): not used." }
    Move-Item "$exe.download" $exe -Force
}
$signature = Get-AuthenticodeSignature -FilePath $exe
$signed = $signature.Status -eq 'Valid' -and $signature.SignerCertificate.Subject -match 'O="Cloudflare, Inc\."'
if (-not $signed) { throw "cloudflared is not signed by Cloudflare ($($signature.Status)): not used." }

if (-not $FilesOnly) {
    if (-not $service) {
        # LocalService has no password; Windows expects an empty one.
        $cred = New-Object System.Management.Automation.PSCredential('NT AUTHORITY\LocalService', (New-Object System.Security.SecureString))
        New-Service -Name $name -DisplayName 'Rush Hour tunnel' -Description 'Cloudflare Tunnel of the Rush Hour game (deploy\tunnel.ps1). Manual: while it runs, the site is online.' -BinaryPathName "`"$exe`" --config `"$config`" tunnel run" -StartupType Manual -Credential $cred | Out-Null
    }
    # As for the app (web.ps1): after a crash start again in 1 s, 1 s, then 30 s. Set on every run.
    Invoke-Checked 'sc failure' { sc.exe failure $name reset= 3600 actions= restart/1000/restart/1000/restart/30000 }
    Set-OwnIdentity $name
    Lock-ServiceKey $name
}

# ---- once: the tunnel and its two names ---------------------------------------------------

if (-not $FilesOnly -and (-not (Test-Path $secret) -or @($names | Where-Object { -not (Test-PublicName $_) }))) {
    try {
        New-Item -ItemType Directory -Force $setup | Out-Null
        Set-FolderRules $setup "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;$ADMINISTRATORS)"
        $env:HOME = $setup
        Write-Host ""
        Write-Host "Log in to Cloudflare once and choose baysarb.com. The link below works on any computer:"
        Write-Host "better open it on your own, and close the browser window that opens on this server."
        Write-Host ""
        & { $ErrorActionPreference = 'Continue'; & $exe tunnel login }
        if (-not (Test-Path (Join-Path $setup '.cloudflared\cert.pem'))) { throw "The login did not finish: run this script again." }
        if (-not (Test-Path $secret)) {
            # Not with --output: that would print the tunnel's token.
            Invoke-Cloudflared @('tunnel', 'create', '--credentials-file', $secret, $tunnel) | Out-Null
            Write-Host "Tunnel $tunnel created."
        }
        $id = (Get-Content $secret -Raw | ConvertFrom-Json).TunnelID
        foreach ($n in $names) {
            $out = Invoke-Cloudflared @('tunnel', 'route', 'dns', $id, $n)
            if ($out -notmatch "(^|\s)$([regex]::Escape($n)) (which will route to this tunnel|is already configured)") {
                throw "DNS for $n went wrong. Was baysarb.com chosen at the login? cloudflared says: $out"
            }
            Write-Host "DNS record of $n points to the tunnel."
        }
    } finally {
        Remove-Item Env:HOME -ErrorAction SilentlyContinue
        if (Test-Path $setup) { Remove-Item -Recurse -Force $setup }
    }
    Write-Host ""
    Write-Host "The login's certificate is deleted here. Please revoke it too: Cloudflare dashboard >"
    Write-Host "My Profile > API Tokens > the Cloudflare Tunnel API Token made just now > Delete."
    Write-Host ""
}

# ---- the settings -------------------------------------------------------------------------

$id = if ($FilesOnly) { '00000000-0000-4000-8000-000000000001' } else { (Get-Content $secret -Raw | ConvertFrom-Json).TunnelID }
if ($id -notmatch '^[0-9a-f-]{36}$') { throw "$secret holds no tunnel ID." }
$text = [System.IO.File]::ReadAllText((Join-Path $PSScriptRoot 'tunnel.yml'))
foreach ($pair in @(@('ROOT\', "$Root\"), @('TUNNEL_ID', $id), @('ACCESS_TEAM', $Team), @('ACCESS_AUD', $Aud))) { $text = $text.Replace($pair[0], $pair[1]) }
$text = ($text -split "`r?`n" | Where-Object { $_ -notmatch '^#' }) -join "`n"
[System.IO.File]::WriteAllText($config, $text, (New-Object System.Text.ASCIIEncoding))
Invoke-Cloudflared @('tunnel', '--config', $config, 'ingress', 'validate') | Out-Null
$rules = foreach ($u in 'https://rush.baysarb.com/api/state', 'https://rush-admin.baysarb.com/api/admin/status', 'https://x.baysarb.com/') {
    if ((Invoke-Cloudflared @('tunnel', '--config', $config, 'ingress', 'rule', $u)) -match 'Matched rule #(\d)') { $Matches[1] }
}
if (($rules -join ',') -ne '0,1,2') { throw "The rules in $config do not match the names as they should: $($rules -join ',')" }
Write-Host "$config is valid."
if ($FilesOnly) { return }

# ---- start it and check (settings and permissions only, never a secret) -----------------------

Start-Service $name
for ($i = 0; $i -lt 40 -and (Get-Connections) -lt 1; $i++) { Start-Sleep -Seconds 1 }
Start-Sleep -Seconds 3

Show-ServiceLock $name $Root 'logs'
$s = Get-CimInstance Win32_Service -Filter "Name='$name'"
Show-Check ($s.State -eq 'Running' -and $s.StartMode -eq 'Manual') "${name}: running, and Manual (it does not start with Windows)"
$process = Get-CimInstance Win32_Process -Filter "ProcessId=$($s.ProcessId)"
Show-Check ((Invoke-CimMethod $process -MethodName GetOwner).User -eq 'LOCAL SERVICE') "its process runs as LocalService"
Show-Check ((Get-FileHash $exe -Algorithm SHA256).Hash -eq $sha -and $signed) "cloudflared is 2026.11.2, signed by Cloudflare"
$connections = Get-Connections
Show-Check ($connections -ge 1) "connected to Cloudflare ($connections connections)"
$listen = @(Get-NetTCPConnection -State Listen -OwningProcess $s.ProcessId -ErrorAction SilentlyContinue)
Show-Check ($listen.Count -gt 0 -and -not ($listen | Where-Object { $_.LocalAddress -ne '127.0.0.1' -or $_.LocalPort -ne $metrics })) "it listens on 127.0.0.1:$metrics only"
Show-Check (-not (Test-Path $setup)) "the login's certificate is gone"
Show-Check (@($names | Where-Object { -not (Test-PublicName $_) }).Count -eq 0) "both names exist in public DNS"
Show-Check ((Get-Service 'rush-app').Status -eq 'Running') "rush-app still runs"
Show-Check ((Get-OtherService) -eq $otherBefore) "the other project's service $other is as it was"
if ($script:failures) {
    Write-Host "$($script:failures) check(s) FAILED. The last lines of the tunnel's log:"
    Get-ChildItem (Join-Path $Root 'logs') -Filter '*.log' | ForEach-Object { Get-Content $_.FullName -Tail 15 }
    Write-Host "Stopping the tunnel."
    Stop-Service $name
    exit 1
}
Write-Host "All checks passed. The site is ONLINE; Stop-Service $name takes it offline."
