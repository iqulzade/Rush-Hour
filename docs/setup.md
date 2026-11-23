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

Then, as `deploy`, create the NATS credentials file:

```bash
mkdir -p ~/rush/state && chmod 700 ~/rush/state
printf 'NATS_URL=nats://10.13.2.3:4222\nNATS_USER=agent\nNATS_PASSWORD=...\n' > ~/rush/state/nats.env
chmod 600 ~/rush/state/nats.env
```

## 3. Prepare 10.13.2.3 (as administrator)

- Windows Time from 10.13.2.4 only, with Microsoft's settings for 1 ms accuracy: in a
  PowerShell opened as administrator, from the repo root, run
  `powershell -File deploy\time-sync.ps1`. Check with
  `w32tm /stripchart /computer:10.13.2.4 /samples:10 /dataonly` (no admin needed):
  once it settles, every offset is within ±1 ms.
- Firewall: allow inbound TCP 4222 from 10.13.2.4 only.
- Service account `svc-rushhour` for the app (not your own account).
- Install Python 3.12, Git, nats-server and cloudflared; Claude will write the service
  configs, you install them as services (admin rights).

## 4. Start Claude Code

```powershell
cd C:\path\to\rush-hour
ssh-add $HOME\.ssh\rush_cron
claude
```

Check that `/context` lists `CLAUDE.md`, then start with step 1 of the build plan in
plan mode.
