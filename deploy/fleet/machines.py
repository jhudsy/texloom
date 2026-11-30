"""Talking to the machines over SSH: running scripts there, the files the tool keeps, what each machine has."""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import ipaddress
import shlex
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .common import EXPORTERS, PACKAGES, PART_UNITS, Problem
from .settings import Cluster, Machine


class Remote:
    """A machine, over SSH (one connection, kept open: ControlMaster)."""

    def __init__(self, c: Cluster, m: Machine, control: Path):
        self.m = m
        host, _, port = m.ssh.rpartition(":") if m.ssh.count(":") == 1 else (m.ssh, "", "")
        self.target = f"{c.ssh_user}@{host}"
        self.root = c.ssh_user == "root"
        self.opts = [*c.ssh_opts, *(["-p", port] if port else []), "-o", "BatchMode=yes", "-o", "ControlMaster=auto",
                     "-o", f"ControlPath={control}/%C", "-o", "ControlPersist=120", "-o", "ServerAliveInterval=15"]

    def argv(self, command: str) -> list[str]:
        """The command line running `command` there, as root."""
        return ["ssh", *self.opts, "-o", "ConnectTimeout=10", self.target, command if self.root else f"sudo {command}"]

    def run(self, script: str, check: bool = True, timeout: float = 1800) -> str:
        """Run a bash script there (as root), returning what it printed."""
        cmd = self.argv("bash -s")
        p = subprocess.run(cmd, input="set -euo pipefail\nexport DEBIAN_FRONTEND=noninteractive\n" + script,
                           capture_output=True, text=True, timeout=timeout)
        if check and p.returncode != 0:
            raise Problem(f"{self.m.name}: {(p.stderr or p.stdout).strip()[-1500:]}")
        return p.stdout


@dataclass
class File:
    """A file the tool keeps on a machine. `once`: written only if it isn't there (the part changes it itself)."""
    path: str
    content: str
    mode: str = "644"
    owner: str = "root:root"
    once: bool = False

    @property
    def sha(self) -> str:
        return hashlib.sha256(self.content.encode()).hexdigest()


def put_script(files: list[File]) -> str:
    """A script writing `files` (those marked once only if they aren't there)."""
    out = []
    for f in files:
        b64 = base64.b64encode(f.content.encode()).decode()
        user, group = f.owner.split(":")
        parent = shlex.quote(str(Path(f.path).parent))
        # (a folder made if missing, never re-moded: `install -d` would loosen e.g. /etc/valkey, 2770, to 755)
        write = (f"[ -d {parent} ] || install -d -m 755 {parent}\n"
                 f"t=$(mktemp) && echo {b64} | base64 -d > \"$t\" && "
                 f"install -m {f.mode} -o {user} -g {group} \"$t\" {shlex.quote(f.path)} && rm -f \"$t\"\n")
        out.append(f"if [ ! -e {shlex.quote(f.path)} ]; then\n{write}fi\n" if f.once else write)
    return "".join(out)


def shas_script(paths: list[str]) -> str:
    return "".join(f"[ -e {shlex.quote(p)} ] && echo \"{p} $(sha256sum < {shlex.quote(p)} | cut -d' ' -f1)\" || echo \"{p} -\"\n"
                   for p in paths)


def changed(r: Remote, files: list[File]) -> list[File]:
    """Those of `files` that aren't on the machine as they should be (missing, or different)."""
    there = dict(line.split(" ", 1) for line in r.run(shas_script([f.path for f in files])).splitlines()) if files else {}
    return [f for f in files if there.get(f.path) != f.sha]


def wait_script(check: str, seconds: int, why: str) -> str:
    """A script waiting up to `seconds` for `check` (a shell command) to succeed, else failing saying `why`."""
    return f"for i in $(seq {seconds}); do {check} && exit 0; sleep 1; done\necho {shlex.quote(why)} >&2; exit 1\n"


def control_dir():
    """A folder for SSH's shared connections: short, since macOS allows a socket's path 104 bytes."""
    return tempfile.TemporaryDirectory(prefix="tl-", dir="/tmp" if Path("/tmp").is_dir() else None)


def on(remotes: dict[str, Remote], machines: list[Machine]) -> list[Remote]:
    return [remotes[m.name] for m in machines]


