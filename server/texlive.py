"""TeX Live files on demand for the in-browser TeX engine (/texlive/<release>/v2/<format>/<name>).

The engine (texlyre-busytex) asks for any file it can't find locally as
GET <endpoint>/<kpathsea format number>/<file name>; a 200 response is the file, a 404 a
miss it remembers. This module answers those requests for the whole of TeX Live without
installing it: it keeps TeX Live's package index (texlive.tlpdb) in SQLite, and the first
time a file is asked for it downloads that one package from a mirror, checks it against
the SHA-512 in the index, and unpacks only that package's run files. Disk grows with what
people use, within a cap. Each file served names the font maps its package adds to pdftex.map
(X-TeXLive-Maps), which the engine puts in its own (deploy/patch-busytex.py, "font maps"). Fonts
that exist only as Metafont sources (bbm) are drawn here, as bitmaps (PK_FORMAT).

The packages must be the ones the engine was built with: its LaTeX format is fixed, and a
package newer than it may need a newer LaTeX ("Your LaTeX release is too old") or have
dropped files. So the index and the packages come from the release's own image (IMAGE, the
.iso the engine was built from, which never changes), never from the live repository,
which changes daily. The image is on every CTAN mirror while the release is current and in
TeX Live's historic archive afterwards; the server reads only what it needs from it, with
HTTP range requests: its directory and package index when the index is built, then each
package's container when first asked for, checked against the index. Every package fetched
is kept (DIR/archive, at most the release's 1.5 GB of them), so it is fetched only once even
when its files leave the cache; --texlive-fetch-all fetches the rest, so that no compile
waits for a mirror.

    texloom-server --texlive DIR --texlive-init        # once (on each deploy: nothing to do then)
    texloom-server --texlive DIR --texlive-fetch-all   # optional: keep every package (~1.5 GB)
    texloom-server --texlive DIR …                     # serve /texlive/<release>/v2/…
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from pathlib import Path

from aiohttp import ClientError, ClientResponse, ClientSession, ClientTimeout, web

from .wire import client_address

log = logging.getLogger("texloom.texlive")

YEAR = 2026  # the in-browser engine's TeX Live release (texlyre-busytex 1.4.x)
# The release's image the engine was built from (tex-assets/busytex/versions.txt names it), and its package index's
# SHA-512 (the image's tlpkg/texlive.tlpdb.sha512): the index is checked against it, the packages against the index.
IMAGE = "texlive2026-20260301.iso"
IMAGE_TLPDB_SHA512 = ("da34cb5b0484be0db6baee84fb3584eacfa5c0ddc0883e0ba6c1b27298a25fe0640b9df1e62c36fa10358874ca980b9"
                      "635298d5b73811b3933294cca420c00a2")
IMAGES = [  # where it is: CTAN's mirrors (the redirector picks one) while current, the historic archive afterwards
    "https://mirror.ctan.org/systems/texlive/Images/{image}",
    "https://ftp.math.utah.edu/pub/tex/historic/systems/texlive/{year}/{image}",
    "https://ftp.tu-chemnitz.de/pub/tug/historic/systems/texlive/{year}/{image}",
]
RELEASE = "2026-03-01"  # in the files' address: browsers keep a file for good, so another image needs another one
SECTOR = 2048
NAME_RE = re.compile(r"^(?:[A-Za-z0-9._+-]{1,255}/){0,8}[A-Za-z0-9._+-]{1,255}$")  # a name, or a path ending in one (\input markdown/markdown)
BASE_RE = re.compile(r"^[A-Za-z0-9._+-]{1,255}$")  # the last part of a name the server answers for (NAME_RE)
NAMES = "names.txt"  # every run file's name, sorted: the engine asks only for these (see names())
MAX_PACKAGE = 300 * 1024 * 1024  # bigger containers (a few font collections) aren't fetched
WAIT = 25  # seconds a request waits for an install (the engine gives up after 30)
FAILED_WAIT = 600  # seconds a package that couldn't be fetched isn't tried again (each try asks every mirror)
TOUCH_EVERY = 3600  # seconds between recordings of a package's last use (for eviction)
# Anyone can ask for any file, and each first ask fetches its package, perhaps pushing others out
# of the cache: per address (an IPv6 /64), at most this many fetches and bytes of packages an
# hour; and for everyone, the cache's size an hour (it can't be turned over faster than that).
INSTALL_WINDOW = 3600
INSTALLS_PER_ADDRESS = 400
INSTALL_BYTES_PER_ADDRESS = 1024**3

# Fonts that exist only as Metafont sources (bbm, …): TeX has their metrics, but the PDF needs bitmaps, which TeX on a
# computer has Metafont draw (mktexpk). The engine has no Metafont, so it asks for them as format 1 (kpse_pk_format),
# named <font>.<dpi>pk, and the server draws them with the system's Metafont (texlive-binaries) from the release's own
# sources, as mktexpk would: mode ljfour, 600 dpi, magnified to the dpi asked for. Without Metafont they're misses.
PK_FORMAT = 1
PK_RE = re.compile(r"^([A-Za-z0-9_+-]{1,64})\.(\d{2,4})pk$")
PK_DPI = (50, 4000)  # 600 dpi from 5 pt up to 33 pt, and some
PK_MODE, PK_BASE_DPI = "ljfour", 600  # mktexpk's defaults, which the engine's pdfTeX, LuaTeX and xdvipdfmx ask for
PK_RUNS = 6  # Metafont runs for one font, each after installing a package its sources input
PK_SECONDS = 60  # the most one run may take
PK_MAX = 256 * 1024**2  # bitmaps kept (DIR/pk); past it, the least recently drawn half goes
MF_SOURCES = ("fonts/source/", "metafont/")

# kpathsea format number -> (default suffixes, folders under texmf-dist in search order).
# Numbers follow kpse_file_format_type in kpathsea/types.h.
FORMATS: dict[int, tuple[tuple[str, ...], tuple[str, ...]]] = {
    3: ((".tfm",), ("fonts/tfm/",)),
    4: ((".afm",), ("fonts/afm/",)),
    6: ((".bib",), ("bibtex/bib/",)),
    7: ((".bst",), ("bibtex/bst/",)),
    11: ((".map",), ("fonts/map/",)),
    20: ((".ofm", ".tfm"), ("fonts/ofm/", "fonts/tfm/")),
    23: ((".ovf", ".vf"), ("fonts/ovf/", "fonts/vf/")),
    25: ((".eps", ".epsi", ".pdf", ".png", ".jpg"), ("tex/",)),
    26: ((".tex",), ("tex/latex/", "tex/generic/", "tex/xelatex/", "tex/lualatex/", "tex/xetex/",
                    "tex/luatex/", "tex/plain/", "tex/")),
    30: ((".pro",), ("dvips/",)),
    32: ((".pfb", ".pfa"), ("fonts/type1/",)),
    33: ((".vf",), ("fonts/vf/",)),
    34: ((), ("dvips/", "fonts/map/dvips/")),
    35: ((".ist",), ("makeindex/",)),
    36: ((".ttf", ".ttc", ".TTF", ".TTC"), ("fonts/truetype/",)),
    37: ((".t42", ".T42"), ("fonts/type42/",)),
    39: ((), ("dvipdfmx/", "tex/", "fonts/")),
    40: ((), ("fonts/", "tex/")),
    41: ((), ("fonts/misc/",)),
    44: ((".enc",), ("fonts/enc/",)),
    45: ((), ("fonts/cmap/",)),
    46: ((".sfd",), ("fonts/sfd/",)),
    47: ((".otf", ".OTF"), ("fonts/opentype/",)),
    48: ((), ("tex/generic/config/", "tex/")),
    51: ((".lua", ".luc", ".texlua"), ("tex/luatex/", "tex/lualatex/", "tex/generic/", "tex/latex/",
                                     "scripts/", "tex/")),
    52: ((".fea",), ("fonts/fea/",)),
    53: ((".cid",), ("fonts/cid/",)),
    54: ((".mlbib", ".bib"), ("bibtex/bib/",)),
    55: ((".mlbst", ".bst"), ("bibtex/bst/",)),
    57: ((".ris",), ("bibtex/ris/",)),
    58: ((".bltxml",), ("bibtex/bltxml/",)),
}


def safe_path(p: str) -> bool:
    """Whether a path from the package index stays under texmf/: relative, with no "..", "." or
    empty parts and no backslashes (the index comes from a mirror, which mustn't name other files)."""
    parts = p.split("/")
    return bool(p) and "\\" not in p and "\0" not in p and all(x not in ("", ".", "..") for x in parts)


MAP_RE = re.compile(r"^execute add(?:Mixed)?Map ([A-Za-z0-9._+-]{1,255}\.map)$")


def parse_tlpdb(text: str):
    """Yield (package, sha512, size, [run file paths relative to texmf-dist], [font map files]) per package.
    The maps are the ones TeX Live's updmap would add to pdftex.map when the package is installed."""
    for rec in text.split("\n\n"):
        lines = rec.split("\n")
        if not lines or not lines[0].startswith("name "):
            continue
        name = lines[0][5:].strip()
        if "." in name:  # platform binaries (name.x86_64-linux) and the like
            continue
        sha, size, run, maps, in_run = None, 0, [], [], False
        for line in lines[1:]:
            if line.startswith(" "):
                if in_run:
                    p = line.strip().split(" ", 1)[0]
                    p = p[6:] if p.startswith("RELOC/") else p[11:] if p.startswith("texmf-dist/") else None
                    if p and safe_path(p):
                        run.append(p)
                continue
            in_run = line.startswith("runfiles")
            if line.startswith("containerchecksum "):
                sha = line.split()[1]
            elif line.startswith("containersize "):
                size = int(line.split()[1])
            elif m := MAP_RE.match(line):
                maps.append(m.group(1))
        if sha and run:
            yield name, sha, size, run, maps


def iso_entries(data: bytes):
    """(name, offset, size, is a folder) of each entry in an ISO 9660 folder's extent, named by its Rock Ridge name
    (TeX Live's images have them: the plain ISO names are cut short)."""
    i = 0
    while i < len(data):
        n = data[i]
        if n == 0:  # the rest of this sector is empty: entries don't cross sectors
            i = (i // SECTOR + 1) * SECTOR
            continue
        rec = data[i:i + n]
        i += n
        if len(rec) < 34:
            break
        at, size, flags, name_len = int.from_bytes(rec[2:6], "little") * SECTOR, int.from_bytes(rec[10:14], "little"), rec[25], rec[32]
        name, su = rec[33:33 + name_len], rec[33 + name_len + (1 - name_len % 2):]
        rr, j = b"", 0
        while j + 4 <= len(su) and su[j + 2] >= 4:
            if su[j:j + 2] == b"NM":
                rr += su[j + 5:j + su[j + 2]]
            j += su[j + 2]
        if name in (b"\0", b"\1"):  # the folder itself and its parent
            continue
        yield (rr or name).decode("utf-8", "replace"), at, size, bool(flags & 2)


CONTAINER_RE = re.compile(r"^(.+)\.r\d+\.tar\.xz$")  # archive/<package>.r<revision>.tar.xz in an image


def _sha512(path: Path) -> str:
    h = hashlib.sha512()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class TexLive:
    def __init__(self, root: Path, max_bytes: float = 4 * 1024**3, min_free: float = 2 * 1024**3,
                 extra_mirrors: list[str] | None = None) -> None:
        self.root = root
        self.files = root / "texmf"
        self.max_bytes, self.min_free = max_bytes, min_free
        self.extra_mirrors = [m.rstrip("/") + "/" for m in (extra_mirrors or [])]
        self.db: sqlite3.Connection | None = None
        self.meta: dict = {}
        self.maps: dict[str, list[str]] = {}  # package -> the font maps it adds to pdftex.map
        self.locks: dict[str, asyncio.Lock] = {}
        self.jobs: dict[str, asyncio.Task] = {}
        self.slots = asyncio.Semaphore(3)  # packages downloading at once
        self.used = 0  # bytes of installed packages' files on disk (what max_bytes caps)
        self.last_used: dict[str, float] = {}  # package -> when a file of it was last served
        self.failed: dict[str, float] = {}  # package -> when fetching it last failed
        self.fetched: dict[str, deque[tuple[float, int]]] = defaultdict(deque)  # address -> (when, bytes) of fetches asked for
        self.turnover: deque[tuple[float, int]] = deque()  # (when, bytes) of every fetch asked for
        self.copy = root / "archive"  # every package fetched, as fetched (<name>.tar.xz)
        self.pk = root / "pk"  # bitmap fonts drawn (<font>.<dpi>pk)
        self.mf = shutil.which("mf-nowin") or shutil.which("mf")
        self.gftopk = shutil.which("gftopk")
        self.drawing = asyncio.Semaphore(2)  # Metafont runs at once
        self._forget_other_release()
        self._open()

    # --- the index ------------------------------------------------------------------
    def _forget_other_release(self) -> None:
        """After moving to a new engine: another release's packages (or the live repository's) must not be served to it."""
        try:
            meta = json.loads((self.root / "repo.json").read_text())
        except (OSError, ValueError):
            return
        if meta.get("year") != YEAR or meta.get("image") != IMAGE:
            log.info("dropping the cached TeX Live files (%s, %s): the engine's are now %s's",
                     meta.get("year"), meta.get("image") or "the live repository", IMAGE)
            shutil.rmtree(self.files, ignore_errors=True)
            shutil.rmtree(self.copy, ignore_errors=True)
            shutil.rmtree(self.pk, ignore_errors=True)
            (self.root / "index.db").unlink(missing_ok=True)
            (self.root / "repo.json").unlink(missing_ok=True)

    def _open(self) -> None:
        db = self.root / "index.db"
        if not db.exists():
            return
        self.db = sqlite3.connect(db, check_same_thread=False)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(pkgs)")}
        if not {"bytes", "used"} <= cols:  # an index of an older layout (before the cache was counted on disk): started again, as for a new engine
            log.info("dropping the TeX Live index and the files cached with it: it is of an older layout")
            self.db.close()
            self.db = None
            shutil.rmtree(self.files, ignore_errors=True)
            db.unlink(missing_ok=True)
            (self.root / "repo.json").unlink(missing_ok=True)
            return
        self.meta = json.loads((self.root / "repo.json").read_text())
        with self.db:
            for (pkg,) in self.db.execute("SELECT name FROM pkgs WHERE installed=1 AND bytes=0").fetchall():
                self.db.execute("UPDATE pkgs SET bytes=? WHERE name=?", (self._on_disk(pkg), pkg))
        self.used = self.db.execute("SELECT COALESCE(SUM(bytes), 0) FROM pkgs WHERE installed=1").fetchone()[0]
        self.maps = defaultdict(list)  # an index from before the maps were kept has none until the next --texlive-init
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='maps'").fetchone():
            for pkg, name in self.db.execute("SELECT pkg, name FROM maps"):
                self.maps[pkg].append(name)
        self.last_used = dict(self.db.execute("SELECT name, used FROM pkgs WHERE installed=1"))
        names = self.root / NAMES
        if not names.exists() or names.stat().st_mtime < db.stat().st_mtime:
            self._write_names()

    def _write_names(self) -> None:
        """names.txt (and a gzipped copy, which aiohttp sends to browsers that take it): the last part of every run
        file's name, sorted, one a line (about 180,000 names, 590 KB gzipped)."""
        names = sorted({b for (b,) in self.db.execute("SELECT DISTINCT base FROM files") if BASE_RE.match(b)})
        text = "\n".join(names).encode()
        for name, data in ((NAMES + ".gz", gzip.compress(text, 9, mtime=0)), (NAMES, text)):  # the plain one last (its time is checked)
            tmp = self.root / (name + ".new")
            tmp.write_bytes(data)
            tmp.replace(self.root / name)

    def _on_disk(self, pkg: str) -> int:
        """Bytes a package's files take on disk now."""
        n = 0
        for (path,) in self.db.execute("SELECT path FROM files WHERE pkg=?", (pkg,)):
            try:
                n += (self.files / path).stat().st_size
            except OSError:
                pass
        return n

    @property
    def ready(self) -> bool:
        return self.db is not None

    def mirrors(self) -> list[str]:
        """Where the image is, in order: the configured copies (--texlive-mirror: the .iso's address, or a folder
        holding it), the mirror the index was read from, then the CTAN redirector three times (each request lands
        on a different mirror) and the historic archive."""
        own = [m if m.endswith(".iso/") else m + IMAGE for m in self.extra_mirrors]
        rest = [u.format(image=IMAGE, year=YEAR) for u in IMAGES]
        pinned = [self.meta["mirror"]] if self.meta.get("mirror") else []
        return [m.removesuffix("/") for m in [*own, *pinned, rest[0], rest[0], *rest]]

    @staticmethod
    def _part(session: ClientSession, url: str, at: int, size: int):
        """Asks for `size` bytes of the image from `at` (async with: the response)."""
        return session.get(url, headers={"Range": f"bytes={at}-{at + size - 1}"}, allow_redirects=True)

    @staticmethod
    def _body(r: ClientResponse, limit: int) -> AsyncIterator[bytes]:
        """A range's body (_part), a piece at a time; ClientError if it isn't a 206 of at most `limit` bytes
        (checked before the first piece, as far as the response says)."""
        if r.status != 206:
            raise ClientError(f"HTTP {r.status}")
        if (r.content_length or 0) > limit:
            raise ClientError("too large")

        async def pieces() -> AsyncIterator[bytes]:
            n = 0
            async for chunk in r.content.iter_chunked(1 << 16):  # read() can return early
                n += len(chunk)
                if n > limit:
                    raise ClientError("too large")
                yield chunk
        return pieces()

    @classmethod
    async def _range(cls, session: ClientSession, url: str, at: int, size: int) -> tuple[bytes, str]:
        """`size` bytes of the image from `at`, and its address after redirects."""
        async with cls._part(session, url, at, size) as r:
            buf = bytearray()
            async for chunk in cls._body(r, size):
                buf += chunk
            if len(buf) != size:
                raise ClientError("cut short")
            return bytes(buf), str(r.url)

    async def build_index(self) -> None:
        """Read the image's package index (checked against IMAGE_TLPDB_SHA512) and where each package's container
        is in it, and index the run files."""
        self.root.mkdir(parents=True, exist_ok=True)
        errors = []
        async with ClientSession(timeout=ClientTimeout(total=600, sock_connect=10, sock_read=60)) as s:
            for url in self.mirrors():
                try:
                    pvd, url = await self._range(s, url, 16 * SECTOR, SECTOR)  # (the redirector's choice, kept to)
                    if pvd[1:6] != b"CD001":
                        raise ValueError("not an ISO 9660 image")
                    root = pvd[156:190]
                    top = {n: (a, z) for n, a, z, d in iso_entries((await self._range(s, url, int.from_bytes(root[2:6], "little") * SECTOR,
                                                                                         int.from_bytes(root[10:14], "little")))[0])}
                    tlpkg = {n: (a, z) for n, a, z, d in iso_entries((await self._range(s, url, *top["tlpkg"]))[0])}
                    where = {}
                    for n, a, z, d in iso_entries((await self._range(s, url, *top["archive"]))[0]):
                        if (m := CONTAINER_RE.match(n)) and not d:
                            where[m.group(1)] = (a, z)
                    raw = (await self._range(s, url, *tlpkg["texlive.tlpdb"]))[0]
                    if hashlib.sha512(raw).hexdigest() != IMAGE_TLPDB_SHA512:
                        raise ValueError("its package index isn't the release's")
                    text = raw.decode("utf-8", "replace")
                    break
                except (ClientError, asyncio.TimeoutError, ValueError, KeyError) as e:
                    errors.append(f"{url}: {e!r}")
            else:
                raise RuntimeError(f"couldn't read {IMAGE}: " + "; ".join(errors))
        await asyncio.get_running_loop().run_in_executor(None, self._write_index, text, url, where)

    def _write_index(self, text: str, mirror: str, where: dict[str, tuple[int, int]] | None = None) -> None:
        new = self.root / "index.db.new"
        new.unlink(missing_ok=True)
        db = sqlite3.connect(new)
        db.executescript("""
            CREATE TABLE pkgs (name TEXT PRIMARY KEY, sha TEXT NOT NULL, size INTEGER NOT NULL,
                               installed INTEGER NOT NULL DEFAULT 0,
                               bytes INTEGER NOT NULL DEFAULT 0,  -- its files on disk, once installed
                               used REAL NOT NULL DEFAULT 0);     -- when last served (for eviction)
            CREATE TABLE files (base TEXT NOT NULL, path TEXT NOT NULL, pkg TEXT NOT NULL);
            CREATE TABLE maps (pkg TEXT NOT NULL, name TEXT NOT NULL);  -- font maps updmap would add (execute addMap)
            CREATE TABLE image (pkg TEXT PRIMARY KEY, at INTEGER NOT NULL, size INTEGER NOT NULL);  -- its container in IMAGE
        """)
        db.executemany("INSERT INTO image VALUES (?,?,?)", [(k, a, z) for k, (a, z) in (where or {}).items()])
        old: dict[str, tuple[int, float]] = {}
        if self.db is not None:  # keep what is installed already
            old = {r[0]: (r[1], r[2]) for r in self.db.execute("SELECT name, bytes, used FROM pkgs WHERE installed=1")}
        n = 0
        for name, sha, size, run, maps in parse_tlpdb(text):
            had = old.get(name)
            db.execute("INSERT INTO pkgs VALUES (?,?,?,?,?,?)", (name, sha, size, int(had is not None), *(had or (0, 0.0))))
            db.executemany("INSERT INTO files VALUES (?,?,?)", [(p.rsplit("/", 1)[-1], p, name) for p in run])
            db.executemany("INSERT INTO maps VALUES (?,?)", [(name, m) for m in maps])
            n += len(run)
        db.execute("CREATE INDEX files_base ON files(base)")
        db.execute("CREATE INDEX maps_pkg ON maps(pkg)")
        db.commit()
        db.close()
        new.replace(self.root / "index.db")
        (self.root / "repo.json").write_text(json.dumps(
            {"year": YEAR, "image": IMAGE, "mirror": mirror, "built": time.time(), "files": n}))
        self._open()
        log.info("TeX Live %d index (%s): %d run files, from %s", YEAR, IMAGE, n, mirror)

    # --- finding a file ------------------------------------------------------------
    def find(self, fmt: int, name: str) -> tuple[str, str] | None:
        """(path under texmf-dist, package) for what kpathsea would find, or None. A name with folders in it
        (markdown.sty's \\input markdown/markdown) is a file of that name in a folder ending so."""
        spec = FORMATS.get(fmt)
        if spec is None or self.db is None:
            return None
        suffixes, folders = spec
        sub, _, name = name.rpartition("/")
        names = [name] if not suffixes or name.endswith(suffixes) else [name + s for s in suffixes] + [name]
        q = ",".join("?" * len(names))
        rows = self.db.execute(f"SELECT base, path, pkg FROM files WHERE base IN ({q})", names).fetchall()
        best = None
        for base, path, pkg in rows:
            rank = next((i for i, f in enumerate(folders) if path.startswith(f)), None)
            if rank is None or (sub and not path.endswith(f"/{sub}/{base}")):
                continue
            key = (names.index(base), rank, len(path), path)
            if best is None or key < best[0]:
                best = (key, path, pkg)
        return (best[1], best[2]) if best else None

    # --- installing a package ----------------------------------------------------------
    async def install(self, pkg: str) -> None:
        lock = self.locks.setdefault(pkg, asyncio.Lock())
        async with lock:
            row = self.db.execute("SELECT sha, size, installed FROM pkgs WHERE name=?", (pkg,)).fetchone()
            if row is None or row[2]:
                return
            sha, size, _ = row
            if size > MAX_PACKAGE:
                raise RuntimeError(f"{pkg} is too large to fetch on demand ({size >> 20} MB)")
            if time.time() - self.failed.get(pkg, 0) < FAILED_WAIT:
                raise RuntimeError(f"couldn't fetch {pkg} a few minutes ago: try again later")
            if shutil.disk_usage(self.root).free - 4 * size < self.min_free:
                raise RuntimeError("the server is short of disk")
            files = {p for (p,) in self.db.execute("SELECT path FROM files WHERE pkg=?", (pkg,))}
            loop = asyncio.get_running_loop()
            try:
                archive = await self._container(pkg, sha, size)
            except RuntimeError:
                self._note_failure(pkg)
                raise
            need = await loop.run_in_executor(None, self._unpacked_size, archive, files)
            self._make_room(need, pkg)
            await loop.run_in_executor(None, self._unpack, archive, files)
            now = time.time()
            with self.db:
                self.db.execute("UPDATE pkgs SET installed=1, bytes=?, used=? WHERE name=?", (need, now, pkg))
            self.used += need
            self.last_used[pkg] = now
            log.info("installed %s (%s KB)", pkg, need >> 10)

    def _note_failure(self, key: str) -> None:
        """Note that fetching a package (or drawing a bitmap font, "pk:<name>") failed: not tried again for
        FAILED_WAIT. Notes older than that are cleared out once there are many."""
        if len(self.failed) > 1000:
            self.failed = {k: v for k, v in self.failed.items() if time.time() - v < FAILED_WAIT}
        self.failed[key] = time.time()

    def _make_room(self, need: int, pkg: str) -> None:
        """Remove the least recently served packages until `need` more bytes fit under max_bytes."""
        if need > self.max_bytes:
            raise RuntimeError(f"{pkg} is larger than the whole TeX Live cache")
        while self.used + need > self.max_bytes:
            row = self.db.execute("SELECT name, bytes FROM pkgs WHERE installed=1 AND name<>? "
                                  "ORDER BY used LIMIT 1", (pkg,)).fetchone()
            if row is None:
                raise RuntimeError("the TeX Live cache is full")
            old, n = row
            for (path,) in self.db.execute("SELECT path FROM files WHERE pkg=?", (old,)).fetchall():
                if safe_path(path):
                    (self.files / path).unlink(missing_ok=True)  # (one being served stays readable until closed)
            with self.db:
                self.db.execute("UPDATE pkgs SET installed=0, bytes=0 WHERE name=?", (old,))
            self.used -= n
            self.last_used.pop(old, None)
            log.info("removed %s from the TeX Live cache (%s KB, least recently used)", old, n >> 10)

    def _touch(self, pkg: str) -> None:
        """Note that a package's file was served (written to the index at most hourly)."""
        now = time.time()
        if now - self.last_used.get(pkg, 0) < TOUCH_EVERY:
            return
        self.last_used[pkg] = now
        with self.db:
            self.db.execute("UPDATE pkgs SET used=? WHERE name=?", (now, pkg))

    @classmethod
    async def _download_to(cls, session: ClientSession, url: str, size: int, dest: Path, at: int) -> str:
        """Write `size` bytes of the image from `at` to `dest` (they never sit whole in memory); their SHA-512."""
        h = hashlib.sha512()
        async with cls._part(session, url, at, size) as r:
            body = cls._body(r, size)
            with open(dest, "wb") as out:  # noqa: ASYNC230 - small writes to local disk, between network reads
                async for chunk in body:
                    h.update(chunk)
                    out.write(chunk)
        return h.hexdigest()

    def _kept(self, pkg: str) -> Path:
        """Where the package's container is kept, as fetched (DIR/archive)."""
        return self.copy / f"{pkg}.tar.xz"

    async def _container(self, pkg: str, sha: str, size: int) -> Path:
        """The package's container, kept in DIR/archive: fetched (checked against the index) the first time."""
        kept = self._kept(pkg)
        if kept.is_file():
            return kept  # (written only once checked; --texlive-fetch-all checks them all again)
        if shutil.disk_usage(self.root).free - 4 * size < self.min_free:
            raise RuntimeError("the server is short of disk")
        self.copy.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=self.copy, prefix=f"{pkg}.", suffix=".part")  # (--texlive-fetch-all may fetch it too)
        os.close(fd)
        part = Path(name)
        try:
            async with self.slots:
                await self._fetch_container(pkg, sha, size, part)
            part.replace(kept)
        finally:
            part.unlink(missing_ok=True)
        return kept

    async def _fetch_container(self, pkg: str, sha: str, size: int, dest: Path) -> None:
        """Read the package's container out of the image to `dest`, checked against the index."""
        row = self.db.execute("SELECT at, size FROM image WHERE pkg=?", (pkg,)).fetchone()
        if row is None:
            raise RuntimeError(f"{pkg} isn't in {IMAGE}")
        at, n = row
        tried = []
        async with ClientSession(timeout=ClientTimeout(total=120, sock_connect=10, sock_read=30)) as s:
            for url in self.mirrors():
                try:
                    got = await self._download_to(s, url, n, dest, at)
                except (ClientError, asyncio.TimeoutError, OSError) as e:
                    tried.append(f"{url}: {e!r}")
                    continue  # this mirror is down or slow: the next one
                if got == sha:
                    return
                tried.append(f"{url}: not the release's")
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"couldn't fetch {pkg}: " + "; ".join(tried))

    async def fetch_all(self) -> None:
        """Keep every package of the release (DIR/archive), so that no compile has to wait for a mirror or
        fails when it is down. Those kept already are checked again; one that differs is fetched again."""
        rows = self.db.execute("SELECT name, sha, pkgs.size FROM pkgs JOIN image ON image.pkg=name WHERE pkgs.size<=? ORDER BY name",
                               (MAX_PACKAGE,)).fetchall()
        loop = asyncio.get_running_loop()
        fetched = bad = 0

        async def one(pkg: str, sha: str, size: int) -> None:
            nonlocal fetched, bad
            kept = self._kept(pkg)
            if kept.is_file():
                if await loop.run_in_executor(None, _sha512, kept) == sha:
                    return
                bad += 1
                kept.unlink()
            try:
                await self._container(pkg, sha, size)
                fetched += 1
            except RuntimeError as e:
                log.warning("%s", e)
        for i in range(0, len(rows), 50):
            await asyncio.gather(*(one(*r) for r in rows[i:i + 50]))
            log.info("TeX Live packages kept: %d of %d checked (%d fetched now, %d differed)", min(i + 50, len(rows)), len(rows), fetched, bad)

    @staticmethod
    def _wanted(m: tarfile.TarInfo, allowed: set[str]) -> str | None:
        """The path under texmf/ of a container member to install, or None."""
        name = m.name[11:] if m.name.startswith("texmf-dist/") else m.name
        if not m.isfile() or name not in allowed or not safe_path(name):
            return None
        return name

    def _unpacked_size(self, archive: Path, allowed: set[str]) -> int:
        with tarfile.open(archive, mode="r:xz") as tar:
            return sum(m.size for m in tar.getmembers() if self._wanted(m, allowed))

    def _unpack(self, archive: Path, allowed: set[str]) -> None:
        """Write the package's run files (only those the index lists for it) under texmf/."""
        with tarfile.open(archive, mode="r:xz") as tar:
            for m in tar.getmembers():
                name = self._wanted(m, allowed)
                if name is None:
                    continue
                dest = self.files / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(dest.name + ".part")
                with tar.extractfile(m) as src, open(tmp, "wb") as out:
                    shutil.copyfileobj(src, out)
                tmp.replace(dest)

    def _may_fetch(self, address: str | None, pkg: str) -> bool:
        """Whether a request from `address` may start fetching `pkg` (see INSTALL_WINDOW); counted if so."""
        row = self.db.execute("SELECT size FROM pkgs WHERE name=?", (pkg,)).fetchone()
        size = row[0] if row else 0
        now = time.monotonic()
        for q in (self.turnover, *([self.fetched[address]] if address else [])):
            while q and now - q[0][0] > INSTALL_WINDOW:
                q.popleft()
        if len(self.fetched) > 10000:  # forget addresses with nothing recent (bounded memory)
            for k in [k for k, q in self.fetched.items() if not q]:
                del self.fetched[k]
        if sum(n for _, n in self.turnover) + size > max(self.max_bytes, MAX_PACKAGE):
            return False
        if address:
            mine = self.fetched[address]
            if len(mine) >= INSTALLS_PER_ADDRESS or sum(n for _, n in mine) + size > INSTALL_BYTES_PER_ADDRESS:
                return False
            mine.append((now, size))
        self.turnover.append((now, size))
        return True

    # --- bitmap fonts --------------------------------------------------------------------
    def _mf_source(self, base: str) -> tuple[str, str] | None:
        """(path, package) of a Metafont source file (base: its name with .mf) in the release, or None."""
        rows = self.db.execute("SELECT path, pkg FROM files WHERE base=?", (base,)).fetchall()
        rows = [r for r in rows if r[0].startswith(MF_SOURCES) and safe_path(r[0])]
        return min(rows, key=lambda r: (len(r[0]), r[0])) if rows else None

    async def _mf(self, cwd: Path, font: str, dpi: int) -> str:
        """Run Metafont as mktexpk does (plain and modes.mf in place of the preloaded base); its log."""
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(cwd), "TEXMFCNF": str(cwd), "TEXMFOUTPUT": str(cwd),
               "MFINPUTS": ":".join(f"{self.files / d}//" for d in MF_SOURCES),  # ("…//": every folder below)
               "MKTEXMF": "0", "MKTEXTFM": "0", "MKTEXPK": "0"}  # (nothing made on the side)
        (cwd / "texmf.cnf").write_text("% texloom: Metafont for bitmap fonts (server/texlive.py)\n")
        proc = await asyncio.create_subprocess_exec(
            self.mf, "-ini", f"-jobname={font}", f"\\input plain; input modes; mode:={PK_MODE}; mag:={dpi}/{PK_BASE_DPI}; batchmode; input {font}",
            cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        try:
            await asyncio.wait_for(proc.wait(), PK_SECONDS)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise RuntimeError(f"Metafont took too long over {font} at {dpi} dpi") from None
        try:
            return (cwd / f"{font}.log").read_text(errors="replace")
        except OSError:
            return ""

    async def _draw(self, font: str, dpi: int, out: Path) -> None:
        """Draw `font` at `dpi` into `out` (a PK file), installing the packages its sources need on the way."""
        async with self.drawing:
            for base in ("plain.mf", "modes.mf"):
                if (hit := self._mf_source(base)) is not None:
                    await self.install(hit[1])
            tmp = Path(tempfile.mkdtemp(dir=self.root, prefix="mf."))
            try:
                for _ in range(PK_RUNS):
                    text = await self._mf(tmp, font, dpi)
                    gf = sorted(tmp.glob(f"{font}.*gf"))
                    if gf:
                        break
                    missing = re.search(r"I can't find file `([^']+)'", text)
                    hit = self._mf_source(missing[1] if missing[1].endswith(".mf") else missing[1] + ".mf") if missing else None
                    if hit is None or self.db.execute("SELECT installed FROM pkgs WHERE name=?", (hit[1],)).fetchone() == (1,):
                        why = re.search(r"^! (.*)$", text, re.M)
                        raise RuntimeError(f"Metafont couldn't draw {font} at {dpi} dpi: {why[1] if why else 'no output'}")
                    await self.install(hit[1])
                else:
                    raise RuntimeError(f"Metafont couldn't draw {font} at {dpi} dpi: its sources need too many packages")
                pk = tmp / out.name
                proc = await asyncio.create_subprocess_exec(self.gftopk, str(gf[0]), str(pk), cwd=tmp, stdin=asyncio.subprocess.DEVNULL,
                                                            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                if await asyncio.wait_for(proc.wait(), PK_SECONDS) != 0 or not pk.is_file():
                    raise RuntimeError(f"gftopk couldn't convert {font} at {dpi} dpi")
                self.pk.mkdir(exist_ok=True)
                self._make_pk_room(pk.stat().st_size)
                pk.replace(out)
                log.info("drew %s (%d KB)", out.name, out.stat().st_size >> 10)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)

    def _make_pk_room(self, need: int) -> None:
        """Keep the bitmaps under PK_MAX: past it, the least recently drawn half goes (each is drawn again if asked for)."""
        kept = sorted(((f.stat().st_mtime, f.stat().st_size, f) for f in self.pk.glob("*pk")), key=lambda k: k[0])
        if sum(k[1] for k in kept) + need <= PK_MAX:
            return
        for _, _, f in kept[:len(kept) // 2 + 1]:
            f.unlink(missing_ok=True)
        log.info("removed %d bitmap fonts (more than %d MB kept)", len(kept) // 2 + 1, PK_MAX >> 20)

    async def bitmap(self, request: web.Request, name: str) -> web.StreamResponse:
        """A bitmap font, <font>.<dpi>pk: drawn by Metafont the first time (see PK_FORMAT)."""
        m = PK_RE.match(name)
        if m is None or not PK_DPI[0] <= int(m[2]) <= PK_DPI[1] or not (self.mf and self.gftopk):
            return self._miss()
        out = self.pk / name
        if not out.is_file():
            hit = self._mf_source(m[1] + ".mf")
            if hit is None or hit[0].startswith("metafont/"):  # (a font's sources are under fonts/source)
                return self._miss()
            key = f"pk:{name}"
            if time.time() - self.failed.get(key, 0) < FAILED_WAIT:
                return self._miss()
            job = self.jobs.get(key)
            if job is None or job.done():
                if not self._may_fetch(client_address(request), hit[1]):
                    return web.Response(status=503, text="too many TeX Live files asked for: try again later",
                                        headers={"Retry-After": "600", "Cache-Control": "no-store"})
                job = self.jobs[key] = asyncio.create_task(self._draw(m[1], int(m[2]), out))
                job.add_done_callback(lambda t, key=key: self._drawn(key, t))
            try:
                await asyncio.wait_for(asyncio.shield(job), WAIT)
            except asyncio.TimeoutError:
                return web.Response(status=503, text="drawing", headers={"Retry-After": "10", "Cache-Control": "no-store"})
            except RuntimeError as e:
                log.warning("%s", e)
                self._note_failure(key)
                return self._miss()
            if not out.is_file():
                return self._miss()
        return web.FileResponse(out, headers={"Cache-Control": "public, max-age=31536000, immutable",
                                              "Content-Type": "application/octet-stream"})

    def _drawn(self, key: str, job: asyncio.Task) -> None:
        """A bitmap font's drawing is over: forgotten (a font is drawn once, so they'd only pile up). What went
        wrong is told to whoever waited for it (bitmap); with nobody waiting, it's dropped here, quietly."""
        if self.jobs.get(key) is job:  # (not a new drawing of it, begun since)
            del self.jobs[key]
        if not job.cancelled():
            job.exception()

    # --- HTTP ------------------------------------------------------------------------
    def routes(self, app: web.Application) -> None:
        """/texlive/<release>/v2/<format>/<name> (see info). A name may have folders in it (markdown.sty's
        \\input markdown/markdown)."""
        app.router.add_get(r"/texlive/{release}/v2/names.txt", self.names)
        app.router.add_get(r"/texlive/{release}/v2/{fmt:\d{1,3}}/{name:.+}", self.handle)

    async def names(self, request: web.Request) -> web.StreamResponse:
        """Every run file's name (_write_names). A file TeX can't find in a project is asked for only if it is one of
        these, alone or with an extension (deploy/patch-busytex.py), so the server never sees the names of a
        project's own files (a figure in figs/ that graphicx looks for with each extension, say)."""
        f = self.root / NAMES
        if request.match_info["release"] != RELEASE or self.db is None or not f.is_file():
            return web.Response(status=404, headers={"Cache-Control": "no-store"})
        return web.FileResponse(f, headers={"Cache-Control": "public, max-age=31536000, immutable",  # the URL names the release
                                            "Content-Type": "text/plain; charset=utf-8"})

    async def handle(self, request: web.Request) -> web.StreamResponse:
        release, fmt, name = request.match_info["release"], request.match_info["fmt"], request.match_info["name"]
        if release != RELEASE or not fmt.isdigit() or len(fmt) > 3 or not NAME_RE.match(name) or any(p.startswith(".") for p in name.split("/")):
            return self._miss()
        if int(fmt) == PK_FORMAT:
            return await self.bitmap(request, name)
        hit = self.find(int(fmt), name)
        if hit is None:
            return self._miss()
        path, pkg = hit
        if not safe_path(path):
            return self._miss()
        f = self.files / path
        if not f.is_file():
            job = self.jobs.get(pkg)
            if job is None or job.done():
                if not self._may_fetch(client_address(request), pkg):
                    return web.Response(status=503, text="too many TeX Live packages fetched: try again later",
                                        headers={"Retry-After": "600", "Cache-Control": "no-store"})
                job = self.jobs[pkg] = asyncio.create_task(self.install(pkg))
            try:
                await asyncio.wait_for(asyncio.shield(job), WAIT)
            except asyncio.TimeoutError:  # still downloading: the next compile will have it
                return web.Response(status=503, text="installing", headers={"Retry-After": "10", "Cache-Control": "no-store"})
            except RuntimeError as e:
                log.warning("%s", e)
                return web.Response(status=503, text=str(e)[:200], headers={"Cache-Control": "no-store"})
            if not f.is_file():
                return self._miss()
        self._touch(pkg)
        headers = {
            "Cache-Control": "public, max-age=31536000, immutable",  # the URL names the release
            "Content-Type": "application/octet-stream",
        }
        if maps := self.maps.get(pkg):
            # The engine's pdftex.map was made from the release's first image, so it lacks fonts added or renamed
            # by later updates (Source Sans 3, in sourcesans 3.2): pdfTeX then knows a font's metrics but not its
            # Type 1 file, and stops. The engine fetches these maps and puts them in (deploy/patch-busytex.py).
            headers["X-TeXLive-Maps"] = " ".join(maps)
        return web.FileResponse(f, headers=headers)

    @staticmethod
    def _miss() -> web.Response:
        return web.Response(status=404, headers={"Cache-Control": "public, max-age=86400"})

    def info(self) -> dict | None:
        # The address names the release's image, since browsers keep the files they fetched: /texlive/2026/v2/… (the
        # live repository's, until 2026-12-08) is no longer served. v2: responses name their package's font maps
        # (X-TeXLive-Maps).
        return {"endpoint": f"/texlive/{RELEASE}/v2", "year": YEAR, "image": IMAGE} if self.ready else None
