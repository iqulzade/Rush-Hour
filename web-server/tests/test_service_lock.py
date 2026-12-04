"""deploy/service-lock.ps1: the permissions of our services' folders, tried on a throwaway folder.

On 25 Nov lock-nats.ps1 set the rules first and the owner last. Windows removes every OWNER
RIGHTS entry when an owner is set, even to the same owner, so the script undid part of its own
work. Here the whole function runs and the result counts. There are no administrator rights in
a test, so the account that runs it stands in for Administrators.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows permissions")

LOCK = Path(__file__).resolve().parents[2] / "deploy" / "service-lock.ps1"
SYSTEM, LOCAL_SERVICE, OWNER_RIGHTS = "S-1-5-18", "S-1-5-19", "S-1-3-4"
WRITE = 0x000D0156      # write, append, delete, change permissions, take ownership
SEE = 0x00020000        # see the permissions

SCRIPT = r"""
$ErrorActionPreference = 'Stop'
. $env:LOCK_SCRIPT
$ADMINISTRATORS = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$dir = $env:LOCK_DIR
$sid = Get-ServiceSid 'rush-app'
function Show([string]$step) {
    $grants = @{'.' = Get-Grants $dir}
    foreach ($item in Get-ChildItem $dir -Recurse) { $grants[$item.FullName.Substring($dir.Length + 1)] = Get-Grants $item.FullName }
    $checks = @(Show-FolderLock 'rush-app' $dir 'data', 'logs' 6>&1 | ForEach-Object { "$_" })
    @{step = $step; grants = $grants; checks = $checks} | ConvertTo-Json -Depth 4 -Compress
}
@{step = 'ids'; admin = $ADMINISTRATORS; service = $sid} | ConvertTo-Json -Compress

New-Item -ItemType Directory $dir, "$dir\data", "$dir\program" | Out-Null
Set-Content "$dir\program\run.txt" 'x'
Set-Content "$dir\data\old.txt" 'x'
icacls $dir /grant '*S-1-5-19:(OI)(CI)RX' | Out-Null            # the rules until now: open
icacls "$dir\data" /grant '*S-1-5-19:(OI)(CI)M' | Out-Null      # for all of LocalService
icacls "$dir\program\run.txt" /grant '*S-1-5-32-545:RX' | Out-Null     # a file with an entry of its own
Grant-ServiceFolder $dir 'rush-app' 'data', 'logs'
New-Item -ItemType Directory "$dir\data\sub" | Out-Null
Set-Content "$dir\data\sub\new.txt" 'y'
Show 'locked'
Grant-ServiceFolder $dir 'rush-app' 'data', 'logs'
Show 'locked again'

icacls $dir /setowner "*$ADMINISTRATORS" /T /C /Q | Out-Null
Show 'owner set afterwards'
Grant-ServiceFolder $dir 'rush-app' 'data', 'logs'
icacls "$dir\data\sub\new.txt" /grant '*S-1-5-19:R' | Out-Null
Show 'one file open'
icacls "$dir\data\sub\new.txt" /remove:g '*S-1-5-19' | Out-Null
Set-FolderRules "$dir\program" (Get-WritableRules $sid)
Show 'program writable'
Set-FolderRules "$dir\program" 'D:'
Set-FolderRules "$dir\logs" 'D:'
Show 'logs not writable'
"""


@pytest.fixture(scope="module")
def steps(tmp_path_factory):
    folder = tmp_path_factory.mktemp("lock") / "service"
    # Without PSModulePath: run from PowerShell 7 (as on GitHub's runners), it leads Windows
    # PowerShell to 7's own modules, which it can't load (Get-Acl, for one).
    env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", SCRIPT],
                          env={**env, "LOCK_SCRIPT": str(LOCK), "LOCK_DIR": str(folder)},
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    return {step["step"]: step for step in map(json.loads, done.stdout.splitlines())}


@pytest.mark.parametrize("step", ["locked", "locked again"])
def test_only_administrators_system_and_the_service(steps, step):
    admin, service = steps["ids"]["admin"], steps["ids"]["service"]
    grants = steps[step]["grants"]
    assert {"program\\run.txt", "data\\old.txt", "data\\sub\\new.txt", "logs"} <= set(grants)
    for path, who in grants.items():
        assert set(who) == {SYSTEM, admin, service, OWNER_RIGHTS}, path
        assert who[OWNER_RIGHTS] == SEE, path
        assert bool(who[service] & WRITE) == path.startswith(("data", "logs")), path


@pytest.mark.parametrize("step", ["locked", "locked again"])
def test_the_check_passes(steps, step):
    checks = steps[step]["checks"]
    assert len(checks) == 2 and all(line.startswith("PASS") for line in checks), checks


@pytest.mark.parametrize("step, check, reason", [
    ("owner set afterwards", 0, f"without {OWNER_RIGHTS}"),       # what happened on 25 Nov
    ("one file open", 0, f"new.txt: also {LOCAL_SERVICE}"),
    ("program writable", 1, "program"),
    ("logs not writable", 1, "logs"),
])
def test_the_check_finds_it_and_says_what(steps, step, check, reason):
    checks = steps[step]["checks"]
    assert checks[check].startswith("FAIL") and reason in checks[check], checks
    assert checks[1 - check].startswith("PASS"), checks
