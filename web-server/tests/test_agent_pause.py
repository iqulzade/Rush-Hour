"""cron-server/agent-pause.sh, run by Git Bash with stand-ins for systemctl and systemd-run that
only log their arguments: it checks its numbers, plans a later pause with one systemd-run and
returns at once (nobody stays logged in to 10.13.2.4), and refuses a second plan."""

import os
import re
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "cron-server" / "agent-pause.sh"
BASH = Path(r"C:\Program Files\Git\bin\bash.exe")
pytestmark = pytest.mark.skipif(not BASH.exists(), reason="needs Git Bash")

SYSTEMCTL = """#!/usr/bin/env bash
echo "systemctl $*" >> "$LOG"
case "$*" in
  *"is-active --quiet job-agent.service"*) exit "${AGENT_EXIT:-0}" ;;
  *"is-active --quiet rush-agent-pause."*) [ -f "$PLANNED" ] && exit 0; exit 3 ;;
  *"is-active job-agent.service"*) echo active ;;
esac
exit 0
"""
SYSTEMD_RUN = """#!/usr/bin/env bash
echo "systemd-run $*" >> "$LOG"
touch "$PLANNED"
"""


def posix(path):
    """C:\\x\\y as Git Bash writes it: /c/x/y."""
    return "/" + path.drive[0].lower() + path.as_posix()[2:]


def pause(tmp_path, *args, agent_exit=0):
    """(exit code, stdout + stderr, the stand-ins' log)."""
    stand_ins = tmp_path / "bin"
    stand_ins.mkdir(exist_ok=True)
    for name, text in (("systemctl", SYSTEMCTL), ("systemd-run", SYSTEMD_RUN)):
        (stand_ins / name).write_text(text, encoding="utf-8", newline="\n")
    log = tmp_path / "log"
    env = {**os.environ, "LOG": posix(log), "PLANNED": posix(tmp_path / "planned"), "AGENT_EXIT": str(agent_exit)}
    command = f'PATH="{posix(stand_ins)}:$PATH" exec bash "{posix(SCRIPT)}" "$@"'
    r = subprocess.run([str(BASH), "-c", command, "agent-pause", *args],
                       capture_output=True, text=True, env=env, timeout=60)
    return r.returncode, r.stdout + r.stderr, log.read_text() if log.exists() else ""


def test_the_script_has_lf_line_ends():
    assert b"\r" not in SCRIPT.read_bytes()


@pytest.mark.parametrize("args", [[], ["abc"], ["0"], ["601"], ["-5"], ["5", "x"], ["5", "9"], ["5", "601"], ["5", ""]])
def test_it_refuses_numbers_out_of_range(tmp_path, args):
    code, out, log = pause(tmp_path, *args)
    assert code != 0 and "stop" not in log and "systemd-run" not in log, (code, out, log)


def test_it_does_nothing_when_job_agent_is_not_running(tmp_path):
    code, out, log = pause(tmp_path, "60", "75", agent_exit=3)
    assert code == 1 and "not running" in out and "systemd-run" not in log


def test_the_later_pause_is_one_timer_and_the_script_returns_at_once(tmp_path):
    code, out, log = pause(tmp_path, "120", "75")
    assert code == 0, out
    assert re.search(r"planned: job-agent stops at \d\d:\d\d:\d\d [+-]\d{4} for 120 s", out), out
    runs = [line for line in log.splitlines() if line.startswith("systemd-run")]
    assert len(runs) == 1
    assert runs[0].startswith("systemd-run --user --quiet --unit=rush-agent-pause --on-active=75s "
                              "--timer-property=AccuracySec=100ms /bin/bash ")
    assert runs[0].endswith("/rush/agent-pause.sh 120")
    assert "--user stop" not in log and "--user start" not in log       # nothing stops now

    code, out, log = pause(tmp_path, "120", "75")                        # planned already
    assert code == 1 and "already planned" in out


def test_the_pause_now_stops_and_starts_job_agent(tmp_path):
    code, out, log = pause(tmp_path, "1")
    assert code == 0, out
    calls = [line for line in log.splitlines() if " job-agent.service" in line and "is-active" not in line]
    assert calls == ["systemctl --user stop job-agent.service", "systemctl --user start job-agent.service"]
    assert "stopped: " in out and "started: " in out and "job-agent: active" in out
