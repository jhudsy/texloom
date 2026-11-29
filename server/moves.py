"""Moving buckets of projects between database groups while they're in use (issue 58; DESIGN.md, "Projects across
several databases"): texloom-server --move-buckets, --spread-buckets and --buckets.

A bucket moves in four steps:
1. its projects' rows are copied to the new group while they go on being used (any left there by a move that
   stopped are cleared first);
2. holding the bucket alone in the old group (every transaction on one of its projects holds it shared:
   Store._unfenced), what changed meanwhile is copied, and committed in the new group with the bucket's next
   generation; then the old group gives it up (generation -1). A store is refused unless the group holds the
   generation its relay's map names, so a relay whose map is out of date can't store in either (it is told Moved,
   reads the map again, and its app sends again). A fence alone, lifted when a bucket moves back, isn't enough:
   models/moves found a relay whose map was two moves old storing in a group before the map named it;
3. the map in the shared database is changed, and every relay told: they close the moved projects' connections,
   and the apps catch up from the new group;
4. once the relays have had time to read the map (CLEAN_AFTER), the old group's rows go. Stored files don't move:
   the file store is keyed by project, not by group.

A move that stops is finished by running it again: a bucket the map's group has given up had been copied whole to the
group holding its next generation (step 2 commits the copy before giving it up), so only the map is left to change;
before that, the move starts again. Rows a stopped clean-up left in a group that gave a bucket up go at the start of
the next move (clean_left).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import defaultdict

from .db import Database, DatabaseError
from .store import BUCKETS, MAIN, MAP_CHANNEL, TABLES, Store, key

log = logging.getLogger("texloom.relay")

MOVE_LOCK = 7319  # held by whoever moves buckets, or backs up several groups, on the shared database: one at a time
LOCK_WAIT = 1800  # seconds a move or a backup waits for the other
CLEAN_AFTER = 60  # seconds after the map changed before the old group's rows go: every relay has read it (MAP_EVERY)
PROJECT_TABLES = {t: k for t, k in TABLES.items() if k[0] == "project"}
# a project's rows that are never changed once written, only added and deleted: copied again by what differs (the log,
# the bulk, by number and content: a snapshot takes the number of the change it ends at); every other table, small per
# project, is replaced whole
GROWING = {"log": "seq, h", "gone": "h", "kept": "h"}
# the tables any project has a row in (the rest only beside these): listed to find a bucket's projects
FIRST = ("head", "projects", "mode", "revoked", "deleted", "floor", "usage", "stored", "trash")
# a project's bucket in SQL, as store.bucket works it out: the low 12 bits of the first four bytes of its sha256
BUCKET_SQL = ("(((get_byte(sha256(convert_to(project, 'UTF8')), 2) & 15) << 8)"
              " | get_byte(sha256(convert_to(project, 'UTF8')), 3))")


async def bucket_projects(c, b: int) -> list[str]:
    """The projects in bucket `b` that group `c` (a database, or a transaction on one) has rows for."""
    union = " UNION ".join(f"SELECT project FROM {t}" for t in FIRST)
    return sorted(r["project"] for r in await c.fetch(f"SELECT project FROM ({union}) p WHERE {BUCKET_SQL} = $1", b))


async def bucket_sizes(c) -> dict[int, int]:
    """What each bucket's projects store in a group (its usage ledger), by bucket: the cheapest to move first."""
    return {int(r["b"]): int(r["n"]) for r in await c.fetch(
        f"SELECT {BUCKET_SQL} AS b, SUM(bytes) AS n FROM usage GROUP BY {BUCKET_SQL}")}


async def _rows(c, table: str, projects: list[str], where: str = "", *args) -> list:
    return await c.fetch(f"SELECT * FROM {table} WHERE project = ANY($1::text[]){where}", projects, *args)


async def _insert(c, table: str, rows: list) -> None:
    if rows:
        cols = list(rows[0].keys())
        await c.executemany(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(f'${i + 1}' for i in range(len(cols)))})",
                            [tuple(r) for r in rows])


async def _clear(c, projects: list[str]) -> None:
    for t in PROJECT_TABLES:
        await c.execute(f"DELETE FROM {t} WHERE project = ANY($1::text[])", projects)


