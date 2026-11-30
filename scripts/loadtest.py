#!/usr/bin/env python3
"""Load test for the relay: what breaks first, and at what size.

Starts its own throwaway `texloom-server` on this machine with an empty database, and drives it
with simulated clients speaking the real protocol from several processes. It can't be pointed at
another server. Results depend heavily on the machine: for real capacity, run it on one like
the server you plan to use.

  uv run python scripts/loadtest.py all          # every scenario, about 15 minutes
  uv run python scripts/loadtest.py rooms files  # just these
  uv run python scripts/loadtest.py browser --people 30 --seconds 180
                                                 # a crowded project for a real browser to join

Several relays (needs Docker and PostgreSQL's programs): relays on this machine sharing a throwaway PostgreSQL and
a Valkey in Docker, each project's people spread over them, so that everything they send each other crosses the
bus. The spread scenarios compare one relay alone with --relays of them, at the same load:

  uv run --extra server python scripts/loadtest.py spread spread-room p2p --relays 3

A server already running (a cluster, or one server set up by deploy/install.sh), from a machine of its own near it
(idle, rooms, one-room, files, catchup): each project's people spread over its doors, each door reached at its own address
under the server's name (so its certificate holds), and, with --ssh, each machine's CPU and its relay's memory read
over SSH. Its doors limit connections per address: exempt the load machine's address for the test. (A certificate
from Let's Encrypt's staging server: SSL_CERT_FILE=its root's file.)

  python3 scripts/loadtest.py rooms one-room catchup --server https://app.example.org --doors 192.0.2.1,192.0.2.2 \
      --ssh root@192.0.2.1,root@192.0.2.2

LOADTEST_PROFILE=DIR runs the (first) relay under cProfile, writing its profile into DIR when it stops.
"""
import argparse
import asyncio
import contextlib
import json
import multiprocessing as mp
import os
import random
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from base64 import urlsafe_b64decode, urlsafe_b64encode
from hashlib import sha256
from pathlib import Path

import aiohttp
import aiohttp.abc
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import testdb  # noqa: E402  (a throwaway database for the server)
try:
    from texloom import __version__ as VERSION
except ImportError:
    VERSION = "9999"
HELLO = {"t": "hello", "since": 0, "v": VERSION}  # (a server with --min-version refuses a hello naming no version)
KiB, MiB = 1 << 10, 1 << 20
MAX_SAMPLES = 40_000  # per process and kind of latency
TOO_SLOW_MS = 200  # a step fails if the slowest 5% of edits take longer than this to arrive
CATCHUP_TOO_SLOW_MS = 2000  # (catchup) or the slowest 5% of catch-ups take longer than this
REMOTE = ("idle", "rooms", "one-room", "files", "catchup")  # the scenarios that can drive a server already running


def b64e(b: bytes) -> str:
    return urlsafe_b64encode(b).rstrip(b"=").decode()


def b64d(s: str) -> bytes:
    return urlsafe_b64decode(s + "=" * (-len(s) % 4))


def new_project() -> dict:
    sk = Ed25519PrivateKey.generate()
    pub = sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return {"project": b64e(pub), "seed": sk.private_bytes_raw().hex()}


def stamped(size: int) -> bytes:
    """Opaque to the relay, like ciphertext: the send time, then random bytes."""
    return struct.pack(">d", time.monotonic()) + os.urandom(size - 8)


def stamp_of(d: str) -> float:
    return struct.unpack(">d", b64d(d[:12])[:8])[0]


def percentile(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    return sorted(values)[min(len(values) - 1, int(len(values) * p))]


# ---------------------------------------------------------------------------------------
# simulated clients (one process per worker)
# ---------------------------------------------------------------------------------------
class Stats:
    def __init__(self):
        self.sent = self.delivered = self.errors = self.dropped = self.refused = self.retried = 0
        self.why: dict[str, int] = {}
        self.edit: list[float] = []
        self.ack: list[float] = []
        self.quiet: list[float] = []
        self.logs: list[float] = []  # when catch-up replies arrived
        self.joins: list[float] = []
        self.transfer = 0.0
        self.p2p: list[float] = []  # how long a peer-to-peer piece took to arrive
        self.p2p_bytes = 0  # bytes of it that arrived in the measured window
        self.catchups: list[float] = []  # how long a catch-up took, from connecting to its last page
        self.catchup_n = self.catchup_bytes = self.catchup_failed = 0

    def sample(self, into: list[float], ms: float) -> None:
        if len(into) < MAX_SAMPLES:
            into.append(ms)
        elif random.random() < 0.05:
            into[random.randrange(MAX_SAMPLES)] = ms


async def reader(ws, spec: dict, c: dict, st: Stats, pending: dict) -> None:
    frm, to = spec["from"], spec["to"]
    async for m in ws:
        if m.type != aiohttp.WSMsgType.TEXT:
            continue
        msg = json.loads(m.data)
        kind = msg.get("t")
        now = time.monotonic()
        if kind == "up":
            sent = stamp_of(msg["d"])
            if frm <= sent < to:
                st.delivered += 1
                st.sample(st.edit, (now - sent) * 1e3)
        elif kind == "ack":
            sent = pending.pop(msg.get("id"), None)
            if sent is not None:
                st.sample(st.ack, (now - sent) * 1e3)
        elif kind == "aw" and c.get("probe"):
            sent = stamp_of(msg["d"])
            if frm <= sent < to:
                st.sample(st.quiet, (now - sent) * 1e3)
        elif kind == "p2p":
            sent = stamp_of(msg["d"])
            if frm <= sent < to:
                st.p2p_bytes += len(msg["d"]) * 3 // 4
                st.sample(st.p2p, (now - sent) * 1e3)
        elif kind == "err":
            st.refused += 1
            why = f"refused: {msg.get('code') or msg.get('m') or '?'}"
            st.why[why] = st.why.get(why, 0) + 1
    if time.monotonic() < spec["stop"]:
        st.dropped += 1


async def paced(rate: float, spec: dict, send) -> None:
    gap = 1 / rate
    due = spec["start"] + random.random() * gap
    while True:
        await asyncio.sleep(max(0, due - time.monotonic()))
        if time.monotonic() >= spec["to"]:
            return
        await send()
        due += gap
        due = max(due, time.monotonic() - 1)  # fallen behind: carry on, don't burst


async def client(http, spec: dict, c: dict, st: Stats) -> None:
    sk = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(c["seed"]))
    ws, wait = None, 0.5
    while ws is None:  # as the web app does when a connection attempt fails
        try:
            ws = await http.ws_connect(f"{c.get('url') or spec['url']}/ws/{c['project']}", max_msg_size=32 * MiB)
            await ws.send_json(HELLO)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            ws = None
            st.retried += 1
            st.why[type(e).__name__ + ": " + str(e)[:70]] = st.why.get(type(e).__name__ + ": " + str(e)[:70], 0) + 1
            if time.monotonic() + wait > spec["start"]:
                st.errors += 1
                return
            await asyncio.sleep(wait)
            wait *= 1.5
    pending: dict[str, float] = {}
    count = [0]

    async def edit():
        data = stamped(80)
        count[0] += 1
        sid = str(count[0])
        if spec["from"] <= time.monotonic() < spec["to"]:
            st.sent += c["others"]
            pending[sid] = time.monotonic()
        await ws.send_json({"t": "up", "id": sid, "d": b64e(data), "s": b64e(sk.sign(b"upd:" + data))})

    async def cursor():
        await ws.send_json({"t": "aw", "d": b64e(stamped(60))})

    async def piece():  # a large peer-to-peer message to the room (as an app sends a file, a piece at a time)
        await ws.send_str(json.dumps({"t": "p2p", "d": b64e(stamped(c["p2p"]))}))

    jobs = [asyncio.create_task(reader(ws, spec, c, st, pending))]
    try:
        senders = []
        if c.get("edits"):
            senders.append(paced(c["edits"], spec, edit))
        if c.get("cursors"):
            senders.append(paced(c["cursors"], spec, cursor))
        if c.get("p2p"):
            senders.append(paced(c["p2p_rate"], spec, piece))
        await asyncio.gather(*senders)
        await asyncio.sleep(max(0, spec["stop"] - time.monotonic()))
    except (ConnectionError, aiohttp.ClientError, RuntimeError):
        st.errors += 1
    finally:
        await ws.close()
        for j in jobs:
            j.cancel()


