"""Packages, and the machines' private network: WireGuard between them, and the firewall."""

from __future__ import annotations

from .common import PORTS, WG, say
from .machines import File, Remote, packages, put_script
from .settings import Cluster, Machine


def wg_conf(c: Cluster, m: Machine) -> File:
    peers = "".join(f"\n[Peer]\n# {o.name}\nPublicKey = {o.pubkey}\nEndpoint = {o.address}:{c.wg_port}\n"
                    f"AllowedIPs = {o.wg}/32\nPersistentKeepalive = 25\n" for o in c.machines if o is not m)
    return File(f"/etc/wireguard/{WG}.conf",
                f"# Written by deploy/cluster.py: the cluster's private network. Changes here are replaced.\n[Interface]\n"
                f"Address = {m.wg}/{c.subnet.prefixlen}\nListenPort = {c.wg_port}\nPostUp = wg set %i private-key /etc/wireguard/{WG}.key\n"
                + peers, "600")


def firewall(c: Cluster, m: Machine) -> File:
    ports = ", ".join(map(str, PORTS))
    if c.firewall == "strict":
        ssh = m.facts.get("ssh_port") or "22"
        chain = (f"        type filter hook input priority 0; policy drop;\n"
                 f"        ct state established,related accept\n        iif lo accept\n        iifname \"{WG}\" accept\n"
                 f"        meta l4proto {{ icmp, ipv6-icmp }} accept\n        tcp dport {{ {ssh}, 80, 443 }} accept\n"
                 f"        udp dport {c.wg_port} accept\n")
    elif c.firewall == "ports":  # only TeXLoom's own ports are closed to everything but WireGuard and this machine
        chain = (f"        type filter hook input priority 0; policy accept;\n"
                 f"        iif lo accept\n        iifname \"{WG}\" accept\n        tcp dport {{ {ports} }} drop\n")
    else:  # off: nothing closed, but the private addresses stay private (Linux would take a packet for one from any
        # neighbour on another interface, and the parts behind them ask for no password inside WireGuard)
        chain = (f"        type filter hook input priority 0; policy accept;\n"
                 f"        ip daddr {c.subnet} iifname != {{ \"lo\", \"{WG}\" }} drop\n")
    return File("/etc/texloom/firewall.nft",
                "# Written by deploy/cluster.py (network.firewall = \"%s\"). Only this table is TeXLoom's: others are left alone.\n"
                "table inet texloom\ndelete table inet texloom\ntable inet texloom {\n    chain input {\n%s    }\n}\n"
                % (c.firewall, chain))

# Early in the boot, before any network (as Debian's nftables.service): without DefaultDependencies=no it would wait for
# basic.target, after sysinit.target, which cloud-init's network stage is part of, and that waits for the network: a
# loop systemd breaks by dropping one of its jobs (seen: cloud-init's, its boot never finished; it may as well drop this)
FIREWALL_UNIT = """[Unit]
Description=TeXLoom's firewall table (deploy/cluster.py)
DefaultDependencies=no
Wants=network-pre.target
Before=network-pre.target shutdown.target
Conflicts=shutdown.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/texloom/firewall.nft
ExecStop=/usr/sbin/nft delete table inet texloom

[Install]
WantedBy=sysinit.target
"""


def step_base(c: Cluster, r: Remote) -> None:
    """Packages (with no service started by installing it), and this machine's WireGuard key."""
    m = r.m
    missing = [p for p in packages(c, m) if p not in m.facts["installed"]]
    plain = [p for p in missing if not p.startswith("prometheus")]
    script = ""
    if missing:
        say(f"  {m.name}: installing {' '.join(missing)}")
        script += """
mkdir -p /etc/postgresql-common
grep -qs '^create_main_cluster' /etc/postgresql-common/createcluster.conf || echo 'create_main_cluster = false' >> /etc/postgresql-common/createcluster.conf
printf '#!/bin/sh\\nexit 101\\n' > /usr/sbin/policy-rc.d && chmod +x /usr/sbin/policy-rc.d
trap 'rm -f /usr/sbin/policy-rc.d' EXIT
apt-get update -qq
[ -z "%s" ] || apt-get install -y -qq -o Dpkg::Options::=--force-confold %s >/dev/null
[ -z "%s" ] || apt-get install -y -qq --no-install-recommends -o Dpkg::Options::=--force-confold %s >/dev/null
apt-get clean  # (the packages' files, kept by apt after installing: some 200 MB)
# (the packages' own services: TeXLoom's are its own units)
# (and Prometheus's, which would listen on every address until the monitoring step sets them up: that starts them)
for s in etcd valkey-server valkey-sentinel patroni prometheus prometheus-alertmanager; do systemctl disable -q --now $s 2>/dev/null || true; done
""" % (" ".join(plain), " ".join(plain), " ".join(set(missing) - set(plain)), " ".join(set(missing) - set(plain)))
    script += f"""
install -d -m 700 /etc/wireguard
[ -f /etc/wireguard/{WG}.key ] || (umask 077 && wg genkey > /etc/wireguard/{WG}.key)
echo "pubkey=$(wg pubkey < /etc/wireguard/{WG}.key)"
"""
    for line in r.run(script).splitlines():
        if line.startswith("pubkey="):
            m.pubkey = line.split("=", 1)[1]


def step_network(c: Cluster, r: Remote) -> None:
    m = r.m
    files = [wg_conf(c, m)]
    files += [firewall(c, m), File("/etc/systemd/system/texloom-firewall.service", FIREWALL_UNIT)]
    r.run(put_script(files) + f"""
systemctl daemon-reload
if systemctl is-active -q wg-quick@{WG}; then
  wg syncconf {WG} <(wg-quick strip {WG} | sed "/^.Interface.$/a PrivateKey = $(cat /etc/wireguard/{WG}.key)")
else systemctl enable -q --now wg-quick@{WG}; fi
systemctl reenable -q texloom-firewall && systemctl restart texloom-firewall  # (reenable: an earlier one was
# wanted by multi-user.target)
""")


def wait_network(c: Cluster, r: Remote) -> None:
    """Every other machine answers through WireGuard."""
    others = " ".join(o.wg for o in c.machines if o is not r.m)
    if not others:
        return
    r.run(f"""
for i in $(seq 60); do
  ok=1; for h in {others}; do ping -c1 -W1 $h >/dev/null 2>&1 || ok=0; done
  [ $ok = 1 ] && exit 0; sleep 1
done
echo "can't reach every machine through WireGuard ({others}): check that UDP port {c.wg_port} is open between them" >&2; exit 1
""")
