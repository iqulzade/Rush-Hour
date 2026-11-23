#!/usr/bin/env bash
# Test helper for build step 3: stop job-agent for N seconds, then start it again.
# Deployed with deploy/cron.ps1, run as deploy:  bash ~/rush/agent-pause.sh <seconds>
# Prints the stop and start times (this server's clock, microseconds) so the check
# can look at exactly that window. Touches only deploy's own job-agent unit.
set -euo pipefail

secs="${1:?usage: agent-pause.sh <seconds>}"
case "$secs" in *[!0-9]*) echo "seconds must be a whole number" >&2; exit 2 ;; esac
if [ "$secs" -lt 1 ] || [ "$secs" -gt 600 ]; then echo "choose 1 to 600 seconds" >&2; exit 2; fi

if ! systemctl --user is-active --quiet job-agent.service; then
  echo "job-agent is not running; nothing to pause" >&2
  exit 1
fi

systemctl --user stop job-agent.service
echo "stopped: $(date '+%Y-%m-%d %H:%M:%S.%6N %z')"
sleep "$secs"
systemctl --user start job-agent.service
echo "started: $(date '+%Y-%m-%d %H:%M:%S.%6N %z')"
echo "job-agent: $(systemctl --user is-active job-agent.service)"
