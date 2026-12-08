"""TeXLoom relay server: the command line.

Stores and relays opaque, end-to-end encrypted Yjs updates and file blobs. It never
sees keys or plaintext, and verifies Ed25519 signatures so read-only link holders
can't write.

Storage. The server can't see what it stores and making a project needs no account,
so storage is governed by *allowances*, given by creation codes kept in the database
(every server sharing it has the same; they see a change within seconds):

  --add-code LABEL --allowance SIZE [--months N | --until YYYY-MM-DD]
                      a new code: an allowance is 0 (store nothing), a size (500M, 5G) or
                      "unlimited", the total stored across every project created with it.
                      After its last day (UTC) a code counts as removed: its projects fall
                      back to the default allowance.
  --default-allowance SIZE
                      for projects created without a code (unset: unlimited; 0: such
                      projects aren't stored on the server)
  --codes-file FILE   (servers before the database kept codes) one rule per line:
                      <code|default>  <allowance>  [until=YYYY-MM-DD]  [label]; re-read when it
                      changes; its codes count on this server only. --import-codes-file
                      moves them into the database.
  --purge-expired-after DAYS
                      delete the stored copies of projects whose code expired more
                      than DAYS days ago (default: never)
  --max-bytes         total the server stores                (default unlimited)
  --min-free          keep this much disk free                (default 2G)
  --project-max-bytes cap per project, except for unlimited allowances (default 200M)

A refused write is still relayed live to collaborators online but not acknowledged, so
the sender keeps it and retries later: nobody loses work.

Run:              texloom-server --port 8787 --data data --default-allowance 0
Add a code:       texloom-server --data data --add-code alice --allowance 2G [--months 12]
Renew a code:     texloom-server --data data --renew-code CODE --months 12 [--allowance 10G]
Remove a code:    texloom-server --data data --remove-code CODE
List codes/usage: texloom-server --data data --list-codes
Purge one code:   texloom-server --data data --purge-code CODE
(With a settings file, --config FILE in place of --data: the commands use its database.)
Move to Postgres: texloom-server --database postgresql:///texloom --copy-database-from sqlite:///…/texloom.db
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import re
import sys
from pathlib import Path

from aiohttp import web

from .bus import open_bus
from .files import Files, FilesError, open_files
from .policy import (
    MEMORY,
    UNLIMITED,
    CodeBook,
    GiB,
    Limits,
    MiB,
    Policy,
    add_months,
    fmt_size,
    parse_date,
    parse_size,
    today,
)
from .app import Settings, make_app
from .relay import LISTEN_BACKLOG, SHUTDOWN_WAIT
from .store import Store
from .wire import version_tuple

log = logging.getLogger("texloom.relay")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="TeXLoom relay server", epilog=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", type=Path, metavar="FILE",
                   help="settings file (TOML; default: TEXLOOM_CONFIG, else /etc/texloom/texloom.toml if it exists). "
                        "Every option below can be set there by name, and as TEXLOOM_<NAME> in the environment")
    p.add_argument("--host", default="127.0.0.1", help="interface to listen on (default: localhost only)")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--database", "--db", dest="database", default="", metavar="URL",
                   help="where edit logs, project records and project lists are kept: an SQLite file, which one "
                        "server uses (default: sqlite:DIR/texloom.db, in --data; or e.g. sqlite:///var/lib/texloom/texloom.db), "
                        "or a PostgreSQL database, which several can share: postgresql:///texloom (this machine, as "
                        "this user) or postgresql://texloom:PASSWORD@db.example.org/texloom")
    p.add_argument("--database-group", dest="database_group", action="append", default=[], metavar="NAME=URL",
                   help="another PostgreSQL database that projects are kept in, past what one can write (DESIGN.md, "
                        "\"Projects across several databases\"); repeatable. `database` is then the shared one (codes, "
                        "project lists, which group holds which projects), and a group of its own named main")
    p.add_argument("--bus", default="", metavar="URL",
                   help="how several servers sharing a PostgreSQL database pass messages to each other: a Redis-compatible "
                        "server, redis://[USER:PASSWORD@]HOST[:PORT], rediss://… (TLS) or redis+sentinel://S1,S2,S3/NAME. "
                        "Unset (one server): in-process")
    p.add_argument("--copy-database-from", metavar="URL",
                   help="copy everything from this database (the one the server used until now) into --database, "
                        "which must be new, then exit. Stop the server first")
    p.add_argument("--data", type=Path, default=Path("data"), metavar="DIR",
                   help="this server's own folder: uploads are spooled here, --min-free is kept free here, and "
                        "stored files go in DIR/files unless --files says otherwise")
    p.add_argument("--files", default="", metavar="DIR or s3://BUCKET[/PREFIX]",
                   help="where stored files' content goes (default: DIR/files of --data)")
    p.add_argument("--s3-endpoint", default="", metavar="URL", help="for --files s3://…: the store's address")
    p.add_argument("--s3-region", default="auto", help="for --files s3://…: the store's region (default auto; Garage: garage)")
    p.add_argument("--s3-key-id", default="", help="for --files s3://…: the access key id")
    p.add_argument("--s3-secret", default="", help="for --files s3://…: the secret key (put it in the settings file)")
    p.add_argument("--static", type=Path, default=Path("web/dist"))
    p.add_argument("--tex-assets", type=Path, default=Path("tex-assets"),
                   help="directory containing busytex/ (in-browser TeX); optional")
    p.add_argument("--max-bytes", type=parse_size, default=UNLIMITED, help="total storage cap, e.g. 20G")
    p.add_argument("--min-free", type=parse_size, default=2 * GiB, help="keep this much disk free, e.g. 2G")
    p.add_argument("--project-max-bytes", type=parse_size, default=200 * MiB, help="per-project cap, e.g. 200M")
    p.add_argument("--memory", type=parse_size, default=MEMORY,
                   help="memory for big work at once (catch-ups, large messages, arXiv imports; default 512M; uploads are checked and stored from disk); "
                        "the process needs about 500M more, so keep systemd's MemoryMax that far above it")
    p.add_argument("--default-allowance", metavar="SIZE",
                   help="what projects created without a creation code may store: 0, a size, or unlimited "
                        "(default: unlimited, or 0 with codes files)")
    p.add_argument("--codes-file", type=Path, action="append",
                   help="(servers before the database kept codes) creation codes from a file (see above); repeatable. "
                        "TEXLOOM_CODES_FILES adds more (separated by ':'). Its codes count on this server only")
    p.add_argument("--add-code", metavar="LABEL", help="create a creation code with this label, print it, exit")
    p.add_argument("--allowance", help="allowance for --add-code (default 1G) or --renew-code (default: unchanged): "
                                       "0, a size, or unlimited")
    p.add_argument("--until", type=parse_date, metavar="YYYY-MM-DD",
                   help="for --add-code / --renew-code: the last day the code is valid")
    p.add_argument("--months", type=int, default=0,
                   help="for --add-code / --renew-code: valid for this many months (a renewal counts from the "
                        "later of today and the code's current expiry)")
    p.add_argument("--renew-code", metavar="CODE", help="change a code's expiry (--until/--months) and/or allowance, then exit")
    p.add_argument("--remove-code", metavar="CODE",
                   help="take a code away, then exit: its projects fall back to the default allowance (their stored "
                        "copies stay until --purge-code or --purge-expired-after)")
    p.add_argument("--purge-code", metavar="CODE",
                   help="delete the stored copies of every project created with this code (expired or removed "
                        "codes only), then exit. Prefer --purge-expired-after, which does it inside the server")
    p.add_argument("--list-codes", action="store_true", help="list codes, allowances, expiry and usage, then exit")
    p.add_argument("--export-codes", metavar="FILE",
                   help="write the database's creation codes to FILE (- for the screen) in the codes file format, which "
                        "--import-codes-file reads, then exit: a copy of every code, or the way to move them elsewhere")
    p.add_argument("--import-codes-file", type=Path, metavar="FILE",
                   help="copy a codes file's codes into the database (those it hasn't already), then exit; then take "
                        "the file out of codes_file. Its default line, if any, is printed: set default_allowance to it")
    p.add_argument("--buckets", action="store_true",
                   help="with several database groups (database_group): how many buckets of projects each holds, and what "
                        "they store, then exit")
    p.add_argument("--move-buckets", metavar="BUCKETS",
                   help="move these buckets of projects (e.g. 7, 0-99, 1,5,9) to the database group --to, while they're in "
                        "use, then exit. Their apps reconnect, and catch up, within seconds (DESIGN.md, \"Moving a bucket, "
                        "in use\")")
    p.add_argument("--to", metavar="GROUP", help="for --move-buckets: the group (main: the shared database)")
    p.add_argument("--spread-buckets", action="store_true",
                   help="move buckets so that every database group holds as many as each other (after adding a group), "
                        "the ones that store least first, then exit")
    p.add_argument("--files-for-backup", type=Path, metavar="DIR",
                   help="print the folder that holds the stored files, for a backup to include, then exit. With "
                        "a bucket, first make DIR a copy of it (copying only what's new), and print DIR")
    p.add_argument("--backup", type=Path, metavar="DIR",
                   help="make a backup in DIR, then exit: the database as it is now, as an SQLite file (DIR/texloom.db, "
                        "whatever the database is: restore it with --copy-database-from), and, with files in a bucket, a "
                        "copy of them (DIR/files: only what's new is copied; --files-restore puts them back). Prints the "
                        "folders to send off-site (deploy/texloom-backup sends them with restic)")
    p.add_argument("--backup-every", type=float, default=0, metavar="MINUTES",
                   help="for --backup: none if one was begun less than this long ago, here or by another server sharing "
                        "the database (exit status 75), so that several servers can each try every hour and one makes it")
    p.add_argument("--backup-no-files", action="store_true",
                   help="for --backup: no copy of the bucket (it is copied elsewhere: to a bucket at another provider, say)")
    p.add_argument("--files-restore", type=Path, metavar="DIR",
                   help="put back into the file store every stored file it lacks, from DIR (a restored backup, "
                        "or the folder when moving to a bucket), then exit")
    # compat(data 0.5.0): settings naming the retired lease failover; not converted: accepted with a warning, so the server starts
    # (two servers taking over from each other gave way to several relays sharing a database and a bus)
    p.add_argument("--failover", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--failover-name", default="", help=argparse.SUPPRESS)
    p.add_argument("--failover-ttl", type=float, default=15, help=argparse.SUPPRESS)
    p.add_argument("--purge-expired-after", type=float, metavar="DAYS", default=None,
                   help="delete the stored copies of projects whose creation code expired more than DAYS days "
                        "ago (checked hourly; default: never). Their files stay on people's devices")
    p.add_argument("--private", action="store_true",
                   help="only projects created with a valid creation code may use this server, even without "
                        "storage; people with such a project's link need nothing else (give codes with --add-code)")
    p.add_argument("--min-version", default="", metavar="X.Y.Z",
                   help="the oldest TeXLoom app allowed to connect: older ones, and those too old to say, are asked "
                        "to update. The admin page shows which versions connect")
    p.add_argument("--codes-url", default="", metavar="URL",
                   help="a web page saying how to get a creation code for this server; the apps link to it where "
                        "they ask for a code (default: none, and they say to ask whoever runs it)")
    p.add_argument("--dropbox-app-key", default="", metavar="KEY",
                   help="the app key of a Dropbox app made for this server (Full Dropbox access; redirect URI "
                        "https://<this server>/dropbox-auth.html): lets the web app keep projects in step with Dropbox "
                        "folders. The key is public; the app secret isn't needed (default: no Dropbox)")
    p.add_argument("--no-project-lists", action="store_true",
                   help="don't store people's encrypted project lists (the sync link and passkey features)")
    p.add_argument("--no-arxiv", action="store_true", help="disable importing arXiv sources through this server")
    p.add_argument("--evict-idle-days", type=float, default=0,
                   help="drop the stored copy of projects nobody opened for this many days (0 = never); their "
                        "writers re-upload them on their next visit")
    p.add_argument("--admin-token", default="", help="enable /admin (read-only usage page) with this password "
                                                     "(at least 16 characters; put it in the settings file)")
    p.add_argument("--admin-token-file", type=Path, help="as --admin-token, read from this file")
    p.add_argument("--texlive", type=Path, metavar="DIR",
                   help="serve TeX Live files on demand to the in-browser engine, cached in DIR")
    p.add_argument("--texlive-init", action="store_true", help="download TeX Live's package index into --texlive (if it isn't there), then exit")
    p.add_argument("--texlive-fetch-all", action="store_true",
                   help="keep every TeX Live package in --texlive (about 1.5 GB), so no compile waits for, or fails without, "
                        "a mirror; then exit. Run again to check them")
    p.add_argument("--texlive-max", type=parse_size, default=4 * GiB, help="disk the TeX Live cache may use (default 4G)")
    p.add_argument("--trusted-proxy", dest="trusted_proxies", action="append", default=[], metavar="ADDRESS",
                   help="a front door (reverse proxy) whose X-Real-IP is believed, besides this computer's: with several "
                        "relays, each door's private address (deploy/cluster.py sets them); repeatable. Only for "
                        "addresses that only your doors can use")
    p.add_argument("--texlive-mirror", action="append", default=[], metavar="URL",
                   help="a copy of the TeX Live release image the engine was built from (its address, or a folder's that holds "
                        "it: see server/texlive.py), read first; repeatable. What differs from the release's isn't used")
    return p


async def _files_command(a: argparse.Namespace, files: Files) -> None:
    """--files-for-backup and --files-restore."""
    from .files import FolderFiles
    store = await Store.open(a.database, files, a.data, groups=a.groups)
    try:
        await files.check()
        if a.files_for_backup is not None:
            if isinstance(files, FolderFiles):
                print(files.root)  # back it up as it is
                return
            copied, removed = await store.files_to_folder(a.files_for_backup)
            print(a.files_for_backup.resolve())
            print(f"{copied} file(s) copied from {files.name}, {removed} removed", file=sys.stderr)
        else:
            copied, missing = await store.files_from_folder(a.files_restore)
            print(f"{copied} file(s) put back into {files.name}" + (f"; {missing} not in {a.files_restore}" if missing else ""))
            if missing:
                sys.exit(1)
    finally:
        await store.close()


def _until(a: argparse.Namespace):
    """A new code's last day: --months from today, or --until (or none)."""
    return add_months(today(), a.months) if a.months else a.until


