"""Short links: a project link (its keys) sealed under a short code, so it can be shared as
https://app.texloom.org/#k7Qm2xPw9aRt instead of a hundred-odd characters of keys.

The code is in the link's fragment, which browsers never send, and the server never sees it. Clients
run it through Argon2id (slow and memory-hard on purpose) to get this entry's id and the key that
seals the full link (web/src/shortlinks.ts, texloom/shortlink.py), so an entry here is opaque: a
copy of the database lets nobody open one without guessing its code, at Argon2id's cost per guess.

An entry belongs to a project: only someone who can sign for it (its owner, or a personal link the
owner hasn't revoked) can make one, and they're deleted with the project. Whoever made one, or the
owner, can delete it, after which it no longer opens. Deleting one doesn't take back access from
whoever opened it already: revoking a personal link, or moving the project to new keys, does.
"""

from __future__ import annotations

import re
import time

from .db import Database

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

    async def get(self, sid: str) -> tuple[str, bytes] | None:
        """(project, sealed link) of an entry."""
        row = await self.db.fetchrow("SELECT project, data FROM short WHERE id=$1", sid)
        return (row["project"], row["data"]) if row else None

    async def put(self, sid: str, project: str, data: bytes, by: str) -> str:
        """Store an entry made by `by` ("owner" or a personal key): "ok" (also if it's stored
        already, as it is), "taken" (another entry has that id) or "full"."""
        async with self.db.tx() as c:
            old = await c.fetchrow("SELECT project, data FROM short WHERE id=$1", sid)
            if old:
                return "ok" if old["project"] == project and bytes(old["data"]) == data else "taken"
            n = await c.fetchrow("SELECT COUNT(*) AS everyone, COUNT(*) FILTER (WHERE project=$1) AS mine FROM short", project)
            if n["mine"] >= MAX_PER_PROJECT or n["everyone"] >= MAX_TOTAL:
                return "full"
            await c.execute("INSERT INTO short(id, project, data, maker, created) VALUES ($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING",
                            sid, project, data, by, time.time())
            return "ok"

    async def made_by(self, sid: str) -> tuple[str, str] | None:
        """(project, who made it) of an entry."""
        row = await self.db.fetchrow("SELECT project, maker FROM short WHERE id=$1", sid)
        return (row["project"], row["maker"]) if row else None

    async def delete(self, sid: str) -> None:
        await self.db.execute("DELETE FROM short WHERE id=$1", sid)
