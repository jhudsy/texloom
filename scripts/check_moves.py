#!/usr/bin/env python3
"""Moving buckets of projects between database groups while they're in use (issue 58, server/moves.py): two relays
in one process sharing a bus, a shared PostgreSQL (group main) and another (g1).

- a bucket moved while an app writes to one of its projects as fast as it's acknowledged: every acknowledged change
  is in the new group once, numbered on without a gap; the app is closed once (going away, or try again while the
  bucket is fenced) and goes on; another app, on the other relay, catches up to all of it; nothing is left in the
  old group, whose fence stays, and the project's stored file and its owner's total come along;
- a move that stopped after the fence, before the map changed, is finished by running it again;
- moved back, it is in its third generation, and the group it left has given it up;
- a relay whose map is two moves old is refused by the group it names (which holds a later generation), reads
  the map again, and its app stores where the bucket is; rows a stopped clean-up left go at the next move;
- two movers at once: the second is refused;
- spreading buckets after a group is added: each group gets its share, from the groups with most.

    uv run --extra server python scripts/check_moves.py     # needs PostgreSQL's programs (scripts/pg.py)
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pg  # noqa: E402
from check_groups import rows, sql  # noqa: E402
from check_relays import App, signed  # noqa: E402
from checklib import check, summary, until  # noqa: E402

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import server.relay as relay_mod  # noqa: E402
import server.store as store_mod  # noqa: E402
from server import moves  # noqa: E402
from server.app import Settings, make_app  # noqa: E402
from server.db import DatabaseError  # noqa: E402
from server.policy import CodeBook  # noqa: E402
from server.store import BUCKETS, Store, bucket  # noqa: E402
from texloom.crypto import Keys, b64e  # noqa: E402

relay_mod.BEAT, relay_mod.GONE_AFTER, relay_mod.HEAD_CHECK = 0.2, 1.0, 1.0
store_mod.MAP_EVERY = 1
CODE = "AAAABBBBCCCC"


class Writer:
    """An app writing change after change, each once the one before is acknowledged; closed, it connects again and
    sends again what wasn't (as apps do)."""

    def __init__(self, c: TestClient, keys: Keys):
        self.c, self.keys = c, keys
        self.acked: dict[int, int] = {}  # change number -> its seq
        self.closes: list[int] = []
        self.stop = False

    async def run(self) -> None:
        i = 0
        while not self.stop:
            app = App(self.c, self.keys, CODE)
            try:
                await app.join()
            except AssertionError:  # (refused while the bucket is fenced: try again)
                self.closes.append(app.ws.close_code or 0)
                await asyncio.sleep(0.1)
                continue
            while not self.stop and not app.closed:
                data = f"change {i}".encode()
                await app.send({"t": "up", "id": str(i), "d": b64e(data), "s": signed(self.keys, b"upd:", data)})
                await until(lambda: bool(app.got("ack", id=str(i))) or app.closed, 10)
                if ack := app.got("ack", id=str(i)):
                    self.acked[i] = ack[-1]["q"]
                    i += 1
            if app.closed:
                self.closes.append(app.ws.close_code or 0)
            else:
                await app.close()


