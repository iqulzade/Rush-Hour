#!/usr/bin/env bash
# Read-only look at 10.13.2.4 before writing job_agent.py (build step 3).
# Deployed with deploy/cron.ps1, run as deploy:  bash ~/rush/inspect-journal.sh
# Prints versions, how the 17 project jobs are defined, team5-collect, real journal
# entries for each kind of job start, and 24 h counts. Changes nothing and never
# reads ~/rush/state (nats.env holds the NATS password).
set -u

STARTING=7d4958e842da4a758f6c1cdc7b36dcc5   # systemd "Starting ..." message
STARTED=39f53479d3a045ac8e11786248231fbf    # systemd "Started/Finished ..." message
FIELDS=MESSAGE,MESSAGE_ID,JOB_TYPE,JOB_RESULT,JOB_ID,UNIT,USER_UNIT,INVOCATION_ID,USER_INVOCATION_ID,_SYSTEMD_UNIT,_SYSTEMD_USER_UNIT,SYSLOG_IDENTIFIER,_COMM,_PID,_UID,_SOURCE_REALTIME_TIMESTAMP

section() { printf '\n===== %s =====\n' "$1"; }

section "machine"
hostname
systemctl --version | head -n 1
python3 --version
python3 -c 'import systemd.journal as j; print("python3-systemd:", j.__file__)'
id
timedatectl show -p Timezone -p NTPSynchronized
if [ -d /var/log/journal ]; then echo "journal: persistent"; else echo "journal: volatile (lost on reboot)"; fi
journalctl --disk-usage
echo "oldest entry: $(journalctl -q -o short-iso --no-pager | head -n 1)"

section "PyPI reachable? (job-agent needs nats-py)"
python3 - <<'PY'
import urllib.request
try:
    print("pypi.org answers:", urllib.request.urlopen("https://pypi.org/simple/nats-py/", timeout=10).status)
except Exception as e:
    print("pypi.org NOT reachable:", e)
PY

section "/usr/local/bin/team5-collect"
cat /usr/local/bin/team5-collect

for f in /etc/cron.d/team5 /etc/crontab /etc/cron.d/e2scrub_all; do
  section "$f"
  cat "$f"
done

section "the 4 project timers and their services"
for t in dpkg-db-backup sysstat-collect sysstat-rotate sysstat-summary; do
  echo "--- $t"
  systemctl show "$t.timer" -p TimersCalendar -p AccuracyUSec -p RandomizedDelayUSec -p Persistent
  systemctl show "$t.service" -p Type -p ExecStart | cut -c1-160
done

section "sample entries: game-a (user unit of deploy)"
journalctl --user -u game-a.service -n 4 -o json --output-fields="$FIELDS" --no-pager

section "sample entries: sysstat-collect (system timer)"
journalctl -u sysstat-collect.service -n 4 -o json --output-fields="$FIELDS" --no-pager

section "sample entries: cron (last 3 CMD lines)"
journalctl -t CRON -n 50 -o json --output-fields="$FIELDS" --no-pager | grep -F ' CMD (' | tail -n 3

section "last 24 h: systemd start messages per unit (digits shown as N)"
COUNT_PY=$(cat <<'PY'
import collections, json, re, sys
STARTING = "7d4958e842da4a758f6c1cdc7b36dcc5"
c = collections.Counter()
for line in sys.stdin:
    e = json.loads(line)
    unit = re.sub(r"\d+", "N", str(e.get("UNIT") or e.get("USER_UNIT") or "?"))
    c[(unit, e.get("MESSAGE_ID") == STARTING)] += 1
print(f"{'Starting':>9} {'Started/Finished':>17}  unit")
for unit in sorted({u for u, _ in c}):
    print(f"{c[(unit, True)]:9d} {c[(unit, False)]:17d}  {unit}")
PY
)
journalctl --since=-24h -o json --output-fields=MESSAGE_ID,UNIT,USER_UNIT --no-pager \
  MESSAGE_ID="$STARTING" MESSAGE_ID="$STARTED" | python3 -c "$COUNT_PY"

section "last 24 h: cron CMD lines"
journalctl -t CRON --since=-24h -o cat --no-pager | grep -F ' CMD (' | sort | uniq -c | sort -rn
