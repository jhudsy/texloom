#!/usr/bin/env python3
"""Short links (server/shortlinks.py, web/src/shortlinks.ts, texloom/shortlink.py), against a
throwaway server (SQLite, nothing online):

- the desktop app turns a code into the id and key in scripts/shortlink-vectors.json (Argon2id),
  which web/scripts/check-shortlinks.mjs checks the web app against, so a short link made in a
  browser opens in the desktop app and on the command line;
- only someone who can sign for a project (its owner, a personal link not revoked) can make one,
  and only for a project the server keeps;
- what's stored is the sealed link: the desktop app opens it again to the full link;
- whoever made one, or the owner, can delete it, and then it no longer opens;
- deleting the project deletes its short links; a project has only so many.

    uv run --extra server python scripts/check_shortlinks.py [--postgresql]
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from checklib import check, summary  # noqa: E402
import pg  # noqa: E402
import server.shortlinks as shortlinks_mod  # noqa: E402
from server.app import Settings, make_app  # noqa: E402
from server.files import FolderFiles  # noqa: E402
from server.policy import CodeBook  # noqa: E402
from server.store import Store  # noqa: E402
from texloom import shortlink  # noqa: E402
from texloom.crypto import Keys, b64d, b64e, seal, unseal  # noqa: E402

CODES = ["k7Qm2xPw9aRt", "111111111111", "zzzzzzzzzzzz"]


def same_as_web() -> None:
    """scripts/shortlink-vectors.json, which web/scripts/check-shortlinks.mjs checks the web app against."""
    v = json.loads((ROOT / "scripts/shortlink-vectors.json").read_text())
    for link in v["links"]:
        sid, key = shortlink.derive(link["code"])
        check(f"{link['code']}: the id and key the web app finds", (sid, key.hex()) == (link["id"], link["key"]), (sid, key.hex()))
        check(f"{link['code']}: opens what the vectors seal", unseal(key, b64d(link["sealed"])).decode() == link["fragment"])
    src = (ROOT / "web/src/shortlinks.ts").read_text()
    check("the web app's settings are the desktop app's (salt, Argon2id's cost, the code's alphabet)",
          "'texloom short link v1'" in src and "{ t: 2, m: 64 * 1024, p: 1, dkLen: 48 }" in src
          and "/^[1-9A-HJ-NP-Za-km-z]{12}$/" in src and shortlink.CODE_RE.pattern == "[1-9A-HJ-NP-Za-km-z]{12}")
    check("a pasted short link is recognised, and a full link isn't one",
          shortlink.parts("https://app.texloom.org/#k7Qm2xPw9aRt") == ("https://app.texloom.org", "k7Qm2xPw9aRt")
          and shortlink.parts("https://app.texloom.org/#p=abc&k=def") is None
          and shortlink.parts("https://app.texloom.org/#k7Qm2xPw9aR0") is None)  # (0 isn't base58)


def made(keys: Keys, signer: Keys, server: str, code: str, write: bool = True) -> tuple[str, bytes, dict]:
    """What the web app sends to make a short link for `keys`' link: (id, sealed link, headers)."""
    sid, key = shortlink.derive(code)
    sealed = seal(key, keys.fragment(write).encode())
    return sid, sealed, {"X-Project": signer.project, "X-Sig": b64e(signer.sign(f"short:{sid}:".encode() + sealed))}


async def register(c: TestClient, owner: Keys) -> None:
    """The project kept on the server: one signed change, as any app's first."""
    ws = await c.ws_connect(f"/ws/{owner.project}")
    await ws.send_json({"t": "hello", "since": 0, "app": "web", "pages": 1})
    await ws.receive_json(timeout=10)
    data = b"first change"
    await ws.send_json({"t": "up", "id": "1", "d": b64e(data), "s": b64e(owner.sign(b"upd:" + data))})
    for _ in range(20):
        if (await ws.receive_json(timeout=10)).get("t") == "ack":
            break
    await ws.close()


async def needs_code(tmp: Path) -> None:
    """Where only projects made with a creation code are kept, a project without one is told so: it never will be."""
    app = make_app(Settings(database=f"sqlite:///{tmp}/n.db", data=tmp / "n", codes=CodeBook(None, "0")))
    async with TestClient(TestServer(app)) as c:
        owner = Keys.generate()
        sid, sealed, headers = made(owner, owner, str(c.make_url("")).rstrip("/"), CODES[0])
        r = await c.put(f"/api/short/{sid}", data=sealed, headers=headers)
        check("a project without a creation code, on a server that needs one, is told it needs one",
              r.status == 404 and (await r.json())["code"] == "needs-code", r.status)