async def _copy_all(src: Database, dst: Database, projects: list[str]) -> int:
    """Step 1: every row of `projects`, a project at a time, while they're in use (what changes meanwhile, step 2)."""
    n = 0
    for p in projects:
        async with dst.tx() as d:
            for t in PROJECT_TABLES:
                rows = await _rows(src, t, [p])
                await _insert(d, t, rows)
                n += len(rows)
    return n


async def _copy_changed(a, d, projects: list[str]) -> int:
    """Step 2, holding the bucket alone in the old group (`a`, its transaction): make the new group's rows (`d`, its
    transaction) what the old group's are: the growing tables by what differs, the rest replaced whole."""
    n = 0
    for t in PROJECT_TABLES:
        if t in GROWING:
            cols = GROWING[t]
            have = {tuple(r) for r in await d.fetch(f"SELECT project, {cols} FROM {t} WHERE project = ANY($1::text[])", projects)}
            want = {tuple(r) for r in await a.fetch(f"SELECT project, {cols} FROM {t} WHERE project = ANY($1::text[])", projects)}
            names = ["project", *[c.strip() for c in cols.split(",")]]
            arrays = ", ".join(f"${i + 1}::{'text' if c == 'project' else 'bigint' if c == 'seq' else 'bytea'}[]"
                               for i, c in enumerate(names))
            for gone, c in ((have - want, d), (want - have, None)):
                if not gone:
                    continue
                cols_of = [[row[i] for row in sorted(gone)] for i in range(len(names))]
                if c is d:  # (in the new group but not the old any more: compacted, or evicted, meanwhile)
                    await d.execute(f"DELETE FROM {t} t USING unnest({arrays}) AS x({', '.join(names)}) WHERE "
                                    + " AND ".join(f"t.{c_} = x.{c_}" for c_ in names), *cols_of)
                else:  # (added meanwhile)
                    rows = await a.fetch(f"SELECT {t}.* FROM {t} JOIN unnest({arrays}) AS x({', '.join(names)}) ON "
                                         + " AND ".join(f"{t}.{c_} = x.{c_}" for c_ in names), *cols_of)
                    await _insert(d, t, rows)
                    n += len(rows)
        else:
            await d.execute(f"DELETE FROM {t} WHERE project = ANY($1::text[])", projects)
            rows = await _rows(a, t, projects)
            await _insert(d, t, rows)
            n += len(rows)
    return n


HOLD = "INSERT INTO held(bucket, gen) VALUES ($1, $2) ON CONFLICT (bucket) DO UPDATE SET gen=excluded.gen"


async def _held(c, b: int) -> int:
    return int(await c.fetchval("SELECT COALESCE((SELECT gen FROM held WHERE bucket=$1), 0)", b))


async def _set_map(store: Store, b: int, group: str, gen: int) -> None:
    await store.db.execute("INSERT INTO buckets(bucket, grp, gen) VALUES ($1, $2, $3) ON CONFLICT (bucket) "
                           "DO UPDATE SET grp=excluded.grp, gen=excluded.gen", b, group, gen)
    store.map[b], store.gens[b] = group, gen
    with contextlib.suppress(DatabaseError, OSError):
        await store.db.notify(MAP_CHANNEL, "")  # (the relays read it again within MAP_EVERY anyway)


async def move_bucket(store: Store, b: int, to: str) -> tuple[str, list[str]]:
    """Move bucket `b` to group `to` (steps 1 to 3); returns the group it was in and its projects, whose rows there
    go once the relays have read the map (clean_up)."""
    if to not in store.groups:
        raise DatabaseError(f"no database group {to!r} in this server's settings")
    frm, gen = store.map[b], store.gens[b]
    if frm == to:
        return frm, []
    src, dst = store.groups[frm], store.groups[to]
    if await _held(src, b) != gen:  # (a move that stopped after the old group gave it up: the map is left)
        has = [g for g, d in store.groups.items() if await _held(d, b) == gen + 1]
        if len(has) != 1:
            raise DatabaseError(f"bucket {b}: {frm} has given it up, but {len(has)} group(s) hold its next generation")
        projects = await bucket_projects(src, b)
        await _set_map(store, b, has[0], gen + 1)
        log.info("bucket %d: finished a move to %s that had stopped", b, has[0])
        if has[0] == to:
            return frm, projects
        await clean_up(store, [(frm, projects)])  # (and on, from there, as asked)
        return await move_bucket(store, b, to)
    projects = await bucket_projects(src, b)
    async with dst.tx() as d:  # (anything a move that stopped left there)
        await _clear(d, projects)
    copied = await _copy_all(src, dst, projects)
    async with src.tx() as a:
        await a.execute("SELECT pg_advisory_xact_lock($1)", key("bucket", str(b)))  # (writers to it wait, then are refused)
        projects = sorted(set(projects) | set(await bucket_projects(a, b)))  # (new ones meanwhile)
        async with dst.tx() as d:
            changed = await _copy_changed(a, d, projects)
            await d.execute(HOLD, b, gen + 1)
        await a.execute(HOLD, b, -1)
    await _set_map(store, b, to, gen + 1)
    log.info("bucket %d: %d project(s) moved from %s to %s (%d rows, %d changed meanwhile)", b, len(projects), frm, to,
             copied, changed)
    return frm, projects