async def returning(http, spec: dict, c: dict, st: Stats) -> None:
    """A client that reconnects when it's cut off, backing off as the web app does."""
    backoff = 1.0
    while time.monotonic() < spec["stop"]:
        try:
            async with http.ws_connect(f"{spec['url']}/ws/{c['project']}", max_msg_size=32 * MiB) as ws:
                await ws.send_json(HELLO)
                async for m in ws:
                    if m.type == aiohttp.WSMsgType.TEXT and json.loads(m.data).get("t") == "log":
                        st.logs.append(time.monotonic())
                        backoff = 1.0
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            st.errors += 1
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 30)


async def joiner(http, spec: dict, project: str, st: Stats) -> None:
    await asyncio.sleep(max(0, spec["from"] + 1 - time.monotonic()))
    t0 = time.monotonic()
    try:
        async with http.ws_connect(f"{spec['url']}/ws/{project}", max_msg_size=32 * MiB) as ws:
            await ws.send_json(HELLO)
            async for m in ws:
                if m.type == aiohttp.WSMsgType.TEXT and json.loads(m.data).get("t") == "log":
                    st.joins.append((time.monotonic() - t0) * 1e3)
                    return
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        st.errors += 1


def blob_id() -> str:
    return os.urandom(16).hex()


async def put_blob(http, url: str, room: dict, data: bytes, st: Stats, bid: str | None = None) -> str:
    bid = bid or blob_id()
    sk = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(room["seed"]))
    async with http.put(f"{url}/blob/{room['project']}/{bid}", data=data,
                        headers={"X-Sig": b64e(sk.sign(f"blob:{bid}:".encode() + data))}) as r:
        if r.status >= 300:
            st.errors += 1
    return bid


async def transfer(http, spec: dict, st: Stats) -> None:
    job = spec["transfer"]
    body = os.urandom(job["size"])
    made = []
    if job["kind"] == "get":
        made = [await put_blob(http, spec["url"], job["room"], body, st)]
    await asyncio.sleep(max(0, spec["from"] + 1 - time.monotonic()))
    t0 = time.monotonic()

    async def get():
        async with http.get(f"{spec['url']}/blob/{job['room']['project']}/{made[0]}") as r:
            await r.read()
            if r.status >= 300:
                st.errors += 1

    if job["kind"] == "get":
        await asyncio.gather(*(get() for _ in range(job["count"])))
    else:
        await asyncio.gather(*(put_blob(http, spec["url"], job["room"], os.urandom(16) + body[16:], st) for _ in range(job["count"])))
    st.transfer = time.monotonic() - t0


class OneAddress(aiohttp.abc.AbstractResolver):
    """A server's name resolved to one of its doors (--doors): the name stays in the request and the TLS handshake."""

    def __init__(self, ip: str):
        self.ip = ip

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> list[dict]:
        return [{"hostname": host, "host": self.ip, "port": port, "family": socket.AF_INET6 if ":" in self.ip else socket.AF_INET,
                 "proto": 0, "flags": socket.AI_NUMERICHOST}]

    async def close(self) -> None:
        pass


async def sessions_for(stack: contextlib.AsyncExitStack, spec: dict) -> list:
    """An HTTP session for each door (--doors), or one."""
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=30)
    return [await stack.enter_async_context(aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(limit=0, **({"resolver": OneAddress(ip)} if ip else {})), timeout=timeout))
        for ip in (spec.get("doors") or [None])]


async def catch_up(http, url: str, project: str) -> int:
    """Opens a project as an app does with nothing of it yet (since 0) and reads its whole log, a page at a time.
    Returns the bytes received."""
    got = 0
    async with http.ws_connect(f"{url}/ws/{project}", max_msg_size=64 * MiB) as ws:
        await ws.send_json(HELLO)
        async for m in ws:
            if m.type != aiohttp.WSMsgType.TEXT:
                continue
            msg = json.loads(m.data)
            if msg.get("t") in ("log", "logmore"):
                got += len(m.data)
                if not msg.get("more"):
                    return got
            elif msg.get("t") == "err":
                raise RuntimeError(f"refused: {msg.get('code') or msg.get('m') or '?'}")
    raise ConnectionError("closed before its catch-up ended")


async def catchers(sessions: list, spec: dict, st: Stats) -> None:
    """Catch-ups begun at a steady rate (spec["catchups"]), each of a project picked at random."""
    job, tasks = spec["catchups"], set()

    async def one():
        t0 = time.monotonic()
        measured = spec["from"] <= t0 < spec["to"]
        try:
            got = await catch_up(random.choice(sessions), spec["url"], random.choice(job["projects"]))
            if measured:
                st.catchup_n += 1
                st.catchup_bytes += got
                st.sample(st.catchups, (time.monotonic() - t0) * 1e3)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, RuntimeError) as e:
            if measured:
                st.catchup_failed += 1
                why = "catch-up: " + (type(e).__name__ + ": " + str(e))[:80]
                st.why[why] = st.why.get(why, 0) + 1

    async def begin():
        t = asyncio.create_task(one())
        tasks.add(t)
        t.add_done_callback(tasks.discard)

    await paced(job["rate"], spec, begin)
    if tasks:
        await asyncio.wait(tasks, timeout=max(1.0, spec["stop"] - time.monotonic()) + 10)