async def server_side(tmp: Path) -> None:
    app = make_app(Settings(database=f"sqlite:///{tmp}/t.db", data=tmp, codes=CodeBook(None)))
    async with TestClient(TestServer(app)) as c:
        base = str(c.make_url("")).rstrip("/")
        info = await (await c.get("/api/info")).json()
        check("the server says it makes short links (/api/info)", info.get("shortLinks") is True)

        owner = Keys.generate()
        sid, sealed, headers = made(owner, owner, base, CODES[0])
        r = await c.put(f"/api/short/{sid}", data=sealed, headers=headers)
        check("a short link for a project the server doesn't keep is refused", r.status == 404 and (await r.json())["code"] == "unknown-project", r.status)

        await register(c, owner)
        r = await c.put(f"/api/short/{sid}", data=sealed, headers=headers)
        check("the owner makes a short link", r.status == 201, r.status)
        r = await c.put(f"/api/short/{sid}", data=sealed, headers=headers)
        check("making the same one again is fine", r.status == 201, r.status)
        other = seal(shortlink.derive(CODES[0])[1], b"p=x&k=y")
        r = await c.put(f"/api/short/{sid}", data=other, headers={**headers, "X-Sig": b64e(owner.sign(f"short:{sid}:".encode() + other))})
        check("another link under a code that's taken is refused", r.status == 409, r.status)

        stranger = Keys.generate()
        _, _, theirs = made(owner, stranger, base, CODES[1])
        sid2, sealed2, _ = made(owner, owner, base, CODES[1])
        r = await c.put(f"/api/short/{sid2}", data=sealed2, headers={**theirs, "X-Project": owner.project})
        check("someone who can't sign for the project can't make one for it", r.status == 403, r.status)
        r = await c.put(f"/api/short/{sid2}", data=sealed2, headers={"X-Project": owner.project, "X-Sig": b64e(owner.sign(b"short:other:" + sealed2))})
        check("a signature of something else is refused", r.status == 403, r.status)
        r = await c.put(f"/api/short/{'0' * 31}x", data=sealed2, headers=headers)
        check("an id that isn't one is refused", r.status == 400, r.status)
        r = await c.put(f"/api/short/{sid2}", data=b"x" * (shortlinks_mod.MAX_SHORT + 1), headers=headers)
        check("a big entry is refused", r.status in (403, 413), r.status)

        r = await c.get(f"/api/short/{sid}")
        check("reading one gives the sealed link, not to be cached", r.status == 200 and await r.read() == sealed and r.headers.get("Cache-Control") == "no-store")
        full = await shortlink.expand(f"{base}/#{CODES[0]}")
        check("the desktop app opens a short link to the full link", full == owner.link(base), full)
        try:
            await shortlink.expand(f"{base}/#{CODES[2]}")
            check("a short link that was never made says so", False)
        except shortlink.ShortLinkError as e:
            check("a short link that was never made says so", "doesn't work" in str(e), e)
        check("a full link is left as it is", await shortlink.expand(owner.link(base)) == owner.link(base))

        # only owners make and delete them; a personal link's holder neither
        _pub, _grant, alice, _name = owner.personal("Alice")
        sid3, sealed3, h3 = made(alice, alice, base, CODES[2])
        r = await c.put(f"/api/short/{sid3}", data=sealed3, headers=h3)
        check("someone with a personal link can't make a short link", r.status == 403, r.status)
        sid3, sealed3, h3 = made(alice, owner, base, CODES[2])
        r = await c.put(f"/api/short/{sid3}", data=sealed3, headers=h3)
        check("the owner makes one for a personal link", r.status == 201, r.status)
        r = await c.delete(f"/api/short/{sid3}", headers={"X-Sig": b64e(alice.sign(f"shortdel:{sid3}".encode()))})
        check("its holder can't delete it", r.status == 403, r.status)
        r = await c.delete(f"/api/short/{sid3}", headers={"X-Sig": b64e(stranger.sign(f"shortdel:{sid3}".encode()))})
        check("nor can someone else", r.status == 403, r.status)
        r = await c.delete(f"/api/short/{sid3}", headers={"X-Sig": b64e(owner.sign(f"shortdel:{sid3}".encode()))})
        check("the owner deletes one (revoking that personal link), which then no longer opens",
              r.status == 204 and (await c.get(f"/api/short/{sid3}")).status == 404 and (await c.get(f"/api/short/{sid}")).status == 200)

        # the owner's Delete: all of the project's short links at once, not another project's
        sid4, sealed4, h4 = made(alice, owner, base, CODES[2])
        await c.put(f"/api/short/{sid4}", data=sealed4, headers=h4)
        theirs_owner = Keys.generate()
        await register(c, theirs_owner)
        sid5, sealed5, h5 = made(theirs_owner, theirs_owner, base, "CCCCCCCCCCCC")
        await c.put(f"/api/short/{sid5}", data=sealed5, headers=h5)

        def all_gone(keys: Keys, signed_by: Keys, at: int) -> dict:
            return {"X-Project": keys.project, "X-At": str(at), "X-Sig": b64e(signed_by.sign(f"shortdel:all:{at}".encode()))}
        now = int(time.time())
        r = await c.delete("/api/short", headers=all_gone(owner, alice, now))
        check("a personal link's holder can't delete them all", r.status == 403, r.status)
        r = await c.delete("/api/short", headers=all_gone(owner, owner, now - 3600))
        check("an old request to delete them all isn't taken again", r.status == 403, r.status)
        r = await c.delete("/api/short", headers={**all_gone(owner, owner, now), "X-At": "soon"})
        check("a time that isn't one is refused", r.status == 400, r.status)
        r = await c.delete("/api/short", headers=all_gone(owner, owner, now))
        check("the owner deletes all of the project's short links, and only its own",
              r.status == 204 and (await c.get(f"/api/short/{sid}")).status == 404 and (await c.get(f"/api/short/{sid4}")).status == 404
              and (await c.get(f"/api/short/{sid5}")).status == 200, r.status)
        await c.put(f"/api/short/{sid}", data=sealed, headers=headers)

        r = await c.delete(f"/api/short/{sid}", headers={"X-Sig": b64e(owner.sign(f"shortdel:{sid}".encode()))})
        try:
            await shortlink.expand(f"{base}/#{CODES[0]}")
            check("a deleted short link no longer opens in the desktop app", False)
        except shortlink.ShortLinkError as e:
            check("a deleted short link no longer opens in the desktop app", "deleted" in str(e), e)

        old = shortlinks_mod.MAX_PER_PROJECT
        shortlinks_mod.MAX_PER_PROJECT = 1
        try:
            a, sa, ha = made(owner, owner, base, "AAAAAAAAAAAA")
            b, sb, hb = made(owner, owner, base, "BBBBBBBBBBBB")
            first, second = (await c.put(f"/api/short/{a}", data=sa, headers=ha)).status, await c.put(f"/api/short/{b}", data=sb, headers=hb)
            check("a project has only so many", first == 201 and second.status == 507 and (await second.json())["code"] == "short-full",
                  (first, second.status))
        finally:
            shortlinks_mod.MAX_PER_PROJECT = old


