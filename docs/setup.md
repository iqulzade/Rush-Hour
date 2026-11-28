# One-time setup (done by you, not by Claude)

## 1. SSH key with a passphrase (on 10.13.2.3, in your own Windows account)

```powershell
ssh-keygen -t ed25519 -f $HOME\.ssh\rush_cron -C "rush-hour deploy"   # set a passphrase
Get-Service ssh-agent | Set-Service -StartupType Manual
Start-Service ssh-agent
```

Add to `C:\Users\<you>\.ssh\config`:

```
Host cron
  HostName 10.13.2.4
  User deploy
  IdentityFile ~/.ssh/rush_cron
  IdentitiesOnly yes
```

Before each Claude Code session: `ssh-add $HOME\.ssh\rush_cron` (you type the
passphrase). After the session: `ssh-add -d $HOME\.ssh\rush_cron`.
Note: the Windows ssh-agent keeps added keys across reboots until you remove them,
so always run the `ssh-add -d` step when you finish.

Claude never types the passphrase. If `ssh cron` prompts or fails, Claude stops and asks you.

## 2. Prepare 10.13.2.4 (as root)

Copy `cron-server/setup-root.sh`, `cron-server/rush-status` and `rush_cron.pub` to the
server with your own account, then:

```bash
sudo bash setup-root.sh ./rush_cron.pub
```

It creates `deploy` (no sudo, in `systemd-journal`, linger on), installs the key and
`/usr/local/bin/rush-status`, makes chrony serve 10.13.2.3 and adds firewall rules.
Add a rule for your own admin access before `ufw enable`.

Then, as `deploy` (`sudo -iu deploy`), create the NATS credentials file with the agent
password you set with `install-nats.ps1` in step 3. `read -s` keeps the password off
the screen and out of the shell history:

```bash
mkdir -p ~/rush/state && chmod 700 ~/rush/state
read -rs -p 'agent password: ' P; echo
(umask 077; printf 'NATS_URL=nats://10.13.2.3:4222\nNATS_USER=agent\nNATS_PASSWORD=%s\n' "$P" > ~/rush/state/nats.env); unset P
ls -l ~/rush/state/nats.env   # must show -rw-------
```

## 3. Prepare 10.13.2.3 (as administrator)

- Windows Time from 10.13.2.4 only, with Microsoft's settings for 1 ms accuracy: in a
  PowerShell opened as administrator, from the repo root, run
  `powershell -File deploy\time-sync.ps1`. Check with
  `w32tm /stripchart /computer:10.13.2.4 /samples:10 /dataonly` (no admin needed):
  once it settles, every offset is within ±1 ms.
- Firewall: the Windows firewall stays off (this server is also the domain controller).
  On OPNsense, a floating rule blocks TCP 4222 to 10.13.2.3 (direction any, quick), so
  only 10.13.2.4, on the same switch, can reach NATS.
- Install Python 3.12 (`pymanager install 3.12`; here `py` is the old launcher), Git and
  nats-server. Python packages for the tools:
  `python -m venv web-server\.venv`, then
  `web-server\.venv\Scripts\python -m pip install -r web-server\requirements.txt`.
- NATS: put `nats-server.exe` in `C:\nats\`. In a PowerShell opened as administrator,
  run `powershell -File web-server\nats\install-nats.ps1` (asks for the agent, app and
  admin passwords). Then run
  `web-server\.venv\Scripts\python web-server\nats\setup_stream.py`: it creates the
  `JOBS` stream and checks each user's rights; every check must pass.
- Secrets for local runs of the app (build step 4a), once:
  `web-server\.venv\Scripts\python web-server\tools\make_dev_secrets.py`. It asks for the
  `app` password, checks it by logging in to NATS, and writes
  `web-server\secrets\dev.env` with a new admin token and cookie key. Git ignores the
  file, and Claude never opens it.
- The app as the Windows service `rush-app` (build step 4b), in a PowerShell opened as
  administrator, from the repo root: `powershell -File deploy\web.ps1`. It needs
  `dev.env`, a clean git tree and no running game, downloads Python, the packages and
  WinSW into `C:\rush-app` (all but Python checked by SHA-256), and must end with "All
  checks passed." Run it again for every update. `install-nats.ps1` locks NATS down the
  same way; for the NATS installed before 25 Nov, `deploy\lock-nats.ps1` did it.

## 4. Put the site online (Cloudflare, build step 4b)

One name goes online: `rush.baysarb.com` (students, Live tab). The admin page does not (see the
end of this section). The other project's service `Cloudflared` stays as it is.

**A. The script**, in a PowerShell opened as administrator, from the repo root:

```powershell
powershell -File deploy\tunnel.ps1
```

It asks you to log in to Cloudflare once and choose baysarb.com (the link works on your own
computer), creates the tunnel `rush-hour` and the DNS record of rush.baysarb.com, and must end
with "All checks passed." **The site is online from then on.** Then delete the login's token:
My Profile > API Tokens > the Cloudflare Tunnel API Token made just now > Delete. It could change
every tunnel of the account; the tunnel does not need it.

**B. After the script**

1. Caching > Cache Rules > Create rule: name `Rush Hour: never cache`, Custom filter expression >
   Edit expression: `(http.host eq "rush.baysarb.com")`; Cache eligibility: **Bypass cache**.
   Deploy.
2. Security > Security rules > Create rule > Rate limiting rules: name `Rush Hour flood`; same
   characteristics: IP; 400 requests per 10 seconds; Block for 10 seconds. The free plan has one
   such rule, and it can match the path but not the name, so it counts these paths on every name
   of baysarb.com. Edit expression:

   ```
   (http.request.uri.path in {"/api/state" "/api/join" "/api/answer" "/api/me" "/api/results" "/api/health" "/api/schedule" "/api/starts" "/stream/live" "/stream/game"})
   ```

   The rule installed on 28 Nov lacks `/api/schedule` and `/api/starts` (build step 5.2 added
   them): edit its expression to the one above. Then, with no game running, check it once:
   `web-server\.venv\Scripts\python web-server\tools\check_online.py --rate-rule`. It sends 600
   quick requests to the two paths and passes when Cloudflare refuses them; this server's
   address is then blocked on the rule's paths for 10 s.

3. Only look, they hold for the whole zone: SSL/TLS > Edge Certificates > Always Use HTTPS, and
   Security > Settings > Bot fight mode. If Always Use HTTPS is off, add Rules > Redirect Rules:
   wildcard `http://rush.baysarb.com/*` to `https://rush.baysarb.com/${1}`, 301, keep the query
   string.

**Online only when needed:** tests, rehearsals and class. As administrator:

```powershell
Start-Service rush-tunnel     # online
Stop-Service rush-tunnel      # offline; the app still runs
```

Check from 10.13.2.3 while it is online and no game runs (reads no secret):
`web-server\.venv\Scripts\python web-server\tools\check_online.py`

**The admin page** is not on the internet. Connect with NetBird, open Remote Desktop to
10.13.2.3 and use a browser there: `http://127.0.0.1:8000/admin/`. Sign in with the admin token
(`RUSH_ADMIN_TOKEN` in `web-server\secrets\dev.env`); the page keeps it in that browser tab only.
The app has admin routes only for that name and never for a request that came through
Cloudflare, and each needs the token. "Show on the projector" opens the stage view: the QR of
the join link, the PIN, the address and the number of players, full screen; Esc closes it.

## 5. Start Claude Code

```powershell
cd C:\path\to\rush-hour
ssh-add $HOME\.ssh\rush_cron
claude
```

Check that `/context` lists `CLAUDE.md`, then start with step 1 of the build plan in
plan mode.