async def in_use(one: TestClient, two: TestClient, store: Store, main: str, g1: str) -> None:
    print("a bucket moved while a project in it is written to:")
    k = Keys.generate()
    while store.map[bucket(k.project)] != "main":
        k = Keys.generate()
    b = bucket(k.project)
    w = Writer(one, k)
    task = asyncio.create_task(w.run())
    await until(lambda: len(w.acked) >= 20, 10)
    blob = os.urandom(3000)
    bid = os.urandom(16).hex()
    r = await one.put(f"/blob/{k.project}/{bid}", data=blob, headers={"X-Sig": signed(k, f"blob:{bid}:".encode(), blob)})
    check("before: changes and a stored file in main", r.status == 201 and await rows(main, "log", k.project) >= 20, r.status)
    n = await moves.move(store, [b], "g1", wait=1.5)
    check("the move says one bucket moved", n == 1, n)
    await until(lambda: bool(w.closes), 10)
    at_move = len(w.acked)
    await until(lambda: len(w.acked) >= at_move + 20, 10)
    w.stop = True
    await task
    seqs = sorted(w.acked.values())
    check("the app went on after the move", len(w.acked) >= at_move + 20, (at_move, len(w.acked)))
    check("its connection was closed by the move (going away, or try again while fenced), and it connected again",
          bool(w.closes) and set(w.closes) <= {1001, 1013}, w.closes)
    import asyncpg
    c = await asyncpg.connect(g1)
    try:
        log_ = [(int(r["seq"]), bytes(r["data"]).decode()) for r in await c.fetch(
            "SELECT seq, data FROM log WHERE project=$1 ORDER BY seq", k.project)]
    finally:
        await c.close()
    stored = {d: q for q, d in log_}
    check("the log in g1 numbered without a gap, each change once (one stored but not yet acknowledged when the app "
          "stopped may be there too)", [q for q, _ in log_] == list(range(1, len(log_) + 1)) and len(stored) == len(log_)
          and len(log_) - len(seqs) in (0, 1), (len(log_), len(seqs)))
    check("every acknowledged change is there, with the number it was acknowledged with",
          all(stored.get(f"change {i}") == q for i, q in w.acked.items()))
    seqs = [q for q, _ in log_]
    check("nothing of it left in main", await rows(main, "log", k.project) == 0 and await rows(main, "head", k.project) == 0
          and await rows(main, "projects", k.project) == 0 and await rows(main, "stored", k.project) == 0)
    check("main has given the bucket up, g1 holds its next generation, and the map says so", await rows_fenced(main, b)
          and store.map[b] == "g1" and store.gens[b] == 1
          and all(r.store.group_of(k.project) == "g1" for r in relays))
    r = await one.get(f"/blob/{k.project}/{bid}")
    check("its stored file still downloads (the file store doesn't move)", r.status == 200 and await r.read() == blob, r.status)
    check("and is counted in g1", await rows(g1, "stored", k.project) == 1)
    c = App(two, k)
    log = await c.join()
    check("an app on the other relay catches up to every change", [e["q"] for e in log["entries"]] == seqs, len(log["entries"]))
    await c.close()

    print("moved back:")
    await moves.move(store, [b], "main", wait=0.5)
    d = App(two, k, CODE)
    await d.join()
    data = b"after moving back"
    await d.send({"t": "up", "id": "x", "d": b64e(data), "s": signed(k, b"upd:", data)})
    ack = await d.heard_one("ack", 5, id="x")
    check("stored in main again, numbered on (its third generation, g1's given up)", ack is not None and ack["q"] == len(seqs) + 1
          and await rows(main, "log", k.project) == len(seqs) + 1 and not await rows_fenced(main, b)
          and store.gens[b] == 2 and await rows_fenced(g1, b), ack)
    await d.close()


async def rows_fenced(url: str, b: int) -> bool:
    import asyncpg
    c = await asyncpg.connect(url)
    try:
        return await c.fetchval("SELECT gen FROM held WHERE bucket=$1", b) == -1
    finally:
        await c.close()


async def stopped(one: TestClient, store: Store, main: str, g1: str) -> None:
    print("a move that stopped after the fence:")
    k = Keys.generate()
    while store.map[bucket(k.project)] != "main":
        k = Keys.generate()
    b = bucket(k.project)
    a = App(one, k, CODE)
    await a.join()
    for i in range(3):
        await a.send({"t": "up", "id": str(i), "d": b64e(f"{i}".encode()), "s": signed(k, b"upd:", f"{i}".encode())})
        await a.heard_one("ack", 5, id=str(i))
    await a.close()
    real = moves._set_map

    async def stops(*_a) -> None:
        raise DatabaseError("stopped (the check)")
    moves._set_map = stops  # type: ignore[assignment]
    try:
        await moves.move(store, [b], "g1", wait=0)
        said = ""
    except DatabaseError as e:
        said = str(e)
    finally:
        moves._set_map = real  # type: ignore[assignment]
    check("stopped: main gave it up, copied to g1, the map unchanged", "stopped" in said and await rows_fenced(main, b)
          and await rows(g1, "log", k.project) == 3 and store.map[b] == "main")
    await moves.move(store, [b], "g1", wait=0.5)
    check("run again, it finishes: the map changed, main's rows gone", store.map[b] == "g1"
          and await rows(main, "log", k.project) == 0 and await rows(g1, "log", k.project) == 3)


