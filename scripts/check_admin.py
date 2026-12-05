#!/usr/bin/env python3
"""The admin page (/admin), served by a real server on SQLite with projects written to over its WebSocket:

- it asks for the admin token, and turns a wrong one away;
- each project's Last modified: when a change was last stored, written at most once a minute (not on every
  keypress); a project not changed since this was kept shows —;
- the projects' and creation codes' columns sort when their headings are clicked (?projects=…&projects_order=…,
  ?codes=…), the other way when clicked again, each keeping the other's order; an unknown column sorts as at first
  (projects by Stored, largest first; codes in their file's order).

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

from check_server_abuse import (  # (its path set up for the server too)
    client,
    join,
    keypair,
    until_type,
    up,
)
from checklib import check, summary

TOKEN = "admin-check-token"


# three creation codes besides the default: their allowances, labels and last days
CODES = "default 10M\nABCD-EFGH-JKMN 1G Zeta until=2099-01-01\nPQRS-TVWX-YZ23 5M Alpha\n4567-89AB-CDEF 100M Mid until=2030-06-01\n"


def section(page: str, name: str) -> str:
    """A table's part of the page: from its heading to the next."""
    return page.split(f"<h2 id={name}>")[1].split("<h2")[0]


def rows(page: str, name: str = "projects") -> list[list[str]]:
    """A table's rows, each cell's text."""
    table = section(page, name)
    return [[re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<td[^>]*>(.*?)</td>", r)] for r in re.findall(r"<tr>(<td.*?)</tr>", table)]


async def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        async with client(Path(tmp), CODES, admin_token=TOKEN) as c:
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
            heads = re.findall(r"<th[^>]*><a href=\"([^\"]+)\">([^<]+)</a></th>", section(page, "projects"))
            check("the projects table has a Last modified column, and each heading sorts by it",
                  [h for _, h in heads] == ["Project id", "Created with", "Stored ▼", "Snapshot", "State", "Created", "Last modified",
                                           "Last opened", "Online"], [h for _, h in heads])
            check("  Last modified: when it last changed, — if not since this was kept",
                  got[small[:10]][6] == "2 h ago" and got[big[:10]][6] == "—", [got[p[:10]][6] for p in (big, small, twice)])
            check("  sorted by Stored, largest first, at first", [r[0][:10] for r in rows(page)] == [big[:10], twice[:10], small[:10]])

            async def order(query: str, name: str = "projects") -> list[str]:
                return [r[0][:10] for r in rows(await (await c.get(f"/admin?{query}", headers=auth)).text(), name)]

            check("  by Last modified: newest first, those without one last",
                  await order("projects=modified&projects_order=desc") == [small[:10], twice[:10], big[:10]])
            check("  and clicked again, oldest first", await order("projects=modified&projects_order=asc") == [big[:10], twice[:10], small[:10]])
            link = {h: u for u, h in heads}["Last modified"]
            sorted_page = await (await c.get("/admin?projects=modified&projects_order=desc", headers=auth)).text()
            check("  its link sorts newest first, then (on the page it gives) the other way",
                  link == "?projects=modified&amp;projects_order=desc#projects"
                  and 'href="?projects=modified&amp;projects_order=asc#projects">Last modified ▼' in sorted_page)
            check("  text columns sort A to Z first", '"?projects=code&amp;projects_order=asc#projects"' in page)
            check("  an unknown column: by Stored, largest first",
                  await order("projects=nonsense&projects_order=sideways") == [big[:10], twice[:10], small[:10]])

            # the creation codes: in the file's order, or by any column
            labels = lambda q: order(q, "codes")  # (a code's label, as far as the first 10 characters)
            cheads = [h for _, h in re.findall(r"<th[^>]*><a href=\"([^\"]+)\">([^<]+)</a></th>", section(page, "codes"))]
            check("the creation codes' headings sort them too", cheads == ["Label", "Code", "Valid until", "Allowance", "Used", "Projects"], cheads)
            check("  at first in the codes' order, the default first", await labels("") == ["default (n", "Zeta", "Alpha", "Mid"])
            check("  by label, A to Z", await labels("codes=label") == ["Alpha", "default (n", "Mid", "Zeta"])
            check("  by allowance, largest first", await labels("codes=allowance") == ["Zeta", "Mid", "default (n", "Alpha"])
            check("  by last day, soonest first, those that don't expire last", await labels("codes=until") == ["Mid", "Zeta", "default (n", "Alpha"])
            check("  and the other way", await labels("codes=until&codes_order=desc") == ["Zeta", "Mid", "default (n", "Alpha"])
            check("  by projects, most first", (await labels("codes=projects"))[0] == "default (n")
            both = await (await c.get("/admin?projects=modified&projects_order=desc&codes=allowance&codes_order=desc", headers=auth)).text()
            check("  sorting one table keeps the other's order in its links",
                  'href="?projects=modified&amp;projects_order=desc&amp;codes=label&amp;codes_order=asc#codes"' in both
                  and 'href="?codes=allowance&amp;codes_order=desc&amp;projects=stored&amp;projects_order=desc#projects"' in both
                  and [r[0][:10] for r in rows(both)] == [small[:10], twice[:10], big[:10]])
            db.close()
    return summary("admin page")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(asyncio.run(main()))
