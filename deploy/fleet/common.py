"""What every part of the deploy tool shares: the parts, ports, packages and secrets, and how it reports."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent  # deploy/ (install.sh, door/, monitoring/ beside the tool)

ROOT = HERE.parent

PARTS = ("relay", "door", "postgresql", "etcd", "valkey", "sentinel", "monitoring")

WG = "texloom"  # the WireGuard interface's name

PG_VERSION = "17"  # Debian 13's

# How soon Patroni replaces a lost primary: its leader key lasts `ttl` seconds, renewed every `loop_wait`; a standby
# takes over once it has expired (15-25 s after the primary's machine is lost; Patroni's defaults, 30/10/10, took
# 20-40 s, and apps waited about a minute in the rehearsal). Patroni asks that loop_wait + 2 * retry_timeout <= ttl.
# Shorter would fail over at a network hiccup between the primary and etcd.
# And check_timeline: a standby on an older timeline than the primary's (one that was cut off and hasn't been
# rewound yet) is never promoted, nor switched over to: it would bring back a history the cluster has left.
PATRONI_DCS = {"ttl": 20, "loop_wait": 5, "retry_timeout": 5, "check_timeline": "true"}

PACKAGES = {  # what each part needs, on Debian 13 (the relay's own are install.sh's)
    "base": ["wireguard-tools", "nftables", "curl", "python3", "rsync", "iputils-ping"],
    "etcd": ["etcd-server", "etcd-client"],
    "postgresql": [f"postgresql-{PG_VERSION}", "patroni", "python3-etcd"],  # (Debian's patroni can use several stores: etcd's client is ours to ask for)
    "valkey": ["valkey-server", "valkey-tools"],
    "sentinel": ["valkey-sentinel", "valkey-tools"],
    "door": [],
    "relay": [],
    "monitoring": ["prometheus"],  # (and Grafana, from Grafana's own repository: Debian has none)
}

# with a machine running `monitoring`, every machine's numbers for Prometheus (installed without what they recommend)
EXPORTERS = {"base": "prometheus-node-exporter", "postgresql": "prometheus-postgres-exporter",
             "valkey": "prometheus-redis-exporter"}

# Each part's systemd units, the first saying whether the part is set up on a machine; and what a part keeps that would
# let it come back as it was (its data, or the settings it rewrites itself). A part taken off a machine that stays in
# the cluster is stopped there, and these are moved aside (deploy/fleet/leaving.py).
PART_UNITS = {
    "relay": ("texloom", "texloom-backup.timer"),
    "door": ("texloom-door-watch", "texloom-cert-metric.timer", "nginx"),
    "postgresql": ("texloom-patroni", "prometheus-postgres-exporter"),
    "etcd": ("etcd",),
    "valkey": ("texloom-valkey", "prometheus-redis-exporter"),
    "sentinel": ("texloom-sentinel",),
    "monitoring": ("prometheus", "grafana-server", "prometheus-alertmanager"),
}
PART_KEPT = {"postgresql": "/var/lib/postgresql/texloom", "etcd": "/var/lib/etcd/texloom",
             "valkey": "/etc/valkey/texloom-valkey.conf", "sentinel": "/etc/valkey/texloom-sentinel.conf"}

EXPORTER_PORTS = {"prometheus-node-exporter": 9100, "prometheus-postgres-exporter": 9187, "prometheus-redis-exporter": 9121}

ACME_PORT = 8788  # where a door answers the other doors' Let's Encrypt checks (not 8790: a sales service may use that)

ACME_DIR = "/var/lib/texloom-acme"  # (nginx reads it: not in the relay's own folder, which it can't enter)

# TeXLoom's own ports, reached only through WireGuard: relay, PostgreSQL, Patroni, etcd (clients, peers), Valkey, Sentinel,
# the doors' certificate checks, the exporters
PORTS = (8787, 5432, 8008, 2379, 2380, 6379, 26379, ACME_PORT, *EXPORTER_PORTS.values())

SECRETS = ("pg-superuser", "pg-replicator", "pg-texloom", "valkey-admin", "valkey-relay", "valkey-sentinel",
           "valkey-replica", "admin-token", "pg-metrics", "valkey-metrics", "grafana-admin", "etcd-root", "etcd-patroni",
           "patroni-api")

# what the relays may send to Valkey (server/bus.py's COMMANDS), and what Sentinels and replicas need
sys.path.insert(0, str(ROOT))  # (the server's own list: server/bus.py needs nothing beyond Python's standard library)
from server.bus import COMMANDS  # noqa: E402

RELAY_COMMANDS = COMMANDS  # what the relays send Valkey: their Valkey user may send only these

SENTINEL_ACL = ("+client +subscribe +publish +ping +info +multi +slaveof +replicaof +config +exec +role "
                "&__sentinel__:hello")

REPLICA_ACL = "+psync +replconf +ping"

METRICS_ACL = "+ping +info +config|get +client|list +slowlog|get +slowlog|len +latency|latest +memory|stats +select +cluster|info"


class Problem(Exception):
    """Something in the settings, or on a machine, that stops the tool (said plainly)."""


def say(*a: object) -> None:
    print(*a, flush=True)
