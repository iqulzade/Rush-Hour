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
# RC = see the permissions; SY = SYSTEM. D:P = nothing from above.
# OWNER RIGHTS is limited because LocalService owns the files a service creates, and an
# owner could otherwise change their permissions back.
function Get-FolderRules([string]$sid) { "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;$ADMINISTRATORS)(A;OICI;0x1200A9;;;$sid)(A;OICI;RC;;;$OWNERRIGHTS)" }
function Get-WritableRules([string]$sid) { "D:(A;OICI;0x1301BF;;;$sid)" }     # added to the folder's own

# Administrators and SYSTEM: everything. The service's ID: read, and change in $writable.
# Everyone else, also LocalService in general: nothing. The same for all that is inside.
function Grant-ServiceFolder([string]$dir, [string]$name, [string[]]$writable = @()) {
    $sid = Get-ServiceSid $name
    # The owner first: Windows removes every OWNER RIGHTS entry when an owner is set.
    Invoke-Checked "icacls $dir (owner)" { icacls $dir /setowner "*$ADMINISTRATORS" /T /C /Q }
    Set-FolderRules $dir (Get-FolderRules $sid)
    if (Get-ChildItem $dir -Force) {        # a file or folder with entries of its own would keep them
        Invoke-Checked "icacls $dir (inside)" { icacls "$dir\*" /reset /T /C /Q }
    }
    foreach ($sub in $writable) {
        $path = Join-Path $dir $sub
        New-Item -ItemType Directory -Force $path | Out-Null
        Set-FolderRules $path (Get-WritableRules $sid)
    }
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
function Show-Check([bool]$ok, [string]$text, [string]$why = '') {
    if ($ok) { Write-Host "PASS  $text"; return }
    Write-Host "FAIL  $text$(if ($why) { " ($why)" })"
    $script:failures++
}

# How the IDs in a table of grants differ from $ids, as text; '' if they are the same.
function Get-IdDifference($grants, [string[]]$ids) {
    $parts = @(Compare-Object $ids @($grants.Keys)) | ForEach-Object {
        if ($_.SideIndicator -eq '<=') { "without $($_.InputObject)" } else { "also $($_.InputObject)" }
    }
    return @($parts) -join ', '
}

# The folder and everything in it: who may open it, and what the service may change.
function Show-FolderLock([string]$name, [string]$dir, [string[]]$writable = @()) {
    $sid = Get-ServiceSid $name
    $dir = (Get-Item $dir -Force).FullName      # as the paths below are written
    $WRITE = 0x000D0156     # write, append, delete, change permissions, take ownership
    $SEE   = 0x00020000     # see the permissions
    $ids = @($SYSTEM, $ADMINISTRATORS, $sid, $OWNERRIGHTS)
    $open = @($writable | ForEach-Object { Join-Path $dir $_ })
    $inside = @(Get-ChildItem $dir -Recurse -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
    $who = @(); $change = @()
    foreach ($path in @($dir) + $inside) {
        try { $grants = Get-Grants $path }
        catch [System.Management.Automation.ItemNotFoundException] { continue }     # gone meanwhile
        catch { $who += "${path}: $($_.Exception.GetType().Name)"; continue }
        $wrong = Get-IdDifference $grants $ids
        if (-not $wrong -and $grants[$OWNERRIGHTS] -ne $SEE) { $wrong = 'its owner may do more than see the permissions' }
        if ($wrong) { $who += "${path}: $wrong" }
        $may = [bool]([int]$grants[$sid] -band $WRITE)
        $should = [bool]($open | Where-Object { $path -eq $_ -or $path.StartsWith("$_\", 'OrdinalIgnoreCase') })
        if ($may -ne $should) { $change += $path }
    }
    Show-Check (-not $who) "${dir} and the $($inside.Count) files and folders in it: open only for Administrators, SYSTEM and $name" "$($who.Count) wrong, the first: $($who[0])"
    Show-Check (-not $change) "${dir}: $name can change what is in $($writable -join ', ') and nothing else" "$($change.Count) wrong, the first: $($change[0])"
}

# Looks at permissions and settings only, never at a secret's value.
function Show-ServiceLock([string]$name, [string]$dir, [string[]]$writable = @()) {
    $wrong = Get-IdDifference (Get-Grants (Get-ServiceKey $name)) @($SYSTEM, $ADMINISTRATORS)
    Show-Check (-not $wrong) "${name}: its registry key opens only for SYSTEM and Administrators" $wrong
    Show-Check (((& sc.exe qc $name) -join ' ') -match 'SERVICE_START_NAME\s*:\s*NT AUTHORITY\\LocalService') "${name}: runs as LocalService"
    Show-Check (((& sc.exe qsidtype $name) -join ' ') -match 'UNRESTRICTED') "${name}: has its own ID"
    $privs = [regex]::Matches(((& sc.exe qprivs $name) -join ' '), 'Se\w+Privilege') | ForEach-Object { $_.Value }
    Show-Check ((@($privs) -join ',') -eq 'SeChangeNotifyPrivilege') "${name}: has one right (SeChangeNotify)"
    Show-FolderLock $name $dir $writable
}