async def clean_left(store: Store) -> int:
    """Rows a stopped clean-up left: those of buckets in groups that gave them up (-1) and the map doesn't name."""
    n = 0
    for g, d in store.groups.items():
        for r in await d.fetch("SELECT bucket FROM held WHERE gen = -1"):
            b = int(r["bucket"])
            if store.map[b] != g and (projects := await bucket_projects(d, b)):
                async with d.tx() as c:
                    await _clear(c, projects)
                n += len(projects)
                log.info("bucket %d: %d project(s) left in %s by a move that stopped, removed", b, len(projects), g)
    return n


async def clean_up(store: Store, moved: list[tuple[str, list[str]]]) -> None:
    """Step 4: the moved projects' rows in the groups they left (their buckets' fences stay)."""
    for frm, projects in moved:
        if projects:
            async with store.groups[frm].tx() as c:
                await _clear(c, projects)


@contextlib.asynccontextmanager
async def turn(store: Store, wait: float = LOCK_WAIT):
    """Holding MOVE_LOCK: moves, and backups of several groups, one at a time (so that a backup's groups agree on where
    each bucket is). Waits up to `wait` seconds for whoever holds it; DatabaseError if it's still held."""
    left = wait
    while True:
        async with store.db.lock(MOVE_LOCK) as got:
            if got:
                yield
                return
        if left <= 0:
            raise DatabaseError("a move of buckets, or a backup, is running: try again once it's done")
        await asyncio.sleep(min(5, left))
        left -= 5


async def move(store: Store, buckets: list[int], to: str, wait: float = CLEAN_AFTER, say=print,
               lock_wait: float = LOCK_WAIT) -> int:
    """Move `buckets` to `to`, one at a time, then clean up. Returns how many moved."""
    async with turn(store, lock_wait):
        await clean_left(store)
        moved = []
        for b in buckets:
            moved.append(await move_bucket(store, b, to))
            say(f"bucket {b}: {moved[-1][0]} -> {to} ({len(moved[-1][1])} project(s))")
        if any(p for _, p in moved):
            say(f"waiting {wait:g} s for every relay to read the map, then removing the moved rows from where they were")
            await asyncio.sleep(wait)
            await clean_up(store, moved)
        return sum(1 for frm, _ in moved if frm != to)


async def plan_spread(store: Store) -> list[tuple[int, str]]:
    """Moves that leave every group with its share of buckets (as many as each other, give or take one): from the
    groups with most, the buckets that store least first (quickest to move), to the groups with fewest."""
    names = sorted(store.groups)
    held: dict[str, list[int]] = defaultdict(list)
    for b in range(BUCKETS):
        held[store.map[b]].append(b)
    share = {g: BUCKETS // len(names) + (1 if i < BUCKETS % len(names) else 0) for i, g in enumerate(names)}
    sizes: dict[int, int] = {}
    for g in names:
        if len(held[g]) > share[g]:
            sizes.update(await bucket_sizes(store.groups[g]))
    spare = [b for g in names for b in sorted(held[g], key=lambda b: sizes.get(b, 0))[:max(0, len(held[g]) - share[g])]]
    plan = []
    for g in names:
        for _ in range(max(0, share[g] - len(held[g]))):
            plan.append((spare.pop(0), g))
    return plan
