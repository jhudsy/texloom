# Several machines

One machine is the place to start, and for many servers the place to stay: [INSTALL.md](INSTALL.md) sets it up with
`deploy/install.sh`, on one small machine. This page is for running TeXLoom on several machines, so that
losing one (or its database, or its message bus) costs people a reconnect rather than an outage, and so that it can
grow.

Three ways to run TeXLoom, each adding to the one before:

- **One server** ([INSTALL.md](INSTALL.md)): one machine, set up by `deploy/install.sh`; backups, and a
  [cold standby](INSTALL.md#a-cold-standby) restored from them, cover losing it.
- **A standby, switched by hand** ([INSTALL.md](INSTALL.md#a-standby-switched-by-hand)): a second machine following
  the first's PostgreSQL, which a person promotes in minutes.
- **Several machines** (this page): relays sharing a database kept available by Patroni, and a bus, taking over
  from each other by themselves. The design is in [DESIGN.md](DESIGN.md#several-relays).

Contents: [what runs where](#what-runs-where) · [what you need](#what-you-need) · [the settings](#the-settings) ·
[setting it up](#setting-it-up) · [DNS](#dns) · [certificates](#certificates) · [what's on each machine](#whats-on-each-machine) ·
[day to day](#day-to-day) · [backups](#backups) · [what a failure costs](#what-a-failure-costs) · [moving a server in](#moving-a-server-in) ·
[monitoring](#monitoring) · [growing](#growing) · [load](#load) · [the front door](#the-front-door) ·
[not done yet](#not-done-yet)

## What runs where

| part | what it does | how many |
|---|---|---|
| **relay** | the TeXLoom server, as install.sh sets it up; any relay serves any project | one per machine people reach, two or more |
| **door** | nginx, on a relay's machine: TLS, the web app, and every request sent to a relay that is well (`deploy/door-watch.py` checks each relay's `/api/health` every 2 s) | on each relay's machine |
| **postgresql** | the database, kept available by Patroni: a primary and standbys; a standby is promoted when the primary is lost | two or more |
| **etcd** | where Patroni keeps track of which PostgreSQL is the primary | an odd number: three keeps working with one lost |
| **valkey** | the relays' message bus (what one relay's people send reaches the others' people) | one primary, a replica or more |
| **sentinel** | finds Valkey's primary for the relays, and replaces it when it's lost | three keeps working with one lost |
| **monitoring** | (optional) Prometheus and Grafana, watching every part; alerts by email | one, if any |

Stored files go in an S3-compatible bucket every relay uses ([INSTALL.md](INSTALL.md#stored-files)); creation codes are
in the database, so every relay has the same.

Three machines running everything (a smaller third can run just a relay, a door, etcd and a Sentinel) keep working
when any one of them is lost: the apps on it reconnect to another door within seconds, a lost PostgreSQL primary is
replaced in 15–25 s (Patroni's wait, shortened from its default), a lost Valkey primary in a few seconds. In the
deploy rehearsal, losing the machine holding both primaries left changes waiting 26–29 s before they were stored again
and reached the others (most of it Patroni's wait); on three rented machines, 23 s. Distance between the machines
costs little: a relay stores a change in 7–9 round trips to the database's primary, so through a relay 9 ms from it
(measured) a change is acknowledged about 70–80 ms later than next to it, and a live change, one round trip on the
bus, reaches the others about 10 ms later; nobody waits for either, as an app shows its own edits at once. So choose
where they are by what you want to outlast: two machines in one city survive losing a machine or a datacentre, not the
city (the third alone isn't a majority); three cities 5–15 ms apart (e.g. Frankfurt, Amsterdam and Paris) survive
losing any one of them.

## What you need

- **Machines running Debian 13**, reached over SSH as root with a key (as install.sh is), each with its own hostname.
  A cheap VPS each is enough to start; they needn't be alike.
- **UDP port 51820 open between them** (WireGuard: the machines talk to each other only through it), and **ports 80
  and 443** open to everyone on the doors.
- **A bucket** for stored files (with more than one relay, a folder can't be shared).
- **A name** (`app.example.org`) whose DNS lists the doors' addresses ([DNS](#dns)).
- This checkout, with the web app's dependencies (`cd web && npm ci`): the tool builds the web app once and copies
  it to every relay.

**Why WireGuard.** The parts talk to each other unencrypted (the relays to PostgreSQL and Valkey, Patroni to etcd,
the doors to the relays), each on ports of its own. With firewall rules alone, each port needs its list of machines
allowed, and the traffic crosses the network in the clear: acceptable on a provider's private network in one
datacentre, not between datacentres or providers. WireGuard gives every machine a private, encrypted address that
works the same wherever the machines are; every part listens only on it, so the firewall needs only TeXLoom's own
ports closed to everything but WireGuard (or, with `firewall = "strict"`, three rules: SSH, HTTP and HTTPS from
anywhere, everything that comes through WireGuard, nothing else). TLS on each part instead would mean five
certificate set-ups rather than one tunnel; Tailscale is WireGuard with no configuration, at the price of its
coordination service.

## The settings

One file, kept somewhere private (it names your machines): start from
[`deploy/cluster.example.toml`](deploy/cluster.example.toml), which explains each setting.

```toml
name = "app.example.org"

[ssh]
key = "~/.ssh/texloom"

[machines.a]
address = "203.0.113.1"
runs = ["relay", "door", "postgresql", "etcd", "valkey", "sentinel"]
[machines.b]
address = "203.0.113.2"
runs = ["relay", "door", "postgresql", "etcd", "valkey", "sentinel"]
[machines.c]
address = "203.0.113.3"
runs = ["relay", "door", "etcd", "sentinel"]

[bucket]
url = "s3://my-bucket"
endpoint = "https://s3.example.org"
key_id = "…"
secret_file = "secrets/s3-secret"

[relay]
default_allowance = "0"
```

- `address` is where the other machines reach a machine (a provider's private network if they share one, else its
  public address); `ssh = "host:port"` if SSH reaches it elsewhere.
- `[relay]` holds settings for every relay, as in [`texloom.example.toml`](texloom.example.toml); `[machines.a.relay]`
  for one. The tool sets the database and its groups, the bus, where the relay listens, the doors it trusts
  (`trusted_proxies`), the bucket and the admin token itself.
- `[tls]`: each door's certificate ([below](#certificates)); `certbot = false` if something in front of the doors
  ends TLS (a provider's load balancer).
- `[monitoring]`, with a machine that `runs` it: [below](#monitoring).
- `[backup]`: [below](#backups).
- `[network] firewall`: `"ports"` (the default) closes TeXLoom's own ports to everything but WireGuard and leaves the
  rest of the machine alone (other services on it are unaffected); `"strict"` lets in nothing but SSH, HTTP(S) and
  WireGuard; `"off"` closes nothing but the machines' private addresses to anything not arriving through WireGuard
  (Linux would otherwise take a packet for one from a neighbour on the same network).
- **Secrets** (the database's, Valkey's, etcd's, Patroni's and the admin passwords) are made by the first `apply` in a folder
  `secrets/` beside the settings, never in them. Keep that folder private, and a copy of it safe: it's all that's
  needed to reach the parts.

## Setting it up

```bash
deploy/cluster.py plan   cluster.toml     # what would change (changes nothing)
deploy/cluster.py apply  cluster.toml     # make it so
deploy/cluster.py status cluster.toml     # every part's health, machine by machine
```

`apply` installs each part's packages, puts the machines on their private network, starts etcd, PostgreSQL (and
makes the relays' role and database), Valkey and its Sentinels, then each relay with install.sh and the settings it
writes, then each door's health watcher and certificate, then (if asked) the monitoring. On new machines it takes about ten minutes; it prints the owner's creation
code the first time (keep it). It's safe to run again whenever: it changes only what differs. `status` exits with an
error when something is unwell (or a machine can't be reached), so a script or a timer can watch it.

`scripts/rehearse_deploy.py` does all of this, and the jobs below, on Docker containers standing in for new
machines (with Pebble, Let's Encrypt's test server, for the certificates). `scripts/rehearse_hosts.py` does much the
same on real machines rented for an afternoon, from your own `cluster.toml`: it sets them up, checks apps through
every door and a backup, cuts off the machine holding both primaries (timing the recovery), reboots one and rotates
every secret while apps edit.

## DNS

The name people use (`name` in the settings) points at every door: one `A` record per door, its public address (and
an `AAAA` record per door with IPv6). Nothing else is needed: no load balancer, no extra machine. Every relay serves
every project, so it doesn't matter which door someone reaches.

```
app.example.org.  300  IN  A  203.0.113.1
app.example.org.  300  IN  A  203.0.113.2
app.example.org.  300  IN  A  203.0.113.3
```

- **Time to live: 300 s** (five minutes). A change reaches everyone within that; lower it to 60 s a day before a
  planned change (moving a server in, replacing a door) and put it back after.
- **A new door**: add its record once `status` says it is well. It gets its certificate before that (the checks pass
  between doors), so it serves HTTPS from its first request.
- **Taking a door out on purpose**: take its record out first, and wait the time to live (and a little: some
  resolvers keep records longer) before taking the machine out ([day to day](#day-to-day)).
- **A door lost**: take its record out as soon as you can (by hand, or a script using your DNS provider's API), and
  put it back once it is well again. Until then, see [below](#when-a-door-is-down).
- **Moving a server in**: the name keeps pointing at the old server until the doors are well; then point it at the
  doors instead (all of them), and `apply` again so that each gets its own certificate.
- DNS doesn't notice a dead door by itself; some providers' records do ([the front door](#the-front-door)).

### When a door is down

A door is nginx on a relay's machine, so a door down is usually its machine down: its relay goes with it (and its
PostgreSQL, Valkey, etcd or Sentinel, if it runs them: each has its own failover, [below](#what-a-failure-costs)).
While its address is still in DNS:

- **People connected through it** lose their connection; their apps connect again, through another door, within
  seconds, and send anything not yet stored. Nothing is lost.
- **The desktop app**, connecting, tries the name's addresses in turn, the next a quarter of a second after one doesn't
  answer: it barely notices.
- **Browsers** also try the next address, but some only after waiting for the dead one (up to its connection timeout:
  tens of seconds for a page load), and the web app's own wait to connect is 15 s before it tries again. People who
  open the web app then may see a slow first load, or a short "offline", until the address is taken out of DNS.
- **Certificates**: a door renewing while Let's Encrypt is sent to the dead address fails that try; certbot tries
  twice a day from 30 days before expiry, so it gets through once the address is out of DNS (or Let's Encrypt is sent
  to another door). `status` and the monitoring warn 14 days before.
- **Nothing else depends on it**: the other doors send only to relays that are well, and the rest of the cluster
  carries on.

## Certificates

Each door gets its own certificate for the name from Let's Encrypt, and certbot (its timer) renews it. Let's Encrypt
checks that a door asking for one is reached through the name, by fetching a file from the name's address; with
several doors that may be another door. So a door that hasn't the file passes the request on to the other doors
over WireGuard, and the one that asked answers it. A door can therefore get and renew its certificate whichever door
the name sends Let's Encrypt to, even before its own address is in DNS. Plain HTTP is sent to HTTPS, except these
checks.

`apply` registers each door with Let's Encrypt (`[tls] email` for its notices), which accepts Let's Encrypt's
subscriber agreement. Let's Encrypt issues five certificates a week for one name, so with more than five doors a new
one may wait a few days for its own (`apply` says so). A door that can't get one yet keeps plain HTTP until the next
`apply`, and `status` says so; a door moved in from a server that had a certificate (install.sh's) keeps it, renewed
through the doors from then on.

## What's on each machine

| part | its settings (written by the tool) | its service | its data |
|---|---|---|---|
| WireGuard | `/etc/wireguard/texloom.conf`; the machine's key `texloom.key` (made there, never leaves it) | `wg-quick@texloom` | |
| firewall | `/etc/texloom/firewall.nft` (its own table, `inet texloom`) | `texloom-firewall` | |
| etcd | `/etc/default/etcd` | `etcd` | `/var/lib/etcd/texloom` |
| PostgreSQL | `/etc/patroni/config.yml` | `texloom-patroni` | `/var/lib/postgresql/texloom` |
| Valkey | `/etc/valkey/texloom-valkey.conf` (written once: Sentinels change it), users in `texloom-users.acl` | `texloom-valkey` | none kept (`save ""`): it holds only what is soon out of date |
| Sentinel | `/etc/valkey/texloom-sentinel.conf` (written once: it keeps what it learns) | `texloom-sentinel` | |
| relay | `/etc/texloom/texloom.toml`, `/etc/texloom/admin-token`; with `[backup]`, `backup.env`, `restic-password` (and `rclone.conf`) there | `texloom`, `texloom-backup.timer` | `/var/lib/texloom` (spooled uploads, the TeX Live cache, the backup's copy) |
| door | nginx's site (install.sh's), which includes `/etc/texloom/door/*.conf` (HTTPS, and the certificate checks: `tls.conf`, `acme.conf`, from
[`deploy/door/`](deploy/door/), as on one server); the relays in `/etc/texloom/relays`, the upstream the watcher writes in `/etc/nginx/conf.d/texloom-relays.conf`; the checks passed between doors in `texloom-acme.conf` there | `nginx`, `texloom-door-watch`, certbot's timer | `/etc/letsencrypt` |
| exporters (with `monitoring`) | `/etc/default/prometheus-node-exporter`, `-postgres-exporter`, `-redis-exporter` | those | |
| monitoring | `/etc/prometheus/prometheus.yml`, `texloom-alerts.yml`, `alertmanager.yml`; Grafana's in `/etc/texloom/grafana.env` and `/etc/grafana/provisioning/` | `prometheus`, `grafana-server`, `prometheus-alertmanager` | `/var/lib/prometheus`, `/var/lib/grafana` |

Everything listens on the machine's WireGuard address (or only on the machine itself), except nginx and SSH, and asks
for a password where it can change something: PostgreSQL, Valkey, etcd (a user for Patroni, allowed only its own keys),
the Sentinels, and Patroni's API (to change its settings, restart or switch over; reading its state needs none). Valkey
has a user for the relays, allowed only the commands they send and keys and channels starting `texloom:`; the Sentinels
one allowed only to say where the primary is, and the relays take only a primary among the settings' Valkey machines
(`primaries` in their bus address), so a Sentinel misused can't send them, and their password, elsewhere. Asked through
a door, a relay's `/api/health` says only whether it is well; which relay it is, its connections and what is wrong are
for the doors' watcher and the tool, which ask on its private address. Changes made by hand to
a file the tool writes are replaced at the next `apply` (change the settings instead), except Valkey's and the
Sentinels' settings, which are written once.

## Day to day

- **Updating TeXLoom**: `apply` from an up-to-date checkout (it runs install.sh on each relay in turn: the first, then
  the rest at once; apps on each reconnect within seconds).
- **Creation codes**: on any relay's machine, as for one server ([INSTALL.md](INSTALL.md#creation-codes)), e.g.
  `sudo -u texloom /var/www/texloom/.venv/bin/texloom-server --config /etc/texloom/texloom.toml --add-code alice
  --allowance 2G`. Every relay has a new code within seconds.
- **Adding a machine**: add it to the settings, `apply`. A new PostgreSQL copies the primary and becomes a standby; a
  new etcd member is added to the cluster before it starts; a new Valkey follows the primary; the Sentinels' quorum
  follows their number; every door starts sending to a new relay. With a door, add its address to DNS once
  `status` is well ([DNS](#dns)).
- **Taking a machine out** (or replacing one: take one out and add another in the same `apply`): take it out of DNS,
  then out of the settings, then `apply`. etcd forgets the member (so the rest keep their majority), the Sentinels
  forget its Valkey and Sentinel, PostgreSQL and the doors stop using it. If the machine is still reachable,
  `deploy/cluster.py retire cluster.toml ADDRESS` stops and disables what the cluster put on it, so that it can't come
  back and rejoin; its data is left in place (wipe it before reusing the machine).
  **If it still runs and holds a primary** (`status` says which machine's PostgreSQL is `primary`, and which Valkey
  has `role:master`), move the primary off it first: the tool doesn't yet, and `apply` stops partway if the
  database's primary is on a machine no longer in the settings. On one of that database group's machines:
  `patronictl -c /etc/patroni/config.yml switchover --candidate OTHER --force` (OTHER: the name of a machine that
  stays). For Valkey, on a Sentinel's machine: `valkey-cli -p 26379 --askpass sentinel failover texloom` (the
  password is in `secrets/valkey-admin`).
- **A part taken off a machine that stays** (`postgresql` dropped from its `runs`, say) isn't stopped there by the
  tool yet: it keeps running, unwatched. Take parts off only with their machine (above).
- **A machine lost** (dead, unreachable): nothing needs doing at once; the rest carry on, and `status` says what's
  missing. If it was a door, take its address out of DNS ([when a door is down](#when-a-door-is-down)). If it comes
  back, `apply` takes it in again. If it won't, take it out (above): until then, etcd counts it, so one more loss would
  stop the database failing over. If it may be in someone else's hands (stolen, its provider account misused), change
  the secrets too (next).
- **Changing every secret** (`deploy/cluster.py rotate cluster.toml`): after taking out a machine that is lost or no
  longer trusted, or now and then. It changes every secret the tool made (the database's and Valkey's passwords, the
  admin token, the monitoring's, the backups' password) while everything runs: Valkey's and the Sentinels' users take
  the new passwords beside the old until every part has them (no secret is put on a command line, where `ps` shows it), PostgreSQL's roles change and their users follow at once, and the relays
  restart one at a time (their apps reconnect to the others). Afterwards the old secrets work nowhere; keep a copy of
  the new `secrets/`. If it stops partway, run it again: it carries on with the same new secrets. It can't change a
  provider's keys (the bucket's, the backups' storage, a mail server's): make a new one there, put it in its file,
  `apply`, and delete the old one there. A lost machine's WireGuard key stops working when it leaves the settings (the
  others forget it); a lost door's certificate stays valid until it expires (90 days at most; Let's Encrypt can revoke
  it from its account if you need that sooner).
- **Backups**: [below](#backups).

## Backups

The PostgreSQL standbys aren't backups: a mistake or a deletion reaches them within a second. With `[backup]` in the
settings, `apply` sets up the same hourly backup as on one server ([INSTALL.md](INSTALL.md#backups):
`deploy/texloom-backup`, with restic) on every relay. Each tries every hour; the first to begin makes the hour's
backup (the database says who began one last), and the others leave it, so backups go on whichever machines are
lost.

```toml
[backup]
repository = "b2:my-bucket:texloom"      # restic's: anywhere it can write, at another provider than the machines'
keys_file = "secrets/backup-keys"         # its keys, as lines KEY=value (B2_ACCOUNT_ID=…, B2_ACCOUNT_KEY=…)
healthcheck_url = "https://hc-ping.com/…"  # (optional) pinged after each backup: so you hear when they stop
also = ["/var/lib/other"]                 # (optional) more of each relay's machine to keep: another service's records
append_only = true                        # (optional) keys_file's keys may only add: below

[backup.bucket_copy]                      # (optional) the stored files copied to a bucket at another provider
url = "s3://texloom-copy"
endpoint = "https://s3.example.net"
key_id = "…"
secret_file = "secrets/copy-secret"
```

Each backup holds what one server's does ([INSTALL.md](INSTALL.md#backups)), with the database as one SQLite file per
[database group](#database-groups). The stored files are copied to the second bucket (in `current/`; a file deleted
from the bucket is moved to `deleted/<date>/` there and kept as long as the backups, so a mistake can't empty both),
or, without `bucket_copy`, into a folder on the relay making the backup (as big as every stored file, and a new relay
starts by copying them all) and sent with restic. The tool makes the restic password, `secrets/restic-password`, the
first time: **keep a copy of `cluster.toml` and `secrets/` somewhere else** (a password manager): every machine's
settings are written from them, and the backups can't be read without that password.

**Backups a relay can't delete** (`append_only = true`): whoever takes a relay's machine has the backups' keys. Give
the relays keys that may only add (on B2, an application key without `deleteFiles`, on a bucket keeping old versions
for a while; or restic's rest-server with `--append-only`), and they forget, prune and delete nothing, the bucket's copy
included (what the bucket deletes stays in `current/`). Old backups are then forgotten from a machine of your own with
keys that may delete, say once a day: `restic forget --tag texloom --group-by tags --keep-hourly 48 --keep-daily 30
--prune` (and, with `bucket_copy`, `rclone sync` of the bucket to `current/` there, to drop what it deleted).

Nothing else needs backing up: Valkey holds only what is soon out of date (live messages, who is connected where),
etcd only which PostgreSQL is the primary, each relay's own folder only uploads in progress and its TeX Live cache
(fetched again), WireGuard's keys are made again by a new machine, and the dashboards come from this repository
(Prometheus's history would be lost).

**Restoring**: as on one server with PostgreSQL ([INSTALL.md](INSTALL.md#backups)), on one relay, with three
differences. Stop every relay first (`systemctl stop texloom` on each). Empty the database before copying the
backup into it (on the primary: `DROP DATABASE texloom`, `CREATE DATABASE texloom OWNER texloom`); the standbys
follow by themselves. With [database groups](#database-groups), each group's database the same way, from its own
file, `texloom-NAME.db`, with `--database` naming that group's address as `database_group` does. Stored files the
bucket lost come back from the second bucket's `current/`, or from a restored folder with `--files-restore`. Then
start the relays. Or build a new cluster and move in a server restored from the backup (a
[cold standby](INSTALL.md#a-cold-standby) is one). Either way people lose nothing made since the backup: each app finds
that the server's log isn't the one it saw, and sends its changes again.

## What a failure costs

Editing never waits: every app holds the whole project and edits locally. What a failure delays is collaborators
seeing each other's changes, and changes reaching the database. It never loses a change: each one is either
acknowledged after it is stored and passed on, or kept by its writer and sent again.

Measured, in seconds from the break (`scripts/rehearse_relays.py` and `scripts/rehearse_deploy.py` on Docker
containers, and three rented machines under load):

| what broke | back after |
|---|---|
| the PostgreSQL primary | a standby promoted and taking writes after 15–25 s (Patroni's wait). A primary cut off from the others demotes itself first, so there are never two |
| the Valkey primary | a replica promoted and taking writes after about 7 s |
| a relay | the doors' watcher (it asks every 2 s, and acts on two answers in a row) stops sending to it within a few seconds; its apps reconnect to another, and every app had every change about 5.5 s after a relay was killed |
| a whole machine, holding both primaries | changes reach the others again after about 7 s, are stored again after 22–29 s, and a newcomer catches up after about 27 s; etcd keeps its majority |

Projects that aren't stored on the server (sync-only) don't wait for the database: their changes reached everyone
again within 5–12 s of any of these. Once mended, every change made reached every app, and a newcomer catching up
from the database alone got every change.

## Moving a server in

A server install.sh set up (with SQLite or its own PostgreSQL, files in a folder or the bucket, codes in files or its
database) can move into a new cluster, bringing its projects, stored files and codes, in one of two ways:

- **As one of the cluster's machines** (the easy way to grow from one server): list it under `[machines]` with what it
  should run (`relay`, `door`; not `postgresql` if it has PostgreSQL databases of its own), and add
  `move_in = "its name"`. It becomes one of the relays, and keeps its certificate.
- **From outside the cluster** (a machine that runs other things too, or not Debian 13): `[move_in] ssh = "host"`.
  Once its copy is in, its server is stopped and won't start again by itself; its data, nginx and the rest are left as
  they were. Until the name points at the doors, they use its certificate (Let's Encrypt's checks still reach it, not
  them); `apply` again afterwards gets them their own.

Either way, `apply` stops its relay (keeping its settings as `/etc/texloom/texloom.toml.before-cluster`), copies its
database into a file beside it, puts its stored files into the bucket (unless they're there already), then, once the
first relay is installed, puts that copy into the cluster's database and imports its codes files. `plan` says what it
would do, and which of its settings the cluster's relays wouldn't have (add those to `[relay]`). It works only into a
new cluster, whose database is still empty; if a step fails, its server is started again as it was and the cluster's
database emptied, so `apply` can try again. Nothing is deleted from it.

People's apps reconnect by themselves; anything changed during the minutes the server was stopped is sent again
(as after a restore from a backup). Point the name at the doors once `status` is well ([DNS](#dns)).

## Monitoring

Optional, and never needed on one machine: `status` and each relay's admin page say what's wrong now. Monitoring
keeps the history (last night's load, a disk filling over a week) and tells you by email when something stays wrong
for a few minutes, because recovery by itself can hide a slow decline: a standby no longer copying, a Sentinel down
(so the next failover would fail), a certificate not renewing.

Add `"monitoring"` to one machine's `runs` (best a small one of its own, so that it still reports when the others are
in trouble; it needs about 0.5 GB of memory, most of it Grafana's, which is also a download of about 400 MB and
nearly 2 GB of disk; `[monitoring] grafana = false` leaves it out, and `apply` turns off Grafana's add-ons other than
Prometheus's), and `[monitoring]` for email ([the example](deploy/cluster.example.toml)).
`apply` then installs, from Debian's packages:

- on every machine, **node_exporter** (CPU, memory, disk, network, and whether each of the cluster's services runs), and
  PostgreSQL's and Valkey's exporters where those run; Patroni, etcd and the relays have their own `/metrics`. All
  listen on WireGuard only.
- on the monitoring machine, **Prometheus** (every part every 15 s, kept 30 days), the alert rules in
  [`deploy/monitoring/alerts.yml`](deploy/monitoring/alerts.yml) (a machine, service or relay down; the bus or database
  away; stores slow; no PostgreSQL primary (this alert assumes one [database group](#database-groups)), or a
  standby not copying; etcd without a leader; a Valkey replica missing;
  a disk over 80% full; memory low; a certificate within 14 days of expiring), **Alertmanager** if alerts are emailed,
  and **Grafana** (from Grafana's own repository; Debian has none) with [the dashboard](deploy/monitoring/dashboard.json):
  TeXLoom's numbers (connections, messages and stores a second, how long a store takes, catch-ups, the bus and the
  database, app versions) beside the machines', PostgreSQL's, etcd's and Valkey's.

Prometheus and Grafana listen on the monitoring machine only. To look:

```bash
ssh -L 3000:127.0.0.1:3000 root@MONITORING-MACHINE    # then http://localhost:3000, user admin, the password in secrets/grafana-admin
```

The relay's numbers ([`server/metrics.py`](server/metrics.py)) say nothing of who works on what: no project ids, codes
or addresses. Keep an uptime check of the site from outside as well (any free one): it notices when the monitoring
itself is down.

## Growing

Grow by what fills first, in this order. The numbers are from [Load](#load), on rented machines with 1 shared CPU and
2 GB each; bigger machines move every limit, but the order held throughout.

1. **A bigger machine.** One server carried 200 edits a second and about 8 catch-ups a second
   ([INSTALL.md](INSTALL.md#how-far-one-server-goes)). A faster core, and a second one for PostgreSQL and nginx,
   carry more before anything on this page does.
2. **A cluster, to stay up.** Three machines keep working with any one lost (etcd and the Sentinels decide by
   majority), but with the database on two of the relays' machines they carried about what one server of the same
   size did: the machine with the database's primary filled first. Move a server in when losing it would cost too
   much, not for capacity.
3. **PostgreSQL on machines of its own, then more relays.** With the database on two machines of its own, two relays
   carried 240 edits a second and four carried 400; catch-ups went from 15 to 30 a second. Relays are
   interchangeable and grow with people.
4. **A second database group**, once the database's primary is what fills (its CPU or disk at peak editing). On these
   machines the relays filled first, and two groups' primaries used about 30% more CPU in all than one did.
5. **Valkey last.** On a laptop it used 16% of a core at 2,600 edits a second, while the busiest relay was at 90%.

Doors come with relays: a door runs on a relay's machine, so more relays are more doors.

### What to watch

With [monitoring](#monitoring), the dashboard shows these; without it, each relay's `/metrics` (on its private
address) and `top` on each machine. `status` says whether each part is well, not how busy it is.

| signal | what it points to |
|---|---|
| each machine's CPU (node_exporter) | which part fills: a relay's machine full, more relays (step 3); the database primary's machine full while the relays have room, machines of its own or bigger ones, then a group (steps 3–4); the first relay much the busiest, Valkey's primary on it (below) |
| `texloom_store_seconds`, how long storing a change takes (the StoresSlow alert: p95 over 1 s for 10 minutes) | the database's primary (its CPU or disk), or relays too busy to wait on it: see which machine is busy |
| the database primary's CPU and disk at peak editing (node_exporter, PostgreSQL's exporter) | steps 3–4 |
| `texloom_catchup_bytes_total`, with apps slow to open projects | catch-ups, which read a project's history from its group's primary; more relays carried more of them in the load tests (reading them from standbys isn't built) |
| `texloom_out_waiting_bytes` growing | a relay can't send to its connections as fast as messages come: more relays |
| `texloom_connections` on each relay | a relay takes at most 2,000 (`MAX_CONNECTIONS` in `server/relay.py`): more relays |
| PostgreSQL's connections (the DatabaseConnectionsHigh alert, at 80% of `max_connections`) | each relay keeps up to about 11 to each group, and the tool's PostgreSQL allows 200: about 15 relays a group. The tool sets up no connection pooler ([INSTALL.md](INSTALL.md#the-database) says what one must allow) |
| Valkey's CPU and network (its machine's node_exporter, Valkey's exporter) | step 5 |
| a door's outbound traffic | mostly the in-browser TeX engine: a CDN in front ([INSTALL.md](INSTALL.md#how-far-one-server-goes)), else more relays |

### How

- **From one server to a cluster**: [moving a server in](#moving-a-server-in).
- **A relay and its door, added or taken away**: [day to day](#day-to-day), and [DNS](#dns) for the door.
- **PostgreSQL on machines of its own**: best from the start: give the database machines of their own in the
  settings (`runs = ["postgresql", "etcd"]`, say) and run no `postgresql` on the relays' machines. Moving it later
  isn't handled by the tool yet (a fix is coming): adding database machines works (each becomes a standby), but don't
  take `postgresql` off a machine that stays in the settings, as it keeps running there. Replacing whole machines
  works ([day to day](#day-to-day): move the primary off a machine before taking it out).
- **A database group**: [below](#database-groups).
- **Valkey's primary off the relays.** The first relay was the busiest in every layout because it also held Valkey's
  primary. A machine may run `valkey` and `sentinel` without a relay. In a new cluster the first machine in the
  settings that runs `valkey` gets the primary, so list such a machine first; in a running one, a Sentinel failover
  ([day to day](#day-to-day)) moves the primary to a replica the Sentinels choose, and `status` shows where it went.
- **More from Valkey**: its replicas are for failover, not capacity. If it ever needs more, in order: send less
  through it (the doors keeping a project's people on one relay: [Load](#load)); its I/O threads (`io-threads` in
  `/etc/valkey/texloom-valkey.conf`, which the tool writes once, so a line added there stays; the network fills
  before its CPU); several independent Valkey groups, each relay choosing one by a hash of the project id (not
  built: nearly everything on the bus is per project, but the relay-wide parts, the list of relays alive, each
  relay's own channel and its numbering, would stay on one group). Valkey Cluster's sharded pub/sub (`SPUBLISH`)
  would do the same split, but the relay's own client would have to learn the cluster's redirects; plain `PUBLISH`
  is copied to every node of a cluster, so it doesn't grow that way.
- **Adding and replacing machines by themselves**, from load and health, isn't built ([not done yet](#not-done-yet)).
  Kubernetes isn't needed: the parts are few, and each has its own way to stay available.

### Database groups

Every change of every project is written by one PostgreSQL primary. Past what it can write (its CPU or disk at peak
editing), projects are split across groups, each a PostgreSQL kept available by Patroni like the first
([DESIGN.md](DESIGN.md#projects-across-several-databases)). A project's bucket, one of 4096 by a hash of its id, is
held by one group; the first group, `main`, is also the shared database (creation codes, project lists, which group
holds each bucket). One group is a cluster as it always was: nothing changes until a second is added.

1. Add machines running `postgresql:NAME` (two, for one to fail over to), and `apply`: Patroni sets up the new
   group (a Patroni cluster of its own, `texloom-NAME`, in the same etcd), and every relay's settings name it
   (`database_group`). It holds no buckets yet.
2. On any relay, as root: `runuser -u texloom -- /var/www/texloom/.venv/bin/texloom-server --config
   /etc/texloom/texloom.toml --spread-buckets`. It moves buckets onto the new group, those that store least first,
   until each group holds as many, while they're in use: each move pauses its projects' stores for a second or two
   (their apps send again), then closes their connections, and the apps catch up from the new group. `--buckets`
   says what each group holds; `--move-buckets 0-99 --to NAME` moves some by hand. A move that stops (a machine
   lost) is finished by running it again.
3. `status` shows each group's PostgreSQL; `/metrics` has `texloom_buckets{group}`, the admin page the groups. The
   monitoring's alert for the database's primary assumes one group: with two, it fires until that is fixed.

Each group fails over on its own: losing one's primary holds up only that group's projects, for as long as a
failover takes. Backups take every group (below); a move and a backup take turns.

With several groups, an owner's allowance is checked against a total up to five seconds old for edits (an owner
can pass it by what they type meanwhile); uploads are checked exactly. A group isn't taken away by the tool yet:
move its buckets off (`--move-buckets … --to main`), then take its machines out of the settings.

## Load

`scripts/loadtest.py` with `--relays 3`: relays on one machine (a laptop: 10 fast and 4 slow cores) sharing a
throwaway PostgreSQL and a Valkey in Docker, simulated apps speaking the real protocol, each project's people put on
different relays (the worst case: everything they send each other crosses the bus). An edit is "too slow" when the
slowest 5% take over 200 ms to arrive.

| | one relay | three relays, people spread | three relays, each project on one |
|---|---|---|---|
| edits a second before too slow (3 people a project, 2 typing) | 800 (1,600 fails: CPU 100%) | 2,600 (busiest relay 90%, p95 10 ms) | 2,600 (busiest 86%, p95 7 ms) |
| CPU at 800 edits a second, all relays | 56% | 120% | 102% |
| Valkey at 2,600 edits a second | | 16% of a core, 5.1 MB/s out | 13%, 1.7 MB/s |
| one project, 100 people typing (200 edits/s, 19,800 deliveries/s) | 78%, p95 17 ms | busiest 40%, p95 8 ms | (one relay) |
| large peer-to-peer pieces (4 MiB) between people on different relays, while others edit | 64 MB/s, edits p95 47 ms | 64 MB/s (Valkey sending 171 MB/s), edits p95 102 ms; at 96 MB/s offered, edits slow to 563 ms | (none cross) |

Every change reached everyone in every row that wasn't too slow. What it says:

- **Several relays carry more, but not in proportion**: three carried about twice what one did. Each edit costs
  more CPU in all: every message is published, and Valkey sends it back to the relay that published it too; and
  here three relays, PostgreSQL, Valkey and the simulated apps shared one laptop, which separate machines don't.
- **The relays fill before Valkey does**: at 2,600 edits a second the busiest relay was at 90% and Valkey at 16%.
  Valkey's cost doesn't grow with the number of relays, since a project's messages go only to the relays with
  someone in it. What fills first is its network, with large peer-to-peer transfers (files in sync-only projects):
  at 64 MB/s of them it sent 171 MB/s, and other people's edits slowed (one connection per relay carries both).
- **Try keeping each project's people on one relay first** if the bus's bandwidth ever matters: nginx's `hash
  $request_uri consistent` for `/ws/`, instead of `least_conn`, cut the bus's traffic to a third and edits' p95
  from 10 to 7 ms, with little CPU saved. It costs balance (a busy project loads one relay) and moves a dead relay's
  projects as a group, so `least_conn` stays the default.

**On rented machines** (2026-11-29; `loadtest.py --server`, the simulated apps on a machine of their own in the
same datacentre): one server set up by install.sh, with PostgreSQL, against a cluster of three of the same size (1
shared CPU and 2 GB each; the third a few ms from the other two; the database's and Valkey's primaries, and the
monitoring, on one machine):

| | one server | the cluster | the cluster, a machine with both primaries cut off |
|---|---|---|---|
| 50 projects, 200 edits/s | p95 36–50 ms, CPU 71–73% | p95 105 ms (machines 49/69/29%) | p95 120 ms (83/41%) |
| 75–100 projects, 300–400 edits/s | 300: too slow (CPU 100%) | 300: too slow (the primaries' machine 100%) | 300: too slow (100%) |
| one project, 20 people typing (40 edits/s) | p95 12–17 ms | p95 156 ms | |
| one project, 50 typing (100 edits/s) | too slow (CPU 96%) | p95 200 ms, all delivered | |
| 200 people in one project, 3 typing | p95 164–209 ms | p95 116 ms | |

What it says, for machines this size:

- **A cluster is for staying up, not for carrying more**: three machines carried about what one did (200 edits a
  second well, too slow at 300), with stores two or three times slower (each crosses the network to the database).
  What fills first is the database primary's machine (PostgreSQL, a relay, and here Valkey's primary and the
  monitoring too): a bigger machine for the two database machines, or the relays and monitoring elsewhere, would
  carry more. Losing the machine with both primaries under load cost what it did idle: changes live again after
  7 s, stored after 22 s, a newcomer after 27 s.
- **A crowded project costs a cluster more than one server**: its changes are stored from whichever relay its people
  are on, each batch in a few round trips to the database's primary, so a relay a few ms from the primary holds the
  project's turn longer. Changes that meet are stored together (DESIGN.md, "Locking"), which keeps 50 people typing
  in one project at 200 ms.
- **Large files don't pass through a relay's CPU**: a bucket's file is sent by nginx, a folder's with sendfile, and
  an upload is checked and stored from disk, mapped: six 50 MB uploads at once took a relay's own memory from 39 to
  45 MB.

**The database on machines of its own, more relays, and database groups** (2026-11-30; rented machines, 1 shared
CPU and 2 GB each, in one datacentre; the simulated apps on a 6-CPU machine there). Each layout has two PostgreSQL
machines (a primary and its standby); its relays run nginx too, and most run etcd, Valkey and a Sentinel; the first
relay has Valkey's primary. A step is left out, or flagged, when the apps' machine was over 80% busy or lost over
10% of its CPU to other guests on its host.

| | one server | 3 machines, the database on 2 of the relays | 4: database 2, relays 2 | 6: database 2, relays 4 | 8: the 6, and a second database group of 2 |
|---|---|---|---|---|---|
| many small projects (3 people, 2 typing): edits a second before too slow | 200 (240 too slow: CPU 86–100%) | 240 (320: the relay with the primaries 100%) | 240, p95 22 ms (320: busiest relay 79%, database primary 73%) | 400, p95 31 ms (520: busiest relay 87%, database primary 70%) | 400, p95 26 ms (520 not measured: the apps' machine lost 26%) |
| at 400 edits a second, the database's primaries | | | | 65% | 45% and 41% (and `main`'s standby 11%, the other's 10%) |
| catch-ups a second, each a 256 KiB snapshot and 200 changes, while 100 edits/s go on | 8, catch-up p95 76 ms (10: 3.3 s) | 10, 81 ms (15: edits' p95 1 s) | 15, 162 ms (20: 0.8 s) | 30 (the most tried), 93 ms | 30, 176 ms |
| one project, 50 typing (100 edits/s) | too slow (220 ms, CPU 91%; flagged) | too slow (262 ms, busiest relay 85%; flagged) | | 122 ms (busiest relay 83%) | 32 ms (relays 51–55%) |
| one project, 200 people, 3 typing | 47 ms | 22 ms | | 61 ms | 20 ms |

On one server, database groups measured the same as 0.5.0 for edits; catch-ups varied between machines more than
between versions.

What it says, for machines this size:

- **Database groups cost nothing measurable while there's one.**
- **More relays carry more**: from two to four, many small projects went from 240 to 400 edits a second and catch-ups
  from 15 to 30 a second. The first relay was the busiest in every layout (it holds Valkey's primary).
- **The database on machines of its own helps a little**: from 3 machines to 4, the same 240 edits a second with edits
  faster (p95 18 ms against 26 at 200 a second), and catch-ups from 10 to 15 a second. With two relays, the database's
  primary and the relays fill at about the same time.
- **A second database group spreads the database's work but doesn't raise the ceiling here**: the relays fill first,
  and the two primaries together used about 30% more CPU than one did. Add groups when the database's primary is what
  fills (its CPU or disk at peak editing), relays before that.

## The front door

The doors (nginx on each relay's machine, sending to every relay that is well) with DNS listing all of them are
the simplest front door, free and with no extra machine: apps and browsers try the next address when one doesn't
answer, so a machine that is off costs little, and a frozen one costs a connect timeout (15 s) before the next
address is tried. DNS isn't health-aware, so a dead machine's address stays until it is taken out
([when a door is down](#when-a-door-is-down)). Good for two or three machines. Other ways, in front of the same doors:

- **Health-checked DNS records** ("failover" or "health checked" at some DNS providers): the provider leaves out an
  address that doesn't answer, so a lost door is taken out for you.
- **A provider's load balancer**: it checks health itself (`/api/health`), balances by connection count, and is
  kept available by the provider. The best value while every machine is at one provider; it can't span providers.
- **A floating address with keepalived** (VRRP) between two door machines: one holds the address, the other takes
  it when the first stops answering. Within one provider and datacentre only, and more to run.
- **A proxying CDN with load balancing**: it spans providers, checks health and absorbs abuse, but is usually paid
  and sees every request (only who connects to which project id, and when: the content is end-to-end encrypted).

Whatever is in front, nginx needs the doors' health watcher (`deploy/door-watch.py`): open-source nginx learns a
relay is down only when a request to it fails, and would send a reconnecting app straight back to a frozen relay.
(HAProxy in nginx's place would do that one job itself.)

## Not done yet

- **Other systems than Debian 13** for the cluster's machines (a server moving in from outside can run anything
  install.sh does).
- **Adding or replacing machines by themselves**, from load and health, through a provider's API
  ([ROADMAP.md](ROADMAP.md)).
- **Moving a part between machines that stay**: a part taken off a machine's `runs` keeps running there.
