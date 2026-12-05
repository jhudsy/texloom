#!/usr/bin/env python3
"""Projects across several database groups (issue 58; DESIGN.md, "Projects across several databases"): two relays in
one process sharing a bus, a shared PostgreSQL (group main) and another (group g1), with half the buckets in each.

- each project's rows are in its bucket's group, and nothing of it in the other; changes reach the other relay's
  apps, and an app catching up through either relay gets them;
- an owner's allowance counts its projects in both groups (an edit against a total a moment old, an upload
  exactly), and an upload's reservation is in the shared database while it's under way;
- the admin page's rows, the heads of open projects and deleting a project work in either group;
- a bucket given up by its group (a move: server/moves.py) refuses stores and catch-ups there: the app is
  asked to try again, and the relay isn't taken for unwell; a change to the map closes the connections of the
  projects that moved, and their apps catch up from the new group;
- the bus says which group numbered a stored change, and each relay keeps each group's timeline;
- a backup (texloom-server --backup) makes a file for each group, and each restored into a new database
  (--copy-database-from) gives back every project where the map says;
- a relay whose settings lack a group the map names refuses to start, saying which.

    uv run --extra server python scripts/check_groups.py     # needs PostgreSQL's programs (scripts/pg.py)
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pg  # noqa: E402
from check_relays import App, signed  # noqa: E402
from checklib import check, summary, until  # noqa: E402

import asyncpg  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import server.relay as relay_mod  # noqa: E402
import server.store as store_mod  # noqa: E402
from server.app import Settings, make_app  # noqa: E402
from server.policy import CodeBook  # noqa: E402
from server.store import Store, bucket  # noqa: E402
from texloom.crypto import Keys, b64e  # noqa: E402

relay_mod.BEAT, relay_mod.GONE_AFTER, relay_mod.HEAD_CHECK = 0.2, 1.0, 1.0
store_mod.OWNER_TOTAL_AGE, store_mod.MAP_EVERY = 0.3, 1
CODE = "AAAABBBBCCCC"


def keys_in(group: str) -> Keys:
    """A new project whose bucket is in `group` (odd buckets: g1)."""
    while True:
        k = Keys.generate()
        if (bucket(k.project) % 2 == 1) == (group == "g1"):
            return k


async def rows(url: str, table: str, project: str) -> int:
    c = await asyncpg.connect(url)
    try:
        return int(await c.fetchval(f"SELECT COUNT(*) FROM {table} WHERE project=$1", project))
    finally:
        await c.close()


async def sql(url: str, query: str, *args) -> None:
    c = await asyncpg.connect(url)
    try:
        await c.execute(query, *args)
    finally:
        await c.close()


async def put(app: App, keys: Keys, data: bytes, mid: str) -> dict | None:
    await app.send({"t": "up", "id": mid, "d": b64e(data), "s": signed(keys, b"upd:", data)})
    await until(lambda: bool(app.got("ack", id=mid) or app.got("err", id=mid)), 5)
    got = app.got("ack", id=mid) or app.got("err", id=mid)
    return got[-1] if got else None


async def placed(one: TestClient, two: TestClient, main: str, g1: str) -> None:
    print("each project in its bucket's group:")
    for group, url, other in (("main", main, g1), ("g1", g1, main)):
        keys = keys_in(group)
        a, b = App(one, keys, CODE), App(two, keys)
        await a.join()
        await b.join()
        ack = await put(a, keys, b"a change in " + group.encode(), "1")
        up = await b.heard_one("up")
        check(f"{group}: stored, and passed on to the other relay's app", ack is not None and ack["t"] == "ack" and up is not None
              and up["q"] == ack["q"], (ack, up))
        check(f"{group}: its rows are in {group}, none in the other", await rows(url, "log", keys.project) == 1
              and await rows(url, "projects", keys.project) == 1 and await rows(other, "log", keys.project) == 0
              and await rows(other, "projects", keys.project) == 0)
        c = App(two, keys)
        log = await c.join()
        check(f"{group}: a catch-up through the other relay has it", [e["q"] for e in log["entries"]] == [ack["q"]], log)
        for app in (a, b, c):
            await app.close()
    tls = relay_mod_relays()
    await until(lambda: all(set(r.timeline) == {"main", "g1"} for r in tls), 5)
    check("each relay keeps each group's timeline", all(set(r.timeline) == {"main", "g1"} for r in tls),
          [r.timeline for r in tls])


def relay_mod_relays() -> list:
    return [r for r in relays if r.policy.store is not None]


async def allowances(one: TestClient, two: TestClient, main: str, g1: str) -> None:
    print("an owner's allowance across groups:")
    k1, k2 = keys_in("main"), keys_in("g1")
    a, b = App(one, k1, CODE), App(two, k2, CODE)
    await a.join()
    await b.join()
    ack = await put(a, k1, os.urandom(60_000), "1")  # (CODE has 100K: this in main, the next in g1)
    check("60 KB stored in a project in main", ack is not None and ack["t"] == "ack", ack)
    await asyncio.sleep(0.5)  # (older than OWNER_TOTAL_AGE: the other relay reads the owner's total again)
    refused = await put(b, k2, os.urandom(60_000), "2")
    check("60 KB more in its project in g1, through the other relay: refused, the owner's total counting main's",
          refused is not None and refused.get("code") == "quota-full", refused)
    small = await put(b, k2, os.urandom(20_000), "3")
    check("20 KB fits", small is not None and small["t"] == "ack", small)

    # an upload: checked exactly, its reservation in the shared database while it's under way
    big = os.urandom(30_000)
    bid = os.urandom(16).hex()
    r = await two.put(f"/blob/{k2.project}/{bid}", data=big, headers={"X-Sig": signed(k2, f"blob:{bid}:".encode(), big),
                                                                     "X-Create-Code": CODE})
    check("an upload past the allowance is refused (exactly)", r.status == 507, r.status)
    bid = os.urandom(16).hex()
    data = os.urandom(5_000)
    r = await two.put(f"/blob/{k2.project}/{bid}", data=data, headers={"X-Sig": signed(k2, f"blob:{bid}:".encode(), data),
                                                                      "X-Create-Code": CODE})
    check("one that fits is stored, in the project's group", r.status == 201 and await rows(g1, "stored", k2.project) == 1
          and await rows(main, "stored", k2.project) == 0, r.status)
    check("and its reservation, in the shared database, is gone once it's stored", await rows(main, "reserved", k2.project) == 0)
    r = await two.get(f"/blob/{k2.project}/{bid}")  # (each relay here has a file store of its own: a folder)
    check("and downloads", r.status == 200 and await r.read() == data, r.status)
    for app in (a, b):
        await app.close()


async def across(one: TestClient, two: TestClient, main: str, g1: str) -> None:
    print("work across groups:")
    store: Store = relays[0].store
    k1, k2 = keys_in("main"), keys_in("g1")
    a, b = App(one, k1, CODE), App(one, k2, "DDDDEEEEFFFF")
    await a.join()
    await b.join()
    await put(a, k1, b"one", "1")
    await put(b, k2, b"two", "1")
    heads = await store.heads([k1.project, k2.project])
    check("the heads of projects in either group, read at once", heads == {k1.project: 1, k2.project: 1}, heads)
    _modes, projects, _apps, _snaps, changed = await store.admin_rows()
    names = {p[0] for p in projects}
    check("the admin page lists projects in both groups", {k1.project, k2.project} <= names)
    check("  with when each last changed, in either group", {k1.project, k2.project} <= set(changed), sorted(changed))
    from server.metrics import METRICS
    text = METRICS.text(relays[0])
    check("/metrics says how many buckets each group holds", 'texloom_buckets{group="main"} 2048' in text
          and 'texloom_buckets{group="g1"} 2048' in text, [x for x in text.splitlines() if "bucket" in x])
    ts = int(time.time())
    await b.send({"t": "delete", "ts": ts, "s": b64e(k2.sign(f"delete:{ts}".encode()))})
    await b.heard_one("deleted")
    check("a project in g1 deleted: its rows there are gone, its tombstone kept",
          await rows(g1, "log", k2.project) == 0 and await rows(g1, "projects", k2.project) == 0
          and await rows(g1, "deleted", k2.project) == 1)
    await a.close()
    await b.close()


async def fenced(one: TestClient, two: TestClient, main: str, g1: str) -> None:
    print("a bucket given up, and the map changed:")
    k = keys_in("g1")
    a = App(one, k, CODE)
    await a.join()
    ack = await put(a, k, b"before", "1")
    check("stored in g1", ack is not None and ack["t"] == "ack", ack)
    b = bucket(k.project)
    await sql(g1, "INSERT INTO held(bucket, gen) VALUES ($1, -1)", b)
    await a.send({"t": "up", "id": "2", "d": b64e(b"after"), "s": signed(k, b"upd:", b"after")})
    await until(lambda: a.closed, 5)
    check("a store in a bucket its group gave up: the app is asked to try again", a.closed and a.ws.close_code == 1013, a.ws.close_code)
    check("nothing stored there", await rows(g1, "log", k.project) == 1)
    check("and the relay isn't taken for unwell", relays[0].unhealthy() is None, relays[0].unhealthy())
    c = App(two, k)
    try:
        await c.join()
        caught = True
    except AssertionError:
        caught = False
    check("a catch-up there: the same", not caught and c.ws.close_code == 1013, c.ws.close_code)

    # the move's end: the rows copied to main, the map changed: connections closed, apps catch up from main
    # (copying is stage 2's move: by hand here)
    src = await asyncpg.connect(g1)
    dst = await asyncpg.connect(main)
    try:
        for table in ("log", "head", "projects", "usage"):
            got = await src.fetch(f"SELECT * FROM {table} WHERE project=$1", k.project)
            for r in got:
                cols = list(r.keys())
                await dst.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(f'${i + 1}' for i in range(len(cols)))})",
                                  *r.values())
    finally:
        await src.close()
    d = App(one, k, CODE)
    await sql(g1, "DELETE FROM held WHERE bucket=$1", b)  # (an app connected before the map changes)
    await d.join()
    await dst.execute("INSERT INTO held(bucket, gen) VALUES ($1, 1)", b)
    await sql(g1, "INSERT INTO held(bucket, gen) VALUES ($1, -1) ON CONFLICT (bucket) DO UPDATE SET gen=-1", b)
    await dst.execute("INSERT INTO buckets(bucket, grp, gen) VALUES ($1, 'main', 1) ON CONFLICT (bucket) DO UPDATE SET grp='main', gen=1", b)
    await dst.execute("SELECT pg_notify('texloom_map', '')")
    await dst.close()
    await until(lambda: d.closed, 5)
    check("the map changed: the moved project's connections are closed (going away)", d.closed and d.ws.close_code == 1001,
          d.ws.close_code)
    check("every relay reads the new map", all(r.store.group_of(k.project) == "main" for r in relay_mod_relays()))
    e = App(two, k, CODE)
    log = await e.join()
    check("an app connecting again catches up from main", [x["q"] for x in log["entries"]] == [1], log)
    ack = await put(e, k, b"after the move", "3")
    check("and stores there, numbered on", ack is not None and ack.get("q") == 2 and await rows(main, "log", k.project) == 2
          and await rows(g1, "log", k.project) == 1, ack)
    await e.close()


async def backup_restore(main: str, g1: str, tmp: Path) -> None:
    print("a backup of both groups, restored:")
    import subprocess
    from checklib import PY, ROOT, SERVER
    store = await Store.open(main, data=tmp / "count", groups={"g1": g1})
    projects = set()
    for g in (main, g1):
        c = await asyncpg.connect(g)
        try:
            projects |= {r["project"] for r in await c.fetch("SELECT project FROM head")}
        finally:
            await c.close()
    want = await store.heads(sorted(projects))  # (each where the map says: the check above left a copy in g1)
    await store.close()
    dest = tmp / "backup"
    p = subprocess.run(PY + [SERVER, "--config", "/dev/null", "--database", main, "--database-group", f"g1={g1}",
                             "--data", str(tmp / "backup-data"), "--backup", str(dest), "--backup-no-files"],
                       cwd=ROOT, capture_output=True, text=True, timeout=300)
    printed = [Path(x) for x in p.stdout.split()]
    check("--backup with two groups: a file for each, printed for the backup to send (and the stored files' folder)",
          p.returncode == 0 and printed[:2] == [dest.resolve() / "texloom.db", dest.resolve() / "texloom-g1.db"]
          and all(x.is_file() for x in printed[:2]),
          (p.returncode, p.stdout, p.stderr[-800:]))
    with pg.running() as new_main, pg.running() as new_g1:
        for src, dst in ((dest / "texloom.db", new_main), (dest / "texloom-g1.db", new_g1)):
            r = subprocess.run(PY + [SERVER, "--config", "/dev/null", "--database", dst, "--copy-database-from", f"sqlite:{src}"],
                               cwd=ROOT, capture_output=True, text=True, timeout=300)
            check(f"{src.name} copied into a new database (--copy-database-from)", r.returncode == 0, r.stderr[-600:])
        restored = await Store.open(new_main, data=tmp / "restored", groups={"g1": new_g1})
        try:
            got = await restored.heads(list(want))
            check("restored, every project is where the map says, with its head", got == want and
                  restored.map == store.map, (len(got), len(want)))
        finally:
            await restored.close()


async def refused_start(main: str, tmp: Path) -> None:
    print("settings that lack a group:")
    try:
        s = await Store.open(main, data=tmp / "lacking")
        await s.close()
        said = ""
    except SystemExit as e:
        said = str(e)
    check("a relay whose settings lack a group the map names refuses to start, saying which", "'g1'" in said, said)


relays: list = []
_init = relay_mod.Relay.__init__


def _recorded(self, *a, **kw):
    _init(self, *a, **kw)
    relays.append(self)


relay_mod.Relay.__init__ = _recorded  # type: ignore[method-assign]


async def main() -> int:
    try:
        pg.bindir()
    except SystemExit:
        print("skipped: no PostgreSQL programs (scripts/pg.py)")
        return 0
    with tempfile.TemporaryDirectory() as t, pg.running() as main_url, pg.running() as g1:
        tmp = Path(t)
        codes = tmp / "codes.txt"
        codes.write_text(f"default 0\n{CODE} 100K one\nDDDDEEEEFFFF 10M two\n")
        # half the buckets in g1, before the relays start (with them running, a change is a move)
        s = await Store.open(main_url, data=tmp / "setup", groups={"g1": g1})
        await s.db.execute("INSERT INTO buckets(bucket, grp, gen) SELECT b, 'g1', 0 FROM generate_series(1, 4095, 2) b")
        await s.close()

        def server(name: str) -> TestServer:
            return TestServer(make_app(Settings(database=main_url, groups={"g1": g1}, bus="memory:check-groups",
                                                data=tmp / name, codes=CodeBook(codes))))
        async with TestClient(server("one")) as one, TestClient(server("two")) as two:
            await placed(one, two, main_url, g1)
            await allowances(one, two, main_url, g1)
            await across(one, two, main_url, g1)
            await fenced(one, two, main_url, g1)
        await backup_restore(main_url, g1, tmp)
        await refused_start(main_url, tmp)
    return summary("database groups")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(asyncio.run(main()))