async def run_clients(spec: dict) -> dict:
    st = Stats()
    async with contextlib.AsyncExitStack() as stack:
        sessions = await sessions_for(stack, spec)
        http = sessions[0]
        run = returning if spec.get("returning") else client
        jobs = [run(sessions[c.get("door", 0) % len(sessions)], spec, c, st) for c in spec["clients"]]
        if spec.get("transfer"):
            jobs.append(transfer(http, spec, st))
        if spec.get("joiners"):
            jobs += [joiner(http, spec, spec["joiners"]["project"], st) for _ in range(spec["joiners"]["n"])]
        if spec.get("catchups"):
            jobs.append(catchers(sessions, spec, st))
        wall, cpu = time.monotonic(), time.process_time()
        try:
            await asyncio.wait_for(asyncio.gather(*jobs), timeout=max(1.0, spec["stop"] - time.monotonic()) + 15)
        except asyncio.TimeoutError:
            pass
        out = vars(st)
        out["busy"] = (time.process_time() - cpu) / max(0.001, time.monotonic() - wall)
    return out


def worker(spec: dict, results) -> None:
    try:
        results.put(asyncio.run(run_clients(spec)))
    except BaseException as e:  # noqa: BLE001 - the parent must always get an answer
        results.put({"crash": repr(e)})


# ---------------------------------------------------------------------------------------
# the server under test
# ---------------------------------------------------------------------------------------
class Server:
    """One relay, or several (`relays`) on consecutive ports sharing a PostgreSQL and the bus `bus`."""

    def __init__(self, port: int, static: Path | None = None, relays: int = 1, bus: "Valkey | None" = None,
                 postgresql: bool = False, grouped: bool = False):
        self.dir = Path(tempfile.mkdtemp(prefix="texloom-loadtest-"))
        self.port, self.static = port, static
        self.relays, self.bus = relays, bus
        self.grouped = grouped  # each project's people on one relay (as a front door hashing the project would send them)
        self.kind = "postgresql" if bus or postgresql else testdb.KIND
        self.database = ""  # a throwaway database in self.dir/db (scripts/testdb.py), started by db()
        self.procs: list[subprocess.Popen] = []
        self.urls = [f"http://127.0.0.1:{port + i}" for i in range(relays)]
        self.url = self.urls[0]

    @property
    def proc(self) -> subprocess.Popen | None:
        return self.procs[0] if self.procs else None

    def db(self) -> str:
        """The server's database (started on first use): PostgreSQL for several relays."""
        if not self.database:
            self.database = testdb.start(self.dir / "db", self.kind)
        return self.database

    def sql(self, query: str, *args):
        """One value from the server's database."""
        from server.db import connect

        async def ask():
            c = await connect(self.db())
            try:
                return await c.fetchval(query, *args)
            finally:
                await c.close()
        return asyncio.run(ask())

    def preload(self, projects: int) -> None:
        """Projects already stored, as many owners as a real server would have."""
        from server.files import FolderFiles
        from server.store import Store

        async def fill():
            store = await Store.open(self.db(), FolderFiles(self.dir / "files"), self.dir)
            now = time.time()
            async with store.tx() as c:
                await c.executemany("INSERT INTO projects(project, created, owner, seen) VALUES ($1,$2,$3,$4)",
                                    [(f"{i:043d}", now, f"code{i // 3}", now) for i in range(projects)])
                await c.executemany("INSERT INTO log(project, seq, snap, data, sig, h) VALUES ($1,1,false,$2,$3,$4)",
                                    [(f"{i:043d}", os.urandom(300), b"s" * 64, sha256(str(i).encode()).digest()) for i in range(projects)])
                await c.executemany("INSERT INTO head(project, seq) VALUES ($1,1)", [(f"{i:043d}",) for i in range(projects)])
            await store.close()
        asyncio.run(fill())

    def start(self) -> float:
        """Returns how long the server (every relay) took to come up."""
        exe = Path(sys.executable).parent / "texloom-server"
        if self.bus:
            self.bus.flush()  # (nothing left from the last server)
        t0 = time.monotonic()
        for i, url in enumerate(self.urls):
            data = self.dir / f"relay{i}" if self.relays > 1 else self.dir
            data.mkdir(exist_ok=True)
            prof = os.environ.get("LOADTEST_PROFILE")  # a folder: relay 0 runs under cProfile, its profile written there at exit
            run = [sys.executable, "-m", "cProfile", "-o", f"{prof}/relay-{time.time():.0f}.prof", "-m", "server.cli"] if prof and i == 0 else [str(exe)]
            args = [*run, "--config", "/dev/null", "--host", "127.0.0.1", "--port", str(self.port + i), "--database", self.db(),
                    "--data", str(data), "--files", str(self.dir / "files"), "--default-allowance", "unlimited",
                    "--min-free", "0", "--project-max-bytes", "unlimited", *(["--bus", self.bus.url] if self.bus else [])]
            if self.static:
                args += ["--static", str(self.static)]
            self.procs.append(subprocess.Popen(args, cwd=ROOT, stdout=subprocess.DEVNULL,
                                               stderr=(self.dir / f"server{i}.log").open("ab")))
            while True:
                if time.monotonic() - t0 > 120:
                    raise RuntimeError("the server didn't start: see " + str(self.dir / f"server{i}.log"))
                try:
                    urllib.request.urlopen(f"{url}/api/health", timeout=1).read()
                    break
                except OSError:
                    time.sleep(0.02)
        return time.monotonic() - t0

    def stop(self) -> float:
        """Returns how long the server (every relay) took to exit."""
        t0 = time.monotonic()
        for proc in self.procs:
            proc.terminate()
        for proc in self.procs:
            try:
                proc.wait(100)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.procs = []
        return time.monotonic() - t0

    def close(self) -> None:
        self.stop()
        if self.database:
            testdb.stop(self.dir / "db", self.kind)
        shutil.rmtree(self.dir, ignore_errors=True)

    def usage(self) -> tuple[float, float]:
        """CPU seconds so far, and memory in MB, of every relay together."""
        each = self.usage_each()
        return sum(c for c, _ in each), sum(m for _, m in each)

    def usage_each(self) -> list[tuple[float, float]]:
        return [self._usage(p.pid) for p in self.procs]

    @staticmethod
    def _usage(pid: int) -> tuple[float, float]:
        """CPU seconds so far, and memory in MB, of one process."""
        if Path(f"/proc/{pid}/stat").exists():
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            tick = os.sysconf("SC_CLK_TCK")
            return (int(fields[11]) + int(fields[12])) / tick, int(fields[21]) * os.sysconf("SC_PAGE_SIZE") / MiB
        out = subprocess.run(["ps", "-o", "time=", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout.split()
        secs = 0.0
        for part in out[0].split(":"):
            secs = secs * 60 + float(part)
        return secs, int(out[1]) / 1024


class Remote:
    """A server already running (--server), with its doors' addresses (--doors) and, to watch its machines, SSH to
    them (--ssh): each machine's CPU (all of it: relay, database, bus, nginx) and its relay's memory."""
    bus = None
    sample_every = 1.0  # (each reading is an SSH round trip to every machine)

    def __init__(self, a):
        self.url = a.server.rstrip("/")
        self.doors = [d.strip() for d in a.doors.split(",") if d.strip()] if a.doors else []
        self.urls = [self.url] * max(1, len(self.doors))  # (which door: the client's "door", by the same index)
        self.ssh = [h.strip() for h in a.ssh.split(",") if h.strip()] if a.ssh else []
        self.ssh_opts = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "ControlMaster=auto", "-o", f"ControlPath={tempfile.gettempdir()}/lt-%C",
                         "-o", "ControlPersist=300", *(["-i", a.ssh_key] if a.ssh_key else [])]

    def start(self) -> float:
        return 0.0

    def stop(self) -> float:
        return 0.0

    def close(self) -> None:
        pass

    def usage(self) -> tuple[float, float]:
        each = self.usage_each()
        return sum(c for c, _ in each), sum(m for _, m in each)

    def usage_each(self) -> list[tuple[float, float]]:
        """Each machine's busy CPU seconds so far, and its relay's memory in MB."""
        if not self.ssh:
            return []
        read = "head -1 /proc/stat; getconf CLK_TCK; ps -C texloom-server -o rss= | awk '{s+=$1} END {print s+0}'"
        procs = [subprocess.Popen(["ssh", *self.ssh_opts, h, read], stdout=subprocess.PIPE, text=True) for h in self.ssh]
        out = []
        for p in procs:
            lines = p.communicate(timeout=30)[0].split("\n")
            cpu = [int(x) for x in lines[0].split()[1:]]  # user nice system idle iowait irq softirq steal ...
            busy = cpu[0] + cpu[1] + cpu[2] + cpu[5] + cpu[6] + (cpu[7] if len(cpu) > 7 else 0)
            out.append((busy / int(lines[1]), int(lines[2]) / 1024))
        return out


def serve(a, **kw):
    """The server under test: one started here, or the one --server names."""
    return Remote(a) if a.server else Server(a.port, **kw)


def here_cpu() -> tuple[int, int, int] | None:
    """This machine's CPU so far, in ticks (Linux only): busy, stolen (a shared host serving its other guests), and all."""
    try:
        cpu = [int(x) for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:9]]
    except (OSError, ValueError):
        return None
    steal = cpu[7] if len(cpu) > 7 else 0
    return cpu[0] + cpu[1] + cpu[2] + cpu[5] + cpu[6], steal, sum(cpu)


