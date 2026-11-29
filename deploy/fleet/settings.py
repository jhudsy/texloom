"""The cluster's settings file (cluster.toml): read, checked, and the secrets beside it."""

from __future__ import annotations

import ipaddress
import secrets
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .common import PARTS, SECRETS, Problem, say


@dataclass
class Machine:
    name: str
    address: str  # where the other machines reach it (WireGuard), and SSH too unless `ssh` says otherwise
    ssh: str  # where SSH reaches it: host or host:port (default: address)
    runs: tuple[str, ...]
    relay: dict = field(default_factory=dict)  # its relay's settings, over [relay]
    wg: str = ""  # its WireGuard address (kept from the machine, or given out by the tool)
    pg_group: str = ""  # with `postgresql`: the database group its PostgreSQL is part of ("main", or postgresql:NAME's)
    pubkey: str = ""
    facts: dict = field(default_factory=dict)

    def has(self, part: str) -> bool:
        return part in self.runs


@dataclass
class Cluster:
    path: Path
    name: str  # the public name (nginx's site; the certificate)
    machines: list[Machine]
    ssh_user: str
    ssh_opts: list[str]
    subnet: ipaddress.IPv4Network
    wg_port: int
    firewall: str
    certbot: bool  # each door gets its own Let's Encrypt certificate
    acme: dict  # [tls]: email, server (the ACME directory: Let's Encrypt's unless this says otherwise)
    monitoring: dict  # [monitoring]: grafana, retention, and email for alerts
    backup: dict  # [backup]: restic's repository and keys, and (bucket_copy) where the stored files are copied
    bucket: dict
    relay_settings: dict
    move_in: str = ""  # a machine (of these) install.sh set up, whose server, data and codes move into the cluster
    outside: Machine | None = None  # or a server install.sh set up outside the cluster, moving in from there
    secrets: dict[str, str] = field(default_factory=dict)

    def of(self, part: str) -> list[Machine]:
        """The machines running `part` (for postgresql: those of every database group)."""
        return [m for m in self.machines if m.has(part)]

    def pg(self, group: str = "main") -> list[Machine]:
        """The machines of one database group (issue 58: projects across several; `main` is the shared database)."""
        return [m for m in self.of("postgresql") if m.pg_group == group]

    @property
    def pg_groups(self) -> list[str]:
        """The database groups, main first."""
        return ["main", *sorted({m.pg_group for m in self.of("postgresql")} - {"main"})]

    @property
    def secrets_dir(self) -> Path:
        return self.path.parent / "secrets"


