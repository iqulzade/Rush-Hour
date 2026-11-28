#!/usr/bin/env bash
# Test helper: stop job-agent for N seconds, then start it again. Deployed with deploy/cron.ps1,
# run as deploy:
#   bash ~/rush/agent-pause.sh <seconds>           now, waiting here (build step 3)
#   bash ~/rush/agent-pause.sh <seconds> <delay>   in <delay> seconds, by a one-off timer of
#       deploy's own systemd. It returns at once, so nobody is logged in when the pause comes
#       (build step 6: a pause in the middle of a game; no login from Start to Reveal).
# Prints the times (this server's clock) so the checks can look at exactly that window.
# Touches only deploy's own job-agent unit and the one-off units rush-agent-pause.
set -euo pipefail

whole() {   # whole VALUE MIN MAX WHAT
  case "$1" in '' | *[!0-9]*) echo "$4 must be a whole number of seconds" >&2; exit 2 ;; esac
  if [ "$1" -lt "$2" ] || [ "$1" -gt "$3" ]; then echo "choose $4 from $2 to $3 seconds" >&2; exit 2; fi
}

secs="${1:?usage: agent-pause.sh <seconds> [<delay>]}"
whole "$secs" 1 600 "the pause"

if ! systemctl --user is-active --quiet job-agent.service; then
  echo "job-agent is not running; nothing to pause" >&2
  exit 1
fi

if [ $# -ge 2 ]; then
  delay="$2"
  whole "$delay" 10 600 "the delay"
  if systemctl --user is-active --quiet rush-agent-pause.timer ||
     systemctl --user is-active --quiet rush-agent-pause.service; then
    echo "a pause is already planned or running" >&2
    exit 1
  fi
  systemctl --user reset-failed rush-agent-pause.timer rush-agent-pause.service 2>/dev/null || true
  systemd-run --user --quiet --unit=rush-agent-pause --on-active="${delay}s" \
    --timer-property=AccuracySec=100ms /bin/bash "$HOME/rush/agent-pause.sh" "$secs"
  echo "planned: job-agent stops at $(date -d "+${delay} seconds" '+%H:%M:%S %z') for ${secs} s"
  exit 0
fi

systemctl --user stop job-agent.service
echo "stopped: $(date '+%Y-%m-%d %H:%M:%S.%6N %z')"
sleep "$secs"
systemctl --user start job-agent.service
echo "started: $(date '+%Y-%m-%d %H:%M:%S.%6N %z')"
echo "job-agent: $(systemctl --user is-active job-agent.service)"
