#!/usr/bin/env bash
# Install or update texloom on an Ubuntu/Debian server, from this checkout.
#
#   deploy/install.sh root@server.example.org texloom.example.org
#
# Re-run it to update. Tested on Ubuntu 24.04 and Debian 13, alongside other nginx sites. It
# only adds things: a `texloom` system user, the app in /var/www/texloom (set
# TEXLOOM_DIR for elsewhere), its files and (unless PostgreSQL) SQLite database in /var/lib/texloom, settings
# in /etc/texloom (texloom.toml, written once: edit it there), a systemd service on 127.0.0.1:8787
# and an nginx site for the domain, plus a Let's Encrypt certificate via certbot. Other sites are
# left alone. It keeps no backups: see INSTALL.md. Extra ssh options can be passed in SSH_OPTS;
# set SKIP_CERT=1 to skip certbot (CERT_EMAIL for Let's Encrypt's notices), and SKIP_BUILD=1 to use the web app as last built. DATABASE=postgresql on the first install uses PostgreSQL (with a
# `texloom` database) instead of SQLite; afterwards, the settings file says which it is, and a
# `database` naming another machine (a hosted PostgreSQL) installs no PostgreSQL here. MONITORING=1 (or MONITORING=grafana,
# with Grafana's dashboard too) adds Prometheus and its alert rules, on the server itself only, and keeps them up to
# date on every later run (INSTALL.md, "Monitoring"; /etc/texloom/monitoring.toml says what).
set -euo pipefail

TARGET=${1:?usage: deploy/install.sh user@host domain}
DOMAIN=${2:?usage: deploy/install.sh user@host domain}
SSH_OPTS=${SSH_OPTS:-}
DATABASE=${DATABASE:-sqlite}
case "$DATABASE" in sqlite|postgresql) ;; *) echo "DATABASE is sqlite or postgresql"; exit 1 ;; esac
APP_DIR=${TEXLOOM_DIR:-/var/www/texloom}
# A copy of the TeX Live release image the engine was built from, read first (server/texlive.py; default: CTAN's
# mirrors). TEXLIVE_COPY=1 keeps every package (about 1.5 GB), fetched in the background, so no compile waits for,
# or fails without, a mirror; otherwise each is kept when first used.
TEXLIVE_MIRROR=${TEXLIVE_MIRROR:-}
TEXLIVE_COPY=${TEXLIVE_COPY:-}
HERE=$(cd "$(dirname "$0")/.." && pwd)
BUSYTEX_VERSION=$(node -p "require('$HERE/web/node_modules/texlyre-busytex/package.json').version")
# sha256 of busytex-assets.tar.gz per release; set BUSYTEX_SHA256 for a version not listed here. Before adding one, try
# it here: npm run download-tex, deploy/patch-busytex.py tex-assets (every patch must apply, or the deploy stops on the
# server) and the in-browser compile checks (DESIGN.md, "Moving to a new TeX Live release")
case "$BUSYTEX_VERSION" in
  1.4.1) BUSYTEX_SHA256=${BUSYTEX_SHA256:-4f63731fe4ec9238d877846074ab424350add6f6e956944def389e6752d2c78b} ;;
esac
[ -n "${BUSYTEX_SHA256:-}" ] || { echo "No checksum known for TeX assets v$BUSYTEX_VERSION: set BUSYTEX_SHA256"; exit 1; }
ssh_() { ssh $SSH_OPTS "$TARGET" "$@"; }

if [ -z "${SKIP_BUILD:-}" ] || [ ! -f "$HERE/web/dist/index.html" ]; then
  echo "==> Building the web app locally"
  (cd "$HERE/web" && npx tsc && npx vite build >/dev/null)
fi
(cd "$HERE" && uv export --frozen --no-dev --extra server --no-emit-project --format requirements-txt -q -o deploy/.requirements.txt)
# TeXLoom itself, built here: built on the server, pip would fetch its build tools (hatchling) unchecked by any hash
WHEEL=$(mktemp -d); trap 'rm -rf "$WHEEL"' EXIT
(cd "$HERE" && uv build -q --wheel --out-dir "$WHEEL")

echo "==> Copying code to $TARGET:$APP_DIR"
# (a fresh machine may lack rsync, which the copy needs at both ends)
ssh_ "mkdir -p '$APP_DIR' && { command -v rsync >/dev/null || { apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq rsync >/dev/null; }; }"
# Only what the server runs: the Python packages, the built web app and the deploy files
# (not the desktop app build, the web sources, caches or CI files).
# (Excluded paths are left alone on the server: its tex-assets and .venv stay.)
rsync -az --delete -e "ssh $SSH_OPTS" \
  --include /web/ --include '/web/dist/***' --exclude '/web/*' \
  --exclude /dist --exclude /packaging --exclude /.github --exclude .ruff_cache --exclude .pytest_cache \
  --exclude .git --exclude .venv --exclude node_modules --exclude /tex-assets --exclude /data \
  --exclude .claude --exclude '__pycache__' --exclude .DS_Store --exclude /build --exclude '*.egg-info' \
  --exclude /.python-version --exclude /texloom.toml --exclude /.wheel \
  "$HERE/" "$TARGET:$APP_DIR/"
rsync -az --delete -e "ssh $SSH_OPTS" "$WHEEL/" "$TARGET:$APP_DIR/.wheel/"

echo "==> Installing on the server"
ssh_ DOMAIN="$DOMAIN" APP_DIR="$APP_DIR" DATABASE="$DATABASE" TEXLIVE_MIRROR="$TEXLIVE_MIRROR" TEXLIVE_COPY="$TEXLIVE_COPY" BUSYTEX_VERSION="$BUSYTEX_VERSION" BUSYTEX_SHA256="$BUSYTEX_SHA256" SKIP_CERT="${SKIP_CERT:-}" CERT_EMAIL="${CERT_EMAIL:-}" CERT_SERVER="${CERT_SERVER:-}" MONITORING="${MONITORING:-}" bash -s <<'REMOTE'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
export PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1  # leave no caches behind

