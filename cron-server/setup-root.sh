#!/usr/bin/env bash
# ONE-TIME setup on 10.13.2.4. Run by a human, as root:
#   sudo bash setup-root.sh /path/to/rush_cron.pub
# Claude must never run or deploy this file.
set -euo pipefail

PUBKEY_FILE="${1:?usage: setup-root.sh /path/to/rush_cron.pub}"
WEB_SERVER="10.13.2.3"
HERE="$(cd "$(dirname "$0")" && pwd)"

[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }

# 1. Packages: venv, journal bindings, chrony, firewall
apt-get update
apt-get install -y python3-venv python3-systemd chrony ufw

# 2. User "deploy": no sudo, can read the whole journal, user units survive logout
id deploy >/dev/null 2>&1 || useradd --create-home --shell /bin/bash deploy
usermod -aG systemd-journal deploy
gpasswd -d deploy sudo 2>/dev/null || true
loginctl enable-linger deploy

# 3. SSH key for Claude Code on 10.13.2.3 (key has a passphrase on the Windows side)
install -d -m 700 -o deploy -g deploy /home/deploy/.ssh
cat "$PUBKEY_FILE" >> /home/deploy/.ssh/authorized_keys
sort -u -o /home/deploy/.ssh/authorized_keys /home/deploy/.ssh/authorized_keys
chown deploy:deploy /home/deploy/.ssh/authorized_keys
chmod 600 /home/deploy/.ssh/authorized_keys

# 4. Read-only status script, root-owned so deploy cannot change it
install -m 755 -o root -g root "$HERE/rush-status" /usr/local/bin/rush-status

# 5. chrony: this server is the clock source for the web server
grep -q "^allow $WEB_SERVER" /etc/chrony/chrony.conf || echo "allow $WEB_SERVER" >> /etc/chrony/chrony.conf
# If its own source is lost it keeps serving: clients refuse a server that was not set for 24 h
# (RFC 1305, test 6), and distance 0.08 is reached within 22 h. Not before the first sync after
# a start (activate), so a clock that was never set is not served.
grep -q "^local " /etc/chrony/chrony.conf || echo "local stratum 10 distance 0.08 activate 0.5" >> /etc/chrony/chrony.conf
systemctl restart chrony

# 6. Firewall: SSH and NTP only from the web server (check you keep your own access!)
ufw allow from "$WEB_SERVER" to any port 22 proto tcp
ufw allow from "$WEB_SERVER" to any port 123 proto udp
echo "Firewall rules added. Add a rule for your own admin access if needed, then: ufw enable"

echo "Done. Next, as deploy: create ~/rush/state/nats.env (mode 600) with the NATS agent credentials."
