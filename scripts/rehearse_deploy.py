#!/usr/bin/env python3
"""A rehearsal of deploy/install.sh and deploy/cluster.py in Docker: new Debian 13 "machines" set up from nothing, a
server moved in, the cluster grown, broken and mended, and a machine replaced.

Each machine is a container running systemd and SSH and nothing else (deploy/rehearsal/Dockerfile.machine), as a new
VPS would be; a bucket (RustFS) stands in for the provider's, and Pebble (Let's Encrypt's test server, with its DNS
server saying where the name points) for Let's Encrypt. The tools are run as you would run them, from this checkout.
The machines:

  old    one server as install.sh sets it up on its own (SQLite, files in a folder, certbot's nginx plugin), given a
         project, a stored file and a codes file of the kind servers had before the database kept codes; then moved
         into the cluster, as one of its machines (or, with --outside, from outside it: old then stays outside)
  a, b   relay, door, PostgreSQL (Patroni), etcd, Valkey, Sentinel; b also Prometheus and Grafana (`monitoring`)
  c      relay, door, etcd, Sentinel (a smaller third); later replaced by d
  d      the same as c, added in c's place

with the strict firewall. In order:

- install.sh on a new machine (the one-machine path), a project there, and its certificate;
- `plan`, then `apply` with `move_in`: the cluster is set up and old's server moved in (its project, its stored file
  and its codes reach every door), and `status` says every part is well. The name still points at old only, so each
  door's certificate check is passed on to the door that asked (or, with --outside, where old passes nothing on, the
  doors use old's certificate until the name points at a door, and then get their own);
- Prometheus finds every part's numbers, Grafana has the dashboard;
- every relay begins a backup at once: one makes it (restic, to the lab's bucket server), the stored files are copied to
  a second bucket, and the database's copy restores;
- apps through different doors (over HTTPS) see each other's changes; `apply` again changes nothing that matters;
- machine a is lost: apps on the other doors carry on, `status` says what is missing, and Prometheus's alert for it
  starts; a comes back, `apply` takes it in again;
- c is replaced by d (c killed, the settings changed, `apply`): etcd's members and the Sentinels follow, every part
  is well; c is started again and `retire` stops what the cluster had put on it;
- PostgreSQL and Valkey moved off a, which holds both primaries, onto d, while apps edit (`apply`): the primaries move
  first, then a stops both and keeps the rest;
- `rotate` changes every secret while apps keep editing: the old ones work nowhere afterwards, and the relays, the
  standby, the monitoring and the backups carry on with the new.

--groups instead rehearses a cluster whose projects are in two database groups; --monitoring, one server set up by
install.sh with its monitoring (MONITORING=grafana).

Needs Docker (privileged containers: systemd, WireGuard), about 10 GB free, the web app's dependencies
(web/node_modules: install.sh builds it) and the TeX engine's files (tex-assets). Everything it makes is removed
afterwards (--keep leaves it running), but the machines' image: it holds what the tools install, downloaded once and
installed by them on every run (deploy/rehearsal/Dockerfile.machine; --fresh downloads it all again, as a new machine
would).

    uv run --extra server python scripts/rehearse_deploy.py
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_restore import App, add_line, text  # noqa: E402
from checklib import ROOT, check, summary, until  # noqa: E402
from rehearse_relays import S3, docker  # noqa: E402

from texloom import tls  # noqa: E402
from texloom.crypto import Keys, b64e  # noqa: E402

LABEL = "texloom-rehearsal=deploy"
IMAGE = "texloom-lab-machine:1"
NET, SUBNET = "texloom-deploy", "172.31.77"
S3_KEY, S3_SECRET = "rehearsal", "rehearsal-secret-123"
EVERYTHING = ["relay", "door", "postgresql", "etcd", "valkey", "sentinel"]
THIRD = ["relay", "door", "etcd", "sentinel"]
NUMBER = {"a": 11, "b": 12, "c": 13, "d": 14, "old": 15}
SSH_PORT, HTTP_PORT, HTTPS_PORT = 2200, 8090, 8490  # + the machine's number
OLD_CODE = "AAAA-BBBB-CCCC"  # in old's codes file
NAME = "app.texloom.test"  # the cluster's name: Pebble's DNS server says which machine it points at
PEBBLE, DNS = "ghcr.io/letsencrypt/pebble:2.8.0", "ghcr.io/letsencrypt/pebble-challtestsrv:2.8.0"
ACME = "https://pebble:14000/dir"
TLS = ssl.create_default_context()  # (Pebble's root, once it has made one)

_getaddrinfo = socket.getaddrinfo


def _lab_getaddrinfo(host, *a, **k):  # the name, from here, is the machines' ports on this computer
    return _getaddrinfo("127.0.0.1" if host == NAME else host, *a, **k)


socket.getaddrinfo = _lab_getaddrinfo


def installed() -> list[str]:
    """Every package deploy/install.sh and deploy/cluster.py install (downloaded into the lab's image)."""
    sys.path.insert(0, str(ROOT / "deploy"))
    from fleet import common as cluster
    out = {p for parts in cluster.PACKAGES.values() for p in parts} | set(cluster.EXPORTERS.values())
    out |= {"prometheus-alertmanager", "restic", "rclone"}  # (with [monitoring] email, and [backup])
    out |= {"nginx", "python3-venv", "rsync", "curl", "certbot", "python3-certbot-nginx"}  # (install.sh's)
    return sorted(out)


def busytex_version() -> str:
    return json.loads((ROOT / "web" / "node_modules" / "texlyre-busytex" / "package.json").read_text())["version"]


def say(what: str) -> None:
    print(f"  {what}", flush=True)


class Lab:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.key = tmp / "id"
        self.settings = tmp / "cluster" / "cluster.toml"
        self.ssh = ["ssh", "-i", str(self.key), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                    "-o", "LogLevel=ERROR", "-o", "BatchMode=yes"]

    def name(self, m: str) -> str:
        return f"texloom-deploy-{m}"

    def start(self, fresh: bool = False) -> None:
        say("building the machines' image (the first time: downloading what the tools install, once)")
        docker("build", "-q", "-t", IMAGE, "--label", LABEL, "-f", str(ROOT / "deploy" / "rehearsal" / "Dockerfile.machine"),
               "--build-arg", f"PACKAGES={' '.join(installed())}", "--build-arg", f"BUSYTEX_VERSION={busytex_version()}",
               "--build-context", f"tex={ROOT / 'tex-assets'}", str(ROOT / "deploy" / "rehearsal"), timeout=3600)
        self.stop()
        docker("network", "create", "--label", LABEL, "--subnet", f"{SUBNET}.0/24", NET)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)], check=True)
        docker("run", "-d", "--label", LABEL, "--name", self.name("s3"), "--network", NET, "--ip", f"{SUBNET}.9",
               "-e", f"RUSTFS_ACCESS_KEY={S3_KEY}", "-e", f"RUSTFS_SECRET_KEY={S3_SECRET}", S3)
        # Let's Encrypt, as Pebble: checks on port 80, the name looked up in its own DNS server (pointing at old at first)
        docker("run", "-d", "--label", LABEL, "--name", self.name("dns"), "--network", NET, "--ip", f"{SUBNET}.8", DNS,
               "-defaultIPv4", f"{SUBNET}.{NUMBER['old']}", "-defaultIPv6", "")
        config = json.dumps({"pebble": {"listenAddress": "0.0.0.0:14000", "managementListenAddress": "0.0.0.0:15000",
                                        "certificate": "test/certs/localhost/cert.pem", "privateKey": "test/certs/localhost/key.pem",
                                        "httpPort": 80, "tlsPort": 443, "ocspResponderURL": "", "externalAccountBindingRequired": False}})
        (self.tmp / "pebble.json").write_text(config)
        docker("run", "-d", "--label", LABEL, "--name", self.name("pebble"), "--network", NET, "--ip", f"{SUBNET}.7",
               "--network-alias", "pebble", "-e", "PEBBLE_VA_NOSLEEP=1", "-e", "PEBBLE_WFE_NONCEREJECT=0",
               "-v", f"{self.tmp / 'pebble.json'}:/lab.json:ro", PEBBLE, "-config", "/lab.json", "-dnsserver", f"{SUBNET}.8:8053")
        docker("cp", f"{self.name('pebble')}:/test/certs/pebble.minica.pem", str(self.tmp / "minica.pem"))
        for m, n in NUMBER.items():
            docker("run", "-d", "--label", LABEL, "--name", self.name(m), "--hostname", m, "--network", NET, "--ip", f"{SUBNET}.{n}",
                   "--privileged", "--cgroupns=host", "-v", "/sys/fs/cgroup:/sys/fs/cgroup:rw", "--tmpfs", "/run", "--tmpfs", "/run/lock",
                   "-p", f"127.0.0.1:{SSH_PORT + n}:22", "-p", f"127.0.0.1:{HTTP_PORT + n}:80", "-p", f"127.0.0.1:{HTTPS_PORT + n}:443",
                   IMAGE)
        for m in NUMBER:
            self.ready(m)
            if fresh:  # (as a new machine: nothing downloaded beforehand)
                docker("exec", self.name(m), "sh", "-c", "rm -rf /var/www/texloom/tex-assets /var/cache/apt/archives/*.deb")
            # (Pebble's own address is certified by its test CA, which the machines' certbot is told to trust)
            docker("cp", str(self.tmp / "minica.pem"), f"{self.name(m)}:/usr/local/share/ca-certificates/pebble-minica.crt")
            docker("exec", self.name(m), "update-ca-certificates")
        root = docker("run", "--rm", "--network", NET, "--label", LABEL, "-v", f"{self.tmp / 'minica.pem'}:/minica.pem:ro",
                      "curlimages/curl:8.17.0", "-sf", "--retry", "10", "--retry-all-errors", "--cacert", "/minica.pem",
                      "https://pebble:15000/roots/0").stdout
        (self.tmp / "pebble-root.pem").write_text(root)
        global TLS
        TLS = ssl.create_default_context(cafile=str(self.tmp / "pebble-root.pem"))
        tls._context = TLS  # (the apps check the doors' certificates against Pebble's root)
        for _ in range(60):
            if docker("exec", self.name("a"), "bash", "-c", f"exec 3<>/dev/tcp/{SUBNET}.9/9000", check_=False).returncode == 0:
                break
            time.sleep(1)
        for bucket in ("bucket", "backups", "bucket-copy"):
            docker("run", "--rm", "--network", NET, "--label", LABEL, "curlimages/curl:8.17.0", "-s", "-X", "PUT", "--aws-sigv4",
                   "aws:amz:us-east-1:s3", "-u", f"{S3_KEY}:{S3_SECRET}", f"http://{SUBNET}.9:9000/{bucket}")
        self.settings.parent.mkdir()
        (self.settings.parent / "secrets").mkdir(mode=0o700)
        (self.settings.parent / "secrets" / "s3-secret").write_text(S3_SECRET + "\n")
        (self.settings.parent / "secrets" / "backup-keys").write_text(
            f"AWS_ACCESS_KEY_ID={S3_KEY}\nAWS_SECRET_ACCESS_KEY={S3_SECRET}\nAWS_DEFAULT_REGION=us-east-1\n")

    def ready(self, m: str) -> None:
        """The machine (started, or started again) answers SSH, with the lab's key."""
        pub = self.key.with_suffix(".pub").read_text().strip()
        for _ in range(60):
            if docker("exec", self.name(m), "systemctl", "is-active", "ssh", check_=False).stdout.strip() == "active":
                break
            time.sleep(1)
        docker("exec", self.name(m), "sh", "-c", f"echo '{pub}' > /root/.ssh/authorized_keys && chmod 600 /root/.ssh/authorized_keys")

    def point(self, m: str) -> None:
        """The name points at machine m (Pebble's DNS server says so)."""
        docker("run", "--rm", "--network", NET, "--label", LABEL, "curlimages/curl:8.17.0", "-sf", "-X", "POST", "-d",
               f'{{"ip": "{SUBNET}.{NUMBER[m]}"}}', f"http://{SUBNET}.8:8055/set-default-ipv4")

    def write_settings(self, machines: dict[str, list[str]], move_in: str = "") -> None:
        outside = move_in and move_in not in machines
        blocks = "".join(f'\n[machines.{m}]\naddress = "{SUBNET}.{NUMBER[m]}"\nssh = "127.0.0.1:{SSH_PORT + NUMBER[m]}"\n'
                         f'runs = [{", ".join(chr(34) + x + chr(34) for x in runs)}]\n' for m, runs in machines.items())
        self.settings.write_text(f"""name = "{NAME}"
{f'move_in = "{move_in}"' if move_in and not outside else ""}

[ssh]
user = "root"
key = "{self.key}"
options = ["-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR"]

[network]
firewall = "strict"
{blocks}
[bucket]
url = "s3://bucket"
endpoint = "http://{SUBNET}.9:9000"
region = "us-east-1"
key_id = "{S3_KEY}"
secret_file = "secrets/s3-secret"

[relay]
min_free = "1M"
default_allowance = "unlimited"   # (the apps here have no creation code)

[tls]
certbot = true
server = "{ACME}"

[backup]
repository = "s3:http://{SUBNET}.9:9000/backups"
keys_file = "secrets/backup-keys"
also = ["/var/lib/lab-records"]

[backup.bucket_copy]
url = "s3://bucket-copy"
endpoint = "http://{SUBNET}.9:9000"
region = "us-east-1"
key_id = "{S3_KEY}"
secret_file = "secrets/s3-secret"
""" + (f'\n[move_in]\nssh = "127.0.0.1:{SSH_PORT + NUMBER[move_in]}"\n' if outside else ""))

    def stop(self) -> None:
        names = docker("ps", "-a", "--filter", f"label={LABEL}", "--format", "{{.Names}}", check_=False).stdout.split()
        if names:
            docker("rm", "-f", "-v", *names, check_=False, timeout=180)
        docker("network", "rm", NET, check_=False)

    def tool(self, command: str, *args: str, timeout: float = 3600) -> tuple[int, str, float]:
        t0 = time.monotonic()
        p = subprocess.run([sys.executable, str(ROOT / "deploy" / "cluster.py"), command, str(self.settings), *args],
                           capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout + p.stderr, time.monotonic() - t0

    def prometheus(self, query: str, on: str = "b") -> list:
        """What Prometheus (on b, the cluster's monitoring machine) answers to a query: its result's series."""
        out = self.on(on, f"curl -s --max-time 5 http://127.0.0.1:9090/api/v1/query --data-urlencode query={shlex.quote(query)}")
        try:
            return json.loads(out.stdout)["data"]["result"]
        except (ValueError, KeyError):
            return []

    def on(self, m: str, script: str) -> subprocess.CompletedProcess:
        return subprocess.run([*self.ssh, "-p", str(SSH_PORT + NUMBER[m]), "root@127.0.0.1", "bash -s"], input=script,
                              capture_output=True, text=True, timeout=600)

    https = False  # (once old has its certificate: from then on, every door has one)

    def url(self, m: str) -> str:
        return f"https://{NAME}:{HTTPS_PORT + NUMBER[m]}" if self.https else f"http://{NAME}:{HTTP_PORT + NUMBER[m]}"

    def served(self, m: str) -> str:
        """The fingerprint of the certificate machine m's door serves for the name ("" if it serves none)."""
        try:
            with socket.create_connection((NAME, HTTPS_PORT + NUMBER[m]), timeout=10) as sock:
                with TLS.wrap_socket(sock, server_hostname=NAME) as t:
                    return hashlib.sha256(t.getpeercert(binary_form=True)).hexdigest()
        except OSError:
            return ""


def show(out: str, lines: int = 40) -> None:
    for line in out.strip().splitlines()[-lines:]:
        print(f"    | {line}", flush=True)


async def apps_agree(lab: Lab, keys: Keys, doors: list[str], tag: str) -> bool:
    """An app through each door; each makes a change; every one sees every change."""
    apps = [App(lab.tmp / f"{tag}-{d}", keys, lab.url(d)) for d in doors]
    try:
        for a in apps:
            await a.start()
        for d, a in zip(doors, apps):
            await a.edit(f"{tag} through {d}")
        want = {f"{tag} through {d}" for d in doors}
        return await until(lambda: all(want <= set(text(a.r).splitlines()) for a in apps), 30)
    except (TimeoutError, AssertionError):
        return False
    finally:
        for a in apps:
            await a.stop()


def put_file(url: str, keys: Keys, data: bytes) -> str:
    bid = os.urandom(16).hex()
    req = urllib.request.Request(f"{url}/blob/{keys.project}/{bid}", data=data, method="PUT",
                                 headers={"X-Sig": b64e(keys.sign(f"blob:{bid}:".encode() + data))})
    urllib.request.urlopen(req, timeout=30, context=TLS).read()
    return bid


def get_file(url: str, keys: Keys, bid: str) -> bytes | None:
    try:
        return urllib.request.urlopen(f"{url}/blob/{keys.project}/{bid}", timeout=30, context=TLS).read()
    except OSError:
        return None


def code_valid(url: str, code: str) -> bool:
    req = urllib.request.Request(f"{url}/api/code", data=f'{{"code": "{code}"}}'.encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        return b'"ok": true' in urllib.request.urlopen(req, timeout=10, context=TLS).read()
    except OSError:
        return False


def install_old(lab: Lab) -> bool:
    """install.sh on a new machine, as for one server, then a codes file of the older kind."""
    env = {**os.environ, "SKIP_CERT": "1", "SSH_OPTS": " ".join([*lab.ssh[1:], "-p", str(SSH_PORT + NUMBER["old"])])}
    t0 = time.monotonic()
    p = subprocess.run([str(ROOT / "deploy" / "install.sh"), "root@127.0.0.1", NAME], env=env, capture_output=True,
                       text=True, timeout=3600)
    ok = p.returncode == 0 and "owner's creation code" in p.stdout
    check(f"install.sh sets up one server on a new Debian 13 machine ({(time.monotonic() - t0) / 60:.1f} min), printing the "
          "owner's code", ok, (p.stdout + p.stderr)[-2500:])
    if not ok:
        return False
    out = lab.on("old", f"""set -e
echo '{OLD_CODE.replace("-", "")} 1G kept in a file' > /etc/texloom/old-codes.txt
chown root:texloom /etc/texloom/old-codes.txt && chmod 640 /etc/texloom/old-codes.txt
sed -i 's#^default_allowance = .*#default_allowance = "unlimited"#' /etc/texloom/texloom.toml
echo 'codes_file = ["/etc/texloom/old-codes.txt"]' >> /etc/texloom/texloom.toml
systemctl restart texloom
for i in $(seq 30); do curl -sf http://127.0.0.1:8787/api/health >/dev/null && exit 0; sleep 1; done; exit 1
""")
    check("and runs with a codes file of the older kind", out.returncode == 0 and code_valid(lab.url("old"), OLD_CODE), out.stderr)
    return out.returncode == 0


def certificate_on_old(lab: Lab, plugin: bool) -> bool:
    """old's certificate, from Pebble: as servers got one before deploy/door/ (`plugin`: certbot's nginx plugin, which
    rewrote the site), or as install.sh gets one now (run again, as an update: certbot's webroot, the doors' way)."""
    if plugin:
        out = lab.on("old", f"certbot --nginx -d {NAME} --non-interactive --redirect --quiet --agree-tos "
                            f"--register-unsafely-without-email --server {ACME}")
        what = "it gets its certificate as servers did before (certbot's nginx plugin; Let's Encrypt being Pebble here)"
    else:
        env = {**os.environ, "CERT_SERVER": ACME, "SKIP_BUILD": "1",
               "SSH_OPTS": " ".join([*lab.ssh[1:], "-p", str(SSH_PORT + NUMBER["old"])])}
        out = subprocess.run([str(ROOT / "deploy" / "install.sh"), "root@127.0.0.1", NAME], env=env, capture_output=True,
                             text=True, timeout=3600)
        what = "install.sh, run again, gets it its certificate (the doors' way; Let's Encrypt being Pebble here)"
    lab.https = True
    ok = out.returncode == 0 and bool(lab.served("old")) and code_valid(lab.url("old"), OLD_CODE)
    check(what, ok, (out.stdout + out.stderr)[-2000:])
    return ok


RESTIC = "set -a; . /etc/texloom/backup.env; set +a; "


async def backups(lab: Lab, relays: list[str], keys: Keys, bid: str) -> None:
    """Every relay begins the hour's backup at once (as their timers do); one makes it."""
    for m in relays:  # (another service's records, kept by `also`; and no hourly backup of the timer's meanwhile)
        lab.on(m, f"systemctl stop texloom-backup.timer; install -d /var/lib/lab-records && echo {m} > /var/lib/lab-records/records.txt")
    for m in relays:  # (the hour's backup not yet claimed, even if the timer made one just now: on the primary)
        lab.on(m, PSQL_ON + "'UPDATE backups SET at = 0' >/dev/null 2>&1 || true")
    before = len(json.loads(lab.on(relays[0], RESTIC + "restic snapshots --json 2>/dev/null").stdout or "[]"))
    started = await asyncio.gather(*(asyncio.to_thread(lab.on, m, "systemctl start texloom-backup; "
                                                       "journalctl -u texloom-backup -n 5 --no-pager") for m in relays))
    snaps = lab.on(relays[0], RESTIC + "restic snapshots --json").stdout
    made = json.loads(snaps or "[]")[before:]
    check(f"every relay begins a backup at once: one makes it ({len(made)} snapshot)", len(made) == 1,
          [s.stdout[-300:] + s.stderr[-300:] for s in started])
    copied = lab.on(relays[1], "rclone --config /etc/texloom/rclone.conf lsf -R copy:bucket-copy").stdout
    check("the stored files are copied to the second bucket", bid in copied, copied[-300:])
    also = lab.on(relays[0], RESTIC + "restic ls latest /var/lib/lab-records").stdout
    check("with what `also` names", "records.txt" in also, also[-300:])
    count = lab.on(relays[-1], RESTIC + "rm -rf /tmp/r && restic restore latest --target /tmp/r --include "
                   "/var/lib/texloom-backup/texloom.db >/dev/null && python3 -c \"import sqlite3; print(sqlite3.connect("
                   f"'/tmp/r/var/lib/texloom-backup/texloom.db').execute('SELECT COUNT(*) FROM log WHERE project = ?', "
                   f"('{keys.project}',)).fetchone()[0])\"")
    check("and restores, on another machine: the database's copy holds the project", count.stdout.strip() not in ("", "0"),
          count.stdout + count.stderr[-400:])


def own_certificates(lab: Lab, doors: list[str], not_like: str) -> bool:
    """Each door serves a certificate of its own for the name (none the same as another's, or as `not_like`)."""
    seen = {d: lab.served(d) for d in doors}
    return all(seen.values()) and len(set(seen.values())) == len(doors) and not_like not in seen.values()


async def rehearse(lab: Lab, outside: bool) -> None:
    print("one server, set up by install.sh:")
    if not install_old(lab):
        return
    keys = Keys.generate()
    seen = await apps_agree(lab, keys, ["old"], "before")
    data = os.urandom(300_000)
    bid = put_file(lab.url("old"), keys, data)
    check("it keeps a project and a stored file", seen and get_file(lab.url("old"), keys, bid) == data)
    if not certificate_on_old(lab, plugin=not outside):
        return
    olds = lab.served("old")

    doors = ["a", "b", "c"] if outside else ["a", "b", "c", "old"]
    machines = {"a": EVERYTHING, "b": [*EVERYTHING, "monitoring"], "c": THIRD, **({} if outside else {"old": ["relay", "door"]})}
    print(f"a cluster, with that server moved in {'from outside' if outside else 'as one of its machines'}:")
    lab.write_settings(machines, move_in="old")
    code, out, _ = lab.tool("plan")
    check("`plan` says what it would install, and that old's server would move in", code == 0 and "install" in out
          and "move its server in" in out and "get a certificate" in out, out[-1500:])
    code, out, secs = lab.tool("apply")
    check(f"`apply` sets up the cluster from nothing and moves old's server in ({secs / 60:.1f} min); every part is well",
          code == 0, "")
    show(out, 70)
    if code != 0:
        return
    check("old's project reaches every door (over HTTPS)", await apps_agree(lab, keys, doors, "moved"))
    check("its stored file too (copied into the bucket)", all(get_file(lab.url(d), keys, bid) == data for d in doors))
    check("and its codes file's code is valid through every door (in the database now)",
          all(code_valid(lab.url(d), OLD_CODE) for d in doors))
    if outside:
        check("with the name still pointing at old (which passes no checks on), the doors use old's certificate",
              all(lab.served(d) == olds for d in doors), str({d: lab.served(d)[:12] for d in doors}))
        st = lab.on("old", "systemctl is-active texloom; systemctl is-enabled texloom; ls /var/lib/texloom/texloom.db").stdout
        check("old's server is stopped and won't start again by itself; its data is left", st.split()[:2] == ["inactive", "disabled"]
              and "texloom.db" in st, st)
        lab.point("a")
        print("the name pointed at door a:")
    else:
        check("each door has its own certificate, though the name points only at old: each check is passed to the door "
              "that asked", own_certificates(lab, doors, ""), "")
        renewal = lab.on("old", f"grep '^authenticator' /etc/letsencrypt/renewal/{NAME}.conf").stdout
        site = lab.on("old", f"grep -c 'managed by Certbot' /etc/nginx/sites-available/{NAME} || true").stdout.strip()
        renewed = lab.on("old", f"certbot renew --cert-name {NAME} --force-renewal --no-random-sleep-on-renew --quiet "
                                "&& echo renewed")
        check("old's site, which certbot's nginx plugin had rewritten, is the doors' way now (its lines out, its own "
              "kept), and its certificate renews through the doors", site == "0" and "renewed" in renewed.stdout,
              (site, renewed.stdout + renewed.stderr[-500:]))
        check("old's certificate (certbot's nginx plugin's) is renewed through the doors from now on",
              "webroot" in renewal, renewal)
        print("again:")
    redirect = lab.on("b", f"curl -s -o /dev/null -w '%{{http_code}}' -H 'Host: {NAME}' http://127.0.0.1/").stdout
    check("plain HTTP is sent to HTTPS", redirect == "301", redirect)
    wasm = lab.on("b", f"""f=/var/www/texloom/tex-assets/busytex/busytex.wasm
size=$(curl -sk --resolve {NAME}:443:127.0.0.1 -H 'Accept-Encoding: gzip' -o /tmp/w.gz -w '%{{size_download}}' https://{NAME}/core/busytex/busytex.wasm)
[ "$(gunzip -c /tmp/w.gz | sha256sum)" = "$(sha256sum < $f)" ] && echo "same $size $(stat -c %s $f)" || echo "differs $size" """).stdout.split()
    check(f"the TeX engine is sent compressed ({int(wasm[1]) // 10**6 if len(wasm) > 1 else '?'} MB rather than "
          f"{int(wasm[2]) // 10**6 if len(wasm) > 2 else '?'}), the same once unpacked",
          len(wasm) == 3 and wasm[0] == "same" and int(wasm[1]) < int(wasm[2]) // 2, wasm)
    want = 2 * len(doors) + 3 * 2 + 3  # node and relay on each machine (all doors); Patroni, PostgreSQL, Valkey on a and b; etcd on 3
    up = []
    for _ in range(40):  # (Prometheus was just restarted: each target shows once it has been scraped)
        up = lab.prometheus("up")
        if len(up) >= want and all(x["value"][1] == "1" for x in up):
            break
        time.sleep(3)
    jobs = {x["metric"]["job"] for x in up}
    check(f"Prometheus finds every part's numbers ({len(up)} targets: {', '.join(sorted(jobs))}), all up",
          up and all(x["value"][1] == "1" for x in up) and jobs >= {"node", "relay", "patroni", "postgresql", "etcd", "valkey"},
          [(x["metric"].get("machine"), x["metric"]["job"], x["value"][1]) for x in up])
    check("with TeXLoom's own: every relay's connections, and the door's certificate's expiry",
          len(lab.prometheus("texloom_connections")) == len(doors)
          and len(lab.prometheus("texloom_certificate_expiry_seconds")) == len(doors)
          and len(lab.prometheus('node_systemd_unit_state{name="texloom.service",state="active"} == 1')) == len(doors))
    password = (lab.settings.parent / "secrets" / "grafana-admin").read_text().strip()
    found = lab.on("b", f"curl -s -u admin:{shlex.quote(password)} 'http://127.0.0.1:3000/api/search?query=TeXLoom'").stdout
    rules = lab.on("b", "curl -s http://127.0.0.1:9090/api/v1/rules").stdout
    check("Grafana has the dashboard, and Prometheus the alert rules", '"uid":"texloom"' in found and "MachineDown" in rules,
          found[:300] + rules[:300])
    await backups(lab, doors, keys, bid)
    locked = lab.on("c", """a=10.77.0.1  # (a's private address: the first machine's)
echo "patroni=$(curl -s -o /dev/null -w '%{http_code}' -X POST http://$a:8008/restart)"
etcdctl --endpoints=http://$a:2379 get /service --prefix --keys-only 2>&1 | grep -q 'user name is empty' && echo "etcd=refused"
valkey-cli -h $a -p 26379 sentinel set texloom quorum 1 2>&1 | grep -q NOAUTH && echo "sentinel=refused"
""").stdout
    modes = lab.on("a", "stat -c %a /etc/valkey; runuser -u nobody -- cat /etc/valkey/texloom-valkey.conf >/dev/null 2>&1 "
                        "&& echo readable || echo refused").stdout.split()
    check("from another machine of the cluster, Patroni's API refuses a change, and etcd and the Sentinels an answer, without "
          "their passwords; Valkey's settings stay its own",
          "patroni=401" in locked and "etcd=refused" in locked and "sentinel=refused" in locked and modes == ["2770", "refused"],
          (locked, modes))

    code, out, secs = lab.tool("apply")
    check(f"`apply` again ({secs / 60:.1f} min) changes nothing that matters, and every part is well", code == 0, out[-1500:])
    if outside:
        check("and each door now has its own certificate (each check reaching a passes it to the door that asked)",
              own_certificates(lab, doors, olds), out[-1500:])
    code, out, _ = lab.tool("plan")
    check("`plan` then has nothing to change but the relays' code", code == 0 and "change /" not in out and "write /" not in out
          and "start " not in out and "move its server in" not in out and "certificate" not in out, out[-1500:])

    print("machine a lost:")
    survivors = [d for d in doors if d != "a"]
    await lose_a(lab, keys, survivors)
    code, out, _ = lab.tool("status")
    check("`status` says what is missing", code != 0 and "can't reach it" in out, out[-1500:])
    for _ in range(30):  # (Prometheus notices at its next scrape and rule evaluation: within 30 s or so)
        alerts = lab.prometheus('ALERTS{alertname="MachineDown"}')
        if any(x["metric"].get("machine") == "a" for x in alerts):
            break
        time.sleep(3)
    check("and Prometheus's alert for it has started (it fires, and is emailed, after two minutes)",
          any(x["metric"].get("machine") == "a" for x in alerts), alerts)

    print("machine a back:")
    docker("start", lab.name("a"))
    lab.ready("a")
    code, out, secs = lab.tool("apply")
    check(f"`apply` takes it in again ({secs / 60:.1f} min), and every part is well", code == 0, out[-2000:])
    check("and apps through every door agree", await apps_agree(lab, keys, doors, "back"))

    print("machine c replaced by d:")
    docker("kill", lab.name("c"))
    machines = {("d" if m == "c" else m): runs for m, runs in machines.items()}
    doors = [("d" if m == "c" else m) for m in doors]
    lab.write_settings(machines, move_in="old")
    code, out, secs = lab.tool("apply")
    check(f"`apply` takes c out of etcd and the Sentinels and adds d ({secs / 60:.1f} min); every part is well",
          code == 0 and "taking out c" in out and "adding d" in out, out[-2500:])
    show(out, 30)
    check("d has its own certificate, though the name doesn't point at it", own_certificates(lab, doors, ""))
    check("apps through every door agree", await apps_agree(lab, keys, doors, "replaced"))
    docker("start", lab.name("c"))
    lab.ready("c")
    code, out, _ = lab.tool("retire", f"127.0.0.1:{SSH_PORT + NUMBER['c']}")
    still = lab.on("c", "systemctl is-active etcd texloom texloom-sentinel wg-quick@texloom || true").stdout.split()
    check("c, started again, is retired: nothing of the cluster's runs on it", code == 0 and "active" not in still, out + str(still))
    code, out, _ = lab.tool("status")
    check("and the cluster, without it, is well", code == 0, out[-1500:])
    await moving_parts(lab, keys, doors, machines)
    await rotating(lab, keys, doors)


def machine_status(out: str, m: str) -> str:
    """Machine m's lines in `status`'s output."""
    lines, mine = [], False
    for line in out.splitlines():
        if not line.startswith(" "):
            mine = line.startswith(f"{m} (")
        elif mine:
            lines.append(line)
    return "\n".join(lines)


def hold_primaries(lab: Lab, m: str) -> list[str]:
    """Machine m made to hold both primaries, PostgreSQL's and Valkey's, as an operator would move them there; which it
    holds in the end."""
    of_m = ""
    for _ in range(40):
        _, before, _ = lab.tool("status")
        of_m = machine_status(before, m)
        if "postgresql up primary" in of_m and "role:master" in of_m:
            break
        if "postgresql up primary" not in of_m:
            lab.on(m, f"patronictl -c /etc/patroni/config.yml switchover --candidate {m} --force >/dev/null 2>&1 || true")
        if "role:master" not in of_m:
            admin = (lab.settings.parent / "secrets" / "valkey-admin").read_text().strip()
            lab.on(m, f"REDISCLI_AUTH={shlex.quote(admin)} valkey-cli --no-auth-warning -h 127.0.0.1 -p 26379 "
                      "sentinel failover texloom >/dev/null 2>&1 || true")
        time.sleep(5)
    return [what for what, mark in (("PostgreSQL's primary", "postgresql up primary"), ("Valkey's primary", "role:master"))
            if mark in of_m]


async def moving_parts(lab: Lab, keys: Keys, doors: list[str], machines: dict[str, list[str]]) -> None:
    """PostgreSQL and Valkey taken off a, which holds both primaries and stays (a relay, a door, etcd, a Sentinel), and
    given to d instead, while apps edit through two doors."""
    print("PostgreSQL and Valkey moved off a (holding both primaries) onto d:")
    held = hold_primaries(lab, "a")
    check(f"a holds {' and '.join(held) or 'neither primary'}", len(held) == 2, held)
    machines.update({"a": THIRD, "d": EVERYTHING})
    lab.write_settings(machines, move_in="old")
    code, out, _ = lab.tool("plan")
    check("`plan` says a stops PostgreSQL and Valkey once their primaries have moved, and d starts them",
          code == 0 and "stop postgresql here" in out and "stop valkey here" in out and "start PostgreSQL" in out, out[-1500:])
    editing = [App(lab.tmp / f"moving-{d}", keys, lab.url(d)) for d in ("b", "d")]
    for a in editing:
        await a.start()
    n = 0
    task = asyncio.create_task(asyncio.to_thread(lab.tool, "apply"))
    while not task.done():
        for a in editing:
            with contextlib.suppress(AssertionError):
                await a.edit(f"while moving {n}")
        n += 1
        await asyncio.sleep(1)
    code, out, secs = task.result()
    for a in editing:
        await a.stop()
    check(f"`apply` ({secs / 60:.1f} min) moves both primaries off a first, then stops PostgreSQL and Valkey there; every "
          "part is well", code == 0 and "its primary moves from a" in out and "Valkey: its primary moved" in out
          and "a: stopped postgresql" in out and "a: stopped valkey" in out, out[-2500:])
    show(out, 30)
    left = lab.on("a", "systemctl is-active texloom-patroni texloom-valkey texloom etcd texloom-sentinel; "
                       "ls -d /var/lib/postgresql/texloom.taken-off-* /etc/valkey/texloom-valkey.conf.taken-off-* | wc -l").stdout.split()
    check("on a: PostgreSQL and Valkey stopped, their data and settings kept aside; its relay, etcd and Sentinel running",
          left == ["inactive", "inactive", "active", "active", "active", "2"], left)
    names, members = [], ""
    for _ in range(30):  # (a stopped member is forgotten once its key in etcd expires: Patroni's ttl, 20 s)
        members = lab.on("b", "curl -s --max-time 3 http://$(grep -m1 -o 'connect_address: .*' /etc/patroni/config.yml "
                              "| cut -d' ' -f2)/cluster").stdout
        try:
            names = sorted(x["name"] for x in json.loads(members)["members"])
        except (ValueError, KeyError):
            names = []
        if names == ["b", "d"]:
            break
        time.sleep(2)
    check("Patroni's members are b and d alone (a can't be promoted)", names == ["b", "d"], members[:400])
    check("apps that edited meanwhile, through two doors, and a newcomer, all agree", await apps_agree(lab, keys, doors, "moved-parts"))
    code, out, _ = lab.tool("plan")
    check("`plan` then has nothing left to stop", code == 0 and "stop " not in out, out[-1500:])


async def lose_a(lab: Lab, keys: Keys, survivors: list[str]) -> None:
    """Machine a killed while two apps edit through other doors; timed from the kill: how soon a change reaches the other
    app live, how soon it is stored again, and how soon a new app can join."""
    held = hold_primaries(lab, "a")  # (the worst case, the same every run)
    writer, reader = (App(lab.tmp / f"lose-{d}", keys, lab.url(d)) for d in survivors[:2])
    await writer.start()
    await reader.start()
    docker("kill", lab.name("a"))
    t0 = time.monotonic()
    live = stored = joined = None
    n = 0
    try:
        while time.monotonic() - t0 < 180 and (live is None or stored is None):
            add_line(writer.r, f"probe {n}")
            n += 1
            await asyncio.sleep(1)
            now = time.monotonic() - t0
            if live is None and any(line.startswith("probe ") for line in text(reader.r).splitlines()):
                live = now
            if stored is None and not writer.r.outbox:
                stored = now
        while joined is None and time.monotonic() - t0 < 240:
            if await apps_agree(lab, keys, survivors[:2], f"after a {time.monotonic() - t0:.0f}"):
                joined = time.monotonic() - t0
    finally:
        await writer.stop()
        await reader.stop()
    say(f"a held {' and '.join(held) or 'neither primary'}; from its loss: a change reached another app live after "
        f"{live or 0:.0f} s, was stored again after {stored or 0:.0f} s; a new app joined after {joined or 0:.0f} s")
    check(f"apps through the other doors carry on: live after {live or 0:.0f} s, stored after {stored or 0:.0f} s, a newcomer "
          f"after {joined or 0:.0f} s" + (f" ({' and '.join(held)} lost with a)" if held else ""),
          live is not None and stored is not None and joined is not None)


async def rotating(lab: Lab, keys: Keys, doors: list[str]) -> None:
    print("every secret changed (rotate):")
    folder = lab.settings.parent / "secrets"
    was = {f.name: f.read_text().strip() for f in folder.iterdir() if f.is_file()}
    editing = [App(lab.tmp / f"rotating-{d}", keys, lab.url(d)) for d in doors[:2]]
    for a in editing:
        await a.start()
    n = 0
    code, out, secs = 0, "", 0.0
    task = asyncio.create_task(asyncio.to_thread(lab.tool, "rotate"))
    while not task.done():  # (an app on each of two doors keeps editing throughout)
        for a in editing:
            with contextlib.suppress(AssertionError):
                await a.edit(f"while rotating {n}")
        n += 1
        await asyncio.sleep(1)
    code, out, secs = task.result()
    for a in editing:
        await a.stop()
    now = {f.name: f.read_text().strip() for f in folder.iterdir() if f.is_file()}
    changed = [k for k in was if not k.endswith(".old") and k not in ("s3-secret", "backup-keys") and was[k] != now.get(k)]
    check(f"`rotate` changes every secret the tool made ({len(changed)}), and every part is well after ({secs / 60:.1f} min)",
          code == 0 and len(changed) >= 12 and not any(k.endswith(".old") for k in now), out[-2500:])
    show(out, 25)
    check("apps that kept editing meanwhile, through two doors, and a newcomer, all agree", await apps_agree(lab, keys, doors, "rotated"))
    pg = "PGCONNECT_TIMEOUT=5 psql -h {h} -U texloom -d texloom -tAc 'SELECT 1' 2>&1"
    a_wg = "$(ip -4 -o addr show texloom | awk '{print $4}' | cut -d/ -f1)"
    old_pg = lab.on("b", f"PGPASSWORD={shlex.quote(was['pg-texloom'])} " + pg.format(h=a_wg)).stdout  # (b: a has no database by now)
    new_pg = lab.on("b", f"PGPASSWORD={shlex.quote(now['pg-texloom'])} " + pg.format(h=a_wg)).stdout
    old_bus = lab.on("b", f"REDISCLI_AUTH={shlex.quote(was['valkey-relay'])} valkey-cli --no-auth-warning --user relay -h 127.0.0.1 ping; "
                          f"REDISCLI_AUTH={shlex.quote(was['valkey-admin'])} valkey-cli --no-auth-warning -p 26379 -h 127.0.0.1 ping; "
                          f"REDISCLI_AUTH={shlex.quote(was['valkey-relay'])} valkey-cli --no-auth-warning --user relay -p 26379 "
                          "-h 127.0.0.1 ping").stdout
    check("the old passwords work nowhere: PostgreSQL's, Valkey's, the Sentinels'", "1" not in old_pg.split()
          and new_pg.strip() == "1" and "PONG" not in old_bus, (old_pg, new_pg, old_bus))
    code, out, _ = lab.tool("status")
    check("the standby still copies the primary", "lag streaming" in out, out[-1200:])
    up = []
    for _ in range(20):  # (what it scrapes now: `up` would still show, for minutes, parts no longer scraped)
        try:
            targets = json.loads(lab.on("b", "curl -s --max-time 5 http://127.0.0.1:9090/api/v1/targets").stdout)
            up = [{"metric": x["labels"], "value": [0, "1" if x["health"] == "up" else "0"]}
                  for x in targets["data"]["activeTargets"]]
        except (ValueError, KeyError):
            up = []
        if up and all(x["value"][1] == "1" for x in up):
            break
        time.sleep(3)
    grafana = lab.on("b", f"curl -s -o /dev/null -w '%{{http_code}}' -u admin:{shlex.quote(now['grafana-admin'])} "
                          "http://127.0.0.1:3000/api/search").stdout
    check("monitoring carries on: every target up, Grafana's new password", up and all(x["value"][1] == "1" for x in up)
          and grafana == "200", (grafana, [(x["metric"].get("machine"), x["metric"]["job"], x["value"][1]) for x in up]))
    lab.on(doors[0], "set -a; . /etc/texloom/backup.env; set +a; restic snapshots --json > /tmp/before.json")
    made = lab.on(doors[0], "EVERY_MINUTES=0 /usr/local/sbin/texloom-backup >/dev/null; set -a; . /etc/texloom/backup.env; set +a; "
                            "python3 -c \"import json; print(len(json.load(open('/tmp/before.json'))))\"; restic snapshots --json "
                            "| python3 -c 'import json,sys; print(len(json.load(sys.stdin)))'").stdout.split()
    old_restic = lab.on(doors[0], f"set -a; . /etc/texloom/backup.env; set +a; printf '%s\\n' {shlex.quote(was['restic-password'])} "
                                  "> /tmp/old; RESTIC_PASSWORD_FILE=/tmp/old restic cat config >/dev/null 2>&1 && echo opens || echo refused").stdout
    check("backups carry on with the new password, and the old one no longer opens them",
          len(made) == 2 and made[0] != made[1] and "refused" in old_restic, (made, old_restic))


SERVER_CLI = "runuser -u texloom -- /var/www/texloom/.venv/bin/texloom-server --config /etc/texloom/texloom.toml"
PSQL_ON = "cd /tmp && runuser -u postgres -- psql -h /var/run/postgresql -d texloom -qtAX -c "


def keys_in(buckets: set[int], inside: bool) -> Keys:
    from server.store import bucket
    while True:
        k = Keys.generate()
        if (bucket(k.project) in buckets) == inside:
            return k


async def rehearse_groups(lab: Lab) -> None:
    """--groups: a cluster whose projects are in two database groups (issue 58)."""
    print("a cluster with two database groups (main on a and b, g1 on d and old):")
    lab.point("a")
    doors = ["a", "b", "c"]
    lab.write_settings({"a": EVERYTHING, "b": EVERYTHING, "c": THIRD, "d": ["postgresql:g1"], "old": ["postgresql:g1"]})
    code, out, _ = lab.tool("plan")
    check("`plan` with a second database group", code == 0 and "start PostgreSQL" in out, out[-1500:])
    code, out, secs = lab.tool("apply")
    check(f"`apply` sets it up from nothing ({secs / 60:.1f} min)", code == 0 and "primary of group g1" in out, "")
    show(out, 40)
    if code != 0:
        return
    lab.https = True
    conf = lab.on("a", "grep -c '^database_group = .*g1=postgresql://' /etc/texloom/texloom.toml").stdout.strip()
    check("every relay's settings name group g1, with its two machines", conf == "1", conf)
    code, out, _ = lab.tool("status")
    check("`status`: every part is well, g1's PostgreSQL shown as its group's", code == 0 and out.count("(group g1)") == 2, out[-2000:])
    first = Keys.generate()
    check("apps through every door agree (every bucket in main still)", await apps_agree(lab, first, doors, "one-group"))

    print("buckets spread onto g1, while a project is in use:")
    editing = asyncio.create_task(apps_agree(lab, first, ["a", "c"], "during-spread"))
    t0 = time.monotonic()
    r = lab.on("a", f"{SERVER_CLI} --spread-buckets 2>&1 | tail -4")
    agreed = await editing
    check(f"--spread-buckets moves half the buckets to g1 ({time.monotonic() - t0:.0f} s)", r.returncode == 0
          and "2048 bucket(s) moved" in r.stdout and "g1" in r.stdout, r.stdout[-600:] + r.stderr[-600:])
    check("apps editing meanwhile agree", agreed)
    moved = {int(x) for x in lab.on("a", PSQL_ON + "\"SELECT bucket FROM buckets WHERE grp='g1'\"").stdout.split()}
    check("the map says g1 holds 2048 buckets", len(moved) == 2048, len(moved))
    k_main, k_g1 = keys_in(moved, False), keys_in(moved, True)
    check("a project in main: apps through every door agree", await apps_agree(lab, k_main, doors, "main"))
    check("a project in g1: the same", await apps_agree(lab, k_g1, doors, "g1"))
    rows = [lab.on(m, PSQL_ON + f"\"SELECT COUNT(*) FROM log WHERE project='{k_g1.project}'\" 2>/dev/null || true").stdout.strip()
            for m in ("d", "old")]
    check("its changes are in g1's database", any(x not in ("", "0") for x in rows), rows)

    print("g1's primary lost:")
    def role(m: str) -> str:
        out = lab.on(m, "curl -s --max-time 3 http://$(grep -m1 -o 'connect_address: .*' /etc/patroni/config.yml "
                        "| cut -d' ' -f2)/patroni").stdout  # (its REST API listens on the WireGuard address)
        try:
            return json.loads(out).get("role", "")
        except ValueError:
            return ""
    roles = {m: role(m) for m in ("d", "old")}
    primary = next((m for m, x in roles.items() if x in ("primary", "master")), "")
    check("g1 has a primary and a standby", primary and sorted(roles.values()) in (["primary", "replica"], ["master", "replica"]),
          roles)
    other = "old" if primary == "d" else "d"
    docker("kill", lab.name(primary or "d"))
    t0 = time.monotonic()
    while time.monotonic() - t0 < 120 and role(other) not in ("primary", "master"):
        time.sleep(2)
    promoted = time.monotonic() - t0
    check(f"{other}, g1's standby, is promoted ({promoted:.0f} s)", role(other) in ("primary", "master"))
    ok = False
    while time.monotonic() - t0 < 180 and not ok:
        ok = await apps_agree(lab, k_g1, doors, "after-failover")
    rows = int(lab.on(other, PSQL_ON + f"\"SELECT COUNT(*) FROM log WHERE project='{k_g1.project}'\"").stdout.strip() or 0)
    check(f"apps of a project in g1 carry on, and their changes are stored on the new primary ({rows} changes there)",
          ok and rows >= 6, (ok, rows))
    check("and those in main weren't held up", await apps_agree(lab, k_main, doors, "main-meanwhile"))
    primary = primary or "d"
    docker("start", lab.name(primary))
    lab.ready(primary)
    code, out, _ = lab.tool("apply")
    check(f"{primary} back, `apply` takes it in again as g1's standby", code == 0, out[-1500:])

    print("backups:")
    r = lab.on("a", "systemctl start texloom-backup; " + RESTIC + "restic ls latest /var/lib/texloom-backup")
    check("a backup holds both groups' databases", "texloom.db" in r.stdout and "texloom-g1.db" in r.stdout,
          r.stdout[-600:] + r.stderr[-600:])


def install_one(lab: Lab, **env: str) -> subprocess.CompletedProcess:
    """install.sh on old, as for one server, with these settings in its environment."""
    env = {**os.environ, "SKIP_CERT": "1", "SSH_OPTS": " ".join([*lab.ssh[1:], "-p", str(SSH_PORT + NUMBER["old"])]), **env}
    return subprocess.run([str(ROOT / "deploy" / "install.sh"), "root@127.0.0.1", NAME], env=env, capture_output=True,
                          text=True, timeout=3600)


def targets_up(lab: Lab) -> tuple[bool, list]:
    """Whether everything old's Prometheus scrapes answers (waiting a little: each shows once it has been scraped)."""
    seen: list = []
    for _ in range(40):
        try:
            seen = [(x["labels"]["job"], x["health"]) for x in json.loads(lab.on(
                "old", "curl -s --max-time 5 http://127.0.0.1:9090/api/v1/targets").stdout)["data"]["activeTargets"]]
        except (ValueError, KeyError):
            seen = []
        if seen and all(h == "up" for _, h in seen):
            return True, seen
        time.sleep(3)
    return False, seen


async def rehearse_monitoring(lab: Lab) -> None:
    """--monitoring: one server, set up by install.sh with its monitoring (MONITORING=grafana, PostgreSQL)."""
    print("one server with monitoring (install.sh MONITORING=grafana, with PostgreSQL):")
    t0 = time.monotonic()
    p = install_one(lab, DATABASE="postgresql", MONITORING="grafana")
    check(f"install.sh sets up the server with Prometheus and Grafana ({(time.monotonic() - t0) / 60:.1f} min)",
          p.returncode == 0 and "monitoring: Prometheus" in p.stdout and "Grafana" in p.stdout, (p.stdout + p.stderr)[-2500:])
    if p.returncode != 0:
        return
    lab.on("old", "sed -i 's#^default_allowance = .*#default_allowance = \"unlimited\"#' /etc/texloom/texloom.toml; "
                  "systemctl restart texloom; for i in $(seq 30); do curl -sf http://127.0.0.1:8787/api/health >/dev/null && break; "
                  "sleep 1; done")  # (the apps here have no creation code)
    keys = Keys.generate()
    check("apps agree through it (something for the numbers to count)", await apps_agree(lab, keys, ["old"], "watched"))
    ok, seen = targets_up(lab)
    check(f"Prometheus scrapes the machine, the relay and PostgreSQL, all up ({', '.join(j for j, _ in seen)})",
          ok and {j for j, _ in seen} == {"node", "relay", "postgresql"}, seen)
    listening = lab.on("old", "ss -ltnH | awk '{print $4}'").stdout.split()
    ours = [a for a in listening if a.rsplit(":", 1)[-1] in ("9090", "9093", "9100", "9187", "3000")]
    check(f"each listens on the machine itself only ({' '.join(sorted(ours))})",
          ours and all(a.startswith(("127.0.0.1:", "[::1]:")) for a in ours), listening)
    rules = lab.on("old", "curl -s http://127.0.0.1:9090/api/v1/rules").stdout
    check("with the alert rules", "StoresSlow" in rules and "DiskFilling" in rules, rules[:300])
    d = json.loads(lab.on("old", "cat /var/lib/texloom-dashboards/texloom.json").stdout or "{}")
    exprs = [(q["title"], t["expr"]) for q in d.get("panels", []) for t in q.get("targets", [])]
    bad = []
    for title, e in exprs:
        r = lab.on("old", f"curl -s --max-time 5 http://127.0.0.1:9090/api/v1/query --data-urlencode query={shlex.quote(e)}").stdout
        if '"status":"success"' not in r:
            bad.append((title, e, r[:200]))
    check(f"the dashboard ({len(d.get('panels', []))} panels, none only a cluster fills): each of its {len(exprs)} queries "
          "works", d and not bad and not any(x in e for _, e in exprs for x in ("patroni_", "etcd_", "redis_")), bad)
    grafana = lab.on("old", "curl -s -u admin:$(cat /etc/texloom/grafana-admin) "
                            "'http://127.0.0.1:3000/api/search?query=TeXLoom'").stdout
    check("Grafana has it, its admin's password in /etc/texloom/grafana-admin", '"uid":"texloom"' in grafana, grafana[:300])
    print("  (waiting 4 minutes: an alert fires only once it has held for its time)")
    time.sleep(240)
    firing = [x["metric"].get("alertname") for x in lab.prometheus('ALERTS{alertstate="firing"}', on="old")]
    check("no alert fires on a well server (a one-shot job between runs isn't a service down)", not firing, firing)
    memory = lab.on("old", "for u in prometheus prometheus-node-exporter prometheus-postgres-exporter grafana-server; do "
                           "echo $u $(( $(systemctl show -p MemoryCurrent --value $u) / 1048576 )); done").stdout
    say("memory (MB): " + "; ".join(memory.split("\n")))
    p = install_one(lab, DATABASE="postgresql")
    ok, seen = targets_up(lab)
    check("install.sh again, without MONITORING: the monitoring kept and brought up to date", p.returncode == 0
          and "monitoring: Prometheus" in p.stdout and ok, (p.stdout + p.stderr)[-1500:])
    lab.on("old", "sed -i 's/^grafana = true/grafana = false/' /etc/texloom/monitoring.toml")
    p = install_one(lab, DATABASE="postgresql")
    state = lab.on("old", "systemctl is-active grafana-server prometheus").stdout.split()
    check("Grafana turned off in monitoring.toml: install.sh stops it, Prometheus carries on",
          p.returncode == 0 and state == ["inactive", "active"], (state, (p.stdout + p.stderr)[-800:]))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--outside", action="store_true", help="old moves in from outside the cluster (and stays outside)")
    ap.add_argument("--groups", action="store_true", help="instead: a cluster whose projects are in two database groups "
                    "(issue 58): set up, buckets spread while in use, a group's primary lost, backups")
    ap.add_argument("--monitoring", action="store_true", help="instead: one server set up by install.sh with its "
                    "monitoring (Prometheus, Grafana), its alerts quiet, its dashboard's queries working")
    ap.add_argument("--keep", action="store_true", help="leave the machines running afterwards (to look at them)")
    ap.add_argument("--fresh", action="store_true", help="download everything as a new machine would (not from the lab's "
                    "image, which holds what the tools install, downloaded but not installed)")
    ap.add_argument("--clean", action="store_true", help="remove what --keep left, then exit")
    a = ap.parse_args()
    kept = Path(tempfile.gettempdir()) / "texloom-deploy-kept"
    if a.clean:
        Lab(Path(tempfile.gettempdir())).stop()
        shutil.rmtree(kept, ignore_errors=True)
        return 0
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        print("skipped: Docker isn't running")
        return 0
    with tempfile.TemporaryDirectory(prefix="texloom-deploy-") as t:
        lab = Lab(Path(t))
        try:
            lab.start(a.fresh)
            asyncio.run(rehearse_groups(lab) if a.groups else rehearse_monitoring(lab) if a.monitoring
                        else rehearse(lab, a.outside))
        finally:
            if a.keep:
                shutil.rmtree(kept, ignore_errors=True)
                shutil.copytree(lab.tmp, kept)
                settings = kept / "cluster" / "cluster.toml"
                if settings.exists():
                    settings.write_text(settings.read_text().replace(str(lab.key), str(kept / "id")))
                print(f"left running; the settings and key: {kept}/cluster/cluster.toml (remove it all: --clean)")
            else:
                lab.stop()
    return summary("deploy rehearsal")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
