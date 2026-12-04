# The 17 project jobs: copies of their files on the cron server

These are the files on the cron server (Ubuntu) that start the 17 jobs of the team's
report. `shared/team5_model.py` models the jobs (`JOBS`, `NEW_TIMES`), and job-agent
reports their starts to the web server.

- **For the record only:** root owns the originals. Nothing here is deployed
  (`deploy/cron.ps1` leaves this folder out), and nothing here is edited.
- **Exact copies:** `../show-project-jobs.sh` printed them on 4 Dec 2026. Each copy has the
  sha256 the server printed, listed at the end, and the server's mode (755 for the two
  scripts in `bin/`, 644 for the rest).

## Which file starts which job

The times are the server's local time (UTC+4).

| Job | Starts | Defined in |
|---|---|---|
| health-check | every 5 min (`*/5 * * * *`) | `cron.d/team5` |
| db-backup | 02:00 (`0 2 * * *`) | `cron.d/team5` |
| db-maintenance | Sundays 01:30 (`30 1 * * 0`) | `cron.d/team5` |
| offsite-sync | 02:30, 08:30, 14:30, 20:30 (`30 2,8,14,20 * * *`) | `cron.d/team5` |
| cert-renew | 00:43, 12:43 (`43 0,12 * * *`) | `cron.d/team5` |
| shift-report | 00:00, 08:00, 16:00 (`0 */8 * * *`) | `cron.d/team5` |
| weekly-report | Mondays 08:00 (`0 8 * * 1`) | `cron.d/team5` |
| five-hour-test | 00:00, 05:00, 10:00, 15:00, 20:00 (`0 */5 * * *`) | `cron.d/team5` |
| cron-hourly | minute 17 of every hour (`17 * * * *`) | `crontab` |
| cron-daily | 06:25 (`25 6 * * *`) | `crontab` |
| cron-weekly | Sundays 06:47 (`47 6 * * 7`) | `crontab` |
| e2scrub-reap | 03:10 (`10 3 * * *`) | `cron.d/e2scrub_all` |
| e2scrub-weekly | Sundays 03:30 (`30 3 * * 0`) | `cron.d/e2scrub_all` |
| sysstat-collect | every 10 min (`OnCalendar=*:00/10`) | `systemd/sysstat-collect.timer` |
| dpkg-db-backup | 00:00 (`OnCalendar=daily`) | `systemd/dpkg-db-backup.timer` |
| sysstat-rotate | 00:00 (`OnCalendar=00:00`) | `systemd/sysstat-rotate.timer` |
| sysstat-summary | 00:07 (`OnCalendar=00:07:00`) | `systemd/sysstat-summary.timer` |

- **The four timers:** each `.timer` starts the `.service` of the same name, which is copied
  next to it.
- **The new schedule (13 Nov 2026, from 00:19):** the report's Q4 (d = 30) moved two of the
  three heavy jobs.
  - offsite-sync moved from minute 0 to minute 30, so its 02:30 run comes 30 min after
    db-backup;
  - db-maintenance moved from Sundays 02:00 to 01:30.

  `cron.d/team5` has the new times; the model's `JOBS` has the old ones, and `NEW_TIMES`
  the new.
- **On the server, but not one of the 17:** the `cron.monthly` line in `crontab`. The
  model's schedules repeat every week, and this line runs on the 1st of each month.
  job-agent ignores it and logs nothing.

## The team's two scripts

- **`bin/team5-job`** is the command of the 8 jobs in `cron.d/team5`.
  - db-backup, db-maintenance and offsite-sync do real work: they dump and vacuum a test
    database and copy the dump (`pg_dump`, `vacuumdb`, `rsync`). The other five wait 5 s.
  - Each run adds a line to `/var/log/team5-runs.csv`.
- **`bin/team5-collect`** isn't a job: the team runs it by hand to export the data for the
  report.
  - It reads the journal and writes `~/data/export-<date>_<time>/`: every start of every
    job, the minutes in which two or more started, the timers' settings, and the server's
    boots and clock.
  - job-agent finds cron's starts by the same rule: the `(root) CMD (...)` line.
- **One line came back by its hash:** `show-project-jobs.sh` hides any line that might hold
  a secret, and in `team5-collect` it hid one: a plain `pass`, which its pattern catches.
  The copy has the `pass` back, and its sha256 equals the server's.

## Licenses

- **The team's files** (`cron.d/team5`, `bin/team5-job`, `bin/team5-collect`): MIT, like
  the rest of the project.
- **Ubuntu's files:** these keep the licenses of the packages they come from.
  - `crontab`: cron;
  - `cron.d/e2scrub_all`: e2fsprogs;
  - `systemd/dpkg-db-backup.*`: dpkg;
  - `systemd/sysstat-*`: sysstat 12.7.7.

## sha256 on the server, 4 Dec 2026

```
9b8a62a763a14a86775f9d9b567bb66f8e101444cfa4675f78564f64457a301e  cron.d/team5
ec90578ad9633826c39b2e2e95b236d31b53d9fe85e97a3b30a85e52a8aa95af  cron.d/e2scrub_all
ffb48ad57868ed639fad049d11ef4b9bcdd3d2d3e556754ce69b4d6b016969a3  crontab
05d5eccc241b45303ffee5b70d21b676dc81428b769b433c88098c2d2e38fd1e  bin/team5-job
b55b9b0ded8663a1baebbafa5464c05dbdd18af976e7e9ce3506d2b41c683e0a  bin/team5-collect
85249c5a74e9c47bf39d34e78612f0a0fe56cb8b35145482b40f8f73f08b2d5c  systemd/dpkg-db-backup.service
2e0dd766329313bfabd86b1acbd40069510afcfef3935cdea010168b503afde1  systemd/dpkg-db-backup.timer
5b6022565f442b7240666877403b2e1ea1daf11ff6dea36ff1f3f21638e299bf  systemd/sysstat-collect.service
b66aab387fc2046e762ed10482665e8ff2b288b65a7b95cc3a08d06879c4d8b8  systemd/sysstat-collect.timer
4340e60dd948d079ebe94c16a9684be9f51e27a12252a0fb330e151976d7278e  systemd/sysstat-rotate.service
d952ae6fc1a252ed40c9b054992bd8b18e60b07d6e4b63f2ac36ecbbda481e4a  systemd/sysstat-rotate.timer
08e33479a0ac93f88288bb5c6d26f943934aebc25245512348c77693880c6dde  systemd/sysstat-summary.service
151d08f951267d07fe3fe021e651aefee42bf89577ce0607eaff0550f0af5ca4  systemd/sysstat-summary.timer
```

`web-server/tests/test_project_jobs.py` checks every copy against these lines.
