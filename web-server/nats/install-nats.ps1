# ONE-TIME setup on 10.13.2.3. Run by a human, in a PowerShell opened as administrator,
# from the repo root:
#   powershell -File web-server\nats\install-nats.ps1
# Before: put nats-server.exe in C:\nats\ (from the nats-server GitHub releases page).
# Installs nats-server as the Windows service "nats-server", running as LocalService,
# with this folder's nats.conf. Asks for the three NATS passwords and never prints them.
# Safe to re-run: it refreshes the config and passwords and restarts the service.
$ErrorActionPreference = 'Stop'

$me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this from a PowerShell opened as administrator."
}

$name = 'nats-server'
$dir  = 'C:\nats'
$exe  = Join-Path $dir 'nats-server.exe'
$conf = Join-Path $dir 'nats.conf'
if (-not (Test-Path $exe)) { throw "Put nats-server.exe in $dir first." }

New-Item -ItemType Directory -Force (Join-Path $dir 'data'), (Join-Path $dir 'logs') | Out-Null
Copy-Item (Join-Path $PSScriptRoot 'nats.conf') $conf -Force

# Lock down C:\nats. Folders under C:\ otherwise let any signed-in user change them,
# which would let them swap the program the service runs. Afterwards only
# Administrators and SYSTEM can change it; LocalService can read it and write only
# data\ and logs\.  SIDs: S-1-5-32-544 Administrators, S-1-5-18 SYSTEM, S-1-5-19 LocalService.
icacls $dir /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' '*S-1-5-19:(OI)(CI)RX' | Out-Null
if ($LASTEXITCODE -ne 0) { throw "icacls failed on $dir" }
foreach ($sub in 'data', 'logs') {
    icacls (Join-Path $dir $sub) /grant:r '*S-1-5-19:(OI)(CI)M' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls failed on $dir\$sub" }
}

# Passwords: 20 or more letters and digits, starting with a letter. NATS reads them as
# config values, so other characters (# quotes spaces) or all digits could change their
# meaning; the same rule keeps nats.env on 10.13.2.4 simple.
$taken = @()
function Read-NatsPassword([string]$user) {
    while ($true) {
        $p1 = [Net.NetworkCredential]::new('', (Read-Host "Password for NATS user '$user'" -AsSecureString)).Password
        $p2 = [Net.NetworkCredential]::new('', (Read-Host "Repeat it" -AsSecureString)).Password
        if ($p1 -cne $p2) { Write-Host "They differ. Try again."; continue }
        if ($p1 -cnotmatch '^[A-Za-z][A-Za-z0-9]{19,}$') {
            Write-Host "Use 20 or more letters and digits, starting with a letter."; continue
        }
        if ($script:taken -ccontains $p1) { Write-Host "Use a different password for each user."; continue }
        $script:taken += $p1
        return $p1
    }
}
$agent = Read-NatsPassword 'agent'
$app   = Read-NatsPassword 'app'
$admin = Read-NatsPassword 'admin'

if (-not (Get-Service $name -ErrorAction SilentlyContinue)) {
    # LocalService has no password; Windows expects an empty one.
    $cred = New-Object System.Management.Automation.PSCredential('NT AUTHORITY\LocalService', (New-Object System.Security.SecureString))
    New-Service -Name $name -DisplayName 'NATS Server (Rush Hour)' -BinaryPathName "`"$exe`" -c `"$conf`"" -StartupType Automatic -Credential $cred | Out-Null
}

# The passwords go into the service's own environment, where nats.conf reads them.
Set-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\$name" -Name Environment -Type MultiString -Value @(
    "NATS_AGENT_PASSWORD=$agent", "NATS_APP_PASSWORD=$app", "NATS_ADMIN_PASSWORD=$admin")
Remove-Variable agent, app, admin, taken

if ((Get-Service $name).Status -eq 'Running') { Restart-Service $name } else { Start-Service $name }
Start-Sleep -Seconds 2
Write-Host "Service $name is $((Get-Service $name).Status)."
try {
    $varz = Invoke-RestMethod -Uri 'http://127.0.0.1:8222/varz' -TimeoutSec 5
    Write-Host "NATS $($varz.version) on $($varz.host):$($varz.port), JetStream on: $([bool]$varz.jetstream.config)"
} catch {
    Write-Host "The monitoring page does not answer yet. See C:\nats\logs\nats.log"
}
Write-Host "Next: web-server\.venv\Scripts\python web-server\nats\setup_stream.py"
