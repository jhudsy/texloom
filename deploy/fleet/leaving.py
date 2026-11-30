"""A part leaving a machine: one taken out of the settings, or a part taken off a machine that stays. Before the part
goes, the primary it may hold moves to a machine that keeps it (PostgreSQL's by Patroni's switchover, Valkey's by a
Sentinel failover: no change lost either way); once nothing uses it any more, a part taken off a machine that stays is
stopped there, and what would let it come back as it was (its data, the settings it rewrites itself) moved aside."""

from __future__ import annotations

import json
import time

from .bus import _fields, sentinel_cli, step_valkey, vadmin
from .common import PART_KEPT, PART_UNITS, Problem, say
from .machines import Remote, parallel
from .settings import Cluster, Machine

WAIT = 1800  # seconds a machine taking over a part may take to have the data (a standby copying a big database)


def dropped(m: Machine) -> list[str]:
    """The parts set up on a machine that its `runs` no longer name."""
    return [p for p in PART_UNITS if p in m.facts.get("parts", set()) and not m.has(p)]


def pg_members(r: Remote) -> list[dict]:
    """Patroni's members of r's database group, as Patroni on r says ([] if it doesn't answer)."""
    try:
        return json.loads(r.run(f"curl -s --max-time 3 http://{r.m.wg}:8008/cluster || true")).get("members", [])
    except ValueError:
        return []


def move_pg_primary(c: Cluster, remotes: dict[str, Remote], group: str) -> None:
    """If group's primary is on a machine that no longer runs its PostgreSQL in the settings, switch over to one that
    does, once one is copying it. (A machine just added copies the database first: that can take a while.)"""
    machines = c.pg(group)
    asked = [m for m in machines if m.facts.get("pg_data") == "yes"]  # (a group new in this apply has no primary yet)
    if not asked:
        return
    r = remotes[asked[0].name]
    wanted = {m.name for m in machines}
    t0, told = time.monotonic(), 0.0
    while time.monotonic() - t0 < WAIT:
        members = pg_members(r)
        leader = next((x["name"] for x in members if x.get("role") == "leader"), None)
        if leader in wanted:
            return
        ready = [x["name"] for x in members if x["name"] in wanted and x.get("state") == "streaming"]
        if leader and ready:
            say(f"  PostgreSQL{'' if group == 'main' else ' of group ' + group}: its primary moves from {leader} to "
                f"{ready[0]} (a switchover)")
            r.run(f"patronictl -c /etc/patroni/config.yml switchover --candidate {ready[0]} --force >/dev/null 2>&1 || true")
        elif time.monotonic() - told > 60:
            told = time.monotonic()
            say(f"  PostgreSQL{'' if group == 'main' else ' of group ' + group}: waiting for "
                f"{', '.join(sorted(wanted))} to copy the primary ({leader or 'not answering'}) before it moves")
        time.sleep(5)
    raise Problem(f"PostgreSQL's primary{'' if group == 'main' else ' of group ' + group} is still on a machine that no "
                  f"longer runs it, and none of {', '.join(sorted(wanted))} is copying it: patronictl list there")


def sentinels_primary(c: Cluster, remotes: dict[str, Remote]) -> str:
    """Valkey's primary's address, as a running Sentinel of the settings says ("" in a cluster new to Valkey)."""
    for m in c.of("sentinel"):
        if m.facts.get("sentinel_conf") == "yes":
            out = remotes[m.name].run(f"{sentinel_cli(c)} sentinel get-master-addr-by-name texloom 2>/dev/null || true").split()
            if out:
                return out[0]
    return ""


def move_valkey_primary(c: Cluster, remotes: dict[str, Remote]) -> None:
    """If Valkey's primary is on a machine that no longer runs Valkey in the settings, start the Valkeys of the settings
    as its replicas, and have the Sentinels fail over to one of them once one has copied it."""
    host = sentinels_primary(c, remotes)
    wanted = {m.wg for m in c.of("valkey")}
    if not host or host in wanted:
        return
    leaving = Machine("leaving", host, host, (), wg=host)
    parallel(lambda r: step_valkey(c, r, leaving), [remotes[m.name] for m in c.of("valkey")])
    # (a replica that is leaving too, on a machine that stays, is one the Sentinels mustn't choose)
    parallel(lambda m: remotes[m.name].run(vadmin(c.secrets["valkey-admin"]) + "v config set replica-priority 0\n"),
             [m for m in c.machines if "valkey" in dropped(m) and m.wg != host])
    ask = remotes[next(m.name for m in c.of("sentinel") if m.facts.get("sentinel_conf") == "yes")]
    t0, tried = time.monotonic(), 0.0
    while time.monotonic() - t0 < WAIT:
        now = ask.run(f"{sentinel_cli(c)} sentinel get-master-addr-by-name texloom 2>/dev/null || true").split()
        if now and now[0] in wanted:
            say(f"  Valkey: its primary moved from {host} to {now[0]}")
            return
        replicas = ask.run(f"{sentinel_cli(c)} --json sentinel replicas texloom 2>/dev/null || echo '[]'")
        try:
            ok = [x for x in map(_fields, json.loads(replicas)) if x.get("ip") in wanted
                  and x.get("master-link-status") == "ok" and "down" not in x.get("flags", "")]
        except ValueError:
            ok = []
        # (only once every Valkey that stays copies it: the Sentinels then point them all at the new primary; one they
        # hadn't found yet would go on following the old)
        if {x.get("ip") for x in ok} >= wanted and time.monotonic() - tried > 30:
            tried = time.monotonic()
            say(f"  Valkey: its primary ({host}) is leaving: the Sentinels fail over")
            ask.run(f"{sentinel_cli(c)} sentinel failover texloom >/dev/null 2>&1 || true")
        time.sleep(3)
    raise Problem(f"Valkey's primary is still on {host}, which no longer runs it: `sentinel replicas texloom` on a Sentinel")


def stop_dropped(c: Cluster, remotes: dict[str, Remote], parts: set[str] | None = None) -> None:
    """On each machine that stays, stop the parts (of `parts`, or all) that its `runs` no longer name, and move aside
    what would let them come back as they were: a part given back to it later starts again from nothing (a standby
    copying the database again; an etcd member added again)."""
    def one(m: Machine) -> None:
        gone = [p for p in dropped(m) if parts is None or p in parts]
        if not gone:
            return
        script = "set -e\nwhen=$(date +%Y%m%d-%H%M%S)\n"
        for p in gone:
            script += "".join(f"if systemctl is-enabled -q {u} 2>/dev/null || systemctl is-active -q {u}; then "
                              f"systemctl disable -q --now {u}; fi\n" for u in PART_UNITS[p])
            if p in PART_KEPT:
                script += f"if [ -e {PART_KEPT[p]} ]; then mv {PART_KEPT[p]} {PART_KEPT[p]}.taken-off-$when; fi\n"
        remotes[m.name].run(script)
        for p in gone:
            m.facts["parts"].discard(p)
        kept = [PART_KEPT[p] for p in gone if p in PART_KEPT]
        say(f"  {m.name}: stopped {', '.join(gone)} (no longer in its runs"
            + (f"; {', '.join(kept)} kept beside, marked taken-off" if kept else "") + ")")
    parallel(one, [m for m in c.machines if not m.facts.get("unreachable")])
