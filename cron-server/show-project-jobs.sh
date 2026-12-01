#!/usr/bin/env bash
# Read-only: prints the files that define the 17 project jobs on 10.13.2.4, for the copies in
# cron-server/project-jobs/. Deployed with deploy/cron.ps1, run as deploy:
#   bash ~/rush/show-project-jobs.sh
# Changes nothing and never reads ~/rush/state. A line that looks like a secret is hidden, and
# such a file gets no base64 block, so its content never leaves the server.
set -u

FILES=(/etc/cron.d/team5 /usr/local/bin/team5-job /usr/local/bin/team5-collect
       /etc/crontab /etc/cron.d/e2scrub_all)
UNITS=(dpkg-db-backup sysstat-collect sysstat-rotate sysstat-summary)
SECRET='pass(word|wd)?|secret|token|api[_-]?key|private[_-]?key|BEGIN [A-Z ]*PRIVATE'

show() {   # one file: its sha256 and mode, its text (secret-looking lines hidden), its base64
  local f=$1
  if [ ! -r "$f" ]; then printf '===== %s: not readable\n' "$f"; return; fi
  printf '===== %s sha256 %s mode %s\n' "$f" "$(sha256sum < "$f" | cut -d' ' -f1)" "$(stat -c %a "$f")"
  sed -E "/$SECRET/I s/.*/[line hidden: may hold a secret]/" "$f"
  if grep -qiE "$SECRET" "$f"; then
    printf -- '----- %s: lines hidden, no base64\n' "$f"
  else
    printf -- '----- base64 %s\n' "$f"; base64 -w 76 < "$f"
  fi
  printf '===== end %s\n' "$f"
}

for f in "${FILES[@]}"; do show "$f"; done
for u in "${UNITS[@]}"; do
  for kind in timer service; do
    show "$(systemctl show -p FragmentPath --value "$u.$kind")"
    for d in $(systemctl show -p DropInPaths --value "$u.$kind"); do show "$d"; done
  done
done