class Watch(threading.Thread):
    """Samples the server's CPU over the measured window (all relays', and the busiest one's), its peak memory, and
    what the bus did meanwhile."""

    def __init__(self, server: Server, frm: float, to: float):
        super().__init__(daemon=True)
        self.server, self.frm, self.to = server, frm, to
        self.peak, self.cpu, self.cpu_max, self.start_mb = 0.0, float("nan"), float("nan"), float("nan")
        self.cpu_each: list[float] = []  # each relay's (or, with --server and --ssh, each machine's) CPU %
        self.bus_cpu = self.bus_mbps = float("nan")
        self.here = self.here_steal = float("nan")  # the load's own machine: % of all its CPUs busy, and stolen
        self.done = threading.Event()

    def run(self):
        at_start = None
        while not self.done.is_set():
            try:
                each = self.server.usage_each()
            except (IndexError, ValueError, OSError, AttributeError):
                break
            if not each:  # (a server elsewhere, without --ssh: nothing to read)
                break
            now = time.monotonic()
            rss = sum(m for _, m in each)
            self.peak = max(self.peak, rss)
            if at_start is None and now >= self.frm:
                at_start = ([c for c, _ in each], now, self.server.bus.stats() if self.server.bus else None, here_cpu())
                self.start_mb = rss
            if at_start and now >= self.to and self.cpu != self.cpu:
                secs = now - at_start[1]
                used = [(c - c0) / secs * 100 for (c, _), c0 in zip(each, at_start[0])]
                self.cpu, self.cpu_max, self.cpu_each = sum(used), max(used), [round(u) for u in used]
                if at_start[2]:
                    cpu, out = self.server.bus.stats()
                    self.bus_cpu = (cpu - at_start[2][0]) / secs * 100
                    self.bus_mbps = (out - at_start[2][1]) / secs / MiB
                if at_start[3] and (h := here_cpu()) and h[2] > at_start[3][2]:
                    all_ = h[2] - at_start[3][2]
                    self.here, self.here_steal = (h[0] - at_start[3][0]) / all_ * 100, (h[1] - at_start[3][1]) / all_ * 100
            time.sleep(getattr(self.server, "sample_every", 0.2))


class Valkey:
    """A throwaway Valkey in Docker for the relays' bus (scripts/check_bus.py starts it: a user allowed only what
    the relays send)."""

    def __enter__(self) -> "Valkey":
        import check_bus
        from pg import free_port
        self._cb = check_bus
        if not check_bus.docker_ready():
            raise SystemExit("several relays need Docker, for Valkey")
        port = free_port()
        self._ctx = check_bus.valkey(check_bus.NAME, port)
        self._ctx.__enter__()
        self.url = f"redis://relay:{check_bus.PASSWORD}@127.0.0.1:{port}"
        return self

    def __exit__(self, *exc) -> None:
        self._ctx.__exit__(None, None, None)

    def flush(self) -> None:
        self._cb.cli(self._cb.NAME, "flushall")

    def stats(self) -> tuple[float, int]:
        """CPU seconds Valkey has used, and the bytes it has sent (to its subscribers, mostly)."""
        info = dict(line.split(":", 1) for line in self._cb.cli(self._cb.NAME, "info", "all").splitlines() if ":" in line)
        return float(info["used_cpu_sys"]) + float(info["used_cpu_user"]), int(info["total_net_output_bytes"])


