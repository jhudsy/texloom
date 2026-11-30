"""PostgreSQL kept available by Patroni, with etcd: their settings, starting them, and the relays' database."""

from __future__ import annotations

import hashlib
import json
import shlex
import time

from .common import PATRONI_DCS, PG_VERSION, Problem, say
from .machines import File, Remote, changed, put_script, wait_script
from .settings import Cluster, Machine


def etcd_conf(c: Cluster, m: Machine, state: str, members: list[Machine] | None = None) -> File:
    """`members`: the cluster as this member joins it (default: every etcd machine). Once started, etcd keeps its
    own list (ETCD_INITIAL_* are read only the first time)."""
    cluster = ",".join(f"{e.name}=http://{e.wg}:2380" for e in (members or c.of("etcd")))
    return File("/etc/default/etcd", "\n".join([
        "# Written by deploy/cluster.py: one of the etcd members Patroni keeps its leader key in. Changes here are replaced.",
        f"ETCD_NAME={m.name}", "ETCD_DATA_DIR=/var/lib/etcd/texloom",
        f"ETCD_LISTEN_PEER_URLS=http://{m.wg}:2380", f"ETCD_LISTEN_CLIENT_URLS=http://{m.wg}:2379,http://127.0.0.1:2379",
        f"ETCD_INITIAL_ADVERTISE_PEER_URLS=http://{m.wg}:2380", f"ETCD_ADVERTISE_CLIENT_URLS=http://{m.wg}:2379",
        f"ETCD_INITIAL_CLUSTER={cluster}", f"ETCD_INITIAL_CLUSTER_STATE={state}", "ETCD_INITIAL_CLUSTER_TOKEN=texloom", ""]))


def patroni_conf(c: Cluster, m: Machine) -> File:
    s = c.secrets
    etcd = json.dumps([f"{e.wg}:2379" for e in c.of("etcd")])
    net = str(c.subnet)
    return File("/etc/patroni/config.yml", f"""# Written by deploy/cluster.py: this machine's part of the PostgreSQL that Patroni keeps available.
# Changes here are replaced. (Settings shared by the cluster, under bootstrap.dcs, are kept in etcd once it started.)
scope: {"texloom" if m.pg_group == "main" else "texloom-" + m.pg_group}
namespace: /service/
name: {m.name}

restapi:
  listen: {m.wg}:8008
  connect_address: {m.wg}:8008
  authentication:  # (what changes things: a switchover, a restart, its settings; reading its state needs none)
    username: patroni
    password: "{s['patroni-api']}"

etcd3:
  hosts: {etcd}
  username: {etcd_patroni_user(s['etcd-patroni'])}
  password: "{s['etcd-patroni']}"

bootstrap:
  dcs:
{"".join(f"    {k}: {v}\n" for k, v in PATRONI_DCS.items())}    maximum_lag_on_failover: 1048576
    postgresql:
      use_pg_rewind: true
      parameters:
        wal_level: replica
        hot_standby: "on"
        wal_log_hints: "on"
        max_wal_senders: 10
        max_replication_slots: 10
        max_connections: 200
        password_encryption: scram-sha-256
  initdb:
    - encoding: UTF8
    - data-checksums

postgresql:
  listen: {m.wg},127.0.0.1:5432
  connect_address: {m.wg}:5432
  data_dir: /var/lib/postgresql/texloom
  bin_dir: /usr/lib/postgresql/{PG_VERSION}/bin
  pgpass: /var/lib/postgresql/.pgpass-patroni
  authentication:
    superuser:
      username: postgres
      password: "{s['pg-superuser']}"
    replication:
      username: replicator
      password: "{s['pg-replicator']}"
    rewind:
      username: postgres
      password: "{s['pg-superuser']}"
  parameters:
    unix_socket_directories: /var/run/postgresql
  pg_hba:
    - local all all peer
    - host all all 127.0.0.1/32 scram-sha-256
    - host replication replicator 127.0.0.1/32 scram-sha-256
    - host replication replicator {net} scram-sha-256
    - host all all {net} scram-sha-256
""", "600", "postgres:postgres")

