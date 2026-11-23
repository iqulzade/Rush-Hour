#!/usr/bin/env bash
# Runs on 10.13.2.4 as user "deploy". Installs/refreshes the game timers and job-agent.
# Idempotent. Touches only ~/rush and ~/.config/systemd/user.
set -euo pipefail

if [ "$(id -u)" -eq 0 ]; then
  echo "Refusing to run as root. Run as deploy." >&2
  exit 1
fi

RUSH="$HOME/rush"
UNITS="$HOME/.config/systemd/user"
mkdir -p "$UNITS" "$RUSH/state"
chmod 700 "$RUSH/state"

# Python venv; --system-site-packages exposes python3-systemd from apt.
if [ ! -x "$RUSH/venv/bin/python" ]; then
  python3 -m venv --system-site-packages "$RUSH/venv"
fi
if [ -f "$RUSH/requirements.txt" ]; then
  "$RUSH/venv/bin/pip" install --quiet -r "$RUSH/requirements.txt"
fi

install -m 644 "$RUSH"/units/*.service "$RUSH"/units/*.timer "$UNITS"/
systemctl --user daemon-reload
systemctl --user enable --now game-a.timer game-b.timer game-c.timer

if [ -f "$RUSH/job_agent.py" ] && [ -f "$RUSH/state/nats.env" ]; then
  systemctl --user enable job-agent.service
  systemctl --user restart job-agent.service
else
  echo "job-agent not started: needs ~/rush/job_agent.py and ~/rush/state/nats.env" >&2
fi

systemctl --user --no-pager list-timers 'game-*'
