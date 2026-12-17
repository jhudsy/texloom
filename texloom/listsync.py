"""Keep a person's list of projects on the server, encrypted, so it can follow them between
devices (the same format as web/src/listsync.ts, which must match).

A list is unlocked by one random secret, carried in a "sync link" (https://server/#sync=…; like a
project link, the part after # never reaches the server). From the secret come an encryption key
and an Ed25519 signing key; the public key is the list's id on the server. The server therefore
stores something it can't read and can't change. See server/lists.py.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import time
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from . import registry, tls
from .config import config_path, linked_folders, load_config
from .crypto import b64d, b64e, seal, unseal
from .i18n import _
from .paths import write_json

log = logging.getLogger(__name__)

SIGN_LABEL, CRYPT_LABEL, TAGS_LABEL = b"texloom list sign", b"texloom list encrypt", b"texloom list tags"
SETTINGS_LABEL, SLOTS_LABEL = b"texloom list settings", b"texloom list slots"
TIMEOUT = 15
YEAR_MS = 365 * 86400_000
# Must match web/src/listsync.ts. A password only ever opens a small entry holding the list's secret.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**17, 8, 1


def explain(code: str) -> str:
    """A ListError's code, in words."""
    return {
        "needs-code": _("This server needs a creation code to store a list."),
        "code-expired": _("The creation code this list was created with has expired."),
        "list-full": _("The server has no room for another list."),
        "list-retired": _("This list was replaced or deleted. Use its new sync link."),
        "update-needed": _("This server needs a newer TeXLoom: update the app."),
        "wrong-password": _("That username and password don't open a list on this server."),
        "password-taken": _("That username and password are already in use. Choose another password."),
        "busy": _("The list keeps changing: try again."),
    }.get(code, code)


def derive(secret: bytes, label: bytes) -> bytes:
    """A key for one purpose, from a list's secret."""
    return hmac.new(secret, label, hashlib.sha256).digest()


class ListError(Exception):
    """code: needs-code, code-expired, list-full, list-retired, password-taken, wrong-password, busy, or a short description."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ListKey:
    secret: bytes

    @classmethod
    def generate(cls) -> ListKey:
        return cls(os.urandom(32))

    @classmethod
    def from_link(cls, link: str) -> tuple[ListKey, str]:
        u = urlsplit(link.strip())
        values = parse_qs(u.fragment).get("sync")
        if not values or u.scheme not in ("http", "https") or not u.netloc:
            raise ValueError("not a sync link")
        secret = b64d(values[0])
        if len(secret) != 32:
            raise ValueError("not a sync link")
        return cls(secret), f"{u.scheme}://{u.netloc}"

    def link(self, server: str) -> str:
        return f"{server.rstrip('/')}/#sync={b64e(self.secret)}"

    # worked out once per key (frozen dataclasses can still cache: cached_property writes __dict__ directly)
    @functools.cached_property
    def _signer(self) -> Ed25519PrivateKey:
        return Ed25519PrivateKey.from_private_bytes(derive(self.secret, SIGN_LABEL))

    @functools.cached_property
    def id(self) -> str:
        return b64e(self._signer.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))

    @functools.cached_property
    def _crypt_key(self) -> bytes:
        return derive(self.secret, CRYPT_LABEL)

    def encrypt(self, plain: bytes) -> bytes:
        return seal(self._crypt_key, plain)

    def decrypt(self, data: bytes) -> bytes:
        return unseal(self._crypt_key, data)

    @property
    def signing_seed(self) -> str:
        """Its signing key's seed, as the record of ways in keeps it (web: ListKey.signingSeed)."""
        return b64e(derive(self.secret, SIGN_LABEL))

    def sign_put(self, seq: int, data: bytes) -> str:
        return sign_put(self.signing_seed, self.id, seq, data)


def sign_put(seed: str, entry_id: str, seq: int, data: bytes) -> str:
    """The signature on writing entry `entry_id` as `seq` (stored data `data`), with its signing seed."""
    return b64e(Ed25519PrivateKey.from_private_bytes(b64d(seed)).sign(f"list:{entry_id}:{seq}:".encode() + data))


def _canon(doc: dict) -> str:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def empty() -> dict:
    return {"v": 1, "projects": {}, "gone": {}}


def _link_params(f: str) -> dict:
    return parse_qs(f.lstrip("#"))


def _owner_link(f: str) -> bool:
    """The owner's link (w=, its signing key), from the fragment alone."""
    return bool(_link_params(f).get("w"))


def _link_key(f: str) -> str | None:
    return (_link_params(f).get("k") or [None])[0]


def merge(a: dict, b: dict) -> dict:
    """Two lists as one, the same whichever way round. The most recently opened copy of an entry
    wins, except that a link is never replaced by one giving less (an edit link by a read-only one,
    the owner's by another of the same project's keys) unless the project was removed in between,
    and the dates keep the earliest creation and the latest change; removed projects stay removed
    unless they were opened again afterwards."""
    out = empty()
    for doc in (a, b):
        for p, when in doc.get("gone", {}).items():
            out["gone"][p] = max(out["gone"].get(p, 0), when)
    for p in sorted({*a.get("projects", {}), *b.get("projects", {})}):
        x, y = a.get("projects", {}).get(p), b.get("projects", {}).get(p)
        if x and y:
            new, old = (x, y) if (x.get("at", 0), _canon(x)) >= (y.get("at", 0), _canon(y)) else (y, x)
            e = {**old, **{k: v for k, v in new.items() if v not in (None, "")}}
            kept = old.get("at", 0) > out["gone"].get(p, 0)  # (keys from before a removal stay forgotten)
            if kept and old.get("w") and not new.get("w"):
                e["f"], e["w"] = old["f"], True
            if kept and _owner_link(old.get("f", "")) and not _owner_link(e["f"]) and _link_key(old.get("f", "")) == _link_key(e["f"]):
                e["f"], e["w"] = old["f"], True
            if x.get("c") and y.get("c"):
                e["c"] = min(x["c"], y["c"])
            if x.get("m") and y.get("m"):
                e["m"] = max(x["m"], y["m"])
        else:
            e = dict(x or y)
        if e.get("at", 0) > out["gone"].get(p, 0):
            out["projects"][p] = e
    return out


