# Running a TeXLoom server

A TeXLoom server is one Python process: it serves the web app and the in-browser TeX files, and
relays and stores projects' encrypted changes. It can't read any project. It needs:

- **a database** for the edit logs, project records and project lists: an SQLite file, which
  needs nothing installed (the default), or PostgreSQL (14 or later) for a standby or several
  relays ([The database](#the-database));
- **a place for stored files** (pictures, PDFs, uploads, all encrypted by the apps): a folder on
  the server, or an S3-compatible bucket;
- **HTTPS** in front of it for anyone but yourself, because browsers only allow the encryption the
  editor relies on over secure connections.

Settings live in one file, `/etc/texloom/texloom.toml` ([Settings](#settings)).

- [On an Ubuntu or Debian server](#on-an-ubuntu-or-debian-server) (the install script)
- [Other ways to give it HTTPS](#other-ways-to-give-it-https)
- [Installing by hand](#installing-by-hand), and [on your own computer](#on-your-own-computer)
- [Settings](#settings)
- [The database](#the-database) · [Stored files](#stored-files)
- [Creation codes](#creation-codes) · [Private servers](#private-servers) ·
  [Retiring old app versions](#retiring-old-app-versions) · [Idle projects, admin page, arXiv import](#idle-projects-admin-page-arxiv-import)
- [Backups](#backups) · [A standby, switched by hand](#a-standby-switched-by-hand) ·
  [How far one server goes](#how-far-one-server-goes) · [Updating](#updating)
- Several machines, taking over from each other by themselves: [CLUSTER.md](CLUSTER.md)

## On an Ubuntu or Debian server

[`deploy/install.sh`](deploy/install.sh) installs or updates a server from a checkout on your own
computer, over ssh. You need a domain name pointing at the server, and on your computer
[uv](https://docs.astral.sh/uv/) and Node.js 22.

```bash
git clone https://github.com/jhudsy/texloom && cd texloom
(cd web && npm ci)
deploy/install.sh root@server.example.org texloom.example.org
```

It is tested on Ubuntu 24.04 and Debian 13. It works alongside other sites on the machine and only adds
things (and installs nginx, certbot, `python3-venv`, `rsync` and `curl` if they're missing, and PostgreSQL
with `DATABASE=postgresql`; it also downloads about 700 MB of in-browser TeX files, checked against a
checksum, so allow a few GB of disk):

| what | where |
|---|---|
| a `texloom` system user | |
| the app and its Python environment | `/var/www/texloom` (`TEXLOOM_DIR=…` for elsewhere) |
| the database (SQLite), stored files, TeX Live packages fetched on demand | `/var/lib/texloom` |
| settings, the admin password | `/etc/texloom/texloom.toml`, `admin-token` (creation codes are in the database) |
| a sandboxed systemd service on 127.0.0.1:8787, using at most 1 GB of memory (`MemoryMax`) | `texloom.service` |
| an nginx site with rate limits and security headers | `/etc/nginx/sites-available/<domain>` |
| a Let's Encrypt certificate (certbot, renewed by its timer), and HTTPS in the site, the same way as on [several doors](CLUSTER.md#certificates) | `/etc/letsencrypt`, `/etc/texloom/door/` |

The first run prints the owner's creation code (unlimited storage) and where the admin page is.
`texloom.toml` is written once, from then on it's yours: later runs don't change it. Options:
`SSH_OPTS="-p 2222"`, `SKIP_CERT=1` (no certificate yet, e.g. before DNS points at the server; without it, a run
that can't get one says so, and the next run tries again), `CERT_EMAIL=you@example.org` (Let's Encrypt's notices;
the first certificate registers with Let's Encrypt, accepting its subscriber agreement),
`TEXLIVE_MIRROR=https://…/` (a copy of the TeX Live release image the engine was built from, read first; see
`server/texlive.py`), `TEXLIVE_COPY=1` (keep every TeX Live package, about 1.5 GB, fetched in the background, so
compiles never wait for a mirror),
`DATABASE=postgresql` (first install only: PostgreSQL instead of SQLite, with a `texloom` database
the `texloom` user reaches over the local socket, no password), `SKIP_BUILD=1` (the web app as last built, rather
than built again).

Then [set up backups](#backups): the script installs the hourly job, which waits until you say where they go.

## Other ways to give it HTTPS

| option | what you need | result |
|---|---|---|
| **nginx + Let's Encrypt** (the install script) | an Ubuntu/Debian server with a domain name | as above |
| **Caddy** ([deploy/Caddyfile](deploy/Caddyfile)) | a domain name pointing at the server, ports 80/443 open | Caddy gets and renews the certificate itself |
| **A tunnel service** | an account with one, and its client on the server | HTTPS with no open ports, e.g. for a machine at home: the client passes requests on to `http://localhost:8787` |
| **Tailscale Funnel** | Tailscale on the server | `tailscale funnel 8787`, also with no open ports |

People only ever make outgoing HTTPS connections to the server, so their firewalls need no changes.

The server limits what one client may do (connections, arXiv imports, TeX Live downloads) by its
address, counting an IPv6 address's /64 as one. Behind a proxy on the same computer it takes the
address from the `X-Real-IP` header, so the proxy must set it from the real client, replacing any
the client sent (the nginx site and the Caddyfile do). Behind a tunnel that passes on a client's
own `X-Real-IP`, a client could choose the address it counts as. Requests from the same computer
without it aren't limited per address.

## Installing by hand

```bash
git clone https://github.com/jhudsy/texloom && cd texloom
uv sync --extra server                      # Python: the server and its PostgreSQL driver
cd web && npm ci && npm run build           # the web app -> web/dist
npm run download-tex                        # in-browser TeX (~685 MB, into ../tex-assets)
cd ..
```

Write a settings file (copy [`texloom.example.toml`](texloom.example.toml) and change what differs;
[Settings](#settings)) and start it. Its database is an SQLite file in `data` unless the settings
name another ([The database](#the-database)).

```bash
uv run texloom-server --config /etc/texloom/texloom.toml
```

To keep it running, create a `texloom` user and use [`deploy/texloom.service`](deploy/texloom.service) as a
systemd unit (edit its paths); it reads `/etc/texloom/env` for `TEXLOOM_<NAME>` settings.

To let in-browser compiles fetch any TeX Live package on demand (without this only the bundled packages in
`tex-assets` are available), set `texlive = "/var/lib/texloom/texlive"` in the settings and build the
package index once:

```bash
uv run texloom-server --config /etc/texloom/texloom.toml --texlive-init       # ~10 s, once
uv run texloom-server --config /etc/texloom/texloom.toml --texlive-fetch-all  # optional: every package (~1.5 GB)
```

Some fonts exist only as Metafont sources (bbm's blackboard bold among them): the server draws them for in-browser
compiles with the system's Metafont, `texlive-binaries` on Debian and Ubuntu (`apt-get install --no-install-recommends
texlive-binaries`, which `deploy/install.sh` does). Without it, documents using them don't compile in the browser.

### On your own computer

For trying it out or working on it:

```bash
uv run --extra server texloom-server --data data     # its database: data/texloom.db
```

To try it with PostgreSQL, [`scripts/pg.py`](scripts/pg.py) runs one of its own in a folder (it
needs PostgreSQL's programs: `brew install postgresql@17` or `apt install postgresql`, nothing set
up as a service):

```bash
uv run --extra server python scripts/pg.py data/pg -- uv run --extra server texloom-server --data data
```

Then open http://localhost:8787. Browsers treat `localhost` as secure, so no certificate is needed.

## Settings

**Running `texloom-server` yourself.** After the install script the program is
`/var/www/texloom/.venv/bin/texloom-server`, which is not on `PATH`, and the settings file is only
readable by the server's user. So a command in this guide that says `texloom-server …` means
`sudo -u texloom /var/www/texloom/.venv/bin/texloom-server --config /etc/texloom/texloom.toml …` (or
`uv run texloom-server …` if you installed by hand).

Every option of `texloom-server` (`texloom-server --help` lists them) can be set in the settings
file under its name, with `_` for `-`; [`texloom.example.toml`](texloom.example.toml) lists them
all, and is what the install script starts from. The file is `--config`, else `TEXLOOM_CONFIG`,
else `./texloom.toml`, else `/etc/texloom/texloom.toml`, if they exist. Tables such as `[s3]` go last: in TOML, every line after one belongs
to it. An environment variable `TEXLOOM_<NAME>`
(`TEXLOOM_MIN_VERSION=0.4.30`) overrides the file, and the command line overrides both. A setting
the server doesn't know is an error, so a typo doesn't go unnoticed. After a change:
`systemctl restart texloom`.

```toml
database = "sqlite:///var/lib/texloom/texloom.db"
data = "/var/lib/texloom"
default_allowance = "0"
admin_token_file = "/etc/texloom/admin-token"
min_free = "2G"
```

| setting | default | what it does |
|---|---|---|
| `database` | `texloom.db` in `data` | an SQLite file or a PostgreSQL database ([The database](#the-database)) |
| `data` | `data` | this server's own folder: uploads are spooled here, `min_free` is kept free here, and stored files go in `data/files` unless `files` says otherwise |
| `files`, `[s3]` | `data/files` | where stored files go ([Stored files](#stored-files)) |
| `database_group` | none | other PostgreSQL databases that projects are split across, past what one primary can write: a list of `"NAME=URL"` ([CLUSTER.md](CLUSTER.md#database-groups) sets them) |
| `bus` | none (in-process) | for several relays sharing a database: the Redis-compatible server (Valkey) through which they pass messages to each other ([CLUSTER.md](CLUSTER.md) sets it). Leave it unset for one server: one with no bus refuses to start on a PostgreSQL database another such server uses |
| `host`, `port` | `127.0.0.1`, `8787` | where it listens |
| `trusted_proxies` | none | front doors besides this computer whose `X-Real-IP` header names the client, for the limits per address: a list of addresses only they can send from ([CLUSTER.md](CLUSTER.md) sets them) |
| `static`, `tex_assets` | `web/dist`, `tex-assets` | the built web app, and the in-browser TeX files |
| `default_allowance` | unlimited (`0` in the install script's settings) | what a project created without a creation code may store ([Creation codes](#creation-codes)) |
| `codes_file` | none | (servers before the database kept codes) codes from files, this server's only; a list. `TEXLOOM_CODES_FILES` adds files to it |
| `min_free` | `2G` | refuse to store anything when the disk of `data` has less free |
| `project_max_bytes` | `200M` | most one project may store (except with an unlimited allowance) |
| `memory` | `512M` | memory for big work at once (catch-ups, large messages, arXiv imports); more waits its turn. Uploads are checked and stored from disk, mapped (the system's file cache), not from this. The process needs about 500M on top, so raise `MemoryMax` in `texloom.service` with it |
| `max_bytes` | unlimited | most the server stores in all |
| `private` | `false` | only projects created with a creation code may use the server ([Private servers](#private-servers)) |
| `min_version` | none | the oldest app allowed ([Retiring old app versions](#retiring-old-app-versions)) |
| `codes_url` | none | a page saying how to get a creation code; the apps link to it |
| `dropbox_app_key` | none | the app key of a Dropbox app for this server (README → Dropbox): lets the web app keep projects in step with Dropbox folders |
| `evict_idle_days` | `0` (never) | drop the stored copy of projects nobody opened for this long |
| `purge_expired_after` | never | drop the stored copies of projects whose code expired this many days ago |
| `admin_token` or `admin_token_file` | none | the password for `/admin` (at least 16 characters) |
| `no_project_lists`, `no_arxiv` | `false` | turn off storing project lists, or importing from arXiv |
| `texlive`, `texlive_max`, `texlive_mirror` | none, `4G`, none | TeX Live packages on demand: the cache folder, its size (the packages used least recently make room), mirrors to try first (a list) |

Secrets (the database password, the S3 secret key, the admin token) belong in the settings file,
readable only by the server's user (the install script makes it `root:texloom`, mode 640), or in
the environment. On the command line they'd show in `ps`.

## The database

`database` is one of:

- **an SQLite file**: `sqlite:///var/lib/texloom/texloom.db` (`sqlite:` and the path; a relative
  path, `sqlite:data/texloom.db`, is from the folder the server starts in). Without the setting,
  `texloom.db` in `data`. Nothing to install or look after, and the install script's choice. One
  server process uses it: a second one started on the same file refuses to run (one-off commands
  such as `--list-codes` can use it while the server runs).
- **PostgreSQL** (14 or later), for a standby ([A standby, switched by hand](#a-standby-switched-by-hand)) or
  several relays ([CLUSTER.md](CLUSTER.md)):
  - `postgresql:///texloom?host=/var/run/postgresql`: on this machine, over the local socket, as
    the user the server runs as (no password anywhere; the install script's choice with
    `DATABASE=postgresql`);
  - `postgresql://texloom:PASSWORD@db.example.org:5432/texloom?sslmode=require`: elsewhere.

  The server uses up to 10 connections for its queries (PostgreSQL allows 100 by default), plus one that
  listens for what other servers tell it, one holding a lock while it runs with no `bus` (so that no second
  server uses the database meanwhile) and, for a moment each hour, one for its upkeep. So connections
  follow the number of servers, not of people: about eight servers fill PostgreSQL's default (a cluster's
  allows 200: [CLUSTER.md](CLUSTER.md#growing)). A connection
  pooler (PgBouncer, or a hosted one) lets more share them, but the listening connection and the advisory
  locks must bypass it, and the pool needs the pooler's settings for prepared statements (not tried here).

The server creates its tables when it starts, either way. To move a server from one to the other
(SQLite up to PostgreSQL, say), stop it, copy everything into the new, empty database, point the
settings at it, and start it again:

```bash
systemctl stop texloom
sudo -u texloom texloom-server --config /etc/texloom/texloom.toml \
  --database "postgresql:///texloom?host=/var/run/postgresql" \
  --copy-database-from sqlite:///var/lib/texloom/texloom.db
# then database = "postgresql:///texloom?host=/var/run/postgresql" in texloom.toml
systemctl start texloom
```

The old database is left as it was.

**A hosted PostgreSQL.** A provider's PostgreSQL service keeps its own standby, switches over by itself and takes
its own backups. Use its address as `database`:

```toml
database = "postgresql://texloom:PASSWORD@HOST:5432/texloom?sslmode=require"
```

The password goes in the settings file or `TEXLOOM_DATABASE` in the environment, as for any secret
([Settings](#settings)); `deploy/install.sh` leaves a PostgreSQL on another machine alone, and installs none
here. Use the provider's direct address, not a connection pooler's in "transaction" mode (PgBouncer's usual
one): the server relies on connections that last through a transaction, and on notifications. The provider
moves its database to its standby and the server keeps using the same address; if the server's machine is
lost, install it on another with the same settings and bucket, and move the name. Providers differ in price,
regions, and what their standbys and backups are (some give a standby only on dearer plans). The data is
encrypted either way, so a provider needs no trust, but choose one near the server, which makes a few queries
for every change.

## Stored files

The database records which files are stored. Their content goes in the folder `data/files`, or
wherever `files` says:

- a folder: `files = "/srv/texloom-files"`;
- an S3-compatible bucket: `files = "s3://BUCKET"` or `"s3://BUCKET/PREFIX"`, with

  ```toml
  [s3]
  endpoint = "https://s3.example.org"
  region = "auto"     # what the store calls its region (the default, auto; Garage's is "garage" unless set otherwise)
  key_id = "…"
  secret = "…"
  ```

Any S3-compatible store works: [Garage](https://garagehq.deuxfleurs.fr/) or RustFS on your own
machines, or a hosted S3-compatible store. It only ever sees encrypted data. The server
checks it can reach the store when it starts, and stops with the reason if not. A bucket adds
redundancy only if the store has it: one Garage on the same machine is no safer than the folder;
Garage on three machines, or a hosted store, is.

To move from the folder to a bucket: stop the server, set `files` and `[s3]`, put the folder's
files into the bucket, and start it:

```bash
sudo -u texloom texloom-server --files-restore /var/lib/texloom/files   # copies only what the bucket lacks
```

`uv run --extra server python scripts/check_files.py s3://BUCKET/PREFIX` (with `TEXLOOM_S3_*` set)
checks a store of your own.

## Creation codes

The server can't see what it stores, and making a project needs no account, so storage is governed
by **allowances**, given by **creation codes**. They are kept in the server's database, so every server
sharing it has the same codes, and a change counts everywhere within seconds. Change them with the server's
command line, on any machine that has the settings file:

```bash
texloom-server --add-code alice --allowance 2G --months 12          # prints a new code
texloom-server --renew-code K7P2-QX4M-9H3D --months 12              # or --until 2028-01-31, --allowance 10G
texloom-server --remove-code K7P2-QX4M-9H3D                          # its projects fall back to the default
texloom-server --list-codes                                         # usage, expiry, removed codes
texloom-server --purge-code K7P2-QX4M-9H3D
texloom-server --export-codes codes.txt                             # every code, to a file (- for the screen)
texloom-server --import-codes-file codes.txt                        # a file's codes into the database (new ones only)
```

(These read the settings file like the server does: run them as described under Settings, as the server's user,
`sudo -u texloom`, since the database is its.) The install script makes the owner's code (unlimited) on a first
install and prints it.

- A code's allowance (`0`, a size such as `500M` or `5G`, or `unlimited`) is the total stored across all projects
  created with it. **`default_allowance`** covers people without a code (`0` in the settings the install script
  writes; unset, unlimited). `0` means "not stored on the server": those people can still create projects, but only
  sync-only ones, whose copies live on their devices. The desktop app makes a project sync-only by itself when it's
  created without a code, or when the server refuses to store one; **Keep a copy on the server…** (Project menu) adds
  a code later.
- Anyone with a project's link can open and edit it; codes only govern storage of new projects. A
  code is entered once per browser (**Create project** asks, or ⚙ Settings → Sync & storage →
  Creation code…). The folder helper takes `texloom new … --code`, or `create_code` in
  `.texloom/config.json`.
- Removing a code revokes it: its projects stay stored, but new changes then count against the default.
- `--months` or `--until` (optional) sets the last day, in UTC, that a code is valid. After that, new changes to its
  projects aren't stored and it can't store new projects. Renewing it restores it, with no restart. A renewal with
  `--months` counts from the later of today and the code's current expiry, so renewing early loses nothing. Projects
  stay tied to the code they were created with, so renew a code rather than issuing a new one.
- `purge_expired_after` drops the stored copies of projects whose code expired more than that many
  days ago (checked hourly; skipped while someone has the project open). The files stay on
  people's devices and the projects carry on sync-only; renewing the code stores them again on
  their next sync. `--purge-code CODE` does it at once for one expired or removed code; it refuses a code that is
  still valid. Restart the server afterwards so its storage totals are current (`purge_expired_after`, inside the
  server, needs no restart).

A change the server refuses to store is never lost: it still reaches everyone online, the sender keeps it and
retries, and the editor says the project isn't saved on the server.

**Codes files** (servers set up before the database kept codes). Such a server's settings name a text file
(`codes_file`), one code a line, which it reads again whenever it changes:

```
# <code|default>  <allowance>  [until=YYYY-MM-DD]  [label]
default          0
K7P2-QX4M-9H3D   2G         until=2027-11-07     alice
```

It keeps working, but a file's codes count only on the server that reads it. To move them into the database:

```bash
sudo -u texloom texloom-server --config /etc/texloom/texloom.toml --import-codes-file /etc/texloom/codes.txt
```

then take the file out of `codes_file` (and set `default_allowance` to its `default` line, which the import prints)
and restart the server. Until then, the commands above change the database's codes, and a code in the file is
renewed in the file. A program that runs `texloom-server --codes-file FILE --add-code …` with no database (a sales
service, say) still writes that file.

## Private servers

By default anyone who can reach your server can use it for live projects, though they can't read
anyone else's. `private = true` keeps it for your own group (with [creation codes](#creation-codes)):

- Only projects created with a valid creation code may connect, even without server storage. The
  default allowance doesn't count.
- People with such a project's link need nothing else: give a code to whoever creates projects,
  and links to everyone else.
- When a code expires or is removed, its projects stop syncing until it's renewed. Copies on
  people's devices carry on working.
- Projects from before the server went private are registered the first time someone opens one
  with a valid code.

The web app and TeX files can still be downloaded by anyone, and `no_arxiv` turns off importing
through the server. For a server nobody outside can even see, put it behind a VPN such as
Tailscale or WireGuard, or a firewall.

## Retiring old app versions

The apps say which version they are when they connect, and the admin page lists the versions that
connect, with when each was last seen. Once old versions have stopped connecting, set the oldest
allowed with `min_version = "X.Y.Z"`. Older apps, and those too old to say, are then turned away
with a request to update: the desktop app shows "Update needed", the web app offers to reload (its
newest version comes from the server), and project lists refuse them too. An app too old to say its
version can't show the request, and is counted as "unknown" on the admin page.

## Idle projects, admin page, arXiv import

- `evict_idle_days` drops the stored copy of projects nobody has opened for that many days. The
  server copy then behaves like a cache: the next time someone with an edit link opens the project,
  their copy is uploaded again. Until then, someone with only a link and no copy of their own can't
  open it.
- `admin_token_file` (or `admin_token`) turns on a read-only page at `/admin`. Log in with any user
  name and the token as password. It shows storage, disk, limits, usage per creation code, the app
  versions that connect, and per project its size, code, state, when it was last modified (to within a
  minute) and last opened. Click a column's heading, in the projects or the creation codes, to sort by it.
  Names and contents stay encrypted.
- Importing an arXiv paper's source goes through the server, because arXiv doesn't let browsers
  fetch it. The server makes one request at a time, at least 3 s apart, at most 10 per hour per
  address, with size caps.

## Backups

The install script sets up a backup every hour, sent off-site with [restic](https://restic.net), which stays off until
you say where to (`deploy/texloom-backup`, run by `texloom-backup.timer`). A server with a
`/usr/local/sbin/texloom-backup` of its own (not this one) keeps it: install.sh leaves it and its units alone, and
says so.

```bash
apt install restic
head -c 32 /dev/urandom | base64 > /etc/texloom/restic-password && chmod 600 /etc/texloom/restic-password   # keep a copy elsewhere too
cat > /etc/texloom/backup.env <<'EOF'
RESTIC_REPOSITORY=b2:my-bucket:texloom
RESTIC_PASSWORD_FILE=/etc/texloom/restic-password
B2_ACCOUNT_ID=…
B2_ACCOUNT_KEY=…
EOF
chmod 600 /etc/texloom/backup.env
systemctl start texloom-backup && journalctl -u texloom-backup -n 5    # the first one now: it makes the repository
```

Each backup holds:

- **the database**, as it was at one moment while the server ran, as an SQLite file whatever the database is
  (`texloom-server --backup`);
- **the stored files**: the files folder as it is (files are written once and never changed), or, with a bucket, a
  copy of it kept in `/var/lib/texloom-backup/files` (only what's new is copied; it needs as much disk as the files).
  Or copy the bucket to a bucket at another provider instead (`BUCKET_COPY`, with rclone: see the top of
  `deploy/texloom-backup`): what's deleted from the bucket is kept in the copy as long as the backups;
- **the settings**, `/etc/texloom` (creation codes are in the database, so its backup has them), and the certificates.

It keeps every backup of the last 48 hours and one a day for 30 days (`KEEP_HOURLY`, `KEEP_DAILY`). Set
`HEALTHCHECK_URL` to a [healthchecks.io](https://healthchecks.io) check (or any URL pinged after each backup, and at
`…/fail` when one fails) so that you hear when backups stop. **Keep the restic password somewhere else as well**: the
backups can't be read without it (the copy in `/etc/texloom`, inside them, opens only with itself). Try a restore now and then (below): it's the only proof
that the backups work. `ALSO_BACK_UP` names more of the machine to keep (another service's records, say), and
`APPEND_ONLY=yes`, with keys that may only add to the backups, has the server forget and delete nothing, so that
whoever takes it can't destroy them (old ones are then forgotten from elsewhere: CLUSTER.md, "Backups").

To restore: `restic restore latest --target /root/restore` (as root), then install the server and stop it, and put
back what follows. `/root` is root's alone, and restored files keep the old machine's user numbers, which needn't be
this one's: give the server's user its own copy of what it reads (`install -o texloom -g texloom`), and run
`texloom-server` as that user (`sudo -u texloom /var/www/texloom/.venv/bin/texloom-server`).

- the database: with SQLite, `install -o texloom -g texloom -m 600 /root/restore/var/lib/texloom-backup/texloom.db
  /var/lib/texloom/texloom.db` (delete any `texloom.db-wal` and `texloom.db-shm` beside it); with PostgreSQL, into an
  empty database: `install -o texloom -g texloom -m 600 /root/restore/var/lib/texloom-backup/texloom.db
  /var/tmp/texloom-restored.db`, then `sudo -u texloom /var/www/texloom/.venv/bin/texloom-server --config
  /etc/texloom/texloom.toml --copy-database-from sqlite:/var/tmp/texloom-restored.db` (and delete that copy);
- the stored files: into the files folder (`cp -r /root/restore/var/lib/texloom-backup/files/. /var/lib/texloom/files/`,
  then `chown -R texloom:texloom /var/lib/texloom/files`); with a bucket, copy them to `/var/tmp` for `texloom` the
  same way and `texloom-server --files-restore` that folder, which puts back whatever the bucket lacks; with a second
  bucket keeping them (CLUSTER.md, `bucket_copy`), from its `current/` (`rclone copy`);
- the settings, from `/root/restore/etc/texloom`,

and start it. Everyone's devices hold full copies of their projects, so edits made since the backup come back as
people reconnect.

### A cold standby

Restoring takes as long as it takes you to find a machine and install it. A cold standby has it ready: a second
machine restores the latest backup every night (the database, the settings, and the stored files or a copy of
the bucket), checks it, and stays stopped. If the server is lost, start it there and move the name to it. Edits
made since the backup aren't lost: each app sends the newest change it has from the server in its hello, finds
that the server's log isn't the one it saw, and sends everything again (`scripts/check_restore.py`). The nightly
restore is also the proof that the backups work.

## A standby, switched by hand

A second machine holding a nearly current copy of the database, so that losing the server means minutes rather
than a restore from last night's backup. Nobody loses work either way: everyone's devices hold full copies and
send what the server lacks when they reconnect (`scripts/check_standby.py` and `scripts/check_restore.py` run
both cases), so a standby buys less waiting, not safety. It is optional: a server with a nightly backup and a
machine you could restore it on is a perfectly good setup. It needs PostgreSQL (your own, below, or a
[hosted one](#the-database), which keeps its own standby), and stored files in a bucket, so that the standby
sees them too ([Stored files](#stored-files)). For machines that take over from each other without you, see
[CLUSTER.md](CLUSTER.md).

PostgreSQL (14 or later, the same major version on both machines) copies the primary's changes to the standby as
they happen (streaming replication). The standby is read-only until promoted, and the server refuses to start on
it, saying why.

1. **Allow each machine in on the other.** Either may be the standby, and after a switch the old primary is
   rebuilt from the new one, so both need to let the other replicate. Create the role once, on the primary (it
   is copied to the standby), and on **each** machine let the other's address in over TLS (in `pg_hba.conf`,
   which is not copied; PostgreSQL's `listen_addresses` must include an address the other can reach: keep it
   off the public internet, with a firewall or a private network):

   ```bash
   sudo -u postgres psql -c "CREATE ROLE replicator REPLICATION LOGIN PASSWORD 'a long random password'"
   sudo -u postgres psql -c "SELECT pg_create_physical_replication_slot('standby')"
   # pg_hba.conf, on each machine, with the OTHER machine's address:
   #   hostssl  replication  replicator  OTHER-ADDRESS/32  scram-sha-256
   systemctl reload postgresql
   ```

   The slot makes the primary keep the changes the standby hasn't received yet, so a standby that is offline
   for a while still catches up; but one that is gone for good makes the primary's disk fill with them, so drop
   the slot (`SELECT pg_drop_replication_slot('standby')`) if you give the standby up.

2. **On the standby**, install the server as for the primary, with the same settings (`/etc/texloom`, and the
   bucket; the creation codes are in the database, so the standby has them), and stop it: `systemctl disable
   --now texloom`. Then replace its PostgreSQL's data with a copy of the primary's (the paths are Debian's:
   change `17` to your version):

   ```bash
   systemctl stop postgresql
   sudo -u postgres rm -rf /var/lib/postgresql/17/main
   sudo -u postgres pg_basebackup -h PRIMARY-ADDRESS -U replicator -D /var/lib/postgresql/17/main \
     -R -X stream -S standby --checkpoint=fast       # asks for the role's password
   systemctl start postgresql
   ```

   `-R` writes the settings that make it a standby. Settings the primary keeps in its `postgresql.conf`
   (memory, `listen_addresses`) are not copied on Debian: set them here too.

3. **Check it is following.** On the primary, `sudo -u postgres psql -c "SELECT client_addr, state, replay_lag
   FROM pg_stat_replication"` shows the standby as `streaming`; on the standby, `sudo -u postgres psql -c
   "SELECT pg_is_in_recovery(), now() - pg_last_xact_replay_timestamp()"` says `t` and how far behind it is (a
   quiet server shows the time since its last change).

4. **Plan how the name will move to the standby**, including a certificate for the name on the standby before
   it is needed. Only a server whose database is the primary runs at all, so its `/api/health` answering 200 is
   the sign. Change the DNS record (with its lifetime lowered to a minute or so beforehand), move a floating
   address, or put a proxy with a health check on `/api/health` in front of both. Apps reconnect by themselves.

**When the primary is lost**, on the standby:

1. Make sure the old primary is really down, and will stay down. Two primaries would number changes
   differently, and the apps would have to untangle it. If you can't be sure (it may only be cut off), power it
   off or disconnect it.
2. Promote the standby: `sudo -u postgres psql -c "SELECT pg_promote()"`. It is now a primary and takes writes.
3. Start the server there: `systemctl enable --now texloom`.
4. Move the name to the standby's address. Apps reconnect on their own, and send again whatever the standby
   lacked, so nobody has to do anything.

**Afterwards, rebuild the old primary.** You now have one server and no standby, and the old primary must not
come back as a primary. Rebuild it as a standby of the new one, on the old primary's machine (as root):

```bash
sudo env PGPASSWORD='the replicator password' /var/www/texloom/deploy/rebuild-standby.py NEW-PRIMARY-ADDRESS
```

It stops the TeXLoom server and PostgreSQL there, **keeps the old data directory aside** (as `….old-DATE`;
delete it when you are sure: it holds the changes the new primary never got, which the apps send again), takes a
streaming base backup of the new primary, starts PostgreSQL as its standby, and waits until it is streaming. A
server can't run on a standby database, so it leaves the server stopped and says so. It refuses, changing
nothing, if this machine's server is the primary (it answers 200 on `/api/health`), if the address is another
cluster, or if you don't confirm; if the backup fails it puts the old data back. `--cluster VERSION/NAME` picks
one if there are several, and `--help` lists the rest. Until it has run, a failure of the new primary has no
standby.

**Switching on purpose**, for maintenance: stop the server on the primary first, wait until the standby has
everything (`SELECT pg_current_wal_lsn()` on the primary, and `pg_last_wal_replay_lsn()` on the standby, are
equal), then promote and move the name: nothing is missing, so there is no catch-up.

A standby copies mistakes as well as data (a project deleted, a table dropped), so it doesn't replace
[Backups](#backups). Try the switch once on your own pair before you need it: `scripts/check_standby.py` does it
on one machine with throwaway databases, which shows the steps and what the apps do, but not your network or
your DNS.

## Monitoring

Optional, and off unless asked for: install.sh once with `MONITORING=1`, or `MONITORING=grafana` for Grafana's
dashboard too.

```bash
MONITORING=1 deploy/install.sh root@server.example.org texloom.example.org
```

It installs Prometheus and node_exporter from the system's packages (and PostgreSQL's exporter, with a PostgreSQL on
the same machine). Every 15 s Prometheus reads the relay's `/metrics`, the machine's CPU, memory, disk and network,
and PostgreSQL's numbers, keeps them 30 days (in at most 2 GB of disk), and checks the same alert rules as a cluster
([`deploy/monitoring/alerts.yml`](deploy/monitoring/alerts.yml)): the relay down or unwell, the database unavailable,
stores slow, a service stopped or failed, the disk over 80% full, memory low. Each part listens on the server itself
only. Every later run of install.sh keeps it up to date; `/etc/texloom/monitoring.toml`, written the first time, says
how long to keep the numbers, whether Grafana runs, and where alerts go: change it there, then run install.sh again.

- **Looking at it**: through an SSH tunnel, `ssh -L 9090:127.0.0.1:9090 root@server.example.org`, then
  http://localhost:9090. Prometheus's own page has the alerts (**Alerts**) and draws any number over time
  (**Query**), e.g. `texloom_connections`, `sum(rate(texloom_stores_total[5m]))` (changes stored a second),
  `histogram_quantile(0.95, sum by (le) (rate(texloom_store_seconds_bucket[5m])))` (how long the slowest 5% take to
  store), `1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes` (memory used).
- **Grafana** (`grafana = true`): TeXLoom's dashboard, a cluster's without the panels only a cluster fills. Through
  `ssh -L 3000:127.0.0.1:3000 …`, http://localhost:3000, user `admin`, the password in `/etc/texloom/grafana-admin`.
  It needs about 250 MB of memory, where Prometheus and the exporters start at about 60 MB (Prometheus's grows with
  what it watches, to perhaps 100-150 MB), hence off unless asked for.
- **Alerts by email**: `email_to`, `smtp` (`host:port`) and, if the mail server wants them, `smtp_user` and
  `smtp_password_file` (a file only root reads). Alertmanager is then installed and sends each alert, and a word when
  it ends.
- On a cluster's machine install.sh leaves this alone: the cluster's own [monitoring](CLUSTER.md#monitoring) watches
  it.

## How far one server goes

Measured with `scripts/loadtest.py` (simulated apps speaking the real protocol, on a machine of their own) against
a server set up by install.sh with PostgreSQL, on a rented machine with 1 shared CPU and 2 GB. An edit is too slow
when the slowest 5% take over 200 ms to arrive.

- **Many small projects** (3 people each, 2 typing): 200 edits a second; at 240 the CPU was full and edits fell
  behind.
- **Catch-ups** (apps opening projects with long histories, each a 256 KiB snapshot and 200 changes) while 100
  edits a second go on: about 8 a second.
- **A crowded project**: 200 people with 3 typing, well (p95 47 ms); 50 typing at once, too slow.

Shared CPUs vary from run to run: run `loadtest.py --server` against a machine like yours before relying on a
number.

**A bigger machine** is the first step. The relay is one Python process, so it uses one core, and the work grows
with connections times edits a second: a faster core carries more (on a laptop's core one relay carried about 800
edits a second). On one CPU the relay, PostgreSQL and nginx take turns; a second core gives them room. More cores
than that the relay can't use. It takes at most 2,000 connections at once (`MAX_CONNECTIONS` in
`server/relay.py`).

Other limits, and what to do about them:

- **Memory.** The systemd unit caps the relay (`MemoryMax=1G`), and `memory` (512M by default) is what big work at
  once may use: catch-ups, large messages, arXiv imports. Past it, big work waits its turn; at the cap the process is
  killed. Raise `memory` and `MemoryMax` together (the cap stays about 500 MB above it).
- **Bandwidth for the in-browser TeX engine.** A first-time visitor downloads the engine (`busytex.wasm` is 32 MB,
  and with TeX Live files on demand a document pulls only the package files it needs), and the browser keeps it.
  This is most of the bytes the server sends, and none of it needs the relay's CPU. If the host's outbound traffic
  is the limit, serve `/core` and `/texlive` from a CDN or a caching proxy in front (static files that change only
  with a release).
- **Storage.** The database holds each project's edit log, replaced by a snapshot as it grows (over 12 MB the
  snapshot is stored as an upload; above 50 MB snapshots stop and the log grows:
  [#18](https://github.com/jhudsy/texloom/issues/18)); stored files are most of it. A project's size on the admin
  page is mostly its stored files; the Snapshot column (the compressed editing history alone) is what the 12 MB
  and 50 MB thresholds are about. `evict_idle_days` (writers upload an evicted project again),
  `project_max_bytes` (200M by default) and creation codes' allowances keep it in bounds.

**What to watch**:

- `/api/health`, for an uptime check: 200 while the relay takes new connections, 503 while its database is
  unavailable (which `/api/info` doesn't show); through nginx, just whether it is well.
- **CPU** (`top`): the `texloom-server` process near 100% of a core means the relay is the limit; PostgreSQL's
  processes busy means the database is.
- **Memory**: `systemctl show texloom -p MemoryCurrent` against `MemoryMax`.
- The admin page (stored bytes, who is connected now, each project's size), the disk, and the host's outbound
  traffic.
- `/metrics`, in Prometheus's format, for history and graphs (no project ids or codes). `texloom_store_seconds`
  is how long storing a change takes (rising: the database, or the CPU it shares); `texloom_out_waiting_bytes`
  is what waits to go out to connections (growing: the relay can't keep up); `texloom_connections`,
  `texloom_catchup_bytes_total`, and `texloom_memory_busy_bytes` against `texloom_memory_limit_bytes`. nginx
  doesn't pass it on: it is reached on the relay's own address (`http://127.0.0.1:8787/metrics`). For these over
  time, and alerts by email: [monitoring](#monitoring).

Beyond one machine, to stay up when one is lost or to carry more than the biggest machine does:
[CLUSTER.md, "Growing"](CLUSTER.md#growing). For availability alone, backups and a
[cold standby](#a-cold-standby), or a [standby switched by hand](#a-standby-switched-by-hand), may be enough.

## Updating

Re-run `deploy/install.sh` with the same arguments: it copies the new version, keeps the data and
settings, and restarts the service, which creates any new tables itself. By
hand: `git pull`, `uv sync --extra server`, rebuild the web app, restart.

A settings file that still says `failover` (two servers sharing a lease in the bucket, retired in favour of
[several relays](CLUSTER.md)) gets a warning in the log and is otherwise unaffected.

**From 0.4 to 0.5**: install.sh changes the nginx site (the relays reached by name, through
`/etc/nginx/conf.d/texloom-relays.conf`; HTTPS through `/etc/texloom/door/`, certbot's own lines taken out of the
site and its certificate kept, the site backed up first and put back if nginx refuses the change; the TeX
engine's large files sent compressed, about 350 MB more on disk; a WebSocket given up after 10 s of silence, and
after 3 s to connect), and the database gains three tables (`codes`, `reserved`, `backups`); nothing is removed.
**Going back** to 0.4 (its install.sh, from its tag) works on the same database, with one more step: put the
WebSocket's timeout back, as 0.4's relay pings only every 30 s and nginx would otherwise cut quiet connections
(apps then connect again every few seconds): `sed -i 's/proxy_read_timeout 10s;/proxy_read_timeout 60s;/'` on the
site file (only `/ws/` says 10s), `nginx -t && systemctl reload nginx`. Installing 0.5 again sets it back.