def load(path: Path) -> Cluster:
    try:
        raw = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise Problem(f"{path}: {e}") from None
    known = {"name", "ssh", "network", "machines", "bucket", "relay", "tls", "move_in", "monitoring", "backup"}
    if extra := set(raw) - known:
        raise Problem(f"{path}: unknown setting(s) {sorted(extra)}")
    name = raw.get("name") or ""
    if not name:
        raise Problem(f"{path}: `name` (the public name people reach, e.g. app.example.org) is needed")
    ssh = raw.get("ssh", {})
    opts = list(ssh.get("options", []))
    if key := ssh.get("key"):
        opts += ["-i", str(Path(key).expanduser())]
    net = raw.get("network", {})
    tls = raw.get("tls", {})
    if extra := set(tls) - {"certbot", "email", "server"}:
        raise Problem(f"[tls]: unknown setting(s) {sorted(extra)}")
    move = raw.get("move_in", "")
    outside = None
    if isinstance(move, dict):  # [move_in] ssh = "host[:port]": a server outside the cluster
        if set(move) != {"ssh"} or not move["ssh"]:
            raise Problem("[move_in]: `ssh` (where SSH reaches the server moving in from outside, host or host:port) and "
                          "nothing else; or move_in = \"name\" for one of [machines]")
        outside = Machine("the server moving in", move["ssh"].rsplit(":", 1)[0], move["ssh"], ())
        move = ""
    machines = []
    for mname, m in (raw.get("machines") or {}).items():
        runs = tuple(m.get("runs", []))
        groups = [p.partition(":")[2] for p in runs if p.startswith("postgresql")]
        if len(groups) > 1:
            raise Problem(f"machine {mname}: one PostgreSQL a machine (it runs {len(groups)})")
        if groups and groups[0] and (not groups[0].isidentifier() or groups[0] == "main"):
            raise Problem(f"machine {mname}: postgresql:{groups[0]}: a database group's name is letters, digits and _ "
                          "(main is plain postgresql)")
        runs = tuple("postgresql" if p.startswith("postgresql") else p for p in runs)
        if bad := [p for p in runs if p not in PARTS]:
            raise Problem(f"machine {mname}: unknown part(s) {bad}: each is one of {', '.join(PARTS)}")
        if not m.get("address"):
            raise Problem(f"machine {mname}: `address` (where the other machines, and SSH, reach it) is needed")
        if extra := set(m) - {"address", "ssh", "runs", "wg", "relay"}:
            raise Problem(f"machine {mname}: unknown setting(s) {sorted(extra)}")
        machines.append(Machine(mname, m["address"], m.get("ssh", m["address"]), runs, m.get("relay", {}), m.get("wg", ""),
                                pg_group=(groups[0] or "main") if groups else ""))
    c = Cluster(path=path, name=name, machines=machines, ssh_user=ssh.get("user", "root"), ssh_opts=opts,
                subnet=ipaddress.ip_network(net.get("subnet", "10.77.0.0/24")), wg_port=int(net.get("port", 51820)),
                firewall=net.get("firewall", "ports"), certbot=bool(tls.get("certbot", True)),
                acme={k: tls[k] for k in ("email", "server") if tls.get(k)}, monitoring=raw.get("monitoring", {}), backup=raw.get("backup", {}),
                bucket=raw.get("bucket", {}),
                relay_settings=raw.get("relay", {}), move_in=move, outside=outside)
    check(c)
    return c


def check(c: Cluster) -> None:
    """The settings make a cluster that can work, or a Problem saying why not."""
    if not c.machines:
        raise Problem("no machines")
    if c.firewall not in ("ports", "strict", "off"):
        raise Problem("network.firewall is ports, strict or off")
    if not c.of("relay"):
        raise Problem("no machine runs a relay")
    if not c.of("door"):
        raise Problem("no machine runs the front door (`door`)")
    for m in c.of("door"):
        if not m.has("relay"):
            raise Problem(f"machine {m.name}: a door runs on a relay's machine (install.sh sets up both)")
    if not c.pg("main"):
        raise Problem("no machine runs PostgreSQL" + (" for the shared database (plain postgresql: the main group)"
                                                      if c.of("postgresql") else ""))
    if not c.of("etcd"):
        raise Problem("PostgreSQL is kept available by Patroni, which needs etcd on some machines (three, ideally)")
    if len(c.of("etcd")) % 2 == 0:
        raise Problem(f"{len(c.of('etcd'))} etcd members: an odd number (1, 3, 5) keeps a majority as well with one less")
    if len(c.of("relay")) > 1 and not (c.of("valkey") and c.of("sentinel")):
        raise Problem("several relays pass messages through Valkey: some machines must run `valkey` and `sentinel`")
    if c.of("valkey") and not c.of("sentinel"):
        raise Problem("Valkey is found through its Sentinels: some machines must run `sentinel` (three, ideally)")
    if len(c.of("relay")) > 1 and not c.bucket.get("url", "").startswith("s3://"):
        raise Problem("several relays share stored files through a bucket: [bucket] url = \"s3://…\" (and its endpoint, key)")
    if len(c.of("monitoring")) > 1:
        raise Problem("one machine runs `monitoring` (Prometheus, Grafana): it watches every machine")
    if extra := set(c.monitoring) - {"grafana", "retention", "email_to", "email_from", "smtp", "smtp_user", "smtp_password_file"}:
        raise Problem(f"[monitoring]: unknown setting(s) {sorted(extra)}")
    if c.monitoring and not c.of("monitoring"):
        raise Problem("[monitoring] is set, but no machine runs `monitoring`")
    b = c.backup
    if extra := set(b) - {"repository", "password_file", "keys_file", "healthcheck_url", "keep_hourly", "keep_daily",
                          "bucket_copy", "append_only", "also"}:
        raise Problem(f"[backup]: unknown setting(s) {sorted(extra)}")
    if not all(isinstance(p, str) and p.startswith("/") and " " not in p for p in b.get("also", [])):
        raise Problem("[backup] also = [\"/a/folder\", …]: absolute paths, without spaces")
    if b and not b.get("repository"):
        raise Problem("[backup] repository = \"…\" (restic's: where backups go, e.g. b2:bucket:texloom) is needed")
    if b.get("bucket_copy") and not str(b["bucket_copy"].get("url", "")).startswith("s3://"):
        raise Problem("[backup.bucket_copy] url = \"s3://…\" (a bucket at another provider), with its endpoint and keys")
    if b.get("bucket_copy") and not c.bucket.get("url", "").startswith("s3://"):
        raise Problem("[backup.bucket_copy]: the stored files are in a folder, not a bucket: they are backed up with restic")
    if c.monitoring.get("email_to") and not c.monitoring.get("smtp"):
        raise Problem("[monitoring] email_to needs smtp = \"host:port\" (the mail server alerts are sent through)")
    names = [m.name for m in c.machines]
    if len(set(names)) != len(names):
        raise Problem("two machines have one name")
    if c.move_in and c.move_in not in [m.name for m in c.of("relay")]:
        raise Problem(f"move_in = {c.move_in!r}: name the machine (one of [machines]) that runs the server moving in, "
                      "with `relay` (and usually `door`) among what it runs")
    if c.outside and c.outside.ssh in [m.ssh for m in c.machines] + [m.address for m in c.machines]:
        raise Problem(f"[move_in] ssh = {c.outside.ssh!r} is one of [machines]: for a server becoming one of the cluster's "
                      "machines, move_in = \"its name\"")


