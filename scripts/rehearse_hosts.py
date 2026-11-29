#!/usr/bin/env python3
"""The deploy rehearsal on real machines: a cluster that deploy/cluster.py sets up from your settings on hosts rented
for an afternoon, checked and broken as the Docker lab (scripts/rehearse_deploy.py) does, timing each recovery.

What it needs: Debian 13 machines you can reach as root by SSH (or a user with sudo), a cluster.toml for them (and its
secrets/ beside it: the first `apply` makes them), the settings' name pointing at every door (each door gets its own
certificate), a bucket, and, for the backup step, [backup]. Nothing here is a real service's: use a name of its own,
a bucket of its own and an empty database (or one moved in from a copy), and delete the machines afterwards.

The apps it runs reach each door through an SSH tunnel to that door's nginx (so a door is chosen whatever DNS
says), over HTTPS with the door's real certificate; try real apps through the name yourself meanwhile.

    uv run --extra server python scripts/rehearse_hosts.py cluster.toml              # every step
    uv run --extra server python scripts/rehearse_hosts.py cluster.toml --skip apply  # the cluster set up already
    uv run --extra server python scripts/rehearse_hosts.py cluster.toml --only lose reboot

The steps, in order (each leaves the cluster well, or says it couldn't):

  apply    `plan`, then `apply` (timed), then `status`: every part well
  apps     an app through each door, each seeing every other's changes; a stored file put through one door and fetched
           through another
  backup   every relay begins a backup at once: one makes it (with [backup])
  lose     the machine holding the primaries (moved there first, if one machine can hold both) cut off: its private
           network and its doors' ports dropped, silently, as a machine that is gone, while apps edit through the
           others. Timed: a change passed on live, stored again, a new app joining. Then mended, and `status` well
  reboot   a machine rebooted (as unattended upgrades do): back and well, timed
  rotate   every secret changed while apps edit through two doors: they agree after, and `status` is well

A machine cut off is mended by deleting the nftables table `texloom_lab` (if the run stops partway: `nft delete table
inet texloom_lab` on it).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "deploy"))
import rehearse_deploy as lab_mod  # noqa: E402
from check_restore import App, add_line, text  # noqa: E402
from checklib import ROOT, check, summary  # noqa: E402
from fleet.machines import Remote, control_dir  # noqa: E402
from fleet.settings import Cluster, Machine, load, load_secrets  # noqa: E402
from rehearse_deploy import apps_agree, get_file, machine_status, put_file, say, show  # noqa: E402

from texloom import tls  # noqa: E402
from texloom.crypto import Keys  # noqa: E402

STEPS = ("apply", "apps", "backup", "lose", "reboot", "reboot-primaries", "update", "rotate")
TUNNEL_PORT = 18400  # + the door's place in the settings: this computer's end of the tunnel to its nginx
CUT = """nft -f - <<'EOF'
table inet texloom_lab {
  chain input { type filter hook input priority -10; policy accept; iifname "texloom" drop; tcp dport { 80, 443 } drop; }
  chain output { type filter hook output priority -10; policy accept; oifname "texloom" drop; }
}
EOF
"""
MEND = "nft delete table inet texloom_lab 2>/dev/null || true\n"


class Hosts:
    """The cluster's machines, as the Docker lab's are to its checks: on(m, script), url(door), tool(command)."""

    def __init__(self, c: Cluster, control: Path, tmp: Path):
        self.c, self.tmp, self.settings = c, tmp, c.path
        self.remotes = {m.name: Remote(c, m, control) for m in c.machines}
        self.doors = [m.name for m in c.of("door")]
        self.tunnels: dict[str, subprocess.Popen] = {}

    def on(self, m: str, script: str, check_: bool = False) -> subprocess.CompletedProcess:
        r = self.remotes[m]
        return subprocess.run(r.argv("bash -s"), input=script, capture_output=True, text=True, timeout=600, check=check_)

    def tool(self, command: str, *args: str, timeout: float = 3600) -> tuple[int, str, float]:
        t0 = time.monotonic()
        p = subprocess.run([sys.executable, str(ROOT / "deploy" / "cluster.py"), command, str(self.settings), *args],
                           capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout + p.stderr, time.monotonic() - t0

    def port(self, door: str) -> int:
        return TUNNEL_PORT + self.doors.index(door)

    def url(self, door: str) -> str:
        return f"https://{self.c.name}:{self.port(door)}"

    def open(self, door: str) -> None:
        """A tunnel from this computer to the door's nginx (opened again if it was closed: the door lost, rebooted)."""
        old = self.tunnels.get(door)
        if old is not None and old.poll() is None:
            return
        r = self.remotes[door]
        # (its own connection, not the tool's shared one: first given, an SSH option wins)
        self.tunnels[door] = subprocess.Popen(["ssh", "-o", "ControlMaster=no", "-o", "ControlPath=none", *r.opts,
                                               "-o", "ExitOnForwardFailure=yes", "-N", "-L",
                                               f"127.0.0.1:{self.port(door)}:127.0.0.1:443", r.target],
                                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", self.port(door)), timeout=1):
                return
            time.sleep(0.2)

    def close(self, door: str | None = None) -> None:
        for d in [door] if door else list(self.tunnels):
            if (t := self.tunnels.pop(d, None)) is not None:
                t.terminate()

    def well(self, seconds: float = 300) -> tuple[bool, str]:
        """`status` says every part is well, within `seconds`."""
        t0, out = time.monotonic(), ""
        while time.monotonic() - t0 < seconds:
            code, out, _ = self.tool("status")
            if code == 0:
                return True, out
            time.sleep(10)
        return False, out


def step_apply(h: Hosts) -> None:
    print("set up by the tool:")
    code, out, secs = h.tool("plan")
    check("`plan` says what it would do", code == 0, out[-1500:])
    show(out, 15)
    code, out, secs = h.tool("apply")
    check(f"`apply` sets up the cluster ({secs / 60:.1f} min)", code == 0, out[-2500:])
    show(out, 20)
    ok, out = h.well(120)
    check("and `status` says every part is well", ok, out[-1500:])
    show(out, 30)


async def step_apps(h: Hosts, keys: Keys) -> None:
    print("apps through every door:")
    for d in h.doors:
        h.open(d)
    check(f"an app through each door ({', '.join(h.doors)}) sees every other's changes",
          await apps_agree(h, keys, h.doors, "first"))
    data = b"a stored file, put through one door and fetched through another\n" * 1000
    bid = put_file(h.url(h.doors[0]), keys, data)
    check("a stored file put through one door is fetched through another", get_file(h.url(h.doors[-1]), keys, bid) == data)


async def step_backup(h: Hosts) -> None:
    print("backups:")
    relays = [m.name for m in h.c.of("relay")]
    # (how many backups there are, and how many minutes ago the last began)
    count = ("set -a; . /etc/texloom/backup.env; set +a; restic snapshots --json 2>/dev/null | python3 -c '"
             "import datetime, json, sys; s = json.load(sys.stdin); t = s[-1][\"time\"] if s else None; "
             "print(len(s), (datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(t)).total_seconds()"
             " // 60 if t else 9999)' || echo 0 9999")
    before = h.on(relays[0], count).stdout.split()
    await asyncio.gather(*(asyncio.to_thread(h.on, m, "systemctl start texloom-backup") for m in relays))
    after = h.on(relays[0], count).stdout.split()
    made = int(after[0]) - int(before[0])
    check(f"every relay begins a backup at once: one makes it ({made} new; none if one was made within the hour)",
          made == 1 or (made == 0 and float(after[1]) < 50), (before, after))
    out = h.on(relays[-1], "journalctl -u texloom-backup -n 3 --no-pager").stdout
    show(out, 3)


def primaries(out: str, m: str) -> list[str]:
    mine = machine_status(out, m)
    return [what for what, mark in (("PostgreSQL's primary", "postgresql up primary"), ("Valkey's primary", "role:master"))
            if mark in mine]


def move_primaries(h: Hosts, m: Machine) -> list[str]:
    """Both primaries moved to m, as the lab does (an operator would: patronictl switchover, SENTINEL FAILOVER)."""
    admin = (h.c.secrets_dir / "valkey-admin").read_text().strip()
    held: list[str] = []
    for _ in range(24):
        _, out, _ = h.tool("status")
        held = primaries(out, m.name)
        want = (["PostgreSQL's primary"] if m.has("postgresql") else []) + (["Valkey's primary"] if m.has("valkey") else [])
        if set(want) <= set(held):
            break
        if m.has("postgresql") and "PostgreSQL's primary" not in held:
            h.on(m.name, f"patronictl -c /etc/patroni/config.yml switchover --candidate {m.name} --force >/dev/null 2>&1 || true")
        if m.has("valkey") and "Valkey's primary" not in held:
            h.on(m.name, f"REDISCLI_AUTH='{admin}' valkey-cli --no-auth-warning -h 127.0.0.1 -p 26379 "
                         "sentinel failover texloom >/dev/null 2>&1 || true")
        time.sleep(5)
    return held


async def edit_until(writer: App, reader: App, t0: float, seconds: float = 180) -> tuple[float | None, float | None]:
    """A change a second through `writer`, until one reaches `reader` live and none waits to be stored."""
    live = stored = None
    n = 0
    while time.monotonic() - t0 < seconds and (live is None or stored is None):
        add_line(writer.r, f"probe {n}")
        n += 1
        await asyncio.sleep(1)
        now = time.monotonic() - t0
        if live is None and any(line.startswith("probe ") for line in text(reader.r).splitlines()):
            live = now
        if stored is None and not writer.r.outbox:
            stored = now
    return live, stored


async def edit_through(writer: App, reader: App, seconds: float, done=None) -> tuple[float, float]:
    """A change a second through `writer` for `seconds`: the longest any took to reach `reader` live, and the longest
    stretch with changes waiting to be stored (a machine restarting cleanly hands over at a moment of its own, so the
    whole time is watched rather than the first change through)."""
    sent: dict[str, float] = {}
    seen: set[str] = set()
    live = unstored = 0.0
    waiting_since = None
    t0, n = time.monotonic(), 0
    while time.monotonic() - t0 < seconds and not (done and done()):
        line = f"probe {n}"
        add_line(writer.r, line)
        sent[line] = time.monotonic()
        n += 1
        await asyncio.sleep(1)
        now = time.monotonic()
        for got in set(text(reader.r).splitlines()) & sent.keys() - seen:
            seen.add(got)
            live = max(live, now - sent[got])
        if writer.r.outbox:
            waiting_since = waiting_since or now
            unstored = max(unstored, now - waiting_since)
        else:
            waiting_since = None
    await asyncio.sleep(5)  # (the last ones' time to arrive)
    now = time.monotonic()
    for got in set(text(reader.r).splitlines()) & sent.keys() - seen:
        seen.add(got)
        live = max(live, now - sent[got])
    late = [now - t for line, t in sent.items() if line not in seen]  # (never arrived)
    return max([live, *late]), unstored


async def step_lose(h: Hosts, keys: Keys) -> None:
    print("a machine lost (cut off: its packets going nowhere):")
    target = next((m for m in h.c.machines if m.has("postgresql") and m.has("valkey") and m.has("door")), h.c.machines[0])
    held = move_primaries(h, target)
    survivors = [d for d in h.doors if d != target.name]
    if len(survivors) < 2:
        check("two other doors to edit through", False, survivors)
        return
    for d in survivors:
        h.open(d)
    writer, reader = (App(h.tmp / f"lose-{d}", keys, h.url(d)) for d in survivors[:2])
    await writer.start()
    await reader.start()
    h.on(target.name, CUT)
    t0 = time.monotonic()
    joined = None
    try:
        live, stored = await edit_until(writer, reader, t0)
        while joined is None and time.monotonic() - t0 < 240:
            if await apps_agree(h, keys, survivors[:2], f"after-{time.monotonic() - t0:.0f}"):
                joined = time.monotonic() - t0
    finally:
        await writer.stop()
        await reader.stop()
        _, out, _ = h.tool("status")
        h.on(target.name, MEND)
    say(f"{target.name} held {' and '.join(held) or 'neither primary'}; from its loss: a change reached another app live after "
        f"{live or 0:.0f} s, was stored again after {stored or 0:.0f} s; a new app joined after {joined or 0:.0f} s")
    check(f"apps through the other doors carry on: live after {live or 0:.0f} s, stored after {stored or 0:.0f} s, a newcomer "
          f"after {joined or 0:.0f} s", live is not None and stored is not None and joined is not None)
    show(machine_status(out, target.name), 10)
    ok, out = h.well(300)
    check(f"mended, {target.name} is taken in again: every part well", ok, out[-1500:])
    h.open(target.name)
    check("and apps through every door agree", await apps_agree(h, keys, h.doors, "mended"))


def booted(h: Hosts, m: str, t0: float) -> float | None:
    """Seconds from t0 until m's boot finished (checked: no ordering cycle, no unit failed); None if not in 10 min."""
    time.sleep(15)
    back, state = None, ""
    while back is None and time.monotonic() - t0 < 600:
        # (its boot finished: "running", or "degraded" with a unit failed; "starting" while one is still waited for)
        state = h.on(m, "timeout 20 systemctl is-system-running --wait 2>/dev/null; true").stdout.strip()
        if state in ("running", "degraded"):
            back = time.monotonic() - t0
        else:
            time.sleep(5)
    if back is None:
        why = h.on(m, "systemctl list-jobs --no-pager; journalctl -b --no-pager -t systemd | grep -A12 'ordering cycle'").stdout
        check(f"{m} rebooted: its boot finished within 10 min", False,
              (f"state {state!r}\n{why}" if state else "not back (a Docker container doesn't come back by itself)")[-2500:])
        return None
    cycles = h.on(m, "journalctl -b --no-pager -t systemd | grep -A12 'ordering cycle'; "
                     "systemctl --failed --no-legend --no-pager").stdout.strip()
    check(f"{m}'s boot: no ordering cycle, no unit failed", state == "running" and not cycles, cycles[-2500:])
    return back


async def step_reboot(h: Hosts, keys: Keys) -> None:
    print("a machine rebooted:")
    m = h.c.machines[-1].name
    h.close(m)
    h.on(m, "systemd-run --on-active=2 systemctl reboot >/dev/null")
    t0 = time.monotonic()
    back = booted(h, m, t0)
    if back is None:
        return
    ok, out = h.well(300)
    check(f"{m} rebooted: back after {back:.0f} s, every part well after {time.monotonic() - t0:.0f} s", ok, out[-1500:])
    for d in h.doors:  # (its own again, and the others' if no earlier step opened them: --only reboot)
        h.open(d)
    check("and apps through every door agree", await apps_agree(h, keys, h.doors, "rebooted"))


async def step_reboot_primaries(h: Hosts, keys: Keys) -> None:
    """The machine holding both primaries rebooted, as a night's update would: shut down cleanly (Patroni and the
    Sentinels can hand over at once), while apps edit through the other doors."""
    print("the machine holding both primaries rebooted:")
    target = next((m for m in h.c.machines if m.has("postgresql") and m.has("valkey") and m.has("door")), h.c.machines[0])
    held = move_primaries(h, target)
    survivors = [d for d in h.doors if d != target.name]
    for d in survivors:
        h.open(d)
    writer, reader = (App(h.tmp / f"reboot-{d}", keys, h.url(d)) for d in survivors[:2])
    await writer.start()
    await reader.start()
    h.close(target.name)
    h.on(target.name, "systemd-run --on-active=1 systemctl reboot >/dev/null")
    t0 = time.monotonic()
    try:
        live, unstored = await edit_through(writer, reader, 90)
    finally:
        await writer.stop()
        await reader.stop()
    say(f"{target.name} held {' and '.join(held) or 'neither primary'}; editing through its reboot (90 s): the slowest change "
        f"reached another app after {live:.0f} s, and changes waited to be stored for {unstored:.0f} s at most")
    check(f"apps through the other doors carry on: slowest live {live:.0f} s, stores waited {unstored:.0f} s at most",
          live < 60 and unstored < 60)
    back = booted(h, target.name, t0)
    if back is None:
        return
    ok, out = h.well(300)
    check(f"{target.name} back after {back:.0f} s, every part well after {time.monotonic() - t0:.0f} s", ok, out[-1500:])
    for d in h.doors:
        h.open(d)
    check("and apps through every door agree", await apps_agree(h, keys, h.doors, "rebooted-primaries"))


async def step_update(h: Hosts, keys: Keys) -> None:
    """An update as it is done (`apply` from this checkout: each relay reinstalled, the first, then the rest at once),
    while apps edit through two doors: the longest any change waited."""
    print("an update (apply) while apps edit:")
    two = h.doors[:2]
    for d in two:
        h.open(d)
    writer, reader = (App(h.tmp / f"update-{d}", keys, h.url(d)) for d in two)
    await writer.start()
    await reader.start()
    applied = asyncio.create_task(asyncio.to_thread(h.tool, "apply"))
    try:
        live, unstored = await edit_through(writer, reader, 3600, done=applied.done)
    finally:
        await writer.stop()
        await reader.stop()
    code, out, secs = await applied
    check(f"`apply` updates every relay ({secs / 60:.1f} min)", code == 0, out[-2500:])
    say(f"editing through it: the slowest change reached the other app after {live:.0f} s; changes waited to be stored "
        f"for {unstored:.0f} s at most")
    check(f"apps carry on through an update: slowest live {live:.0f} s, stores waited {unstored:.0f} s at most",
          live < 30 and unstored < 30)
    for d in h.doors:  # (the others' too, if no earlier step opened them: --only update)
        h.open(d)
    check("and apps through every door agree", await apps_agree(h, keys, h.doors, "updated"))


async def step_rotate(h: Hosts, keys: Keys) -> None:
    print("every secret changed (rotate):")
    two = h.doors[:2]
    for d in two:
        h.open(d)
    apps = [App(h.tmp / f"rotate-{d}", keys, h.url(d)) for d in two]
    for a in apps:
        await a.start()
    stop = asyncio.Event()

    async def keep_editing(a: App, d: str) -> None:
        n = 0
        while not stop.is_set():
            add_line(a.r, f"while rotating, through {d}, {n}")
            n += 1
            await asyncio.sleep(2)
    editing = [asyncio.create_task(keep_editing(a, d)) for a, d in zip(apps, two)]
    try:
        code, out, secs = await asyncio.to_thread(h.tool, "rotate")
    finally:
        stop.set()
        await asyncio.gather(*editing)
        for a in apps:
            await a.stop()
    check(f"`rotate` changes every secret ({secs / 60:.1f} min)", code == 0, out[-2500:])
    show(out, 15)
    ok, out = h.well(120)
    check("every part well after", ok, out[-1500:])
    check("apps that kept editing meanwhile, and a newcomer, all agree", await apps_agree(h, keys, two, "rotated"))


async def run(h: Hosts, steps: list[str]) -> None:
    keys = Keys.generate()
    for s in steps:
        if s == "apply":
            step_apply(h)
        elif s == "apps":
            await step_apps(h, keys)
        elif s == "backup":
            if h.c.backup:
                await step_backup(h)
            else:
                say("no [backup] in the settings: skipped")
        elif s == "lose":
            await step_lose(h, keys)
        elif s == "reboot":
            await step_reboot(h, keys)
        elif s == "reboot-primaries":
            await step_reboot_primaries(h, keys)
        elif s == "update":
            await step_update(h, keys)
        elif s == "rotate":
            await step_rotate(h, keys)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("settings", type=Path, help="the cluster's settings (cluster.toml)")
    ap.add_argument("--only", nargs="+", choices=STEPS, help="just these steps")
    ap.add_argument("--skip", nargs="+", choices=STEPS, default=[], help="all but these")
    ap.add_argument("--ca", type=Path, help="trust this CA for the doors' certificates (a test CA's, e.g. Let's Encrypt's "
                                            "staging roots, or the Docker lab's Pebble)")
    ap.add_argument("--log", type=Path, help="write the apps' own log here, with times (what they tried, and when)")
    a = ap.parse_args()
    if a.log:
        logging.basicConfig(filename=a.log, level=logging.INFO, format="%(asctime)s.%(msecs)03d %(name)s %(message)s",
                            datefmt="%H:%M:%S")
    steps = [s for s in (a.only or STEPS) if s not in a.skip]
    c = load(a.settings.resolve())
    load_secrets(c, make="apply" in steps)
    ctx = ssl.create_default_context(cafile=str(a.ca)) if a.ca else ssl.create_default_context()
    lab_mod.TLS = ctx  # (put_file and get_file's)
    tls._context = ctx  # (the apps')
    real = socket.getaddrinfo

    def resolve(host, *args, **kw):  # the name, from here, is this computer's end of a tunnel to a door
        return real("127.0.0.1" if host == c.name else host, *args, **kw)
    socket.getaddrinfo = resolve
    with control_dir() as control, tempfile.TemporaryDirectory(prefix="texloom-hosts-") as tmp:
        h = Hosts(c, Path(control), Path(tmp))
        try:
            asyncio.run(run(h, steps))
        finally:
            h.close()
            for m in c.machines:  # (a machine cut off by a run that stopped partway)
                with contextlib.suppress(Exception):
                    h.on(m.name, MEND)
    return summary("real machines")


if __name__ == "__main__":
    sys.exit(main())