PATRONI_UNIT = """[Unit]
Description=PostgreSQL kept available by Patroni (deploy/cluster.py)
After=network-online.target etcd.service wg-quick@texloom.service
Wants=network-online.target

[Service]
Type=simple
User=postgres
Group=postgres
ExecStart=/usr/bin/patroni /etc/patroni/config.yml
ExecReload=/bin/kill -HUP $MAINPID
KillMode=process
TimeoutSec=30
Restart=on-failure

[Install]
WantedBy=multi-user.target
"""


def etcdctl(c: Cluster) -> str:
    """etcd's command line on a member, as its root user (in the environment, not on the command line, where `ps` shows
    it; harmless before etcd asks for users: etcd_users)."""
    return f"ETCDCTL_USER=root:{shlex.quote(c.secrets['etcd-root'])} etcdctl --endpoints=http://127.0.0.1:2379"


def etcd_patroni_user(password: str) -> str:
    """The etcd user Patroni is, named after its password: a new password (rotate) is a new user, which Patroni moves
    to before the old one goes, so it is never without one that works (an etcd user has one password at a time)."""
    return "patroni-" + hashlib.sha256(password.encode()).hexdigest()[:8]


def etcd_users(c: Cluster, r: Remote, retired: str | None = None) -> None:
    """etcd asking for a user (it took anyone before): root, for this tool, and Patroni's, allowed only Patroni's
    keys (/service/). Run on one member once Patroni has been given its user (it carries on meanwhile: Patroni takes
    "authentication is not enabled" for an answer). `retired`: Patroni's previous password, whose user goes (rotate)."""
    s, q = c.secrets, shlex.quote
    user = etcd_patroni_user(s["etcd-patroni"])
    r.run(f"""
e() {{ {etcdctl(c)} "$@"; }}
e user get root >/dev/null 2>&1 || printf '%s\n' {q(s['etcd-root'])} | e user add root --interactive=false >/dev/null
e user grant-role root root >/dev/null
e role get patroni >/dev/null 2>&1 || e role add patroni >/dev/null
e role grant-permission patroni --prefix=true readwrite /service/ >/dev/null
e user get {user} >/dev/null 2>&1 || printf '%s\n' {q(s['etcd-patroni'])} | e user add {user} --interactive=false >/dev/null
e user grant-role {user} patroni >/dev/null
e auth status | grep -q 'Authentication Status: true' || e auth enable >/dev/null
""" + (f"e user delete {etcd_patroni_user(retired)} >/dev/null 2>&1 || true\n" if retired else ""))
PSQL = "runuser -u postgres -- psql -h /var/run/postgresql -qtAX -v ON_ERROR_STOP=1"  # (run from /tmp: postgres can't read cwd)


def set_passwords(passwords: dict[str, str]) -> str:
    """A script setting PostgreSQL roles' passwords: the SQL on psql's input, not its command line (where `ps` shows it)."""
    sql = "".join(f"ALTER ROLE {role} PASSWORD '{pw.replace(chr(39), chr(39) * 2)}';\n" for role, pw in passwords.items())
    return f"cd /tmp\n{PSQL} -f - >/dev/null <<'SQL'\n{sql}SQL\n"


def step_etcd(c: Cluster, r: Remote, state: str, members: list[Machine] | None = None) -> None:
    conf = etcd_conf(c, r.m, state, members)
    if not changed(r, [conf]) and r.run("systemctl is-active etcd || true").strip() == "active":
        return  # (as it is: a restart would only cost the cluster a member for a moment)
    r.run(put_script([conf]) + """
install -d -o etcd -g etcd -m 700 /var/lib/etcd/texloom
systemctl enable -q etcd
systemctl restart etcd --no-block
""")


def etcd_members(c: Cluster, r: Remote) -> list[dict]:
    """etcd's members as one of them sees them: id (hex, as etcdctl takes it), name, peer address."""
    out = json.loads(r.run(f"{etcdctl(c)} member list -w json"))
    return [{"id": format(x["ID"], "x"), "name": x.get("name", ""), "peer": (x.get("peerURLs") or [""])[0]}
            for x in out.get("members", [])]


