"""Short links (server/shortlinks.py): https://app.texloom.org/#k7Qm2xPw9aRt stands for a full
project link, kept sealed on that server. Argon2id turns the code into the entry's id and the key
that seals it, so the server can't read it. The web app makes them (web/src/shortlinks.ts, which
this must match); the desktop app and the command line open them."""

from __future__ import annotations

import asyncio
import re
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from . import tls
from .crypto import unseal

CODE_RE = re.compile(r"[1-9A-HJ-NP-Za-km-z]{12}")  # base58: 12 of them, about 70 bits
SALT = b"texloom short link v1"


class ShortLinkError(Exception):
    pass


def parts(link: str) -> tuple[str, str] | None:
    """(server, code) of a short link, or None if `link` isn't one."""
    u = urlsplit(link.strip())
    if u.scheme not in ("https", "http") or not u.netloc or not CODE_RE.fullmatch(u.fragment):
        return None
    return f"{u.scheme}://{u.netloc}", u.fragment


def derive(code: str) -> tuple[str, bytes]:
    """(entry id, sealing key) for a code: Argon2id, 64 MiB, two passes."""
    out = Argon2id(salt=SALT, length=48, iterations=2, lanes=1, memory_cost=64 * 1024).derive(code.encode())
    return out[:16].hex(), out[16:]


async def expand(link: str) -> str:
    """The full link a short link stands for (on the short link's server); any other link as it is."""
    found = parts(link)
    if not found:
        return link
    import aiohttp
    server, code = found
    sid, key = await asyncio.to_thread(derive, code)
    try:
        async with aiohttp.ClientSession(connector=tls.connector(), timeout=aiohttp.ClientTimeout(total=20)) as http, \
                http.get(f"{server}/api/short/{sid}") as r:
            if r.status == 404:
                raise ShortLinkError("this short link doesn't work: it was deleted, or isn't typed as it was sent")
            if not r.ok:
                raise ShortLinkError(f"couldn't open the short link: its server answered {r.status}")
            data = await r.read()
    except (aiohttp.ClientError, TimeoutError) as e:
        raise ShortLinkError(f"couldn't open the short link: {e}") from e
    try:
        fragment = unseal(key, data).decode()
    except Exception as e:  # (a damaged entry: InvalidTag, or not UTF-8)
        raise ShortLinkError("this short link doesn't work: what its server has can't be opened") from e
    if not parse_qs(fragment).get("p"):
        raise ShortLinkError("this short link doesn't work: what its server has isn't a project link")
    return f"{server}/#{fragment}"