def step(server: Server, a, label: str, clients: list[dict], warm=3.0, dur=8.0, connect=None, extra: dict | None = None,
         catchups: dict | None = None) -> dict:
    """Connects `clients`, measures for `dur` seconds and returns one row of results. `catchups`: {"rate": a second,
    "projects": [ids]}, shared out between the client processes (each catch-up's pages are parsed as an app would)."""
    probe_room = new_project()
    probe = [dict(probe_room, probe=True, cursors=20, others=1, url=server.urls[0], door=0),
             dict(probe_room, probe=True, others=1, url=server.urls[-1], door=len(server.urls) - 1)]  # (across the bus, with several relays)
    room, at = None, -1
    for i, c in enumerate(clients):  # each project's people spread over the relays (rooms_of lists them together),
        if c["project"] != room:     # starting at the next relay for each project (its first people are the typists)
            room, at = c["project"], at + 1
        c["door"] = (at if getattr(server, "grouped", False) else i + at) % len(server.urls)
        c["url"] = server.urls[c["door"]]
    connect = connect if connect is not None else 6 + len(clients) / 100
    now = time.monotonic()
    spec = {"url": server.url, "doors": getattr(server, "doors", None), "start": now + connect, "from": now + connect + warm,
            "to": now + connect + warm + dur}
    spec["stop"] = spec["to"] + 2.5
    n = max(1, a.workers)
    parts = [{**spec, "clients": clients[i::n], **({"catchups": {**catchups, "rate": catchups["rate"] / n}} if catchups else {})}
             for i in range(n)]
    parts.append({**spec, "clients": probe, **(extra or {})})
    ctx = mp.get_context("spawn")
    results = ctx.Queue()
    procs = [ctx.Process(target=worker, args=(p, results), daemon=True) for p in parts]
    watch = Watch(server, spec["from"], spec["to"])
    watch.start()
    for p in procs:
        p.start()
    out = [results.get(timeout=spec["stop"] - time.monotonic() + 40) for _ in procs]
    for p in procs:
        p.join(5)
    watch.done.set()
    watch.join(2)
    time.sleep(1)  # everyone has gone: what memory stays taken?
    after_mb = server.usage()[1]
    crashed = [o["crash"] for o in out if "crash" in o]
    if crashed:
        raise RuntimeError(crashed[0])
    pick = lambda k: [v for o in out for v in o[k]]  # noqa: E731
    total = lambda k: sum(o[k] for o in out)  # noqa: E731
    sent, delivered = total("sent"), total("delivered")
    row = {
        "step": label, "connections": len(clients), "edits_out": round(sum(c.get("edits", 0) for c in clients)),
        "deliveries_per_s": round(delivered / dur), "delivered_pct": round(100 * delivered / sent, 1) if sent else None,
        "edit_p50": percentile(pick("edit"), 0.5), "edit_p95": percentile(pick("edit"), 0.95), "edit_p99": percentile(pick("edit"), 0.99),
        "ack_p95": percentile(pick("ack"), 0.95), "quiet_p95": percentile(pick("quiet"), 0.95),
        "quiet_max": max(pick("quiet"), default=float("nan")), "cpu_pct": watch.cpu, "cpu_max": watch.cpu_max, "cpu_each": watch.cpu_each,
        "bus_cpu": watch.bus_cpu, "bus_mbps": watch.bus_mbps, "relays": len(server.urls),
        "p2p_p95": percentile(pick("p2p"), 0.95), "p2p_mbps": total("p2p_bytes") / dur / MiB, "start_mb": watch.start_mb, "peak_mb": watch.peak, "after_mb": after_mb,
        "errors": total("errors"), "dropped": total("dropped"), "refused": total("refused"),
        "client_busy": max(o["busy"] for o in out[:-1]) if len(out) > 1 else 0,
        "load_cpu": watch.here, "load_steal": watch.here_steal,
        "joins_p95": percentile(pick("joins"), 0.95), "joins_max": max(pick("joins"), default=float("nan")),
        "transfer_s": max(o["transfer"] for o in out),
        "retried": total("retried"), "why": {k: v for o in out for k, v in o["why"].items()},
        "catchups_per_s": total("catchup_n") / dur, "catchup_p50": percentile(pick("catchups"), 0.5),
        "catchup_p95": percentile(pick("catchups"), 0.95), "catchup_mbps": total("catchup_bytes") / dur / MiB,
        "catchup_failed": total("catchup_failed"),
    }
    return row


def failed(r: dict) -> bool:
    bad_delivery = r["delivered_pct"] is not None and r["delivered_pct"] < 98
    return bool(r["edit_p95"] > TOO_SLOW_MS or bad_delivery or r["errors"] or r["dropped"])


COLUMNS = [("step", "step", "{}"), ("connections", "conns", "{}"), ("edits_out", "edits/s", "{}"), ("deliveries_per_s", "deliv/s", "{}"), ("delivered_pct", "deliv%", "{}"),
           ("edit_p50", "p50ms", "{:.1f}"), ("edit_p95", "p95ms", "{:.1f}"), ("edit_p99", "p99ms", "{:.1f}"), ("ack_p95", "ack95", "{:.1f}"),
           ("quiet_p95", "quiet95", "{:.1f}"), ("quiet_max", "quietmax", "{:.0f}"), ("cpu_pct", "cpu%", "{:.0f}"), ("cpu_max", "cpu1%", "{:.0f}"), ("bus_cpu", "buscpu%", "{:.0f}"), ("bus_mbps", "busMB/s", "{:.1f}"), ("start_mb", "MBstart", "{:.0f}"), ("peak_mb", "MBpeak", "{:.0f}"), ("after_mb", "MBafter", "{:.0f}"),
           ("retried", "retried", "{}"), ("errors", "err", "{}"), ("dropped", "drop", "{}"), ("refused", "refused", "{}"), ("client_busy", "client", "{:.2f}"), ("load_cpu", "loadcpu%", "{:.0f}"), ("load_steal", "steal%", "{:.0f}")]


def show(r: dict, a, extra: str = "") -> dict:
    cells = []
    for key, name, fmt in COLUMNS:
        v = r[key]
        cells.append(f"{name}=" + ("-" if v is None or v != v else fmt.format(v)))
    if len(r.get("cpu_each") or []) > 1:
        cells.append("cpu_each=" + "/".join(map(str, r["cpu_each"])))
    note = " !! TOO SLOW" if failed(r) else ""
    if r["client_busy"] > 0.8 or r.get("load_cpu", 0) > 80 or r.get("load_steal", 0) > 10:
        note += " ?? simulated clients overloaded (or their machine's CPU taken by its host): not a valid reading"
    print("  " + " ".join(cells) + (" " + extra if extra else "") + note, flush=True)
    if r["why"]:
        print("    connection failures:", r["why"], flush=True)
    a.rows.append({**r, "extra": extra})
    return r


def rooms_of(rooms: int, people: int, typing: int, edits: float, cursors: float) -> list[dict]:
    out = []
    for _ in range(rooms):
        room = new_project()
        for i in range(people):
            out.append(dict(room, others=people - 1, edits=edits if i < typing else 0, cursors=cursors if i < typing else 0))
    return out


# ---------------------------------------------------------------------------------------
# scenarios
# ---------------------------------------------------------------------------------------
def scenario(name: str):
    def wrap(fn):
        SCENARIOS[name] = fn
        return fn
    return wrap


SCENARIOS: dict = {}
SEVERAL = {"spread", "spread-room", "p2p"}  # (not in "all": they need Docker and PostgreSQL)