async def _code_change(a: argparse.Namespace, codes: CodeBook) -> None:
    """--add-code, --renew-code and --remove-code, in the database (its codes table alone)."""
    from .store import CodeTable
    store = await CodeTable.open(a.database)
    try:
        rows = {r[0]: r for r in await store.all()}
        if a.add_code is not None:
            code = CodeBook.new_code()
            until = _until(a)
            await store.put(CodeBook.normalize(code), a.allowance or "1G", a.add_code, until.isoformat() if until else "")
            print(code)
            return
        if a.remove_code is not None:
            c = CodeBook.normalize(a.remove_code)
            if await store.remove(c):
                print(f"{CodeBook.display(c)} removed: its projects fall back to the default allowance")
                return
            codes.load()
            sys.exit(f"no such code: {a.remove_code}" + (" (it's in a codes file: delete its line there)" if c in codes.codes else ""))
        c = CodeBook.normalize(a.renew_code)
        row = rows.get(c)
        if row is None:  # (perhaps in a codes file: renewed there)
            if not codes.paths:
                sys.exit(f"no such code: {a.renew_code}")
            try:
                label, until, size = codes.renew(a.renew_code, a.until, a.months, a.allowance)
            except (KeyError, FileNotFoundError):
                sys.exit(f"no such code: {a.renew_code}")
        else:
            _, size, label, until_text = row
            until = CodeBook.renewed(parse_date(until_text) if until_text else None, a.until, a.months)
            size = a.allowance or size
            await store.put(c, size, label, until.isoformat() if until else "")
        print(f"{label or a.renew_code}: {size}, {f'valid until {until}' if until else 'no expiry'}")
    finally:
        await store.close()


