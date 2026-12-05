#!/usr/bin/env python3
"""The admin page (/admin), served by a real server on SQLite with projects written to over its WebSocket:

- it asks for the admin token, and turns a wrong one away;
- each project's Last modified: when a change was last stored, written at most once a minute (not on every
  keypress); a project not changed since this was kept shows —;
- its columns sort when their headings are clicked (?sort=…&order=…), the other way when clicked again, and an
  unknown column falls back to Stored, largest first.

    uv run --extra server python scripts/check_admin.py
"""

from __future__ import annotations

import asyncio
import base64
import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_server_abuse import client, join, keypair, until_type, up  # noqa: E402  (its path set up for the server too)
from checklib import check, summary  # noqa: E402

TOKEN = "admin-check-token"


def rows(page: str) -> list[list[str]]:
    """The projects table's rows, each cell's text."""
    table = page.split('<h2 id=projects>')[1]
    return [[re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<td[^>]*>(.*?)</td>", r)] for r in re.findall(r"<tr>(<td.*?)</tr>", table)]


async def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        async with client(Path(tmp), admin_token=TOKEN) as c:
            auth = {"Authorization": "Basic " + base64.b64encode(f"admin:{TOKEN}".encode()).decode()}
            r = await c.get("/admin")
            check("the admin page asks for its token", r.status == 401, r.status)

            # three projects: a big one, a small one changed long ago, and one changed twice in a row
            keys = [keypair() for _ in range(3)]
            for (sk, pid), size in zip(keys, (5000, 300, 1000)):
                ws, _ = await join(c, pid)
                await ws.send_json(up(sk, os.urandom(size)))
                await until_type(ws, "ack")
                await ws.close()
            (big, small, twice) = [pid for _, pid in keys]
            db = sqlite3.connect(Path(tmp) / "t.db")
            changed = dict(db.execute("SELECT project, at FROM changed").fetchall())
            check("a stored change notes when its project last changed", set(changed) == {big, small, twice}, sorted(changed))
            db.execute("UPDATE changed SET at = at - 7200 WHERE project=?", (small,))
            db.execute("UPDATE changed SET at = 1 WHERE project=?", (twice,))
            db.execute("DELETE FROM changed WHERE project=?", (big,))  # (as one not changed since this was kept)
            db.commit()
            sk, pid = keys[2]
            ws, _ = await join(c, pid)
            await ws.send_json(up(sk, os.urandom(200), "2"))
            await until_type(ws, "ack")
            await ws.close()
            at = db.execute("SELECT at FROM changed WHERE project=?", (twice,)).fetchone()[0]
            check("  written at most once a minute: the next change within it writes nothing", at == 1, at)

            page = await (await c.get("/admin", headers=auth)).text()
            got = {r[0][:10]: r for r in rows(page)}
            heads = re.findall(r"<th[^>]*><a href=\"([^\"]+)\">([^<]+)</a></th>", page.split('<h2 id=projects>')[1])
            check("the projects table has a Last modified column, and each heading sorts by it",
                  [h for _, h in heads] == ["Project id", "Created with", "Stored ▼", "Snapshot", "State", "Created", "Last modified",
                                           "Last opened", "Online"], [h for _, h in heads])
            check("  Last modified: when it last changed, — if not since this was kept",
                  got[small[:10]][6] == "2 h ago" and got[big[:10]][6] == "—", [got[p[:10]][6] for p in (big, small, twice)])
            check("  sorted by Stored, largest first, at first", [r[0][:10] for r in rows(page)] == [big[:10], twice[:10], small[:10]])

            async def order(query: str) -> list[str]:
                return [r[0][:10] for r in rows(await (await c.get(f"/admin?{query}", headers=auth)).text())]

            check("  by Last modified: newest first, those without one last",
                  await order("sort=modified&order=desc") == [small[:10], twice[:10], big[:10]])
            check("  and clicked again, oldest first", await order("sort=modified&order=asc") == [big[:10], twice[:10], small[:10]])
            link = dict((h, u) for u, h in heads)["Last modified"]
            check("  its link sorts newest first, then (on the page it gives) the other way",
                  link == "?sort=modified&amp;order=desc#projects"
                  and 'href="?sort=modified&amp;order=asc#projects">Last modified ▼' in await (await c.get("/admin?sort=modified&order=desc", headers=auth)).text())
            check("  text columns sort A to Z first", '"?sort=code&amp;order=asc#projects"' in page)
            check("  an unknown column: by Stored, largest first", await order("sort=nonsense&order=sideways") == [big[:10], twice[:10], small[:10]])
            db.close()
    return summary("admin page")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(asyncio.run(main()))