@scenario("idle")
def idle(a):
    """What just being connected costs (long enough to include the 30-second heartbeat)."""
    s = serve(a)
    try:
        s.start()
        alone = s.usage()[1]
        print(f"  server alone: {alone:.0f} MB", flush=True)
        for n in (200, 1000, 1950):
            r = step(s, a, f"idle {n}", rooms_of(n // 3, 3, 0, 0, 0), dur=32)
            show(r, a, f"per_connection={(r['peak_mb'] - alone) * 1024 / n:.0f}KB")
    finally:
        s.close()


@scenario("rooms")
def rooms(a):
    """Many small projects: how many edits per second before typing feels slow?"""
    steps = [(int(n), 2) for n in a.rooms.split(",")] if a.rooms else [(50, 2), (100, 2), (200, 2), (400, 2), (650, 2), (650, 4), (650, 8), (650, 16)]
    for n, rate in steps:
        s = serve(a)
        try:
            s.start()
            r = show(step(s, a, f"{n} rooms x3, {rate}/s", rooms_of(n, 3, 2, rate, 2), dur=a.measure), a)
        finally:
            s.close()
        if failed(r):
            break


@scenario("projects")
def projects(a):
    """The same load with more projects already stored, and how long startup takes."""
    for n in (0, 1000, 10_000, 100_000):
        s = Server(a.port)
        try:
            s.preload(n)
            up = s.start()
            show(step(s, a, f"{n} stored", rooms_of(100, 3, 2, 2, 2)), a, f"startup={up:.2f}s")
        finally:
            s.close()


@scenario("one-room")
def one_room(a):
    """One project, everyone typing and moving their cursor; then mostly watching."""
    for n in (5, 10, 20, 50, 100):
        s = serve(a)
        try:
            s.start()
            r = show(step(s, a, f"{n} typing", rooms_of(1, n, n, 2, 2)), a)
        finally:
            s.close()
        if failed(r):
            break
    for n in (50, 200):
        s = serve(a)
        try:
            s.start()
            show(step(s, a, f"{n} people, 3 typing", rooms_of(1, n, 3, 2, 2)), a)
        finally:
            s.close()


@scenario("reconnect")
def reconnect(a):
    """1,000 people connected when the server restarts."""
    s = Server(a.port)
    try:
        s.start()
        clients = [c for c in rooms_of(333, 3, 0, 0, 0)][:999]
        n = max(1, a.workers)
        now = time.monotonic()
        spec = {"url": s.url, "returning": True, "start": now, "from": now, "to": now, "stop": now + 160}
        ctx = mp.get_context("spawn")
        results = ctx.Queue()
        procs = [ctx.Process(target=worker, args=({**spec, "clients": clients[i::n]}, results), daemon=True) for i in range(n)]
        for p in procs:
            p.start()
        time.sleep(12)
        t_down = time.monotonic()
        took = s.stop()
        print(f"  the old server took {took:.1f}s to exit, with everyone connected", flush=True)
        up = s.start()
        ready = time.monotonic()
        out = [results.get(timeout=240) for _ in procs]
        back = sorted(t for o in out for t in o.get("logs", []) if t > t_down)
        errors = sum(o.get("errors", 0) for o in out)
        print(f"  {len(back)} of {len(clients)} back. Server restart {up:.2f}s. Back after server ready: "
              f"p50 {percentile(back, .5) - ready:.2f}s, p95 {percentile(back, .95) - ready:.2f}s, last {back[-1] - ready if back else float('nan'):.2f}s. Failed attempts: {errors}", flush=True)
        a.rows.append({"step": "reconnect", "back": len(back), "of": len(clients), "last_s": back[-1] - ready if back else None, "failed_attempts": errors, "restart_s": up, "exit_s": took})
    finally:
        s.close()


@scenario("files")
def files(a):
    """Large uploads and downloads while people are editing."""
    jobs = [("no transfers", None, 0, 0), ("4 x 5 MB up", "put", 5 * MiB, 4), ("4 x 50 MB up", "put", 50 * MiB, 4),
            ("4 x 50 MB up, again", "put", 50 * MiB, 4), ("20 x 50 MB down", "get", 50 * MiB, 20)]
    for label, kind, size, count in jobs:
        s = serve(a)
        try:
            s.start()
            extra = {"transfer": {"kind": kind, "size": size, "count": count, "room": new_project()}} if kind else None
            r = step(s, a, label, rooms_of(100, 3, 2, 1, 2), extra=extra, connect=8 if kind == "get" else None)
            show(r, a, f"transfer={r['transfer_s']:.2f}s")
        finally:
            s.close()


async def seed_snapshot(url: str, room: dict, size: int) -> None:
    sk = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(room["seed"]))
    async with aiohttp.ClientSession() as http:
        async with http.ws_connect(f"{url}/ws/{room['project']}", max_msg_size=32 * MiB) as ws:
            await ws.send_json(HELLO)
            data = stamped(80)
            await ws.send_json({"t": "up", "id": "1", "d": b64e(data), "s": b64e(sk.sign(b"upd:" + data))})
            async for m in ws:
                if m.type == aiohttp.WSMsgType.TEXT and json.loads(m.data).get("t") == "ack":
                    break
            snap = os.urandom(size)
            await ws.send_json({"t": "snap", "upto": 1, "d": b64e(snap), "s": b64e(sk.sign(b"snap:1:" + snap))})
            await asyncio.sleep(1.5)


@scenario("joiners")
def joiners(a):
    """Bursts of people opening a project with a large snapshot."""
    for size, n in [(2 * MiB, 20), (2 * MiB, 50), (int(11.9 * MiB), 20), (int(11.9 * MiB), 50)]:
        s = Server(a.port)
        try:
            s.start()
            room = new_project()
            asyncio.run(seed_snapshot(s.url, room, size))
            stored = s.sql("SELECT COUNT(*) FROM log WHERE snap")
            r = step(s, a, f"{n} join {size / MiB:.0f} MB", [], extra={"joiners": {"project": room["project"], "n": n}}, connect=4, dur=12)
            show(r, a, f"snapshot_stored={stored} join_p95={r['joins_p95']:.0f}ms join_max={r['joins_max']:.0f}ms")
        finally:
            s.close()


async def crowd(url: str, keys, people: int, seconds: float, rate: float) -> None:
    """Real encrypted Yjs edits, so a browser joining has to do its real work."""
    from pycrdt import Doc, Map, Text
    base = Doc()
    files, meta = base.get("files", type=Map), base.get("meta", type=Map)
    files["main.tex"] = Text("\\documentclass{article}\n\\begin{document}\n" + "A line of text in this document.\n" * 200 + "\\end{document}\n")
    meta["main"] = "main.tex"
    seed = base.get_update()

    def signed(update: bytes) -> dict:
        data = keys.encrypt(update)
        return {"t": "up", "id": os.urandom(4).hex(), "d": b64e(data), "s": b64e(keys.sign(b"upd:" + data))}

    def varint(n: int) -> bytes:
        out = bytearray()
        while n > 127:
            out.append(n & 127 | 128)
            n >>= 7
        return bytes(out) + bytes([n])

    async def person(http, i: int) -> None:
        doc = Doc(client_id=1000 + i)
        doc.apply_update(seed)
        text = doc.get("files", type=Map)["main.tex"]
        pending: list[bytes] = []
        doc.observe(lambda e: pending.append(e.update))
        body = json.dumps({"user": {"name": f"sim {i}", "color": "#88aacc", "colorLight": "#88aacc33"}}).encode()
        clock = 0
        async with http.ws_connect(f"{url}/ws/{keys.project}", max_msg_size=32 * MiB) as ws:
            await ws.send_json(HELLO)
            end = time.monotonic() + seconds
            await asyncio.sleep(random.random() / rate)
            while time.monotonic() < end:
                clock += 1
                aw = varint(1) + varint(1000 + i) + varint(clock) + varint(len(body)) + body
                await ws.send_json({"t": "aw", "d": b64e(keys.encrypt(aw))})
                text.insert(random.randrange(len(text) + 1), "x")
                while pending:
                    await ws.send_json(signed(pending.pop(0)))
                await asyncio.sleep(1 / rate)

    async with aiohttp.ClientSession() as http:
        async with http.ws_connect(f"{url}/ws/{keys.project}") as ws:
            await ws.send_json(HELLO)
            await ws.send_json(signed(seed))
            await asyncio.sleep(0.5)
        await asyncio.gather(*(person(http, i) for i in range(people)))


@scenario("soak")
def soak(a):
    """Round after round of people coming and going: does memory keep climbing?"""
    s = Server(a.port)
    try:
        s.start()
        print(f"  server alone: {s.usage()[1]:.0f} MB", flush=True)
        for i in range(10):
            show(step(s, a, f"round {i + 1}", rooms_of(150, 3, 2, 2, 2), dur=5), a)
    finally:
        s.close()


def relay_counts(a):
    """One relay alone (no bus), then --relays of them through Valkey, each project's people spread over them, and
    then each project's on one of them (grouped): (how many, the bus or None, grouped). All on PostgreSQL."""
    if a.relays < 2:
        raise SystemExit("the spread scenarios compare one relay with several: --relays 2 or more")
    if not hasattr(a, "valkey"):
        a.valkey = a.stack.enter_context(Valkey())
    return [(1, None, False), (a.relays, a.valkey, False), (a.relays, a.valkey, True)]


@scenario("spread")
def spread(a):
    """Many small projects, each one's people on different relays: one relay alone, then several through the bus."""
    for relays, bus, grouped in relay_counts(a):
        for n, rate in [(100, 2), (200, 2), (400, 2), (650, 2), (650, 4), (650, 8), (650, 16)]:
            s = Server(a.port, relays=relays, bus=bus, postgresql=True, grouped=grouped)
            try:
                s.start()
                r = show(step(s, a, f"{relays} relay(s){' grouped' if grouped else ''}: {n} rooms x3, {rate}/s", rooms_of(n, 3, 2, rate, 2)), a)
            finally:
                s.close()
            if failed(r):
                break


@scenario("spread-room")
def spread_room(a):
    """One project, its people spread over the relays, everyone typing; then mostly watching."""
    for relays, bus, grouped in relay_counts(a):
        if grouped:
            continue  # (one project, or pairs: grouped, they'd be on one relay, as above)
        for label, clients in [(f"{n} typing", rooms_of(1, n, n, 2, 2)) for n in (10, 20, 50, 100)] + \
                              [("200 people, 3 typing", rooms_of(1, 200, 3, 2, 2))]:
            s = Server(a.port, relays=relays, bus=bus, postgresql=True, grouped=grouped)
            try:
                s.start()
                show(step(s, a, f"{relays} relay(s){' grouped' if grouped else ''}: {label}", clients), a)
            finally:
                s.close()


@scenario("p2p")
def p2p(a):
    """Large peer-to-peer pieces (as an app sends a file or a big catch-up) between people on different relays,
    while others edit: how fast they go, and what they do to everyone else's edits."""
    for relays, bus, grouped in relay_counts(a):
        if grouped:
            continue  # (one project, or pairs: grouped, they'd be on one relay, as above)
        for pairs, rate in [(1, 2), (4, 2), (8, 2), (8, 3)]:
            pushers = []
            for _ in range(pairs):  # (one sends, one receives, next to each other: on two relays)
                room = new_project()
                pushers += [dict(room, others=1, p2p=4 * MiB, p2p_rate=rate), dict(room, others=1)]
            s = Server(a.port, relays=relays, bus=bus, postgresql=True, grouped=grouped)
            try:
                s.start()
                r = step(s, a, f"{relays} relay(s){' grouped' if grouped else ''}: {pairs} x 4 MiB x {rate}/s", pushers + rooms_of(100, 3, 2, 1, 2), dur=12)
                show(r, a, f"p2p={r['p2p_mbps']:.1f}MB/s of {pairs * rate * 4} p2p_p95={r['p2p_p95']:.0f}ms")
            finally:
                s.close()


async def seed_one(http, url: str, room: dict, snap_size: int, tail: int) -> None:
    """A project with a history: a change, a snapshot of `snap_size` bytes replacing it, and `tail` changes after."""
    sk = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(room["seed"]))
    async with http.ws_connect(f"{url}/ws/{room['project']}", max_msg_size=64 * MiB) as ws:
        async def until(kind: str) -> None:
            async for m in ws:
                if m.type == aiohttp.WSMsgType.TEXT:
                    msg = json.loads(m.data)
                    if msg.get("t") == kind:
                        return
                    if msg.get("t") == "err":
                        raise RuntimeError(f"refused: {msg.get('code') or msg.get('m') or '?'}")
            raise ConnectionError(f"closed while waiting for {kind}")

        def up(i: int) -> dict:
            data = os.urandom(300)
            return {"t": "up", "id": str(i), "d": b64e(data), "s": b64e(sk.sign(b"upd:" + data))}
        await ws.send_json(HELLO)
        await ws.send_json(up(1))
        await until("ack")
        snap = os.urandom(snap_size)
        await ws.send_json({"t": "snap", "upto": 1, "d": b64e(snap), "s": b64e(sk.sign(b"snap:1:" + snap))})
        await until("snapped")
        for i in range(tail):  # (sent without waiting: the relay takes them in order)
            await ws.send_json(up(i + 2))
        for _ in range(tail):
            await until("ack")


