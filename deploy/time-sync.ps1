# ONE-TIME setup on 10.13.2.3 (Windows Server). Run by a human, in a PowerShell
# opened as administrator, from the repo root:
#   powershell -File deploy\time-sync.ps1
# Makes Windows Time follow chrony on 10.13.2.4 only, with Microsoft's settings for
# 1 ms accuracy. Safe to re-run. Claude does not run this: it needs admin rights.
$ErrorActionPreference = 'Stop'

$me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this from a PowerShell opened as administrator."
}

# Microsoft's high-accuracy values: poll the source every 64 s (2^6), adjust the clock
# every second (100 = 1 s) and correct the clock frequency faster (2). MinPollInterval
# and UpdateInterval already had these values here; they are set anyway so a rebuilt
# server ends up the same.
$cfg = 'HKLM:\SYSTEM\CurrentControlSet\Services\W32Time\Config'
Set-ItemProperty -Path $cfg -Name MinPollInterval      -Value 6   -Type DWord
Set-ItemProperty -Path $cfg -Name MaxPollInterval      -Value 6   -Type DWord
Set-ItemProperty -Path $cfg -Name UpdateInterval       -Value 100 -Type DWord
Set-ItemProperty -Path $cfg -Name FrequencyCorrectRate -Value 2   -Type DWord

# After 8 unanswered polls Windows drops a source; by default it tries again after 15 min and
# doubles that up to 32 h (on 25 Nov it sat waiting for hours). Try again every minute.
$client = 'HKLM:\SYSTEM\CurrentControlSet\Services\W32Time\TimeProviders\NtpClient'
Set-ItemProperty -Path $client -Name ResolvePeerBackoffMinutes  -Value 1 -Type DWord
Set-ItemProperty -Path $client -Name ResolvePeerBackoffMaxTimes -Value 0 -Type DWord

# 10.13.2.4 is the only time source, polled in client mode (0x8).
w32tm /config /manualpeerlist:10.13.2.4,0x8 /syncfromflags:manual /update
if ($LASTEXITCODE -ne 0) { throw "w32tm /config failed" }

# Restart so every value above takes effect; the service syncs as it starts.
Restart-Service w32time

w32tm /query /peers
Write-Host "Done. Tell Claude; it measures the offset from here (no admin needed)."
