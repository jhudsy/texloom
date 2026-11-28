"""The relays' bus: Valkey and its Sentinels, their users and settings."""

from __future__ import annotations

import json
import shlex
import time

from .common import METRICS_ACL, RELAY_COMMANDS, REPLICA_ACL, SENTINEL_ACL, Problem, say
from .machines import File, Remote, changed, on, parallel, put_script
from .settings import Cluster, Machine


def valkey_users(c: Cluster, old: dict[str, str] | None = None) -> File:
    """Valkey's users. `old`: their passwords before `rotate`, valid as well as the new ones meanwhile."""
    def pw(user: str) -> str:
        new, was = c.secrets[f"valkey-{user}"], (old or {}).get(f"valkey-{user}")
        return f">{new}" + (f" >{was}" if was and was != new else "")
    relay = " ".join(f"+{x}" for x in RELAY_COMMANDS)
    return File("/etc/valkey/texloom-users.acl", "\n".join([
        "user default off",
        f"user admin on {pw('admin')} ~* &* +@all",
        f"user relay on {pw('relay')} resetkeys ~texloom:* resetchannels &texloom:* -@all {relay}",
        f"user sentinel on {pw('sentinel')} -@all {SENTINEL_ACL}",
        f"user replica on {pw('replica')} -@all {REPLICA_ACL}",
        *([f"user metrics on {pw('metrics')} resetkeys resetchannels -@all {METRICS_ACL}"] if c.of("monitoring") else []),
        ""]), "640", "valkey:valkey")


def vadmin(*passwords: str, sentinel: bool = False) -> str:
    """Shell defining `v CMD…` (`s CMD…` for the Sentinel): a command to this machine's Valkey as its admin, with the
    first of `passwords` it takes (valkey-cli says nothing in its exit status of a refused login, or of an error reply:
    so each reply is checked), the password passed in the environment (not on the command line, where `ps` shows it;
    a secret to send goes on valkey-cli's input: `printf %s "$pw" | v -x config set masterauth`)."""
    tries = " ".join(shlex.quote(p) for p in passwords)
    fn, cli = ("s", "-p 26379") if sentinel else ("v", "--user admin")
    return f"""
for VPW in {tries}; do [ "$(REDISCLI_AUTH="$VPW" valkey-cli --no-auth-warning {cli} -h 127.0.0.1 ping 2>&1)" = PONG ] && break; VPW=; done
[ -n "$VPW" ] || {{ echo "{'The Sentinel' if sentinel else 'Valkey'} refused every admin password it was given" >&2; exit 1; }}
{fn}() {{ out=$(REDISCLI_AUTH="$VPW" valkey-cli --no-auth-warning {cli} -h 127.0.0.1 "$@" 2>&1); [ "$out" = OK ] || {{ echo "valkey $1: $out" >&2; exit 1; }}; }}
"""


def valkey_conf(c: Cluster, m: Machine, primary: Machine | None) -> File:
    lines = [
        "# Written once by deploy/cluster.py; Valkey and its Sentinels change it afterwards (replicaof, at a failover).",
        f"bind {m.wg} 127.0.0.1", "port 6379", "protected-mode no", "aclfile /etc/valkey/texloom-users.acl",
        "masteruser replica", f"masterauth {c.secrets['valkey-replica']}", f"replica-announce-ip {m.wg}",
        'save ""', "appendonly no", "dir /var/lib/valkey", "maxmemory 256mb", "maxmemory-policy volatile-ttl"]
    if primary is not None and primary is not m:
        lines.append(f"replicaof {primary.wg} 6379")
    return File("/etc/valkey/texloom-valkey.conf", "\n".join(lines) + "\n", "640", "valkey:valkey", once=True)


def sentinel_cli(c: Cluster) -> str:
    """valkey-cli to this machine's Sentinel (it listens on WireGuard and on the machine itself), as its admin."""
    return f"REDISCLI_AUTH={shlex.quote(c.secrets['valkey-admin'])} valkey-cli --no-auth-warning -h 127.0.0.1 -p 26379"


def sentinel_users(c: Cluster) -> list[str]:
    """A Sentinel's users: its admin (the default user: the tool, and the other Sentinels, `sentinel-pass`), and the
    relays', with Valkey's relay password, allowed only to ask where the primary is."""
    return [f"user default on >{c.secrets['valkey-admin']} ~* &* +@all",
            f"user relay on >{c.secrets['valkey-relay']} -@all +sentinel|get-master-addr-by-name +ping"]


def quorum(c: Cluster) -> int:
    """How many Sentinels must agree that Valkey's primary is gone: a majority of them."""
    return len(c.of("sentinel")) // 2 + 1


def sentinel_conf(c: Cluster, m: Machine, primary: Machine) -> File:
    return File("/etc/valkey/texloom-sentinel.conf", "\n".join([
        "# Written once by deploy/cluster.py; the Sentinel keeps what it learns here.",
        f"bind {m.wg} 127.0.0.1", "port 26379", "protected-mode no", f"sentinel announce-ip {m.wg}",
        "dir /var/lib/valkey", *sentinel_users(c), f"sentinel sentinel-pass {c.secrets['valkey-admin']}",
        f"sentinel monitor texloom {primary.wg} 6379 {quorum(c)}",
        "sentinel auth-user texloom sentinel", f"sentinel auth-pass texloom {c.secrets['valkey-sentinel']}",
        "sentinel down-after-milliseconds texloom 5000", "sentinel failover-timeout texloom 60000",
        "sentinel parallel-syncs texloom 1", ""]), "640", "valkey:valkey", once=True)