async def seed_rooms(spec: dict) -> int:
    """Seeds spec["rooms"], several at once, each through the next door. Returns how many failed (after a retry)."""
    gate, failed_n = asyncio.Semaphore(8), 0
    async with contextlib.AsyncExitStack() as stack:
        sessions = await sessions_for(stack, spec)

        async def one(i: int, room: dict) -> None:
            nonlocal failed_n
            async with gate:
                for attempt in range(2):
                    try:
                        await seed_one(sessions[i % len(sessions)], spec["url"], room, spec["snap"], spec["tail"])
                        return
                    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, RuntimeError) as e:
                        if attempt:
                            failed_n += 1
                            print(f"  seeding {room['project'][:8]}… failed: {type(e).__name__}: {e}", flush=True)
        await asyncio.gather(*(one(i, r) for i, r in enumerate(spec["rooms"])))
    return failed_n


def seed_worker(spec: dict, results) -> None:
    try:
        results.put(asyncio.run(seed_rooms(spec)))
    except BaseException as e:  # noqa: BLE001 - the parent must always get an answer
        results.put({"crash": repr(e)})


def seed(server, a, rooms: list[dict]) -> float:
    """Stores `rooms` with their histories (--catchup-snapshot, --catchup-tail), from every client process.
    Returns the seconds it took."""
    n = max(1, a.workers)
    spec = {"url": server.url, "doors": getattr(server, "doors", None), "snap": a.catchup_snapshot * KiB, "tail": a.catchup_tail}
    ctx = mp.get_context("spawn")
    results = ctx.Queue()
    procs = [ctx.Process(target=seed_worker, args=({**spec, "rooms": rooms[i::n]}, results), daemon=True) for i in range(n)]
    t0 = time.monotonic()
    for p in procs:
        p.start()
    out = [results.get(timeout=7200) for _ in procs]
    for p in procs:
        p.join(5)
    if crashed := [o["crash"] for o in out if isinstance(o, dict)]:
        raise RuntimeError(crashed[0])
    if sum(out) > len(rooms) // 20:
        raise RuntimeError(f"{sum(out)} of {len(rooms)} projects couldn't be stored")
    return time.monotonic() - t0