async def in_database(tmp: Path, url: str, kind: str) -> None:
    """The table's own calls, on SQLite and PostgreSQL alike."""
    store = await Store.open(url, FolderFiles(tmp / "files"), tmp, serving=True)
    try:
        owner = Keys.generate()
        await store.register(owner.project, "default", "check")
        shorts = shortlinks_mod.ShortLinks(store.db)
        stored = [await shorts.put("a" * 32, owner.project, b"sealed", "owner"), await shorts.put("a" * 32, owner.project, b"sealed", "owner"),
                  await shorts.put("a" * 32, owner.project, b"other", "owner"), await shorts.put("b" * 32, owner.project, b"sealed", "owner")]
        check(f"{kind}: stored, again, taken, another", stored == ["ok", "ok", "taken", "ok"], stored)
        check(f"{kind}: read back", await shorts.get("a" * 32) == (owner.project, b"sealed"))
        await shorts.delete_all(owner.project)
        check(f"{kind}: all of a project's deleted at once", await shorts.get("a" * 32) is None and await shorts.get("b" * 32) is None)
        await shorts.put("a" * 32, owner.project, b"sealed", "owner")
        await store.delete_project(owner.project, b"s" * 64, 1)
        check(f"{kind}: deleting the project deletes its short links", await shorts.get("a" * 32) is None)
    finally:
        await store.close()


async def main() -> None:
    same_as_web()
    with tempfile.TemporaryDirectory() as d:
        await server_side(Path(d))
    with tempfile.TemporaryDirectory() as d:
        await needs_code(Path(d))
    with tempfile.TemporaryDirectory() as d:
        await in_database(Path(d), f"sqlite:{Path(d) / 's.db'}", "SQLite")
    try:
        pg.bindir()
    except SystemExit:
        if "--postgresql" in sys.argv:
            raise
        print("postgresql: its programs aren't installed (scripts/pg.py), skipped")
        return
    with tempfile.TemporaryDirectory() as d, pg.running() as url:
        await in_database(Path(d), url, "PostgreSQL")


if __name__ == "__main__":
    asyncio.run(main())
    sys.exit(summary("short links"))