def valkey_unit(kind: str) -> str:
    binary, conf = ("valkey-server", "texloom-valkey.conf") if kind == "valkey" else ("valkey-sentinel", "texloom-sentinel.conf")
    return f"""[Unit]
Description=TeXLoom's {'Valkey' if kind == 'valkey' else 'Valkey Sentinel'} (deploy/cluster.py)
After=network-online.target wg-quick@texloom.service
Wants=network-online.target

[Service]
Type=notify
User=valkey
Group=valkey
ExecStart=/usr/bin/{binary} /etc/valkey/{conf} --supervised systemd --daemonize no
Restart=always
LimitNOFILE=10032
ReadWritePaths=/var/lib/valkey /etc/valkey
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
"""


def current_valkey_primary(c: Cluster, remotes: dict[str, Remote]) -> Machine:
    """Where Valkey's primary is: what a Sentinel already running says, or else the first Valkey machine."""
    for m in c.of("sentinel"):
        if not m.facts.get("sentinel_conf") == "yes":
            continue
        out = remotes[m.name].run(f"{sentinel_cli(c)} sentinel get-master-addr-by-name texloom 2>/dev/null || true")
        host = out.split()[0] if out.split() else ""
        for v in c.of("valkey"):
            if v.wg == host:
                return v
    return c.of("valkey")[0]


def step_valkey(c: Cluster, r: Remote, primary: Machine) -> None:
    acl = valkey_users(c)
    new_users = bool(changed(r, [acl]))
    r.run(put_script([acl, valkey_conf(c, r.m, primary), File("/etc/systemd/system/texloom-valkey.service", valkey_unit("valkey"))]) + f"""
# Valkey and Sentinel rewrite their settings (passwords in them) as 644: the folder keeps them to valkey (Debian's 2770;
# an earlier apply had made it 755)
chmod 2770 /etc/valkey && chmod 640 /etc/valkey/texloom-*.conf
systemctl daemon-reload
systemctl enable -q texloom-valkey
if systemctl is-active -q texloom-valkey; then
  {vadmin(c.secrets['valkey-admin']) + "v acl load" if new_users else ":"}
else systemctl start texloom-valkey; fi
""")


def step_sentinel(c: Cluster, r: Remote, primary: Machine) -> None:
    r.run(put_script([sentinel_conf(c, r.m, primary), File("/etc/systemd/system/texloom-sentinel.service", valkey_unit("sentinel"))]) + """
chmod 2770 /etc/valkey && chmod 640 /etc/valkey/texloom-*.conf  # (as step_valkey)
systemctl daemon-reload
systemctl enable -q texloom-sentinel
systemctl is-active -q texloom-sentinel || systemctl start texloom-sentinel
""")

SENTINEL_KNOWS = r"""
q() { @CLI@ --json "$@"; }
echo "replicas=$(q sentinel replicas texloom | tr -d '\n')"
echo "sentinels=$(q sentinel sentinels texloom | tr -d '\n')"
echo "primary=$(q sentinel master texloom | tr -d '\n')"
"""


def _fields(x) -> dict:
    """A Sentinel's answer about one server, as a dict (valkey-cli --json gives a map, or a flat list of pairs)."""
    if isinstance(x, dict):
        return x
    return dict(zip(x[::2], x[1::2])) if isinstance(x, list) else {}


def sentinel_knows(c: Cluster, r: Remote) -> tuple[set[str], set[str], dict]:
    out = dict(line.split("=", 1) for line in r.run(SENTINEL_KNOWS.replace("@CLI@", sentinel_cli(c))).splitlines()
               if "=" in line)
    replicas = {_fields(x).get("ip", "") for x in json.loads(out.get("replicas") or "[]")}
    sentinels = {_fields(x).get("ip", "") for x in json.loads(out.get("sentinels") or "[]")}
    return replicas, sentinels, _fields(json.loads(out.get("primary") or "[]"))


def tidy_sentinels(c: Cluster, remotes: dict[str, Remote]) -> None:
    """Each Sentinel's quorum made right for how many there are, and one that remembers a Valkey or Sentinel no longer
    in the settings told to forget it (SENTINEL RESET: one Sentinel at a time, waiting until it has found the rest
    again, so that they are never all relearning at once)."""
    valkeys, sentinels = {m.wg for m in c.of("valkey")}, {m.wg for m in c.of("sentinel")}
    knows = dict(zip([m.name for m in c.of("sentinel")], parallel(lambda r: sentinel_knows(c, r), on(remotes, c.of("sentinel")))))
    for m in c.of("sentinel"):
        r = remotes[m.name]
        replicas, others, primary = knows[m.name]
        if str(primary.get("quorum")) != str(quorum(c)):
            r.run(f"{sentinel_cli(c)} sentinel set texloom quorum {quorum(c)} >/dev/null")
        if replicas - valkeys or others - sentinels:
            say(f"  {m.name}: its Sentinel forgets {', '.join(sorted((replicas - valkeys) | (others - sentinels)))} (no longer in the settings)")
            r.run(f"{sentinel_cli(c)} sentinel reset texloom >/dev/null")
            t0 = time.monotonic()
            while time.monotonic() - t0 < 90:
                time.sleep(3)
                replicas, others, _ = sentinel_knows(c, r)
                if len(replicas) >= len(valkeys) - 1 and len(others) >= len(sentinels) - 1:
                    break
            else:
                raise Problem(f"{m.name}: its Sentinel hasn't found the other Valkeys and Sentinels again after forgetting")