@scenario("catchup")
def catchup(a):
    """Apps opening projects with long histories (a snapshot and the changes since: the database's reads) while others
    type: how many a second before catching up, or everyone else's typing, is too slow."""
    if a.catchup_tail > 500:
        raise SystemExit("--catchup-tail: 500 at most (a relay takes 600 messages per connection per 10 s)")
    s = serve(a)
    try:
        s.start()
        rooms = [new_project() for _ in range(a.catchup_projects)]
        took = seed(s, a, rooms)
        size = len(rooms) * (a.catchup_snapshot * KiB + a.catchup_tail * 300) / MiB
        print(f"  stored {len(rooms)} projects, each a {a.catchup_snapshot} KiB snapshot and {a.catchup_tail} changes after it "
              f"(about {size:.0f} MiB in all), in {took:.0f}s", flush=True)
        if a.server and a.settle:  # (the database writing out what was just stored, and vacuuming it, would be measured too)
            print(f"  letting the server settle for {a.settle:g}s", flush=True)
            time.sleep(a.settle)
        ids = [r["project"] for r in rooms]
        rates = [float(x) for x in a.catchups.split(",")]
        for rate in rates:
            r = step(s, a, f"{rate:g} catch-ups/s", rooms_of(50, 3, 2, 1, 2), dur=a.measure,
                     catchups={"rate": rate, "projects": ids})
            show(r, a, f"catchups/s={r['catchups_per_s']:.1f} catchup_p50={r['catchup_p50']:.0f}ms "
                       f"catchup_p95={r['catchup_p95']:.0f}ms catchupMB/s={r['catchup_mbps']:.1f} catchup_failed={r['catchup_failed']}")
            if failed(r) or r["catchup_failed"] or not r["catchup_p95"] <= CATCHUP_TOO_SLOW_MS:
                if not failed(r):
                    print("  !! catch-ups TOO SLOW", flush=True)
                break
    finally:
        s.close()


def browser(a):
    from texloom.crypto import Keys
    s = Server(a.port, ROOT / "web" / "dist")
    try:
        s.start()
        keys = Keys.generate()
        print(f"LINK {s.url}/#{keys.fragment()}", flush=True)
        time.sleep(a.lead)
        print(f"crowd of {a.people} starting for {a.seconds:.0f}s", flush=True)
        asyncio.run(crowd(s.url, keys, a.people, a.seconds, a.rate))
    finally:
        s.close()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("scenarios", nargs="+", help=f"any of: all, browser, {', '.join(SCENARIOS)}")
    p.add_argument("--workers", type=int, default=8, help="client processes")
    p.add_argument("--port", type=int, default=8811)
    p.add_argument("--out", type=Path, help="write the results as JSON")
    p.add_argument("--people", type=int, default=30, help="browser: simulated people")
    p.add_argument("--seconds", type=float, default=180, help="browser: how long")
    p.add_argument("--lead", type=float, default=20, help="browser: seconds to open the link first")
    p.add_argument("--rate", type=float, default=2, help="browser: edits and cursor updates per second, each")
    p.add_argument("--relays", type=int, default=3, help="spread, spread-room, p2p: how many relays (compared with one)")
    p.add_argument("--measure", type=float, default=8.0, help="rooms: seconds each step is measured (longer: to break something meanwhile)")
    p.add_argument("--rooms", help="rooms: these numbers of projects, comma-separated (each with 3 people, 2 typing at 2 edits/s)")
    p.add_argument("--settle", type=float, default=60, help="catchup, with --server: seconds to wait after storing the projects")
    p.add_argument("--catchups", default="5,10,20,40,80,160,320", help="catchup: catch-ups begun a second, comma-separated steps "
                   "(while 50 projects' people type, 100 edits/s)")
    p.add_argument("--catchup-projects", type=int, default=200, help="catchup: projects stored first, each caught up at random")
    p.add_argument("--catchup-snapshot", type=int, default=256, help="catchup: each one's snapshot, KiB (for "
                   "catch-ups read from disk, make the total more than the database machine's memory)")
    p.add_argument("--catchup-tail", type=int, default=200, help="catchup: changes (300 bytes) after each one's snapshot")
    p.add_argument("--server", help=f"a server already running, e.g. https://app.example.org ({', '.join(REMOTE)})")
    p.add_argument("--doors", help="with --server: its doors' addresses, comma-separated (each project's people spread over them)")
    p.add_argument("--ssh", help="with --server: user@host of each of its machines, comma-separated, to read their CPU and memory")
    p.add_argument("--ssh-key", help="with --ssh: the key to use")
    a = p.parse_args()
    a.rows = []
    a.stack = contextlib.ExitStack()
    if a.scenarios == ["browser"]:
        browser(a)
        return
    names = [n for n in SCENARIOS if n not in SEVERAL] if a.scenarios == ["all"] else a.scenarios
    if a.server:
        names = list(REMOTE) if a.scenarios == ["all"] else names
        if other := [n for n in names if n not in REMOTE]:
            raise SystemExit(f"--server: only {', '.join(REMOTE)} (not {', '.join(other)}: they start their own)")
    with a.stack:
        for n in names:
            print(f"== {n}: {SCENARIOS[n].__doc__}", flush=True)
            SCENARIOS[n](a)
    if a.out:
        a.out.write_text(json.dumps(a.rows, indent=1, default=str))


if __name__ == "__main__":
    main()