def parallel(fn, items) -> list:
    """fn(item) for each item at once; the first Problem raised is raised here (after all have finished)."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(items))) as ex:
        futures = [ex.submit(fn, i) for i in items]
        results, problems = [], []
        for f in futures:
            try:
                results.append(f.result())
            except Problem as e:
                problems.append(str(e))
                results.append(None)
    if problems:
        raise Problem("\n".join(problems))
    return results

FACTS = r"""
. /etc/os-release
echo "os=$ID $VERSION_ID"
echo "hostname=$(hostname)"
if [ -f /etc/wireguard/texloom.key ]; then echo "pubkey=$(wg pubkey < /etc/wireguard/texloom.key)"; fi
if [ -f /etc/wireguard/texloom.conf ]; then echo "wg=$(sed -n 's#^Address = \([0-9.]*\)/.*#\1#p' /etc/wireguard/texloom.conf)"; fi
echo "etcd_data=$([ -d /var/lib/etcd/texloom/member ] && echo yes || echo no)"
echo "pg_data=$([ -f /var/lib/postgresql/texloom/PG_VERSION ] && echo yes || echo no)"
echo "valkey_conf=$([ -f /etc/valkey/texloom-valkey.conf ] && echo yes || echo no)"
echo "sentinel_conf=$([ -f /etc/valkey/texloom-sentinel.conf ] && echo yes || echo no)"
echo "installed=$(dpkg-query -W -f='${Package} ${db:Status-Status}\n' 2>/dev/null | awk '$2=="installed"{print $1}' | tr '\n' ' ')"
echo "ssh_port=$(sshd -T 2>/dev/null | awk '$1=="port"{print $2; exit}')"
if [ -d /var/lib/postgresql ] && ls /etc/postgresql/*/* >/dev/null 2>&1; then echo "pg_clusters=$(ls -d /etc/postgresql/*/* | tr '\n' ' ')"; fi
echo "parts=$(for p in @PARTS@; do systemctl is-enabled -q "${p#*:}" 2>/dev/null && printf '%s ' "${p%%:*}"; done)"
# the door's certificate: its own (Let's Encrypt's), or one copied from a server moving in
if [ -d "/etc/letsencrypt/live/$SITE_NAME" ]; then echo "cert=own"
elif [ -f "/etc/texloom/tls/$SITE_NAME.crt" ]; then echo "cert=copied"; fi
""".replace("@PARTS@", " ".join(f"{p}:{units[0]}" for p, units in PART_UNITS.items()))


def facts(c: Cluster, r: Remote) -> dict:
    out = {}
    for line in r.run(f"SITE_NAME={shlex.quote(c.name)}\n" + FACTS).splitlines():
        k, _, v = line.partition("=")
        out[k] = v.strip()
    out["installed"] = set(out.get("installed", "").split())
    out["parts"] = set(out.get("parts", "").split())  # (the parts set up here: their first unit enabled)
    if out.get("os") != "debian 13":
        raise Problem(f"{r.m.name}: runs {out.get('os') or 'an unknown system'}; the tool knows Debian 13")
    if r.m.has("postgresql") and out.get("pg_clusters"):
        raise Problem(f"{r.m.name}: already has PostgreSQL cluster(s) of its own ({out['pg_clusters'].strip()}): "
                      "Patroni runs PostgreSQL here, so use a machine without one (or remove them first)")
    return out


def give_wg_addresses(c: Cluster) -> None:
    """Each machine keeps the WireGuard address it has; one without gets the next free one in the subnet."""
    taken = {m.facts.get("wg") or m.wg for m in c.machines} - {""}
    free = (str(h) for h in c.subnet.hosts() if str(h) not in taken)
    for m in c.machines:
        m.wg = m.facts.get("wg") or m.wg or next(free)
        if ipaddress.ip_address(m.wg) not in c.subnet:
            raise Problem(f"machine {m.name}: its WireGuard address {m.wg} isn't in {c.subnet}")


def packages(c: Cluster, m: Machine) -> list[str]:
    want = list(PACKAGES["base"])
    for p in m.runs:
        want += [x for x in PACKAGES[p] if x not in want]
    if c.of("monitoring"):
        want += [x for p, x in EXPORTERS.items() if p == "base" or m.has(p)]
        if m.has("monitoring") and c.monitoring.get("email_to"):
            want.append("prometheus-alertmanager")
    if c.backup and m.has("relay"):
        want += ["restic"] + (["rclone"] if c.backup.get("bucket_copy") else [])
    return want


def connect(c: Cluster, control: Path, tolerate: bool = False) -> dict[str, Remote]:
    """Every machine's facts. `tolerate`: one that can't be reached is noted (facts["unreachable"]), not a Problem."""
    remotes = {m.name: Remote(c, m, control) for m in c.machines}

    def get(m: Machine) -> None:
        try:
            m.facts = facts(c, remotes[m.name])
        except (Problem, subprocess.TimeoutExpired) as e:
            if not tolerate:
                raise
            m.facts = {"unreachable": str(e).splitlines()[-1][:200], "installed": set(), "parts": set()}
    parallel(get, c.machines)
    give_wg_addresses(c)
    for m in c.machines:
        m.pubkey = m.facts.get("pubkey", "")
    if c.outside:
        remotes[c.outside.name] = Remote(c, c.outside, control)
    return remotes