# the database: what the settings say, once there are settings (TEXLOOM_DATABASE in env overrides them)
CONF=/etc/texloom/texloom.toml
if [ -f "$CONF" ]; then
  if grep -qsE '^\s*(database\s*=\s*"|TEXLOOM_DATABASE=)postgres(ql)?://([^/@"]*@)?[^/@"?][^/@"]*([/?"]|$)' "$CONF" /etc/texloom/env; then
    # a PostgreSQL on another machine (a host in the address): someone else's to run, so none is installed here
    DATABASE=external
  elif grep -qsE '^\s*(database\s*=\s*"postgres|TEXLOOM_DATABASE=postgres)' "$CONF" /etc/texloom/env; then
    DATABASE=postgresql
  elif ! grep -qsE '^\s*(database\s*=|TEXLOOM_DATABASE=)' "$CONF" /etc/texloom/env \
       && [ -n "$(runuser -u postgres -- psql -qtAX -c "SELECT 1 FROM pg_database WHERE datname='texloom'" 2>/dev/null)" ]; then
    # settings from before SQLite was the default, which used PostgreSQL's `texloom` database without saying so
    # (before any table such as [s3]: in TOML, the lines after one belong to it)
    awk 'BEGIN { line = "# (added by deploy/install.sh: the database this server has used all along)\ndatabase = \"postgresql:///texloom?host=/var/run/postgresql\"\n" }
         !done && /^[[:space:]]*\[/ { printf "%s\n", line; done = 1 } { print } END { if (!done) printf "\n%s", line }' "$CONF" > "$CONF.new"
    mv "$CONF.new" "$CONF"  # (its owner and mode are set below)
    echo "    settings: database = PostgreSQL's texloom database, as before"
    DATABASE=postgresql
  elif ! grep -qsE '^\s*(database\s*=|TEXLOOM_DATABASE=)' "$CONF" /etc/texloom/env && dpkg -s postgresql >/dev/null 2>&1; then
    # no database in the settings, PostgreSQL installed, but its texloom database couldn't be checked:
    # don't guess (the server would start on a new, empty SQLite file)
    echo "$CONF names no database, and PostgreSQL's texloom database couldn't be checked: add database = … there, then run this again"
    exit 1
  else
    DATABASE=sqlite
  fi
fi
echo "    database: $DATABASE"

# packages (only installs what's missing)
need=()
pkgs=(nginx python3-venv rsync curl)
[ "$DATABASE" = postgresql ] && pkgs+=(postgresql)
for p in "${pkgs[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || need+=("$p"); done
command -v certbot >/dev/null || need+=(certbot python3-certbot-nginx)
if ((${#need[@]})); then apt-get update -qq && apt-get install -y -qq "${need[@]}"; fi
# Metafont (texlive-binaries, without the rest of TeX Live): the server draws the bitmap fonts some documents need for
# in-browser compiles with it, bbm's blackboard bold among them (server/texlive.py, PK_FORMAT)
dpkg -s texlive-binaries >/dev/null 2>&1 || { apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends texlive-binaries >/dev/null; }

# user, directories, Python environment
id texloom >/dev/null 2>&1 || useradd --system --home /var/lib/texloom --shell /usr/sbin/nologin texloom
install -d -o texloom -g texloom -m 750 /var/lib/texloom
install -d -m 700 /root/texloom-backups
cd "$APP_DIR"
python3 -m venv .venv
# (the system's pip, as Debian signed it: nothing fetched that isn't checked by its hash)
.venv/bin/pip install -q --no-cache-dir --require-hashes -r deploy/.requirements.txt
.venv/bin/pip install -q --no-cache-dir --no-deps --force-reinstall .wheel/*.whl
chown -R root:root "$APP_DIR" && chmod -R a+rX "$APP_DIR"

# PostgreSQL: a `texloom` database, which the texloom user reaches over the local socket (no password)
if [ "$DATABASE" = postgresql ]; then
  systemctl enable -q --now postgresql
  pg() { runuser -u postgres -- psql -qtAX "$@"; }
  [ "$(pg -c "SELECT 1 FROM pg_roles WHERE rolname='texloom'")" = 1 ] || runuser -u postgres -- createuser texloom
  [ "$(pg -c "SELECT 1 FROM pg_database WHERE datname='texloom'")" = 1 ] || runuser -u postgres -- createdb -O texloom texloom
  AFTER_DB=" postgresql.service"
else
  AFTER_DB=""
fi

# in-browser TeX (WebAssembly TeX Live): downloaded once, ~700 MB unpacked
if [ "$(cat tex-assets/.version 2>/dev/null)" != "$BUSYTEX_VERSION" ]; then
  echo "    downloading TeX assets v$BUSYTEX_VERSION"
  rm -rf tex-assets.new && mkdir -p tex-assets.new
  tmp=$(mktemp)
  curl -fsSL -o "$tmp" "https://github.com/TeXlyre/texlyre-busytex/releases/download/assets-v$BUSYTEX_VERSION/busytex-assets.tar.gz"
  echo "$BUSYTEX_SHA256  $tmp" | sha256sum -c --quiet - || { rm -f "$tmp"; echo "TeX assets checksum mismatch: refusing to install"; exit 1; }
  tar -xzf "$tmp" -C tex-assets.new && rm -f "$tmp"
  [ -f tex-assets.new/busytex/busytex.wasm ] || { echo "unexpected archive layout"; ls -R tex-assets.new | head; exit 1; }
  echo "$BUSYTEX_VERSION" > tex-assets.new/.version
  # patched before it replaces the engine in use: if a patch no longer fits, the deploy stops and the old engine stays
  python3 deploy/patch-busytex.py tex-assets.new || { rm -rf tex-assets.new; echo "TeX assets v$BUSYTEX_VERSION not installed: deploy/patch-busytex.py doesn't fit them"; exit 1; }
  # the archive unpacks as uid 1000 with a world-writable directory: make it root-owned, read-only
  chown -R root:root tex-assets.new && chmod -R u=rwX,go=rX tex-assets.new
  rm -rf tex-assets && mv tex-assets.new tex-assets
fi
# fixes to the engine (e.g. biber and .bib files in folders, compiles starting from the last one's files); idempotent,
# on every deploy (a new patch reaches an engine already installed). One that doesn't fit stops the deploy here.
python3 deploy/patch-busytex.py tex-assets
# a compressed copy of each large file, which nginx sends a browser that takes one (gzip_static): a new user's first
# compile downloads ~80 MB rather than ~125 MB. Made again only for a file changed since (once per version)
find tex-assets -type f \( -name '*.wasm' -o -name '*.data' -o -name '*.js' \) -size +100k | while read -r f; do
  [ "$f.gz" -nt "$f" ] || gzip -6 -k -f "$f"
done

# settings: written once, then yours to edit (texloom-server --help lists every setting)
install -d -o root -g texloom -m 750 /etc/texloom
NEW_SETTINGS=
if [ ! -f /etc/texloom/texloom.toml ]; then  # from texloom.example.toml, with this install's paths
  NEW_SETTINGS=1
  sed -e "s#/var/www/texloom#$APP_DIR#g" texloom.example.toml > /etc/texloom/texloom.toml
  if [ "$DATABASE" = postgresql ]; then
    sed -i 's#^database = .*#database = "postgresql:///texloom?host=/var/run/postgresql"#' /etc/texloom/texloom.toml
  fi
  if [ -n "$TEXLIVE_MIRROR" ]; then
    sed -i "s#^\# texlive_mirror = .*#texlive_mirror = [\"$TEXLIVE_MIRROR\"]#" /etc/texloom/texloom.toml
  fi
fi
chown root:texloom /etc/texloom/texloom.toml && chmod 640 /etc/texloom/texloom.toml

# storage allowances: without a code nothing is stored (default_allowance 0); on a first install, the owner's code
# (in the database, as the server's own user: the database is its)
if [ -n "$NEW_SETTINGS" ]; then
  echo "    owner's creation code (unlimited): $(runuser -u texloom -- .venv/bin/texloom-server --config /etc/texloom/texloom.toml --add-code owner --allowance unlimited)"
fi
if [ -f /etc/texloom/codes.txt ]; then chown root:texloom /etc/texloom/codes.txt && chmod 640 /etc/texloom/codes.txt; fi
# admin page (/admin, read-only usage): password in /etc/texloom/admin-token
if [ ! -s /etc/texloom/admin-token ]; then
  head -c 24 /dev/urandom | base64 | tr -d '/+=' > /etc/texloom/admin-token
  echo "    admin page: https://$DOMAIN/admin  (password: sudo cat /etc/texloom/admin-token)"
fi
chown root:texloom /etc/texloom/admin-token && chmod 640 /etc/texloom/admin-token

# TeX Live files on demand for the in-browser engine: the package index (read once from the release's image; ~10 s),
# packages read from the image when first asked for, into this folder
install -d -o texloom -g texloom -m 750 /var/lib/texloom/texlive
runuser -u texloom -- .venv/bin/texloom-server --config /etc/texloom/texloom.toml --texlive-init \
  || echo "    couldn't build the TeX Live index; keeping the one there is (if any)"
if [ -n "$TEXLIVE_COPY" ]; then  # every package kept, fetched in the background (run again, it checks them)
  systemd-run --unit=texloom-texlive-copy --uid=texloom --gid=texloom --working-directory="$APP_DIR" --collect \
      "$APP_DIR/.venv/bin/texloom-server" --config /etc/texloom/texloom.toml --texlive-fetch-all >/dev/null 2>&1 \
    && echo "    keeping every TeX Live package: fetching them in the background (journalctl -u texloom-texlive-copy)" \
    || echo "    TeX Live packages: already being fetched (journalctl -u texloom-texlive-copy)"
fi

# systemd service
cat > /etc/systemd/system/texloom.service <<UNIT
[Unit]
Description=TeXLoom relay server
After=network-online.target$AFTER_DB
Wants=network-online.target$AFTER_DB

[Service]
User=texloom
WorkingDirectory=$APP_DIR
# settings: /etc/texloom/texloom.toml (TEXLOOM_<NAME> variables in /etc/texloom/env override it)
EnvironmentFile=-/etc/texloom/env
# buffers over 1 MB (catch-ups, uploads) go back to the system when freed, rather than staying
# in the heap, where MemoryMax would keep counting them
Environment=MALLOC_MMAP_THRESHOLD_=1048576
# (where it listens is the settings' host and port: 127.0.0.1:8787 unless they say otherwise)
ExecStart=$APP_DIR/.venv/bin/texloom-server --config /etc/texloom/texloom.toml
Restart=on-failure
UMask=0077
MemoryMax=1G
LimitNOFILE=8192
TasksMax=128
NoNewPrivileges=true
CapabilityBoundingSet=
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
PrivateDevices=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectKernelLogs=true
ProtectControlGroups=true
ProtectClock=true
ProtectHostname=true
RestrictNamespaces=true
RestrictRealtime=true
RestrictSUIDSGID=true
LockPersonality=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
SystemCallArchitectures=native
SystemCallFilter=@system-service
ReadWritePaths=/var/lib/texloom

[Install]
WantedBy=multi-user.target
UNIT
# Backups (deploy/texloom-backup): every hour once /etc/texloom/backup.env says where to (INSTALL.md, "Backups").
# A texloom-backup of another kind (a server's own, from before) is left as it is, with its units.
if [ -f /usr/local/sbin/texloom-backup ] && ! grep -qF "texloom-server --backup:" /usr/local/sbin/texloom-backup; then
  echo "    backups: /usr/local/sbin/texloom-backup is one of your own: left as it is (see INSTALL.md, \"Backups\")"
else
install -m 755 "$APP_DIR/deploy/texloom-backup" /usr/local/sbin/texloom-backup
cat > /etc/systemd/system/texloom-backup.service <<'UNIT'
[Unit]
Description=TeXLoom's backup, sent off-site with restic (deploy/texloom-backup)
ConditionPathExists=/etc/texloom/backup.env
After=network-online.target texloom.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/texloom-backup
Nice=10
IOSchedulingClass=idle
UNIT
cat > /etc/systemd/system/texloom-backup.timer <<'UNIT'
[Unit]
Description=TeXLoom's backup, every hour (off until /etc/texloom/backup.env exists)

[Timer]
OnCalendar=hourly
Persistent=true

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable -q --now texloom-backup.timer
fi
systemctl daemon-reload
systemctl enable -q texloom
systemctl restart texloom

# Where nginx sends what reaches the relay: written once, as this machine's relay alone. With several relays,
# deploy/cluster.py's health watcher (texloom-door-watch) keeps it, listing every relay that is well.
if [ ! -f /etc/nginx/conf.d/texloom-relays.conf ]; then
  cat > /etc/nginx/conf.d/texloom-relays.conf <<'UPSTREAM'
# The relays nginx sends TeXLoom's requests to (deploy/install.sh writes this once, for this machine's relay)
upstream texloom_relays {
    server 127.0.0.1:8787;
}
UPSTREAM
fi

# Certificates, the same way on one server as on several doors (deploy/door/; CLUSTER.md, "Certificates"): Let's
# Encrypt's checks answered from $ACME_DIR (and, with several doors, passed between them), HTTPS from
# /etc/texloom/door/tls.conf once there is a certificate, certbot's timer renewing it the same way. Written once:
# deploy/cluster.py rewrites them for several doors.
ACME_DIR=/var/lib/texloom-acme
# nginx resolves the bucket's host itself when it fetches a download for the relay (files.conf): this machine's own
# resolver
RESOLVER=$(awk '/^nameserver/ { print ($2 ~ /:/ ? "[" $2 "]" : $2); exit }' /etc/resolv.conf 2>/dev/null)
door() {  # one of deploy/door/'s files, for this server alone: door NAME [CERT KEY]
  sed -e "s#@ACME_PORT@#8788#g" -e "s#@ACME_DIR@#$ACME_DIR#g" -e 's#@DOORS@#    server 127.0.0.1:8788;\n#' \
      -e "s#@CERT@#${2:-}#g" -e "s#@KEY@#${3:-}#g" -e "s#@RESOLVER@#${RESOLVER:-127.0.0.53}#g" "$APP_DIR/deploy/door/$1"
}
install -d -m 755 "$ACME_DIR" /etc/texloom/door /etc/letsencrypt/renewal-hooks/deploy
[ -f /etc/nginx/conf.d/texloom-acme.conf ] || door texloom-acme.conf > /etc/nginx/conf.d/texloom-acme.conf
[ -f /etc/texloom/door/acme.conf ] || door acme.conf > /etc/texloom/door/acme.conf
door texloom-nginx > /etc/letsencrypt/renewal-hooks/deploy/texloom-nginx && chmod 755 /etc/letsencrypt/renewal-hooks/deploy/texloom-nginx
# downloads the relay hands to nginx (issue 57): on every update (the copy before, put back if nginx refuses it)
[ ! -f /etc/texloom/door/files.conf ] || cp /etc/texloom/door/files.conf /root/texloom-backups/files.conf
door files.conf > /etc/texloom/door/files.conf
LIVE=/etc/letsencrypt/live/$DOMAIN

# nginx site. Static files are served by nginx; only /ws/ and /blob/ reach Python.
# Written only on first install: certbot adds the TLS lines to this file afterwards.
SITE=/etc/nginx/sites-available/$DOMAIN
if [ ! -f "$SITE" ]; then
  cat > "$SITE" <<NGINX
# Rate limits (http context; names prefixed to avoid clashing with other sites). They count per
# client: an IPv4 address, or an IPv6 address's /64 (its first 8 bytes: one home or server gets a
# whole /64, so counting single IPv6 addresses would limit nothing)
map \$binary_remote_addr \$texloom_client { "~(?s)^(?<texloom_net>.{8}).{8}\$" \$texloom_net; default \$binary_remote_addr; }
limit_req_zone \$texloom_client zone=texloom_code64:1m rate=6r/m;
limit_req_zone \$texloom_client zone=texloom_list64:1m rate=1r/s;
limit_req_zone \$texloom_client zone=texloom_texlive64:1m rate=20r/s;
map \$request_method \$texloom_put_key { PUT \$texloom_client; default ""; }
limit_req_zone \$texloom_put_key zone=texloom_upload64:10m rate=10r/s;
limit_conn_zone \$texloom_client zone=texloom_ws64:10m;
limit_conn_zone \$texloom_client zone=texloom_blob64:10m;
# pages are always rechecked: an old copy would ask for build files a deploy has replaced (a blank page)
map \$sent_http_content_type \$texloom_html_expires { ~^text/html epoch; default off; }

server {
    listen 80;
    listen [::]:80;
    server_name $DOMAIN;
    # several doors (deploy/cluster.py): each one's certificate, and Let's Encrypt's checks passed between them
    include /etc/texloom/door/*.conf;

    root $APP_DIR/web/dist;
    expires \$texloom_html_expires;
    gzip on;
    gzip_types text/css application/javascript application/json image/svg+xml;
    gzip_static on;  # (the TeX engine's large files, compressed once by install.sh)
    gzip_vary on;

    # security headers (a location that sets its own add_header loses these: it repeats them all)
    add_header Content-Security-Policy "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self' blob:; connect-src 'self' https: wss: http://localhost:* http://127.0.0.1:* ws://localhost:* ws://127.0.0.1:*; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; font-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" always;
    add_header X-Content-Type-Options nosniff always;
    add_header Referrer-Policy no-referrer always;
    add_header Strict-Transport-Security "max-age=31536000" always;
    add_header Cross-Origin-Opener-Policy same-origin always;
    add_header Permissions-Policy "camera=(), microphone=(), geolocation=(), payment=(), usb=()" always;

    # encrypted sync (WebSocket); connections are long-lived
    location /ws/ {
        limit_conn texloom_ws64 30;
        proxy_pass http://texloom_relays;
        proxy_next_upstream error timeout http_503;  # (a relay refusing new connections: the next one)
        proxy_connect_timeout 3s;  # (one that is gone: the next, well before an app's own wait to connect, 15 s)
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        # a relay that says nothing for 10 s is given up on (it pings every connection every 5 s, so a healthy one
        # is never that quiet), before an app's own wait to connect (15 s) runs out; the app then connects again
        proxy_read_timeout 10s;
        proxy_send_timeout 1h;
    }
    # encrypted file blobs (images, PDFs)
    location /blob/ {
        limit_conn texloom_blob64 20;
        limit_req zone=texloom_upload64 burst=40;
        proxy_pass http://texloom_relays;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Texloom-Files accel;  # a download from a bucket is handed back to nginx (files.conf)
        client_max_body_size 75m;
        proxy_request_buffering off;
    }
    # server info and creation-code checks
    location = /api/code {
        limit_req zone=texloom_code64 burst=5 nodelay;
        proxy_pass http://texloom_relays;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
    }
    # importing an arXiv paper's source: the relay fetches it (rate-limited there too)
    location /api/arxiv/ {
        limit_req zone=texloom_code64 burst=3 nodelay;
        proxy_pass http://texloom_relays;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_read_timeout 120s;
    }
    # project lists: slows anyone trying passwords or creation codes
    location /api/list/ {
        limit_req zone=texloom_list64 burst=60 nodelay;
        proxy_pass http://texloom_relays;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
    }
    location /api/ {
        proxy_pass http://texloom_relays;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
    }
    # TeX Live files on demand (a package is fetched from a mirror the first time)
    location /texlive/ {
        limit_req zone=texloom_texlive64 burst=1000 delay=400;
        proxy_pass http://texloom_relays;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_read_timeout 60s;
    }
    # read-only admin page (HTTP basic auth against /etc/texloom/admin-token)
    location = /admin {
        limit_req zone=texloom_code64 burst=5 nodelay;
        proxy_pass http://texloom_relays;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
    }

    # the in-browser engine's scripts: revalidated (deploys can patch them; cheap with ETags)
    location ~ ^/core/(.+\.js)\$ {
        alias $APP_DIR/tex-assets/\$1;
        add_header Cache-Control "no-cache";
        add_header X-Content-Type-Options nosniff always;
        add_header Content-Security-Policy "default-src 'self'; script-src 'self' 'wasm-unsafe-eval' 'unsafe-eval'; worker-src 'self' blob:; connect-src 'self' https: wss: http://localhost:* http://127.0.0.1:* ws://localhost:* ws://127.0.0.1:*; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; font-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" always;
        add_header Referrer-Policy no-referrer always;
        add_header Strict-Transport-Security "max-age=31536000" always;
        add_header Cross-Origin-Opener-Policy same-origin always;
        add_header Permissions-Policy "camera=(), microphone=(), geolocation=(), payment=(), usb=()" always;
    }
    # in-browser TeX engine and packages: big, immutable per version
    location /core/ {
        alias $APP_DIR/tex-assets/;
        expires 30d;
        add_header Cache-Control "public";
        add_header X-Content-Type-Options nosniff always;
        add_header Content-Security-Policy "default-src 'self'; script-src 'self' 'wasm-unsafe-eval' 'unsafe-eval'; worker-src 'self' blob:; connect-src 'self' https: wss: http://localhost:* http://127.0.0.1:* ws://localhost:* ws://127.0.0.1:*; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; font-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" always;
        add_header Referrer-Policy no-referrer always;
        add_header Strict-Transport-Security "max-age=31536000" always;
        add_header Cross-Origin-Opener-Policy same-origin always;
        add_header Permissions-Policy "camera=(), microphone=(), geolocation=(), payment=(), usb=()" always;
    }
    # hashed build output (.mjs is missing from nginx's default MIME table)
    location /assets/ {
        types { application/javascript js mjs; text/css css; }
        expires 1y;
        add_header Cache-Control "public, immutable";
        add_header X-Content-Type-Options nosniff always;
        add_header Content-Security-Policy "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self' blob:; connect-src 'self' https: wss: http://localhost:* http://127.0.0.1:* ws://localhost:* ws://127.0.0.1:*; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; font-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" always;
        add_header Referrer-Policy no-referrer always;
        add_header Strict-Transport-Security "max-age=31536000" always;
        add_header Cross-Origin-Opener-Policy same-origin always;
        add_header Permissions-Policy "camera=(), microphone=(), geolocation=(), payment=(), usb=()" always;
    }
    location / {
        try_files \$uri /index.html;
    }
    location ~ /\. { return 404; }
}
NGINX
  ln -sf "$SITE" "/etc/nginx/sites-enabled/$DOMAIN"
else
  # Updating: add routes introduced since the site
  # was first written, before the catch-all /api/ location (certbot's lines stay as they are).
  cp "$SITE" "/root/texloom-backups/nginx-$DOMAIN.bak"
  python3 - "$SITE" "$APP_DIR" "$DOMAIN" "$LIVE" <<'PY'
import os
import sys
path, app_dir, domain, live = sys.argv[1:5]
site = open(path).read()
# certbot's nginx plugin's HTTPS (how install.sh got certificates before deploy/door/): its lines (marked "managed by
# Certbot") and its redirecting server block taken out, the site's own lines kept, `listen 80` put back. HTTPS is then
# /etc/texloom/door/tls.conf, with the same certificate, as on several doors.
if "# managed by Certbot" in site:
    lines, blocks, depth, start = site.split("\n"), [], 0, None
    for i, line in enumerate(lines):
        if depth == 0 and line.startswith("server {"):
            start = i
        depth += line.count("{") - line.count("}")
        if depth == 0 and start is not None:
            blocks.append((start, i))
            start = None
    drop = {i for a, b in blocks if "return 404; # managed by Certbot" in "\n".join(lines[a:b + 1]) for i in range(a, b + 1)}
    site = "\n".join(line for i, line in enumerate(lines) if i not in drop and "# managed by Certbot" not in line)
    if "    listen 80;" not in site:
        site = site.replace(f"    server_name {domain};\n", f"    listen 80;\n    listen [::]:80;\n    server_name {domain};\n", 1)
    while "\n\n\n" in site:
        site = site.replace("\n\n\n", "\n\n")
    open(path, "w").write(site)
    tls = "/etc/texloom/door/tls.conf"
    if os.path.isdir(live) and not os.path.exists(tls):
        text = open(f"{app_dir}/deploy/door/tls.conf").read()
        open(tls, "w").write(text.replace("@CERT@", f"{live}/fullchain.pem").replace("@KEY@", f"{live}/privkey.pem"))
        open("/root/texloom-backups/tls-new", "w").close()  # (taken away again if nginx refuses the change)
    print("    nginx: HTTPS the doors' way (deploy/door/): certbot's lines taken out of the site, its certificate kept")
blocks = {
    "location /api/list/": """    # project lists: slows anyone trying passwords or creation codes
    location /api/list/ {
        limit_req zone=texloom_list burst=60 nodelay;
        proxy_pass http://127.0.0.1:8787;
        proxy_set_header Host $host;
    }
""",
    "location /api/arxiv/": """    # importing an arXiv paper's source: the relay fetches it (rate-limited there too)
    location /api/arxiv/ {
        limit_req zone=texloom_code burst=3 nodelay;
        proxy_pass http://127.0.0.1:8787;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_read_timeout 120s;
    }
""",
    "location /texlive/": """    # TeX Live files on demand (a package is fetched from a mirror the first time)
    location /texlive/ {
        limit_req zone=texloom_texlive burst=1000 delay=400;
        proxy_pass http://127.0.0.1:8787;
        proxy_set_header Host $host;
        proxy_read_timeout 60s;
    }
""",
    "location ~ ^/core/": """    # the in-browser engine's scripts: revalidated (deploys can patch them; cheap with ETags)
    location ~ ^/core/(.+\\.js)$ {
        alias APP_DIR/tex-assets/$1;
        add_header Cache-Control "no-cache";
        add_header X-Content-Type-Options nosniff always;
    }
""".replace("APP_DIR", app_dir),
    "location = /admin": """    # read-only admin page (HTTP basic auth against /etc/texloom/admin-token)
    location = /admin {
        limit_req zone=texloom_code burst=5 nodelay;
        proxy_pass http://127.0.0.1:8787;
        proxy_set_header Host $host;
    }
""",
}
if "zone=texloom_list" not in site:  # (named texloom_list64 since it counts IPv6 /64s)
    zone = "limit_req_zone $binary_remote_addr zone=texloom_list:1m rate=1r/s;\n"
    code_zone = site.index("limit_req_zone $binary_remote_addr zone=texloom_code:")
    site = site[:code_zone] + zone + site[code_zone:]
    open(path, "w").write(site)
if "zone=texloom_texlive" not in site:  # TeX Live files: anyone can ask, each first ask fetches a package
    at = site.index("limit_req_zone $binary_remote_addr zone=texloom_code:")
    site = site[:at] + "limit_req_zone $binary_remote_addr zone=texloom_texlive:1m rate=20r/s;\n" + site[at:]
    site = site.replace("    location /texlive/ {\n", "    location /texlive/ {\n        limit_req zone=texloom_texlive burst=1000 delay=400;\n", 1)
    open(path, "w").write(site)
if "zone=texloom_blob" not in site:
    at = site.index("limit_conn_zone $binary_remote_addr zone=texloom_ws:")
    site = site[:at] + "limit_conn_zone $binary_remote_addr zone=texloom_blob:10m;\n" + site[at:]
    site = site.replace("    location /blob/ {\n", "    location /blob/ {\n        limit_conn texloom_blob 20;\n", 1)
    open(path, "w").write(site)
# downloads from a bucket handed back to nginx (/etc/texloom/door/files.conf, issue 57)
if "X-Texloom-Files" not in site and "    location /blob/ {\n" in site:
    site = site.replace("    location /blob/ {\n", "    location /blob/ {\n"
                        "        proxy_set_header X-Texloom-Files accel;  # a download from a bucket is handed back to nginx (files.conf)\n", 1)
    open(path, "w").write(site)
    print("    nginx: downloads from a bucket sent by nginx, not through the relay")
# the page's policy: connections to other servers' projects (wss:, and ws: on this computer for testing)
old_csp = "connect-src 'self' https: http://localhost:* http://127.0.0.1:*;"
if old_csp in site:
    site = site.replace(old_csp, "connect-src 'self' https: wss: http://localhost:* http://127.0.0.1:* ws://localhost:* ws://127.0.0.1:*;")
    open(path, "w").write(site)
    print("    nginx: page policy allows other servers' websockets")
# movies in presentations (web/src/present/) play from blob: addresses the page makes from the project's files
if "media-src" not in site and "img-src 'self' blob: data:; " in site:
    site = site.replace("img-src 'self' blob: data:; ", "img-src 'self' blob: data:; media-src 'self' blob:; ")
    open(path, "w").write(site)
    print("    nginx: page policy allows movies from the page's own blob: addresses")
if "$texloom_html_expires" not in site:  # pages always rechecked (else a stale page loads replaced build files)
    root = f"    root {app_dir}/web/dist;\n"
    if root in site:
        at = site.index("\nserver {")
        site = (site[:at] + "\n# pages are always rechecked: an old copy would ask for build files a deploy has replaced\n"
                "map $sent_http_content_type $texloom_html_expires { ~^text/html epoch; default off; }" + site[at:])
        site = site.replace(root, root + "    expires $texloom_html_expires;\n")
        open(path, "w").write(site)
        print("    nginx: pages are always rechecked")
if "include /etc/texloom/door/" not in site and f"    root {app_dir}/web/dist;\n" in site:  # (several doors: CLUSTER.md)
    root = f"    root {app_dir}/web/dist;\n"
    site = site.replace(root, "    # several doors (deploy/cluster.py): each one's certificate, and Let's Encrypt's checks passed between them\n"
                        "    include /etc/texloom/door/*.conf;\n" + root, 1)
    open(path, "w").write(site)
    print("    nginx: the site includes /etc/texloom/door/ (several doors' certificates; nothing there on one server)")
if "gzip_static on;" not in site and "    gzip on;\n" in site:  # the TeX engine's files sent compressed
    site = site.replace("    gzip on;\n", "    gzip on;\n    gzip_static on;  # (the TeX engine's large files, compressed once by install.sh)\n"
                        "    gzip_vary on;\n", 1)
    open(path, "w").write(site)
    print("    nginx: the TeX engine's files sent compressed (gzip_static)")
anchor = "    location /api/ {"
missing = "".join(b for k, b in blocks.items() if k not in site)
if missing and anchor in site:
    site = site.replace(anchor, missing + anchor, 1)
    open(path, "w").write(site)
    print("    nginx: added", ", ".join(k for k in blocks if k in missing))
import re
before = site
# limits count an IPv6 address's /64, not each address (one home or server gets a whole /64). The
# zones are renamed: nginx won't reload a zone whose key changed
if "$texloom_client {" not in site:
    at = min(i for i in (site.find("limit_req_zone "), site.find("map $request_method")) if i >= 0)
    site = (site[:at] + "# limits count per client: an IPv4 address, or an IPv6 address's /64 (its first 8 bytes)\n"
            'map $binary_remote_addr $texloom_client { "~(?s)^(?<texloom_net>.{8}).{8}$" $texloom_net; default $binary_remote_addr; }\n'
            + site[at:])
site = re.sub(r"\btexloom_(code|list|texlive|upload|ws|blob)\b", r"texloom_\g<1>64", site)
site = (site.replace("limit_req_zone $binary_remote_addr ", "limit_req_zone $texloom_client ")
        .replace("limit_conn_zone $binary_remote_addr ", "limit_conn_zone $texloom_client ")
        .replace("{ PUT $binary_remote_addr;", "{ PUT $texloom_client;"))
# every proxied location says who the client is (the relay's own per-address limits); one a client sends is replaced
site = re.sub(r"(\n([ \t]*)proxy_set_header Host \$host;\n)(?![ \t]*proxy_set_header X-Real-IP)",
              lambda m: m.group(1) + m.group(2) + "proxy_set_header X-Real-IP $remote_addr;\n", site)
# security headers: two more for the server, and all of them in each location that sets its own
# add_header (nginx then drops the server's: the in-browser engine's worker scripts had no policy)
csp = re.search(r'^    add_header Content-Security-Policy (".*?") always;$', site, re.M)
perm = '"camera=(), microphone=(), geolocation=(), payment=(), usb=()"'
extra = ["add_header Cross-Origin-Opener-Policy same-origin always;", f"add_header Permissions-Policy {perm} always;"]
referrer = "    add_header Referrer-Policy no-referrer always;\n"
if "Cross-Origin-Opener-Policy" not in site and referrer in site:
    site = site.replace(referrer, referrer + "".join(f"    {h}\n" for h in extra), 1)
if csp:
    every = [f"add_header Content-Security-Policy {csp[1]} always;", "add_header X-Content-Type-Options nosniff always;",
             "add_header Referrer-Policy no-referrer always;", 'add_header Strict-Transport-Security "max-age=31536000" always;', *extra]

    def headers(m):
        body = m.group(2)
        if "add_header" not in body or "Content-Security-Policy" in body:
            return m.group(0)
        mine = every
        if "/core" in m.group(1):  # the engine's worker: eval too (its Perl may use it), still nothing else
            mine = [h.replace("script-src 'self' 'wasm-unsafe-eval'", "script-src 'self' 'wasm-unsafe-eval' 'unsafe-eval'") for h in every]
        add = "".join(f"        {h}\n" for h in mine if h.split()[1] not in body)
        return m.group(1) + body + add + m.group(3)
    site = re.sub(r"(\n    location [^\n{]*\{\n)(.*?\n)(    \}\n)", headers, site, flags=re.S)
if site != before:
    open(path, "w").write(site)
    print("    nginx: limits per IPv6 /64, X-Real-IP on every proxied location, security headers in every location")
# WebSockets: a relay that says nothing for 10 s is given up on (it pings every connection every 5 s), before an app's
# own wait to connect runs out, so an app sent to a hung one connects again rather than waiting
ws = re.search(r"(\n    location /ws/ \{\n.*?\n    \}\n)", site, re.S)
if ws and re.search(r"proxy_read_timeout (1h|60s);", ws.group(1)):
    site = site.replace(ws.group(1), re.sub(r"proxy_read_timeout (1h|60s);", "proxy_read_timeout 10s;", ws.group(1)), 1)
    open(path, "w").write(site)
    print("    nginx: WebSockets given up on after 10 s without a word from the server")
# the relays by the upstream's name (one, or several: /etc/nginx/conf.d/texloom-relays.conf), and a WebSocket a relay
# refuses (it is unwell) tried on the next
if "proxy_pass http://127.0.0.1:8787;" in site:
    site = site.replace("proxy_pass http://127.0.0.1:8787;", "proxy_pass http://texloom_relays;")
    ws = re.search(r"(\n    location /ws/ \{\n.*?\n    \}\n)", site, re.S)
    if ws and "proxy_next_upstream" not in ws.group(1):
        site = site.replace(ws.group(1), ws.group(1).replace(
            "proxy_pass http://texloom_relays;\n", "proxy_pass http://texloom_relays;\n        proxy_next_upstream error timeout http_503;\n", 1), 1)
    open(path, "w").write(site)
    print("    nginx: the relays by name (texloom_relays)")
ws = re.search(r"(\n    location /ws/ \{\n.*?\n    \}\n)", site, re.S)
if ws and "proxy_next_upstream" in ws.group(1) and "proxy_connect_timeout" not in ws.group(1):
    site = site.replace(ws.group(1), re.sub(r"(\n        proxy_next_upstream [^\n]*\n)",
                                            r"\1        proxy_connect_timeout 3s;\n", ws.group(1), 1), 1)
    open(path, "w").write(site)
    print("    nginx: a relay that is gone given up on after 3 s (the next tried)")
PY
fi
# (started if it isn't running: a package's service isn't always started when it is installed)
if ! nginx -t -q || ! systemctl reload-or-restart nginx; then
  if [ -f "/root/texloom-backups/nginx-$DOMAIN.bak" ]; then
    [ ! -f /root/texloom-backups/tls-new ] || rm -f /etc/texloom/door/tls.conf
    if [ -f /root/texloom-backups/files.conf ]; then cp /root/texloom-backups/files.conf /etc/texloom/door/files.conf; else rm -f /etc/texloom/door/files.conf; fi
    cp "/root/texloom-backups/nginx-$DOMAIN.bak" "$SITE"; systemctl reload-or-restart nginx; echo "nginx update failed: restored"
  else
    echo "nginx refused the site: nginx -t, and journalctl -u nginx"
  fi
  exit 1
fi
rm -rf /root/texloom-backups  # only needed until nginx accepted the change

# The certificate (registering with Let's Encrypt the first time, accepting its subscriber agreement; CERT_EMAIL for its
# notices, CERT_SERVER for another ACME server, e.g. its staging one)
if [ -z "$SKIP_CERT" ] && [ ! -d "$LIVE" ]; then
  if certbot certonly --webroot -w "$ACME_DIR" -d "$DOMAIN" --cert-name "$DOMAIN" --non-interactive --agree-tos --quiet \
       $([ -n "${CERT_EMAIL:-}" ] && echo "--email $CERT_EMAIL" || echo --register-unsafely-without-email) \
       ${CERT_SERVER:+--server "$CERT_SERVER"}; then
    echo "    certificate: from Let's Encrypt"
  else
    echo "    no certificate yet: Let's Encrypt couldn't reach $DOMAIN here (does its DNS point at this server?). Run this again then"
  fi
fi
# one certbot's nginx plugin got: renewed the doors' way from now on (its renewal settings changed; nothing is asked)
if grep -qs '^authenticator = nginx' "/etc/letsencrypt/renewal/$DOMAIN.conf"; then
  python3 - "/etc/letsencrypt/renewal/$DOMAIN.conf" "$ACME_DIR" "$DOMAIN" <<'PY'
import re
import sys
path, folder, name = sys.argv[1:4]
s = open(path).read()
s = re.sub(r"(?m)^authenticator = nginx$", "authenticator = webroot", s)
s = re.sub(r"(?m)^installer = nginx\n", "", s)
if "webroot_path" not in s:
    s = s.replace("[renewalparams]\n", f"[renewalparams]\nwebroot_path = {folder},\n", 1)
if "[[webroot_map]]" not in s:
    s = s.rstrip("\n") + f"\n[[webroot_map]]\n{name} = {folder}\n"
open(path, "w").write(s)
PY
  echo "    certificate: renewed the doors' way from now on (certbot's webroot, not its nginx plugin)"
fi
if [ -z "$SKIP_CERT" ] && [ -d "$LIVE" ] && [ ! -f /etc/texloom/door/tls.conf ]; then
  door tls.conf "$LIVE/fullchain.pem" "$LIVE/privkey.pem" > /etc/texloom/door/tls.conf
  if nginx -t -q 2>/dev/null; then systemctl reload nginx; else
    nginx -t || true; rm -f /etc/texloom/door/tls.conf; systemctl reload nginx; echo "nginx refused HTTPS (above)"; exit 1
  fi
fi

sleep 1
systemctl is-active --quiet texloom && echo "    texloom service: running" || { journalctl -u texloom -n 30 --no-pager; exit 1; }

# Monitoring (optional): asked for once, kept up to date afterwards, as /etc/texloom/monitoring.toml says (deploy/fleet/
# alone.py). A cluster's machine is watched by deploy/cluster.py's own monitoring instead.
if [ -n "$MONITORING" ] || [ -f /etc/texloom/monitoring.toml ]; then
  if [ -f /etc/wireguard/texloom.conf ]; then
    echo "    monitoring: not here (a cluster's machine: deploy/cluster.py's [monitoring] watches it)"
  else
    (cd "$APP_DIR/deploy" && DATABASE="$DATABASE" DOMAIN="$DOMAIN" MONITORING="$MONITORING" python3 -m fleet.alone)
  fi
fi

REMOTE

echo "==> Done: https://$DOMAIN"