async def stale_map(two: TestClient, store: Store, main: str, g1: str) -> None:
    print("a relay whose map is two moves old, and a clean-up that stopped:")
    k = Keys.generate()
    while store.map[bucket(k.project)] != "main":
        k = Keys.generate()
    b = bucket(k.project)
    other = next(r for r in relays if r.number == 2 or r is relays[-1])
    real_clean = moves.clean_up

    async def stops(*_a) -> None:
        raise DatabaseError("stopped (the check)")
    await moves.move(store, [b], "g1", wait=0)
    moves.clean_up = stops  # type: ignore[assignment]
    try:
        with contextlib.suppress(DatabaseError):
            await moves.move(store, [b], "main", wait=0)  # (there and back: main holds its third generation)
    finally:
        moves.clean_up = real_clean  # type: ignore[assignment]
    other.store.map[b], other.store.gens[b] = "main", 0  # (this relay never heard of either move)
    a = App(two, k, CODE)
    try:
        await a.join()
        joined = True
    except AssertionError:
        joined = False
    check("its app is refused by main, which holds a later generation, and asked to try again",
          not joined and a.ws.close_code == 1013, a.ws.close_code)
    await until(lambda: other.store.gens[b] == 2, 5)
    a = App(two, k, CODE)
    await a.join()
    data = b"once the map is read again"
    await a.send({"t": "up", "id": "1", "d": b64e(data), "s": signed(k, b"upd:", data)})
    ack = await a.heard_one("ack", 5, id="1")
    check("the relay reads the map again, and its app stores in main", ack is not None and await rows(main, "log", k.project) == 1, ack)
    await a.close()
    await sql(g1, "INSERT INTO projects(project, created, owner) VALUES ($1, 0, 'x') ON CONFLICT DO NOTHING", k.project)
    n = await moves.clean_left(store)
    check("the next move removes what the stopped clean-up left in g1", n >= 1 and await rows(g1, "projects", k.project) == 0, n)


async def two_movers(store: Store, main: str) -> None:
    print("two movers at once:")
    async with store.db.lock(moves.MOVE_LOCK):
        try:
            await moves.move(store, [5], "g1", wait=0, lock_wait=1)
            said = ""
        except DatabaseError as e:
            said = str(e)
    check("the second waits, and is refused if the first goes on", "is running" in said, said)


async def spread(store: Store) -> None:
    print("spreading buckets:")
    plan = await moves.plan_spread(store)
    held = {g: sum(1 for x in store.map if x == g) for g in store.groups}
    after = dict(held)
    for b, g in plan:
        after[store.map[b]] -= 1
        after[g] += 1
    check("after a group is added, each group's share: as many as each other", sorted(after.values()) == [BUCKETS // 2] * 2,
          (held, after))
    check("taken from the group with most", all(store.map[b] == "main" and g == "g1" for b, g in plan), plan[:3])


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
        codes.write_text(f"default 0\n{CODE} 10M one\n")
        files = tmp / "files"  # (one file store for both relays, as a bucket would be)

        def server(name: str) -> TestServer:
            from server.files import FolderFiles
            return TestServer(make_app(Settings(database=main_url, groups={"g1": g1}, bus="memory:check-moves",
                                                data=tmp / name, codes=CodeBook(codes), files=FolderFiles(files))))
        async with TestClient(server("one")) as one, TestClient(server("two")) as two:
            store = await Store.open(main_url, data=tmp / "mover", groups={"g1": g1})  # (the command line's)
            try:
                await in_use(one, two, store, main_url, g1)
                await stopped(one, store, main_url, g1)
                await stale_map(two, store, main_url, g1)
                await two_movers(store, main_url)
                await spread(store)
            finally:
                await store.close()
    return summary("moving buckets")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(asyncio.run(main()))