def _forget_old_removals(doc: dict) -> dict:
    cutoff = time.time() * 1000 - YEAR_MS
    return {**doc, "gone": {p: when for p, when in doc["gone"].items() if when >= cutoff}}


# --- tags (web/src/listcore.ts must match) --------------------------------------------------------
def empty_tags() -> dict:
    return {"v": 1, "tags": {}, "on": {}}


# The order and length matter: a tag nobody has chosen a colour for gets one from its id, the same
# on every device, and changing this list would repaint those tags.
TAG_COLOURS = ("red", "orange", "yellow", "green", "teal", "blue", "indigo", "purple", "pink", "grey")


def tag_colour(tid: str, chosen: str | None = None) -> str:
    """The colour a tag shows: the one chosen for it if this version knows it, else one from its id."""
    if chosen in TAG_COLOURS:
        return chosen
    total = 0
    for ch in tid:
        total = (total * 31 + ord(ch)) & 0xFFFFFFFF
    return TAG_COLOURS[total % len(TAG_COLOURS)]


def fold_tag(name: str) -> str:
    """The form in which two tag names count as the same."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", name)).strip().lower()


def _later_mark(a: int, b: int) -> int:
    return (a if abs(a) > abs(b) else b) if abs(a) != abs(b) else max(a, b)


def merge_tags(a: dict, b: dict) -> dict:
    """Two sets of tags as one, the same whichever way round. Each tag, and each tag on each project
    (`on`: when last assigned, negative if taken off), takes its latest change; on a tie, deleting
    and assigning win. Tags given the same name apart become one, with every project either had."""
    out = empty_tags()
    atags, btags = a.get("tags", {}), b.get("tags", {})
    for tid in {*atags, *btags}:
        x, y = atags.get(tid), btags.get(tid)
        if not x or not y:
            out["tags"][tid] = dict(x or y)
            continue
        if x["at"] != y["at"]:
            first = x["at"] > y["at"]
        elif bool(x.get("gone")) != bool(y.get("gone")):
            first = bool(x.get("gone"))
        else:
            first = _canon(x) >= _canon(y)
        out["tags"][tid] = dict(x if first else y)
    for p in {*a.get("on", {}), *b.get("on", {})}:
        marks = out["on"][p] = dict(a.get("on", {}).get(p, {}))
        for tid, when in b.get("on", {}).get(p, {}).items():
            marks[tid] = _later_mark(marks[tid], when) if tid in marks else when
    named: dict[str, str] = {}
    for tid in sorted(out["tags"]):
        tag = out["tags"][tid]
        if tag.get("gone"):
            continue
        keep = named.setdefault(fold_tag(tag["n"]), tid)
        if keep == tid:
            continue
        out["tags"][tid] = {"n": "", "at": tag["at"], "gone": True}
        for marks in out["on"].values():
            if tid in marks:
                when = marks.pop(tid)
                marks[keep] = _later_mark(marks[keep], when) if keep in marks else when
    return out


def tidy_tags(doc: dict, listed: set[str], now: int | None = None) -> dict:
    """Drop what is no longer needed: old deletions, marks for deleted tags, and projects that left the list."""
    cutoff = (int(time.time() * 1000) if now is None else now) - YEAR_MS
    out = empty_tags()
    out["tags"] = {tid: tag for tid, tag in doc.get("tags", {}).items() if not tag.get("gone") or tag["at"] >= cutoff}
    for p, marks in doc.get("on", {}).items():
        if p not in listed:
            continue
        kept = {tid: when for tid, when in marks.items()
                if tid in out["tags"] and not out["tags"][tid].get("gone") and (when > 0 or -when >= cutoff)}
        if kept:
            out["on"][p] = kept
    return out


# --- settings that follow the list (web/src/listcore.ts must match) --------------------------------
def empty_settings() -> dict:
    return {"v": 1, "s": {}}


SETTING_SKEW = 10 * 60_000  # ms: a setting dated further ahead counts as dated now + this


def merge_settings(a: dict, b: dict, now: int | None = None) -> dict:
    """Settings that travel with the list: the creation codes (code:<server>), the servers keeping
    copies (copy:<server>), your name (and, from the web app, its Zotero, git hosts' and Dropbox
    accounts with their tokens), each with when it was set: the latest wins, and a tie goes the
    same way on every device. A time more than SETTING_SKEW ahead counts as now + SETTING_SKEW, so
    a setting dated far in the future (by someone who had the link, say) can't stay ahead of every
    later change. As web/src/listcore.ts."""
    limit = (int(time.time() * 1000) if now is None else now) + SETTING_SKEW
    out = empty_settings()
    for name in sorted({*a.get("s", {}), *b.get("s", {})}):
        x, y = a.get("s", {}).get(name), b.get("s", {}).get(name)
        x = {**x, "at": limit} if x and x["at"] > limit else x
        y = {**y, "at": limit} if y and y["at"] > limit else y
        out["s"][name] = y if not x else x if not y else x if (x["at"], _canon(x)) >= (y["at"], _canon(y)) else y
    return out


# --- usernames, passwords, and what's stored (web/src/listcore.ts must match) ----------------------
# What counts as space around a username: the same set the web app strips (JavaScript's trim() and
# Python's strip() each miss some of the other's).
_EDGES = "\t\n\v\f\r \x1c-\x1f\x85\xa0  -     　﻿"
_AROUND = re.compile(f"^[{_EDGES}]+|[{_EDGES}]+\\Z")


def norm_username(username: str) -> str:
    """A username as it is salted: without space around it, in lower case, NFKC."""
    return unicodedata.normalize("NFKC", _AROUND.sub("", username).lower())


# Passwords people pick most, and keyboard runs: in a new password each counts as one guess of a few
# hundred, not as its letters (the same list as the web app's: scripts/listsync-vectors.json).
COMMON_PASSWORDS = (
    "password", "passw0rd", "qwerty", "qwertyuiop", "asdfgh", "asdfghjkl", "zxcvbn", "zxcvbnm", "qazwsx", "1qaz2wsx", "azerty", "qwertz",
    "letmein", "welcome", "iloveyou", "iloveu", "admin", "administrator", "login", "master", "monkey", "dragon", "football",
    "baseball", "soccer", "hockey", "princess", "sunshine", "shadow", "superman", "batman", "trustno1", "starwars", "pokemon",
    "charlie", "michael", "jennifer", "jordan", "hunter", "buster", "freedom", "whatever", "secret", "computer", "internet",
    "samsung", "google", "apple", "cheese", "chocolate", "summer", "winter", "spring", "autumn", "flower", "butterfly",
    "purple", "orange", "banana", "cookie", "pepper", "ginger", "liverpool", "chelsea", "arsenal", "killer", "mustang",
    "harley", "ranger", "tigger", "love", "lovely", "loveme", "angel", "baby", "babygirl", "family", "friends", "hello",
    "abc123", "test", "testing", "guest", "default", "changeme", "temp", "access", "passport", "matrix", "nothing", "thomas",
    "daniel", "andrew", "robert", "jessica", "ashley", "nicole", "maggie", "texloom", "latex", "overleaf", "thesis", "project",
    "sync", "mylist", "mypassword", "passwort", "motdepasse", "contrasena", "senha", "correcthorsebatterystaple", "qwer",
    "asdf", "zxcv",
)
MIN_PASSWORD = 12  # characters
MIN_PASSWORD_BITS = 60
_LEET = {"0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"}
_POOL = {"a": 26, "A": 26, "0": 10, "!": 33, "*": 100}


def _fold(c: str) -> str:
    return _LEET.get(c) or (c.lower() if "A" <= c <= "Z" else c)


def _kind(c: int) -> str:
    return "a" if 97 <= c <= 122 else "A" if 65 <= c <= 90 else "0" if 48 <= c <= 57 else "!" if 32 <= c <= 126 else "*"


def password_strength(password: str, username: str = "") -> tuple[int, str | None]:
    """How hard a new password is to guess, roughly (bits, rounded down), and what's wrong with it:
    "short" (under MIN_PASSWORD characters), "weak" (under 6 different characters, or under
    MIN_PASSWORD_BITS), or None. Repeats (aaaa, abab), runs (abcd, 4321), common passwords and the
    username count for little. Only for setting one: a password set before still opens the list.
    As web/src/listcore.ts passwordStrength."""
    cs = list(unicodedata.normalize("NFKC", password))
    n, cp, t = len(cs), [ord(c) for c in cs], [_fold(c) for c in cs]
    words = {"".join(_fold(c) for c in w) for w in [*COMMON_PASSWORDS, *re.split(r"[^a-z0-9]+", norm_username(username))]}
    covered, found = [False] * n, 0
    for w in sorted((w for w in words if len(w) >= 3), key=lambda w: (-len(w), w)):
        for i in range(n - len(w) + 1):
            if "".join(t[i:i + len(w)]) != w or any(covered[i:i + len(w)]):
                continue
            covered[i:i + len(w)] = [True] * len(w)
            found += 1
    fresh = 0
    for i in range(n):
        if covered[i]:
            continue
        if i >= 1 and cp[i] == cp[i - 1]:  # aaaa
            continue
        if i >= 2 and abs(cp[i] - cp[i - 1]) == 1 and cp[i] - cp[i - 1] == cp[i - 1] - cp[i - 2]:  # abcd, 4321
            continue
        if any(cp[i] == cp[i - p] and cp[i - 1] == cp[i - 1 - p] for p in range(2, i)):  # abab, xyzxyz
            continue
        fresh += 1
    pool = sum(_POOL[k] for k in {_kind(c) for c in cp})
    bits = math.floor(fresh * math.log2(max(pool, 1)) + 8 * found)
    problem = "short" if n < MIN_PASSWORD else "weak" if len(set(cs)) < 6 or bits < MIN_PASSWORD_BITS else None
    return bits, problem


def suggest_passphrase() -> str:
    """A passphrase to suggest: four made-up words of three syllables each (80 syllables: about 75 bits)."""
    cons, vowels = "bdfghjklmnprstvz", "aeiou"
    while True:
        syl = [secrets.choice(cons) + secrets.choice(vowels) for _ in range(12)]
        out = "-".join("".join(syl[i:i + 3]) for i in (0, 3, 6, 9))
        if password_strength(out)[1] is None:
            return out


PAD_TO = 512  # entries are stored padded with spaces (which JSON ignores) to a multiple of this


def padded(text: str) -> bytes:
    """An entry as stored before encryption: padded, so that a password's or passkey's small entry is
    the same size as a small list, its tags or settings."""
    data = text.encode()
    return data + b" " * (max(PAD_TO, -(-len(data) // PAD_TO) * PAD_TO) - len(data))


def slot_hash(data: bytes) -> str:
    """A way in's entry as stored (encrypted), as the record of ways in keeps it ("h"), so that a copy
    holding something else in its place can't have that copied to the other servers."""
    return b64e(hashlib.sha256(data).digest())