def grow_etcd(c: Cluster, remotes: dict[str, Remote], started: list[Machine]) -> None:
    """etcd's members made those of the settings: those gone taken out, new ones added one at a time."""
    live = remotes[started[0].name]
    wanted = {m.name: m for m in c.of("etcd")}
    for x in etcd_members(c, live):
        if x["name"] not in wanted or f"http://{wanted[x['name']].wg}:2380" != x["peer"]:
            say(f"  etcd: taking out {x['name'] or x['peer']} (no longer in the settings)")
            live.run(f"{etcdctl(c)} member remove {x['id']}")
    members = list(started)
    for m in c.of("etcd"):
        if m in started:
            continue
        say(f"  etcd: adding {m.name}")
        # (etcd refuses a change of members until it has settled after the last one: "unhealthy cluster")
        live.run(f"""for i in $(seq 30); do
  if out=$({etcdctl(c)} member add {m.name} --peer-urls=http://{m.wg}:2380 2>&1); then exit 0; fi
  case "$out" in *"unhealthy cluster"*) sleep 2;; *) echo "$out" >&2; exit 1;; esac
done
echo "$out" >&2; exit 1""")
        members.append(m)
        step_etcd(c, remotes[m.name], "existing", members)
        wait_etcd(c, remotes[m.name])


def wait_etcd(c: Cluster, r: Remote) -> None:
    r.run(wait_script(f"{etcdctl(c)} endpoint health >/dev/null 2>&1", 90, "etcd didn't become healthy: journalctl -u etcd"))


def step_patroni(c: Cluster, r: Remote) -> None:
    r.run(put_script([patroni_conf(c, r.m), File("/etc/systemd/system/texloom-patroni.service", PATRONI_UNIT)]) + """
install -d -o postgres -g postgres -m 700 /var/lib/postgresql/texloom
systemctl daemon-reload
systemctl enable -q texloom-patroni
if systemctl is-active -q texloom-patroni; then systemctl reload texloom-patroni; else systemctl start texloom-patroni; fi
""")


def primary_pg(c: Cluster, r: Remote, wait: float = 180) -> Machine:
    """The machine whose PostgreSQL is the primary of `r`'s database group (asked of Patroni there)."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < wait:
        out = r.run(f"curl -s --max-time 3 http://{r.m.wg}:8008/cluster || true")
        try:
            members = json.loads(out).get("members", [])
        except ValueError:
            members = []
        for x in members:
            if x.get("role") == "leader" and x.get("state") == "running":
                found = next((m for m in c.pg(r.m.pg_group) if m.name == x["name"]), None)
                if found:  # (else on a machine leaving the group: a switchover is under way, leaving.move_pg_primary)
                    return found
        time.sleep(2)
    raise Problem("no PostgreSQL primary on a machine of the settings after waiting: journalctl -u texloom-patroni on "
                  "the database machines, patronictl list there")


def step_database(c: Cluster, r: Remote) -> None:
    """The relays' role and database, on the primary (idempotent); and Patroni's timing, which a running cluster keeps in
    etcd (its settings file's bootstrap section is read only when the cluster is made)."""
    timing = " ".join(f"-s {k}={v}" for k, v in PATRONI_DCS.items())
    r.run(f"patronictl -c /etc/patroni/config.yml edit-config --force --quiet {timing} >/dev/null 2>&1 || "
          f"patronictl -c /etc/patroni/config.yml edit-config --force {timing} >/dev/null\n")
    monitored = bool(c.of("monitoring"))
    r.run(f"""
cd /tmp
q() {{ {PSQL} "$@"; }}
for i in $(seq 60); do q -c 'SELECT 1' >/dev/null 2>&1 && break; sleep 1; done
[ "$(q -c "SELECT 1 FROM pg_roles WHERE rolname='texloom'")" = 1 ] || q -c "CREATE ROLE texloom LOGIN"
[ "$(q -c "SELECT 1 FROM pg_database WHERE datname='texloom'")" = 1 ] || q -c "CREATE DATABASE texloom OWNER texloom"
""" + ("" if not monitored else """
[ "$(q -c "SELECT 1 FROM pg_roles WHERE rolname='metrics'")" = 1 ] || q -c "CREATE ROLE metrics LOGIN IN ROLE pg_monitor"
""") + set_passwords({"texloom": c.secrets["pg-texloom"], **({"metrics": c.secrets["pg-metrics"]} if monitored else {})}))