def warnings(c: Cluster) -> list[str]:
    out = []
    if len(c.of("etcd")) < 3:
        out.append(f"{len(c.of('etcd'))} etcd member(s): with fewer than three, losing one stops the database failing over")
    if c.of("sentinel") and len(c.of("sentinel")) < 3:
        out.append(f"{len(c.of('sentinel'))} Sentinel(s): with fewer than three, losing one stops Valkey failing over")
    for g in c.pg_groups:
        if len(c.pg(g)) < 2:
            out.append("one PostgreSQL: nothing to fail over to" if g == "main" else
                       f"database group {g}: one PostgreSQL, nothing to fail over to")
    if c.certbot and len(c.of("door")) > 5:
        out.append(f"{len(c.of('door'))} doors, each with its own certificate: Let's Encrypt issues five a week for one name, "
                   "so a new door may wait for its own")
    return out


RESTIC_PASSWORD = "secrets/restic-password"  # (unless [backup] password_file names another)


def new_secret(path: Path, nbytes: int = 24) -> str:
    """A new secret, written to `path` (which only its owner may read), and returned."""
    path.parent.mkdir(mode=0o700, exist_ok=True)
    value = secrets.token_urlsafe(nbytes)
    path.write_text(value + "\n")
    path.chmod(0o600)
    return value


def read_beside(c: Cluster, setting: str, path: str) -> str:
    """What the file a setting names holds (beside the settings file, if not absolute)."""
    p = (c.path.parent / path).expanduser()
    try:
        return p.read_text().strip()
    except OSError as e:
        raise Problem(f"{setting} {p}: {e.strerror}") from None


def load_secrets(c: Cluster, make: bool) -> None:
    """The cluster's secrets, from secrets/ beside the settings (made there the first time, if `make`; the backups'
    password too, with [backup], unless it names its own)."""
    d = c.secrets_dir
    for name in SECRETS:
        f = d / name
        if f.exists():
            c.secrets[name] = f.read_text().strip()
        else:
            c.secrets[name] = new_secret(f) if make else "(made at apply)"
    if make and c.backup and "password_file" not in c.backup and not (c.path.parent / RESTIC_PASSWORD).exists():
        new_secret(c.path.parent / RESTIC_PASSWORD, 32)
        say(f"  backups: made a password for them in {c.path.parent / RESTIC_PASSWORD}: keep a copy somewhere else "
            "(without it they can't be read)")
    if sf := c.bucket.get("secret_file"):
        c.secrets["s3"] = read_beside(c, "[bucket] secret_file", sf)
