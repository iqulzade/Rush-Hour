# Functions for our Windows services on 10.13.2.3, dot-sourced by lock-nats.ps1, web.ps1,
# tunnel.ps1 and install-nats.ps1. This file changes nothing by itself.
#
# 10.13.2.3 is the domain controller, so each service runs as LocalService (no password, no
# identity on the network) with three limits:
#   - its own ID, NT SERVICE\<name>: only that ID can open the service's folder, so one
#     service cannot read another's files or look into its process;
#   - its registry key, where its secrets are, opens only for SYSTEM and Administrators;
#   - one right (SeChangeNotify, which every program has) instead of all of LocalService's:
#     those include SeImpersonate, which known attacks use to become SYSTEM.

$script:SYSTEM = 'S-1-5-18'
$script:ADMINISTRATORS = 'S-1-5-32-544'
$script:LOCALSERVICE = 'S-1-5-19'
$script:OWNERRIGHTS = 'S-1-3-4'

function Assert-Administrator {
    $me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Run this from a PowerShell opened as administrator."
    }
}

# Run a native command; stop if it fails. Its output is shown only then.
function Invoke-Checked([string]$what, [scriptblock]$command) {
    $out = & $command
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE): $($out -join ' ')" }
}

# The ID of a service. Windows computes it from the name, so it works before the service exists.
function Get-ServiceSid([string]$name) {
    $text = (& sc.exe showsid $name) -join ' '
    if ($text -notmatch 'S-1-5-80(-\d+){5}') { throw "no service ID for $name" }
    return $Matches[0]
}

# Its own ID and one right; both take effect when the service starts next.
function Set-OwnIdentity([string]$name) {
    Invoke-Checked "sc sidtype $name" { sc.exe sidtype $name unrestricted }
    Invoke-Checked "sc privs $name" { sc.exe privs $name SeChangeNotifyPrivilege }
}

# Replace a folder's permissions by $sddl; what is inside follows. (Not icacls: it refuses
# the ID of a service that does not exist yet.)
function Set-FolderRules([string]$path, [string]$sddl) {
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $acl.SetSecurityDescriptorSddlForm($sddl, 'Access')
    [System.IO.Directory]::SetAccessControl($path, $acl)
}

# OICI = also everything inside; FA = everything, 0x1200A9 = read and run, 0x1301BF = change,
# RC = see the permissions; SY = SYSTEM, BA = Administrators. D:P = nothing from above.
# OWNER RIGHTS is limited because LocalService owns the files a service creates, and an
# owner could otherwise change their permissions back.
function Get-FolderRules([string]$sid) { "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200A9;;;$sid)(A;OICI;RC;;;$OWNERRIGHTS)" }
function Get-WritableRules([string]$sid) { "D:(A;OICI;0x1301BF;;;$sid)" }     # added to the folder's own

# Administrators and SYSTEM: everything. The service's ID: read, and change in $writable.
# Everyone else, also LocalService in general: nothing.
function Grant-ServiceFolder([string]$dir, [string]$name, [string[]]$writable = @()) {
    $sid = Get-ServiceSid $name
    Set-FolderRules $dir (Get-FolderRules $sid)
    foreach ($sub in $writable) {
        $path = Join-Path $dir $sub
        New-Item -ItemType Directory -Force $path | Out-Null
        Set-FolderRules $path (Get-WritableRules $sid)
    }
    Invoke-Checked "icacls $dir (owner)" { icacls $dir /setowner "*$ADMINISTRATORS" /T /C /Q }
}

function Get-ServiceKey([string]$name) { "HKLM:\SYSTEM\CurrentControlSet\Services\$name" }

# D:P = nothing inherited; KA = full control; SY = SYSTEM, BA = Administrators.
function Lock-ServiceKey([string]$name) {
    $acl = New-Object System.Security.AccessControl.RegistrySecurity
    $acl.SetSecurityDescriptorSddlForm('D:P(A;CI;KA;;;SY)(A;CI;KA;;;BA)', 'Access')
    Set-Acl -Path (Get-ServiceKey $name) -AclObject $acl
}

# Who may do what on a folder or registry key: a table of ID -> the access bits it is allowed.
function Get-Grants([string]$path) {
    $sddl = (Get-Acl -Path $path).GetSecurityDescriptorSddlForm('Access')
    $grants = @{}
    foreach ($ace in (New-Object System.Security.AccessControl.RawSecurityDescriptor $sddl).DiscretionaryAcl) {
        if ($ace.AceQualifier -eq 'AccessAllowed') {
            $grants[$ace.SecurityIdentifier.Value] = [int]$grants[$ace.SecurityIdentifier.Value] -bor $ace.AccessMask
        }
    }
    return $grants
}

$script:failures = 0
function Show-Check([bool]$ok, [string]$text) {
    if ($ok) { Write-Host "PASS  $text" } else { Write-Host "FAIL  $text"; $script:failures++ }
}

function Test-SameIds($grants, [string[]]$ids) {
    return -not (Compare-Object @($grants.Keys) $ids)
}

# Looks at permissions and settings only, never at a secret's value.
function Show-ServiceLock([string]$name, [string]$dir, [string[]]$writable = @()) {
    $sid = Get-ServiceSid $name
    $WRITE = 0x000D0156     # write, append, delete, change permissions, take ownership

    Show-Check (Test-SameIds (Get-Grants (Get-ServiceKey $name)) @($SYSTEM, $ADMINISTRATORS)) "${name}: its registry key opens only for SYSTEM and Administrators"
    Show-Check (((& sc.exe qc $name) -join ' ') -match 'SERVICE_START_NAME\s*:\s*NT AUTHORITY\\LocalService') "${name}: runs as LocalService"
    Show-Check (((& sc.exe qsidtype $name) -join ' ') -match 'UNRESTRICTED') "${name}: has its own ID"
    $privs = [regex]::Matches(((& sc.exe qprivs $name) -join ' '), 'Se\w+Privilege') | ForEach-Object { $_.Value }
    Show-Check ((@($privs) -join ',') -eq 'SeChangeNotifyPrivilege') "${name}: has one right (SeChangeNotify)"

    $ids = @($SYSTEM, $ADMINISTRATORS, $sid, $OWNERRIGHTS)
    $grants = Get-Grants $dir
    Show-Check (Test-SameIds $grants $ids) "${dir}: opens only for Administrators, SYSTEM and $name"
    Show-Check (([int]$grants[$sid] -band $WRITE) -eq 0) "${dir}: $name cannot change its own program"
    foreach ($sub in $writable) {
        $path = Join-Path $dir $sub
        $grants = Get-Grants $path
        Show-Check ((Test-SameIds $grants $ids) -and ([int]$grants[$sid] -band 0x2)) "${path}: $name can write here, no other service can open it"
    }
}
