"""Short links: a project link (its keys) sealed under a short code, so it can be shared as
https://app.texloom.org/#k7Qm2xPw9aRt instead of a hundred-odd characters of keys.

The code is in the link's fragment, which browsers never send, and the server never sees it. Clients
run it through Argon2id (slow and memory-hard on purpose) to get this entry's id and the key that
seals the full link (web/src/shortlinks.ts, texloom/shortlink.py), so an entry here is opaque: a
copy of the database lets nobody open one without guessing its code, at Argon2id's cost per guess.

An entry belongs to a project: only its owner can make one (for any of the project's links), and
they're deleted with the project. The owner can delete one, after which it no longer opens, or all
of the project's at once. Deleting one doesn't take back access from whoever opened it already:
revoking a personal link, or moving the project to new keys, does.

A project has at most MAX_PER_PROJECT entries, counted exactly. The server's total (MAX_TOTAL) is
checked against a count read again from the database at most every TOTALS_EVERY seconds, plus the
entries this server made since, as the store does its total: with several servers, it can be passed
by what they make in that time.
"""

from __future__ import annotations

import re
import time

from .db import Database
from .store import TOTALS_EVERY

SHORT_RE = re.compile(r"[0-9a-f]{32}")  # an entry's id: 16 bytes of the code's Argon2id output, in hex
MAX_SHORT = 1024  # bytes per entry: a sealed personal link is about 300
MAX_PER_PROJECT = 200
MAX_TOTAL = 500_000


def short_id(s: object) -> bool:
    return isinstance(s, str) and SHORT_RE.fullmatch(s) is not None


class ShortLinks:
    """Entries in the table `short` (created with the store's schema, store.py). In the shared
    database, like project lists: a project's group can move, its short links needn't."""

    def __init__(self, db: Database):
        self.db = db
        self._total = 0  # entries in the table, as last read (and counting those made here since)
        self._total_at: float | None = None  # when it was read (time.monotonic()); None: not yet

    async def get(self, sid: str) -> tuple[str, bytes] | None:
        """(project, sealed link) of an entry."""
        row = await self.db.fetchrow("SELECT project, data FROM short WHERE id=$1", sid)
        return (row["project"], row["data"]) if row else None

    async def put(self, sid: str, project: str, data: bytes) -> str:
        """Store an entry, made by the project's owner (the column `maker` is kept, always "owner"): "ok" (also
        if it's stored already, as it is), "taken" (another entry has that id) or "full"."""
        async with self.db.tx() as c:
            old = await c.fetchrow("SELECT project, data FROM short WHERE id=$1", sid)
            if old:
                return "ok" if old["project"] == project and bytes(old["data"]) == data else "taken"
            if self._total_at is None or time.monotonic() - self._total_at >= TOTALS_EVERY:
                self._total, self._total_at = int(await c.fetchval("SELECT COUNT(*) FROM short")), time.monotonic()
            # (the project's own, through the index short_project rather than the whole table)
            if self._total >= MAX_TOTAL or int(await c.fetchval("SELECT COUNT(*) FROM short WHERE project=$1", project)) >= MAX_PER_PROJECT:
                return "full"
            await c.execute("INSERT INTO short(id, project, data, maker, created) VALUES ($1,$2,$3,'owner',$4) ON CONFLICT DO NOTHING",
                            sid, project, data, time.time())
            self._total += 1
            return "ok"

    async def delete(self, sid: str) -> None:
        await self.db.execute("DELETE FROM short WHERE id=$1", sid)

    async def delete_all(self, project: str) -> None:
        await self.db.execute("DELETE FROM short WHERE project=$1", project)
