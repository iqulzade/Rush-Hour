# Closes a weakness from step 2 on 10.13.2.3. Run by a human, in a PowerShell opened as
# administrator, from the repo root, while no game is running:
#   powershell -File deploy\lock-nats.ps1
# - The registry key of the service nats-server, where the three NATS passwords are, opens
#   only for SYSTEM and Administrators (until now: for every signed-in account).
# - nats-server gets its own ID; C:\nats opens for that ID instead of for every program that
#   runs as LocalService; and it keeps one right instead of all of LocalService's.
# It asks for no password and shows none. NATS restarts once (a few seconds). If NATS does not
# come back, the script undoes the parts that can stop it and starts it again.
# Safe to re-run.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'service-lock.ps1')
Assert-Administrator

$name = 'nats-server'
$dir  = 'C:\nats'
$writable = 'data', 'logs'

# The stream's last message number, or $null while NATS does not answer.
function Get-LastSeq {
    try {
        $jsz = Invoke-RestMethod -Uri 'http://127.0.0.1:8222/jsz?streams=true' -TimeoutSec 3
        $stream = $jsz.account_details[0].stream_detail | Where-Object name -eq 'JOBS'
        return [int64]$stream.state.last_seq
    } catch { return $null }
}

function Wait-Nats([int]$seconds) {
    $end = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $end) {
        if ((Get-Service $name).Status -eq 'Running' -and $null -ne (Get-LastSeq)) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

$before = Get-LastSeq
if ($null -eq $before) { throw "NATS does not answer on 127.0.0.1:8222: nothing was changed." }
Write-Host "Before: JOBS holds messages up to number $before."

# Services that need NATS (rush-app, once it exists) stop with it and start again at the end.
$dependents = @((Get-Service $name).DependentServices | Where-Object { $_.Status -eq 'Running' })
Stop-Service $name -Force
try {
    Set-OwnIdentity $name
    Grant-ServiceFolder $dir $name $writable
    Lock-ServiceKey $name
    Start-Service $name
    if (-not (Wait-Nats 20)) { throw "NATS did not come back within 20 s" }
} catch {
    Write-Host "PROBLEM: $_"
    Write-Host "Undoing the new ID, the single right and the folder's permissions; the registry key stays locked."
    Stop-Service $name -ErrorAction SilentlyContinue
    Remove-ItemProperty -Path (Get-ServiceKey $name) -Name RequiredPrivileges -ErrorAction SilentlyContinue
    sc.exe sidtype $name none | Out-Null
    icacls $dir /grant:r "*${LOCALSERVICE}:(OI)(CI)RX" | Out-Null
    icacls $dir /remove:g "*${OWNERRIGHTS}" | Out-Null
    foreach ($sub in $writable) { icacls (Join-Path $dir $sub) /grant:r "*${LOCALSERVICE}:(OI)(CI)M" | Out-Null }
    Start-Service $name
    if (Wait-Nats 20) { Write-Host "NATS runs again as before." } else { Write-Host "NATS still does not answer: see C:\nats\logs\nats.log" }
    $dependents | ForEach-Object { Start-Service $_.Name }
    exit 1
}
$dependents | ForEach-Object { Start-Service $_.Name }

Show-ServiceLock $name $dir $writable
$after = Get-LastSeq
Show-Check ($after -ge $before) "JOBS kept its messages: the last number is $after (before: $before)"
Start-Sleep -Seconds 10
$later = Get-LastSeq
Show-Check ($later -gt $after) "new messages arrive: the last number is now $later"
if ($script:failures) { Write-Host "$($script:failures) check(s) FAILED."; exit 1 }
Write-Host "All checks passed."