async def _export_codes(a: argparse.Namespace) -> None:
    """--export-codes: the database's codes, as lines of a codes file."""
    from .store import CodeTable
    store = await CodeTable.open(a.database)
    try:
        rows = sorted(await store.all(), key=lambda r: (r[2], r[0]))
    finally:
        await store.close()
    lines = [f"# TeXLoom creation codes, exported {today().isoformat()}: <code> <allowance> [until=YYYY-MM-DD] [label]\n"]
    for code, size, label, until in rows:
        lines.append("  ".join([CodeBook.display(code), size, *([f"until={until}"] if until else []), *([label] if label else [])]) + "\n")
    if a.export_codes == "-":
        sys.stdout.writelines(lines)
    else:
        fd = os.open(a.export_codes, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # (codes are secrets)
        with os.fdopen(fd, "w") as f:
            f.writelines(lines)
        print(f"{len(rows)} code(s) written to {a.export_codes}", file=sys.stderr)


async def _import_codes(a: argparse.Namespace) -> None:
    """--import-codes-file: a codes file's codes into the database."""
    book = CodeBook(a.import_codes_file)
    if not a.import_codes_file.is_file():
        sys.exit(f"no such file: {a.import_codes_file}")
    book.load()
    from .store import CodeTable
    store = await CodeTable.open(a.database)
    try:
        have = {r[0] for r in await store.all()}
        added = kept = 0
        for code, size, label, until in book.local:
            if code == "default":
                print(f"its default allowance is {size}: set default_allowance = \"{size}\" in the settings")
            elif code in have:
                kept += 1
            else:
                await store.put(code, size, label, until)
                have.add(code)
                added += 1
        print(f"{added} code(s) copied into the database" + (f", {kept} it had already" if kept else "") +
              f". Now take {a.import_codes_file} out of codes_file (the database's codes count on every server)")
    finally:
        await store.close()


async def _codes_command(a: argparse.Namespace, codes: CodeBook, files: Files) -> None:
    """--list-codes and --purge-code: they read (and purge) the store."""
    store = await Store.open(a.database, files, a.data, groups=a.groups)
    codes.set_stored(await store.all_codes())
    try:
        if a.purge_code is not None:
            c = CodeBook.normalize(a.purge_code)
            if c in codes.codes and not codes.expired(c):
                sys.exit(f"{a.purge_code} is still valid{f' (until {codes.until[c]})' if c in codes.until else ''}: "
                         "let it expire, or remove it (--remove-code), first")
            n, freed, _ = await Policy(store, codes).purge(c)
            await store.empty_trash()
            print(f"purged {n} project(s), {fmt_size(freed)} freed. If the server is running, restart it so its "
                  "storage totals are up to date.")
            return

        def expiry(c: str) -> str:
            if c not in codes.until:
                return ""
            days = codes.lapsed_since(c)
            return f"  EXPIRED {codes.until[c]} ({days} day{'s' * (days != 1)} ago)" if days is not None else f"  until {codes.until[c]}"
        print(f"{'default':16}  {fmt_size(codes.default):>9}  used {fmt_size(store.owner_usage('default')):>7}  "
              f"{sum(1 for o in store.owners.values() if o == 'default')} project(s)")
        for c, (allowance, label) in codes.codes.items():
            n = sum(1 for o in store.owners.values() if o == c)
            print(f"{codes.display(c)}  {fmt_size(allowance):>9}  used {fmt_size(store.owner_usage(c)):>7}  "
                  f"{n} project(s){expiry(c)}  {label}")
        removed = sorted({o for o in store.owners.values() if o not in codes.codes and o != "default"})
        for c in removed:
            if store.owner_usage(c):
                print(f"{codes.display(c)}  {'removed':>9}  used {fmt_size(store.owner_usage(c)):>7}  "
                      f"{len(store.stored_by(c))} stored project(s)  (--purge-code to delete them)")
    finally:
        await store.close()


def _bucket_list(spec: str) -> list[int]:
    """"7", "0-99", "1,5,9" (and mixes) as bucket numbers."""
    from .store import BUCKETS
    out: list[int] = []
    for part in spec.split(","):
        lo, dash, hi = part.strip().partition("-")
        first, last = int(lo), int(hi) if dash else int(lo)
        if not 0 <= first <= last < BUCKETS:
            raise ValueError(f"--move-buckets {spec}: buckets are 0 to {BUCKETS - 1}")
        out += range(first, last + 1)
    return sorted(set(out))


async def _buckets_command(a: argparse.Namespace, files: Files) -> None:
    """--buckets, --move-buckets and --spread-buckets."""
    from . import moves
    store = await Store.open(a.database, files, a.data, groups=a.groups)
    try:
        if a.move_buckets:
            if not a.to:
                raise ValueError("--move-buckets needs --to GROUP")
            n = await moves.move(store, _bucket_list(a.move_buckets), a.to)
            print(f"{n} bucket(s) moved to {a.to}")
        elif a.spread_buckets:
            plan = await moves.plan_spread(store)
            for to in sorted({g for _, g in plan}):
                await moves.move(store, [b for b, g in plan if g == to], to)
            print(f"{len(plan)} bucket(s) moved" if plan else "every group holds its share already")
        held = {g: sum(1 for b in store.map if b == g) for g in store.groups}
        for g in sorted(store.groups):
            stored = int(await store.groups[g].fetchval("SELECT COALESCE(SUM(bytes), 0) FROM usage"))
            print(f"{g:12}  {held[g]:5} bucket(s)  {fmt_size(stored):>9} stored")
    finally:
        await store.close()


async def _backup_command(a: argparse.Namespace, files: Files) -> int:
    """--backup: the database (as an SQLite file, whatever it is) and the stored files, as they are now."""
    from .files import FolderFiles
    from .store import claim_backup, copy_database
    if not await claim_backup(a.database, a.backup_every * 60):
        print(f"no backup: one was begun less than {a.backup_every:g} minutes ago (by this server, or another sharing "
              "its database)", file=sys.stderr)
        return 75
    store = await Store.open(a.database, files, a.data, groups=a.groups)
    try:
        dest = a.backup.resolve()
        dest.mkdir(parents=True, exist_ok=True)
        dest.chmod(0o700)
        paths = []
        # With several database groups, each is copied into a file of its own (texloom-NAME.db), holding moves off
        # meanwhile (moves.turn) so that they agree on where each bucket is: restored, each goes back into its group
        # (--copy-database-from). Projects never span groups, so the moments needn't be the same.
        async with contextlib.AsyncExitStack() as held:
            if a.groups:
                from .moves import turn
                await held.enter_async_context(turn(store))
            for name, url in {"": a.database, **a.groups}.items():
                target = dest / (f"texloom-{name}.db" if name else "texloom.db")
                new = target.with_name(target.name + ".new")
                for suffix in ("", "-wal", "-shm"):
                    Path(f"{new}{suffix}").unlink(missing_ok=True)
                counts = await copy_database(url, f"sqlite:{new}", live=True)
                os.replace(new, target)
                print(f"the database{f' group {name}' if name else ''}: {sum(counts.values())} row(s), as it was at "
                      "one moment", file=sys.stderr)
                paths.append(target)
        for old in dest.glob("texloom-*.db"):  # (a group no longer in the settings)
            if old not in paths:
                old.unlink()
        if isinstance(files, FolderFiles):
            paths.append(files.root)  # (backed up as it is: its files never change; leave out its .incoming)
        elif not a.backup_no_files:
            copied, removed = await store.files_to_folder(dest / "files")
            print(f"stored files: {copied} copied from {files.name}, {removed} removed", file=sys.stderr)
            paths.append(dest / "files")
        for path in paths:
            print(path)
        return 0
    finally:
        await store.close()


async def _copy_command(a: argparse.Namespace) -> None:
    """--copy-database-from."""
    from .db import redact
    from .store import copy_database
    print(f"copying {redact(a.copy_database_from)} into {redact(a.database)}", file=sys.stderr)
    counts = await copy_database(a.copy_database_from, a.database,
                                 lambda table, n: print(f"  {table}: {n} rows…", end="\r", file=sys.stderr))
    for table, n in counts.items():
        print(f"  {table}: {n} row(s)" + " " * 10)
    print("done: point the server at the new database (database = … in its settings), then start it")


def main() -> None:
    from .config import parse
    p = parser()
    a = parse(p)
    a.groups = {}
    for g in a.database_group:
        name, eq, url = g.partition("=")
        if not eq or not name.strip() or not url.strip():
            p.error(f"--database-group {g!r}: NAME=URL")
        a.groups[name.strip()] = url.strip()
    in_files = bool(a.codes_file) and not a.database  # (a codes file named, no database: changes go to the file, as before)
    if not a.database:  # an SQLite file in the server's own folder
        a.database = f"sqlite:{(a.data / 'texloom.db').resolve()}"
    if a.copy_database_from:
        from .db import DatabaseError
        try:
            asyncio.run(_copy_command(a))
        except DatabaseError as e:
            sys.exit(str(e))
        return
    # (the creation codes' commands need the database alone: not the file store)
    try:
        codes = CodeBook(a.codes_file or None, a.default_allowance)
    except ValueError as e:
        p.error(f"--default-allowance: {e}")
    if a.until and a.months:
        sys.exit("give --until or --months, not both")
    if a.import_codes_file:
        asyncio.run(_import_codes(a))
        return
    if a.export_codes:
        asyncio.run(_export_codes(a))
        return
    if (a.add_code is not None or a.renew_code is not None) and a.allowance:
        try:
            parse_size(a.allowance)
        except ValueError as e:
            sys.exit(f"--allowance: {e}")
    if a.renew_code is not None and not (a.until or a.months or a.allowance):
        sys.exit("--renew-code needs --until, --months and/or --allowance")
    if not in_files and any(x is not None for x in (a.add_code, a.renew_code, a.remove_code)):
        asyncio.run(_code_change(a, codes))
        return
    try:
        files = open_files(a.files, a.data / "files",
                           {"endpoint": a.s3_endpoint, "region": a.s3_region, "key_id": a.s3_key_id, "secret": a.s3_secret})
    except FilesError as e:
        p.error(str(e))
    if a.texlive_init:
        if not a.texlive:
            sys.exit("--texlive-init needs --texlive DIR")
        from .texlive import TexLive
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
        tl = TexLive(a.texlive, extra_mirrors=a.texlive_mirror)
        if tl.ready:  # the image never changes: its index once is enough
            print(f"TeX Live index: {tl.meta.get('files')} run files, from {tl.meta.get('image')}")
        else:
            asyncio.run(tl.build_index())
        return
    if a.texlive_fetch_all:
        if not a.texlive:
            sys.exit("--texlive-fetch-all needs --texlive DIR")
        from .texlive import TexLive
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
        tl = TexLive(a.texlive, a.texlive_max, extra_mirrors=a.texlive_mirror)
        if not tl.ready:
            sys.exit("no TeX Live index yet: run with --texlive-init first")
        asyncio.run(tl.fetch_all())
        return
    if a.backup is not None:
        from .db import DatabaseError
        try:
            sys.exit(asyncio.run(_backup_command(a, files)))
        except DatabaseError as e:
            sys.exit(str(e))
    if a.files_for_backup is not None or a.files_restore is not None:
        asyncio.run(_files_command(a, files))
        return
    if a.buckets or a.move_buckets or a.spread_buckets:
        from .db import DatabaseError
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
        try:
            asyncio.run(_buckets_command(a, files))
        except (DatabaseError, ValueError) as e:
            sys.exit(str(e))
        return
    if a.remove_code is not None:  # (a codes file named and no database: --remove-code is the database's)
        sys.exit("--remove-code removes a code from the database: a codes file's code is removed by deleting its line there")
    if any(x is not None for x in (a.add_code, a.renew_code, a.purge_code)) or a.list_codes:
        # (--add-code and --renew-code here: a codes file named and no database, as servers kept codes before)
        if a.add_code is not None:
            print(codes.add(a.add_code, a.allowance or "1G", _until(a)))
            return
        if a.renew_code is not None:
            try:
                label, until, size = codes.renew(a.renew_code, a.until, a.months, a.allowance)
            except (KeyError, FileNotFoundError):
                sys.exit(f"no such code in {', '.join(map(str, a.codes_file))}: {a.renew_code}")
            print(f"{label or a.renew_code}: {size}, {f'valid until {until}' if until else 'no expiry'}")
            return
        codes.load()
        asyncio.run(_codes_command(a, codes, files))
        return
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    admin_token = (a.admin_token_file.read_text().strip() if a.admin_token_file else a.admin_token.strip())
    if admin_token and len(admin_token) < 16:
        sys.exit("the admin token must be at least 16 characters")
    limits = Limits(a.max_bytes, a.min_free, a.project_max_bytes, a.memory)
    if a.config:
        log.info("settings from %s", a.config)
    if a.private:
        log.info("private server: only projects with a valid creation code may connect")
    log.info("limits: total %s, keep %s free, %s per project, %s of memory for big work; %s",
             fmt_size(limits.max_bytes), fmt_size(limits.min_free), fmt_size(limits.project_max), fmt_size(limits.memory),
             "creation codes in the database" + (f" and {', '.join(map(str, a.codes_file))}" if codes.path else "") +
             f"; default allowance {fmt_size(codes.default)}")
    if a.min_version and not version_tuple(a.min_version):
        p.error("--min-version is a version such as 0.4.30")
    if a.codes_url and not re.match(r"https?://", a.codes_url, re.I):
        p.error("--codes-url must be an http:// or https:// address")
    if a.dropbox_app_key and not re.fullmatch(r"[a-z0-9]{8,32}", a.dropbox_app_key):
        p.error("--dropbox-app-key is the app key from the Dropbox App Console (letters and digits), not the secret")
    try:
        open_bus(a.bus)  # (only to check the address: the server opens it)
    except ValueError as e:
        p.error(str(e))
    if a.failover:
        log.warning("`failover` is no longer a setting (the lease between two servers was retired): this server runs as "
                    "any other. Several servers sharing a database and a bus take over from each other (CLUSTER.md)")
    from .wire import TRUSTED_PROXIES
    TRUSTED_PROXIES.update(a.trusted_proxies)
    settings = Settings(
        a.database, groups=a.groups, bus=a.bus, static=a.static, data=a.data, files=files, tex=a.tex_assets, limits=limits, codes=codes,
        private=a.private, min_version=a.min_version, codes_url=a.codes_url, dropbox_app_key=a.dropbox_app_key,
        lists=not a.no_project_lists, arxiv=not a.no_arxiv, admin_token=admin_token, evict_days=a.evict_idle_days,
        purge_days=a.purge_expired_after, texlive=a.texlive, texlive_max=a.texlive_max, texlive_mirrors=a.texlive_mirror)
    web.run_app(make_app(settings), host=a.host, port=a.port, backlog=LISTEN_BACKLOG, shutdown_timeout=SHUTDOWN_WAIT)


if __name__ == "__main__":
    main()