def _request(method: str, url: str, data: bytes | None = None, headers: dict | None = None):
    """(status, body, headers)."""
    from . import __version__
    req = urllib.request.Request(url, data=data, method=method, headers={**(headers or {}), "X-TeXLoom": f"desktop/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=tls.context()) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers
    except (urllib.error.URLError, OSError) as e:
        raise ListError(f"can't reach the server: {e}") from None


def _get_raw(server: str, entry_id: str) -> tuple[int, bytes] | None | str:
    """An entry as stored (encrypted): (sequence number, data), None if missing, "retired" if retired."""
    status, body, headers = _request("GET", f"{server}/api/list/{entry_id}")
    if status == 404:
        return None
    if status == 410:
        return "retired"
    if status == 426:
        raise ListError("update-needed")
    if status != 200:
        raise ListError(f"server said {status}")
    return int(headers.get("X-Seq", 0)), body


def pull(key: ListKey, server: str) -> tuple[int, dict | None]:
    """(sequence number, the list), or (0, None) if the server has none."""
    got = _get_raw(server, key.id)
    if got == "retired":
        raise ListError("list-retired")
    if got is None:
        return 0, None
    return got[0], json.loads(key.decrypt(got[1]))


def _push(key: ListKey, server: str, seq: int, doc: dict, code: str | None) -> bool:
    """False if someone else got there first."""
    return _put_raw(server, key.id, seq, key.encrypt(padded(_canon(doc))), key.signing_seed, code)


def _put_raw(server: str, entry_id: str, seq: int, data: bytes, seed: str, code: str | None) -> bool:
    """Write an entry as stored, signed with the seed of its signing key. False if someone else got there first."""
    headers = {"X-Seq": str(seq), "X-Sig": sign_put(seed, entry_id, seq, data), "Content-Type": "application/octet-stream"}
    if code:
        headers["X-Create-Code"] = code
    status, body, _headers = _request("PUT", f"{server}/api/list/{entry_id}", data, headers)
    if status == 409:
        return False
    if status != 200:
        try:
            raise ListError(json.loads(body).get("code", f"server said {status}"))
        except (ValueError, AttributeError):
            raise ListError(f"server said {status}") from None
    return True


# --- copies of the list on several servers -----------------------------------------------------
# A list can be kept on several servers, so it outlives any one of them. Its settings carry
# copy:<origin> (on or off, with when that was set), this computer remembers the set (with the
# link), and each sync reads every copy, merges, and writes back to those that lack something.
# Every part of a list merges in any order, so a copy that was offline catches up the next time; a
# list retired on any copy is retired. Same rules as web/src/listsync.ts.
# A server the list's settings name but that wasn't chosen on this computer ("ask") is neither read
# nor written until it is ticked here: whoever had the list's link could have added it.
COPY = "copy:"
copy_problems: dict[str, str] = {}  # server -> why it wasn't reached or written at the last sync


def copies(home: str) -> dict[str, dict]:
    """The servers keeping copies (origin -> {"on", "at"}); at first, the one the link points to."""
    try:
        c = json.loads(_saved().read_text()).get("copies")
    except (OSError, ValueError, AttributeError):
        c = None
    return c if isinstance(c, dict) and c else {home.rstrip("/"): {"on": True, "at": 1}}


def _save_copies(c: dict[str, dict]) -> None:
    link = saved_link()
    if link:
        _write_saved({"link": link, "copies": c})


def copy_servers(home: str) -> list[str]:
    """The servers keeping copies of the list, the link's own first."""
    home = home.rstrip("/")
    on = [s for s, v in copies(home).items() if isinstance(v, dict) and v.get("on") and not v.get("ask") and _origin(s) == s]
    return sorted(on, key=lambda s: (s != home, s))


def suggested_copies(home: str) -> list[str]:
    """Servers the list's settings say keep a copy, not chosen on this computer: used once ticked here."""
    return sorted(s for s, v in copies(home).items() if isinstance(v, dict) and v.get("on") and v.get("ask") and _origin(s) == s)


def set_copy(home: str, server: str, on: bool) -> None:
    """Keep a copy of the list on `server`, or stop (the next sync tells the list's settings)."""
    c = copies(home)
    c[server] = {"on": on, "at": int(time.time() * 1000)}
    _save_copies(c)


def _take_copies(home: str, settings: dict) -> bool:
    """The copies the list's settings name, taken on here. True if they changed."""
    had = copies(home)
    nxt = dict(had)
    for name, v in settings.get("s", {}).items():
        server = _origin(name[len(COPY):]) if name.startswith(COPY) else None
        if not server or server != name[len(COPY):] or not isinstance(v, dict) or not isinstance(v.get("at"), int):
            continue
        mine = had.get(server)
        on = v.get("v") == "1"
        if not mine or v["at"] > mine.get("at", 0) or (v["at"] == mine.get("at") and on != mine.get("on")):
            confirmed = isinstance(mine, dict) and mine.get("on") and not mine.get("ask")
            nxt[server] = {"on": True, "at": v["at"], "ask": True} if on and not confirmed else {"on": on, "at": v["at"]}
    if _canon(nxt) == _canon(had):
        return False
    _save_copies(nxt)
    return True


def _update_on(entry: ListKey, server: str, change, blank: dict | None, code: str | None) -> dict:
    """Read an entry on one server, change it, write it back unless that changed nothing (a missing
    entry that would equal `blank` isn't made), retrying if another device got there first."""
    for _attempt in range(5):
        seq, remote = pull(entry, server)
        merged = change(remote)
        before = remote if remote is not None else blank
        if before is not None and _canon(merged) == _canon(before):
            return merged
        if _push(entry, server, seq + 1, merged, code):
            return merged
    raise ListError("busy")


def _replicate(entry: ListKey, home: str, merge_in, mine: dict, blank_for, code: str | None) -> dict:
    """One entry on every copy: each read and merged into what's known so far (`merge_in(had,
    known)`, from `mine`), written back where that adds something; then the copies written before
    others added more are written again. An unreachable copy is skipped (it catches up later), but
    one is needed; a copy that says the list was retired stops it. `code`: the link's own server's."""
    known, holds, failure = mine, {}, None
    for s in copy_servers(home):
        try:
            known = _update_on(entry, s, lambda had, k=known: merge_in(had, k), blank_for(s), _code_on(s, home, code))
            holds[s] = _canon(known)
            copy_problems.pop(s, None)
        except ListError as e:
            if e.code == "list-retired":
                raise
            failure = e
            copy_problems[s] = e.code
    if not holds:
        raise failure or ListError("server")
    for s, held in holds.items():
        if held != _canon(known):
            try:
                known = _update_on(entry, s, lambda had, k=known: merge_in(had, k), blank_for(s), _code_on(s, home, code))
            except ListError:
                pass  # next sync
    return known


def sync(key: ListKey, server: str, local: dict, code: str | None = None) -> dict:
    """Merge `local` with the list's copies (`server`: the one its link points to), update those that
    lacked something; returns the result."""
    return _replicate(key, server, lambda had, known: _forget_old_removals(merge(had or empty(), known)), local,
                      lambda _s: None, code)


def sync_tags(key: ListKey, server: str, local: dict, listed: set[str], code: str | None = None) -> dict:
    """Merge `local` with the tags kept beside the list (an entry of their own, so that clients which
    don't know about tags can't lose them). A new entry needs a creation code; without one, none is
    made until there is something to put in it."""
    entry = ListKey(derive(key.secret, TAGS_LABEL))
    return _replicate(entry, server, lambda had, known: tidy_tags(merge_tags(had or empty_tags(), known), listed), local,
                      lambda s: None if _code_on(s, server, code) else empty_tags(), code)


def sync_settings(key: ListKey, server: str, local: dict, code: str | None = None) -> dict:
    """Merge `local` with the settings kept beside the list, such as the creation codes and the
    copies (an entry of their own, like tags). A missing entry isn't made until there is something
    to put in it."""
    entry = ListKey(derive(key.secret, SETTINGS_LABEL))
    return _replicate(entry, server, lambda had, known: merge_settings(had or empty_settings(), known), local,
                      lambda _s: empty_settings(), code)


# --- other ways in: passkeys and passwords ----------------------------------------------------
# Each way in is a secret (a passkey's, or a password's) that opens a small entry holding the list's
# secret ({"v": 1, "wrap": …}). A further entry, opened by the list's secret, records each way in's
# id, kind, when it was added and its signing seed, so that it can be removed; and the removed ones,
# so that a copy that missed a removal can't bring one back. Same as web/src/listsync.ts.
PASSKEY, PASSWORD = "passkey", "password"


def no_slots() -> dict:
    return {"v": 1, "slots": {}}


def merge_registry(a: dict, b: dict) -> dict:
    """The ways in either copy knows, less those removed since they were added (web: mergeRegistry)."""
    gone = dict(a.get("gone") or {})
    for sid, at in (b.get("gone") or {}).items():
        gone[sid] = max(gone.get(sid, 0), at)
    slots: dict = {}
    for sid, slot in [*(a.get("slots") or {}).items(), *(b.get("slots") or {}).items()]:
        if gone.get(sid, 0) >= slot["at"]:
            continue
        if sid not in slots or slot["at"] > slots[sid]["at"]:
            slots[sid] = slot
    return {"v": 1, "slots": slots, **({"gone": gone} if gone else {})}


def _registry_key(key: ListKey) -> ListKey:
    return ListKey(derive(key.secret, SLOTS_LABEL))


def _registry(key: ListKey, home: str, change: dict | None = None) -> dict:
    """The record of ways in, as every copy knows it (with `change` merged in and written)."""
    return _replicate(_registry_key(key), home, lambda had, known: merge_registry(had or no_slots(), known),
                      change or no_slots(), lambda _s: no_slots() if change is None else None, _code_on(home, home))


def read_slots(key: ListKey, home: str) -> dict[str, dict]:
    """The ways in (id -> {"kind", "at", "seed"})."""
    return _registry(key, home)["slots"]


def _code_on(server: str, home: str, code: str | None = None) -> str | None:
    """The creation code to use on `server`, one of the copies of a list whose link points to
    `home`: there, `code` if given; else the one this computer has for that server (code_for)."""
    return (code if server == home.rstrip("/") else None) or code_for(server) or None


def add_password(key: ListKey, home: str, username: str, password: str) -> str:
    """Make a username and password a way in, on every copy (one unreachable now gets it at a later
    sync: copy_ways); returns its id. Refused if that pair already opens something. The same
    encrypted entry goes to each, and its hash to the record of ways in (copy_ways checks it)."""
    way = ListKey(password_secret(username, password))
    data = way.encrypt(padded(_canon({"v": 1, "wrap": b64e(key.secret)})))
    made, failure = 0, None
    for server in copy_servers(home):
        try:
            had = _get_raw(server, way.id)
            if had is not None:  # (retired: used before, then changed)
                raise ListError("password-taken")
            if not _put_raw(server, way.id, 1, data, way.signing_seed, _code_on(server, home)):
                raise ListError("password-taken")
            made += 1
        except ListError as e:
            if e.code == "password-taken":
                raise
            failure = e
    if not made:
        raise failure or ListError("server")
    _registry(key, home, {"v": 1, "slots": {way.id: {"kind": PASSWORD, "at": int(time.time() * 1000), "seed": way.signing_seed,
                                                     "h": slot_hash(data)}}})
    return way.id


def set_password(key: ListKey, home: str, username: str, password: str) -> None:
    """Set the list's one password, replacing any earlier one."""
    fresh = add_password(key, home, username, password)
    for sid, slot in read_slots(key, home).items():
        if slot.get("kind") == PASSWORD and sid != fresh:
            remove_slot(key, home, sid, slot)


def remove_slot(key: ListKey, home: str, sid: str, slot: dict) -> None:
    """Stop a way in opening the list, on every copy reachable now."""
    for server in copy_servers(home):
        try:
            _retire(server, sid, slot["seed"])
        except ListError:
            pass  # one offline: its stale entry's seed went with the record (copy_ways)
    _registry(key, home, {"v": 1, "slots": {}, "gone": {sid: int(time.time() * 1000)}})


def _retire(server: str, entry_id: str, seed: str) -> None:
    """Delete an entry on one server, keeping its id out of use, given the seed of its signing key."""
    sig = b64e(Ed25519PrivateKey.from_private_bytes(b64d(seed)).sign(f"listdel:{entry_id}".encode()))
    status, _body, _headers = _request("DELETE", f"{server}/api/list/{entry_id}", None, {"X-Sig": sig})
    if status not in (200, 204, 404, 410):
        raise ListError(f"server said {status}")


def copy_ways(key: ListKey, home: str) -> None:
    """Passwords on every copy: each entry copied as it is, encrypted, signed with the seed the
    record keeps, and only if it is what the record's hash says (a copy can't have something else
    copied in its place). One retired anywhere isn't copied (a copy that missed the removal says it
    has none). A passkey only works on the server it was made on, so it stays there. As the web app."""
    servers = copy_servers(home)
    for sid, slot in read_slots(key, home).items():
        if slot.get("kind") != PASSWORD or not slot.get("h"):
            continue
        blob, lacking, retired = None, [], False
        for s in servers:
            try:
                got = _get_raw(s, sid)
            except ListError:
                continue  # unreachable: neither having nor lacking it
            if got is None:
                lacking.append(s)
            elif got == "retired":
                retired = True
            elif slot_hash(got[1]) == slot["h"]:
                blob = blob or got
        for s in lacking if blob and not retired else []:
            try:
                _put_raw(s, sid, 1, blob[1], slot["seed"], _code_on(s, home))
            except ListError as e:
                copy_problems[s] = e.code


def _retire_list(key: ListKey, home: str, servers: list[str] | None = None) -> None:
    """Retire a list and every way into it on every copy, keeping their ids out of use. A copy that
    can't be reached now keeps them, but a device still using the list finds it retired on the
    others, and a list retired on any copy is retired."""
    slots = read_slots(key, home)
    entries = [_registry_key(key), ListKey(derive(key.secret, TAGS_LABEL)), ListKey(derive(key.secret, SETTINGS_LABEL)), key]
    done = 0
    for server in copy_servers(home) if servers is None else servers:
        try:
            for sid, slot in slots.items():
                _retire(server, sid, slot["seed"])
            for e in entries:
                _retire(server, e.id, e.signing_seed)
            done += 1
        except ListError:
            continue
    if not done:
        raise ListError("server")


def replace_list(keep: list[str] | tuple[str, ...] = ()) -> str:
    """Move this computer's list to a new secret, for when the link has got out; returns the new
    link. Everything that opened the old one stops working, passkeys and passwords too (whoever
    has the old link could read them). The new list is kept on the server the link points to and
    on those of `keep` (other copies the person ticked: whoever had the old link could have added
    one); the old one is retired on every copy."""
    found = sync_this_computer()
    if found is None:
        raise ListError("no list")
    home, doc = found
    home = home.rstrip("/")
    old_link = saved_link() or ""
    old, before = ListKey.from_link(old_link)[0], copies(home)
    old_servers = copy_servers(home)
    now = int(time.time() * 1000)
    kept = {home: {"on": True, "at": now}, **{s: {"on": True, "at": now} for s in keep if s in old_servers}}
    fresh, code = ListKey.generate(), _code_on(home, home)
    _write_saved({"link": old_link, "copies": kept})
    try:
        sync(fresh, home, doc, code)  # on the copies kept
        _retire_list(old, home, old_servers)
    except ListError:
        _write_saved({"link": old_link, "copies": before})
        raise
    link = fresh.link(home)
    _write_saved({"link": link, "copies": kept})
    sync_this_computer(code)  # its tags and settings
    return link


def delete_list() -> None:
    """Delete this computer's list, and every way into it, from every copy; this computer stops using it."""
    link = saved_link()
    if not link:
        return
    key, home = ListKey.from_link(link)
    _retire_list(key, home)
    save_link(None)


def password_secret(username: str, password: str) -> bytes:
    """The secret a username and password stand for. Slow on purpose, and done on this computer:
    neither is ever sent anywhere."""
    salt = "texloom list password v1:" + norm_username(username)
    return hashlib.scrypt(unicodedata.normalize("NFKC", password).encode(), salt=salt.encode(),
                          n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32, maxmem=256 * 1024 * 1024)


def unlock_with_password(server: str, username: str, password: str) -> ListKey:
    """The list a username and password open: tried on `server`, then on the others this computer knows."""
    unlocking = ListKey(password_secret(username, password))
    first = server.rstrip("/")
    for s in [first, *(x for x in known_servers() if x != first)]:
        try:
            _seq, entry = pull(unlocking, s)
        except ListError as e:
            if e.code == "list-retired":  # a password that was changed or removed
                continue
            if s == first:
                raise
            continue
        if entry is not None:
            return ListKey(b64d(entry["wrap"]))
    raise ListError("wrong-password")


# --- this computer -----------------------------------------------------------------------------
def _saved() -> Path:
    return registry.config_dir() / "project-list.json"


def saved_link() -> str | None:
    try:
        return json.loads(_saved().read_text()).get("link") or None
    except (OSError, ValueError):
        return None


def save_link(link: str | None) -> None:
    """Use this list here (its copies start as the server the link points to), or none."""
    if link is None:
        _saved().unlink(missing_ok=True)
        return
    _write_saved({"link": link, "copies": {ListKey.from_link(link)[1].rstrip("/"): {"on": True, "at": 1}}})
    copy_problems.clear()


def _write_saved(state: dict) -> None:
    write_json(_saved(), state, private=True)  # it opens every project on the list


def _name_file() -> Path:
    return registry.config_dir() / "name.json"


def _stamped(path: Path) -> tuple[str, int]:
    """A setting kept with when it was set ({"v": text, "at": milliseconds}); ("", 0) if there's none."""
    try:
        d = json.loads(path.read_text())
        if isinstance(d, dict) and isinstance(d.get("v"), str) and isinstance(d.get("at"), int):
            return d["v"], d["at"]
    except (OSError, ValueError):
        pass
    return "", 0


def my_name() -> tuple[str, int]:
    """The name shown to collaborators, and when it was set (milliseconds; 0 if never). With a
    project list, the latest one set anywhere, in a browser or here, follows the list."""
    return _stamped(_name_file())


def name_in(d: Path) -> str:
    """The name you're shown as in a folder's project: the folder's own ("name" in its settings),
    else the one for every project (my_name); "" if neither is set."""
    try:
        own = load_config(d).get("name")
    except (OSError, ValueError):
        own = None
    return str(own or my_name()[0] or "")


def remember_name(name: str, at: int | None = None) -> None:
    was = my_name()[0]
    write_json(_name_file(), {"v": name.strip()[:64], "at": int(time.time() * 1000) if at is None else at}, private=True)
    if was.strip() and was.strip().lower() != name.strip().lower():
        _add_past_name(was)


MAX_PAST = 20  # as web/src/myname.ts


def _past_file() -> Path:
    return registry.config_dir() / "past-names.json"


def _past_setting() -> tuple[str, int]:
    """The names you went by before, as the list carries them ("pastNames": a JSON list, newest first), and when set."""
    return _stamped(_past_file())


def past_names() -> list[str]:
    """The names you went by before (newest first): a mention of one is still of you (issue 60)."""
    try:
        v = json.loads(_past_setting()[0] or "[]")
    except ValueError:
        return []
    return [n for n in v if isinstance(n, str) and n.strip()] if isinstance(v, list) else []


def _remember_past(v: str, at: int) -> None:
    write_json(_past_file(), {"v": v, "at": at}, private=True)


def _add_past_name(name: str) -> None:
    now = my_name()[0].strip().lower()
    out = [n for n in unique_names([name, *past_names()]) if n.lower() != now]
    _remember_past(json.dumps(out[:MAX_PAST], ensure_ascii=False), int(time.time() * 1000))


def unique_names(names: list[str]) -> list[str]:
    """The names without spaces around them, leaving out empty ones and any already there in another case."""
    out: list[str] = []
    for n in names:
        n = n.strip()
        if n and all(n.lower() != o.lower() for o in out):
            out.append(n)
    return out


def names_in(d: Path) -> list[str]:
    """Every name a mention of you in a folder's project may use: the one you're shown as there (name_in), the
    one for every project, and those you went by before."""
    return unique_names([name_in(d), my_name()[0], *past_names()])


def _origin(s: str) -> str | None:
    """A server address as an origin (scheme://host[:port]), or None: https, or http on this computer."""
    try:
        u = urlsplit(s)
    except ValueError:
        return None
    local = u.hostname in ("localhost", "127.0.0.1", "::1")
    if not u.netloc or u.username or u.password or not (u.scheme == "https" or (u.scheme == "http" and local)):
        return None
    return f"{u.scheme}://{u.netloc}".lower()


def _last_server_file() -> Path:
    return registry.config_dir() / "last-server.json"


def last_server() -> str | None:
    """The server the last new project here was made on."""
    try:
        s = json.loads(_last_server_file().read_text()).get("server")
    except (OSError, ValueError, AttributeError):
        return None
    return _origin(s) if isinstance(s, str) else None


def remember_server(server: str) -> None:
    if o := _origin(server):
        write_json(_last_server_file(), {"server": o})


def known_servers() -> list[str]:
    """Servers this computer knows: the last used, its folders', the project list's, and those it
    has a creation code for. For choosing where a new project goes."""
    out: list[str] = []
    def add(s: str | None) -> None:
        if s and (o := _origin(s)) and o not in out:
            out.append(o)
    add(last_server())
    for _d, _keys, server in linked_folders():
        add(server)
    if link := saved_link():
        try:
            add(ListKey.from_link(link)[1])
        except ValueError:
            pass
    for s in _saved_codes():
        add(s)
    return out


def _codes_file() -> Path:
    return registry.config_dir() / "creation-codes.json"


def _saved_codes() -> dict:
    try:
        codes = json.loads(_codes_file().read_text())
        return codes if isinstance(codes, dict) else {}
    except (OSError, ValueError):
        return {}


def remember_code(server: str, code: str, at: int | None = None) -> None:
    """Keep the creation code used on `server`, with when it was entered; with a project list, the
    latest one entered anywhere follows the list."""
    codes = {**_saved_codes(), server.rstrip("/"): {"v": code, "at": int(time.time() * 1000) if at is None else at}}
    write_json(_codes_file(), codes, private=True, indent=2)


def keep_code(server: str, code: str) -> bool:
    """Remember a creation code entered here (remember_code), unless it's the one already offered
    for `server` (code_for). True if it was new."""
    if code == code_for(server):
        return False
    remember_code(server, code)
    return True


def code_for(server: str) -> str:
    """The creation code to offer for a new project on `server`: the latest one entered here or on
    the project list, else one a folder here already uses."""
    saved = _saved_codes().get(server.rstrip("/"))
    if isinstance(saved, dict) and isinstance(saved.get("v"), str) and saved["v"]:
        return saved["v"]
    return _known_code(server) or ""


def folder_dates(d: Path) -> tuple[int, int]:
    """(when this folder became a project here, when one of its files last changed), in ms."""
    from .folder import project_files
    st = config_path(d).parent.stat()
    born = getattr(st, "st_birthtime", None) or (st.st_ctime if os.name == "nt" else config_path(d).stat().st_mtime)
    newest = 0.0
    for rel in project_files(d):
        try:
            newest = max(newest, (d / rel).stat().st_mtime)
        except OSError:
            continue
    return int(born * 1000), int((newest or born) * 1000)


def local_folders(server: str) -> dict:
    """This computer's synced folders, as a list kept on `server`: a project on another server
    carries that server ("s"), as in the web app (web/src/servers.ts)."""
    doc = empty()
    for d, keys, there in linked_folders():
        try:
            at = int(config_path(d).stat().st_mtime * 1000)
            created, changed = folder_dates(d)
        except (OSError, ValueError, KeyError):
            continue
        # its server always named: copies of the list may be on several servers
        doc["projects"][keys.project] = {"f": keys.fragment(), "n": d.name, "at": at, "w": keys.writable, "c": created, "m": changed,
                                         "s": there.rstrip("/")}
    return doc


def not_here(doc: dict, server: str) -> list[tuple[str, dict]]:
    """Entries of the list with no folder on this computer, most recently opened first."""
    here = local_folders(server)["projects"]
    return sorted(((p, e) for p, e in doc["projects"].items() if p not in here), key=lambda x: -x[1].get("at", 0))


def sync_this_computer(code: str | None = None) -> tuple[str, dict] | None:
    """Merge this computer's folders into its saved list: (server, the list), or None if it has none."""
    link = saved_link()
    if not link:
        return None
    key, server = ListKey.from_link(link)
    _sync_my_settings(key, server, code)  # first: they say where the copies are
    doc = sync(key, server, local_folders(server), code)
    _sync_my_tags(key, server, doc, code)
    try:
        copy_ways(key, server)
    except ListError as e:
        log.debug("list ways in: %s", e.code)
    global last_synced
    last_synced = time.time()
    return server, doc


_tags_error: str | None = None
last_synced = 0.0  # when this computer's list was last synced (time.time())


def tags_problem() -> str | None:
    """Why tags aren't reaching the server, if they aren't; the list itself may be fine."""
    return _tags_error


def _known_code(server: str) -> str | None:
    """A creation code this computer already uses on `server`."""
    for d, _keys, there in linked_folders():
        if there.rstrip("/") != server.rstrip("/"):
            continue
        try:
            if code := load_config(d)["create_code"]:
                return code
        except (OSError, ValueError):  # gone meanwhile
            continue
    return None


def _sync_my_tags(key: ListKey, server: str, doc: dict, code: str | None) -> None:
    global _tags_error
    from . import tags
    listed = set(doc["projects"])
    here = listed | {keys.project for _d, keys, _s in linked_folders()}  # and any folder not on the list yet keeps its tags here
    try:
        tags.apply(sync_tags(key, server, tags.doc(), listed, code or _known_code(server)), here)
        _tags_error = None
    except ListError as e:
        _tags_error = e.code


CODE_FOR = "code:"  # settings key of a server's creation code: code:<origin> (as web/src/listsync.ts)


def _sync_my_settings(key: ListKey, server: str, code: str | None) -> None:
    """The creation codes and your name follow the list: this computer's latest ones go on it, and
    later ones set elsewhere (say in the web app) come back here. Each code is `code:<origin>`,
    named by its server, as the list may be kept on several."""
    home = server.rstrip("/")
    saved_all = _saved_codes()
    local = empty_settings()
    for origin, c in saved_all.items():
        if _origin(origin) == origin and isinstance(c, dict) and isinstance(c.get("v"), str) and c["v"] \
                and isinstance(c.get("at"), int):
            local["s"][CODE_FOR + origin] = {"v": c["v"], "at": c["at"]}
    if CODE_FOR + home not in local["s"] and (known := _known_code(server)):
        local["s"][CODE_FOR + home] = {"v": known, "at": 1}  # from before codes were dated: older than any that is
    name, name_at = my_name()
    if name_at:
        local["s"]["name"] = {"v": name, "at": name_at}
    past, past_at = _past_setting()
    if past_at:
        local["s"]["pastNames"] = {"v": past, "at": past_at}
    for origin, c in copies(server).items():
        if _origin(origin) == origin and isinstance(c, dict):
            local["s"][COPY + origin] = {"v": "1" if c.get("on") else "", "at": int(c.get("at", 1))}
    try:
        merged = sync_settings(key, server, local, code or code_for(server) or None)
        if _take_copies(server, merged):  # new copies: they get the settings too
            merged = sync_settings(key, server, merged, code or code_for(server) or None)
    except ListError as e:
        if e.code == "list-retired":
            raise
        log.debug("list settings: %s", e.code)
        return
    for name, got in merged["s"].items():
        if name.startswith(CODE_FOR) and (o := _origin(name[len(CODE_FOR):])) == name[len(CODE_FOR):]:
            there = o
        else:
            continue
        if got and got != local["s"].get(name) and isinstance(got.get("v"), str) and isinstance(got.get("at"), int):
            remember_code(there, got["v"], got["at"])
    got = merged["s"].get("name")
    if got and got != local["s"].get("name") and isinstance(got.get("v"), str) and isinstance(got.get("at"), int):
        remember_name(got["v"], got["at"])
    got = merged["s"].get("pastNames")
    if got and got != local["s"].get("pastNames") and isinstance(got.get("v"), str) and isinstance(got.get("at"), int):
        _remember_past(got["v"], got["at"])
