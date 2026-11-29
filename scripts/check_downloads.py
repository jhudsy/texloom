#!/usr/bin/env python3
"""Checks that a stored file's download doesn't pass through the relay's Python (issue 57), in a real nginx.

From a bucket (a throwaway Garage, as in check_files.py), the relay checks the request and hands nginx a signed address
for that one file (X-Accel-Redirect), which nginx fetches with deploy/door/files.conf, the same file install.sh writes;
the /blob/ location is the one install.sh writes too. From a folder, the relay sends it with sendfile.

- the file arrives whole, with the relay's headers (attachment, cached a year, nosniff) and none of the bucket's;
- a part of it (Range) arrives as asked;
- the internal location can't be asked for directly, the signed address works for that file alone and runs out,
  and a missing file is a 404;
- straight to the relay (no nginx saying it can take it), the file still comes, through the relay as before;
- from a folder, the same, part of it too.

Needs `nginx` and `garage` (brew install nginx garage; on Debian, apt install nginx and Garage's binary); skipped
without them.

    uv run --extra server python scripts/check_downloads.py
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT))
from check_files import garage  # noqa: E402
from checklib import check, free_port, summary  # noqa: E402
import testdb  # noqa: E402

from server.app import Settings, make_app  # noqa: E402
from server.files import FolderFiles, S3Files  # noqa: E402
from texloom.crypto import Keys, b64e  # noqa: E402

BUCKET_HEADERS = re.compile(r"^(x-amz-|cf-)", re.I)


def blob_location(relay: str) -> str:
    """install.sh's /blob/ location, as it writes it in a new site, sending to `relay` (its limits' zones aren't here)."""
    text = (ROOT / "deploy" / "install.sh").read_text()
    block = re.search(r"\n(    location /blob/ \{\n.*?\n    \}\n)", text, re.S).group(1)
    block = block.replace("\\$", "$").replace("http://texloom_relays", relay)
    return "".join(line for line in block.splitlines(True) if not line.strip().startswith("limit_"))


def nginx_conf(tmp: Path, port: int, relay: str) -> Path:
    files_conf = (ROOT / "deploy" / "door" / "files.conf").read_text().replace("@RESOLVER@", "127.0.0.1")
    # the CA file install.sh's machines have, or this computer's (only plain HTTP is fetched here, but nginx reads it)
    ca = next((f for f in ("/etc/ssl/certs/ca-certificates.crt", "/etc/ssl/cert.pem", ssl.get_default_verify_paths().cafile)
               if f and Path(f).is_file()), None)
    files_conf = files_conf.replace("/etc/ssl/certs/ca-certificates.crt", ca or "/etc/ssl/certs/ca-certificates.crt")
    temps = "".join(f"    {d}_temp_path {tmp}/{d};\n" for d in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
    conf = tmp / "nginx.conf"
    conf.write_text(f"""daemon off;
worker_processes 1;
error_log {tmp}/error.log warn;
pid {tmp}/nginx.pid;
events {{}}
http {{
    access_log off;
{temps}    server {{
        listen 127.0.0.1:{port};
{files_conf}
{blob_location(relay)}
    }}
}}
""")
    return conf


async def serve(files, tmp: Path, db: str):
    app = make_app(Settings(db, ROOT / "web" / "dist", data=tmp / "data", files=files))
    runner = web.AppRunner(app)
    await runner.setup()
    port = free_port()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return runner, f"http://127.0.0.1:{port}"


async def upload(http: aiohttp.ClientSession, url: str, keys: Keys, data: bytes) -> str:
    bid = os.urandom(16).hex()
    async with http.put(f"{url}/blob/{keys.project}/{bid}", data=data,
                        headers={"X-Sig": b64e(keys.sign(f"blob:{bid}:".encode() + data))}) as r:
        assert r.status in (200, 201), (r.status, await r.text())
    return bid


async def bucket_cases(env: dict[str, str], tmp: Path) -> None:
    files = S3Files(env["TEXLOOM_S3_ENDPOINT"], "texloom", "downloads", env["TEXLOOM_S3_REGION"],
                    env["TEXLOOM_S3_KEY_ID"], env["TEXLOOM_S3_SECRET"])
    with testdb.running() as db:
        runner, relay = await serve(files, tmp, db)
        port = free_port()
        proc = subprocess.Popen(["nginx", "-c", str(nginx_conf(tmp, port, relay))], stderr=subprocess.PIPE)
        door = f"http://127.0.0.1:{port}"
        try:
            async with aiohttp.ClientSession() as http:
                for _ in range(100):
                    try:
                        async with http.get(f"{door}/blob/x/y"):
                            break
                    except aiohttp.ClientError:
                        await asyncio.sleep(0.05)
                keys = Keys.generate()
                data = os.urandom(3_000_000)
                bid = await upload(http, door, keys, data)

                # through nginx: handed over, fetched by nginx
                async with http.get(f"{relay}/blob/{keys.project}/{bid}", headers={"X-Texloom-Files": "accel"}) as r:
                    handed = r.headers.get("X-Accel-Redirect", "")
                    body = await r.read()
                check("the relay hands a bucket's file to nginx: a signed address, no bytes",
                      handed.startswith("/_texloom_bucket/http/") and "X-Amz-Signature=" in handed and not body, handed[:120])
                async with http.get(f"{door}/blob/{keys.project}/{bid}") as r:
                    got, h = await r.read(), r.headers
                check("through nginx the file arrives whole", r.status == 200 and got == data, f"{r.status}, {len(got)} bytes")
                check("with the relay's headers, once each",
                      h.getall("Content-Disposition", []) == ["attachment"] and h.getall("Cache-Control", []) == ["public, max-age=31536000, immutable"]
                      and h.get("X-Content-Type-Options") == "nosniff" and h.get("Content-Type") == "application/octet-stream", str(list(h.items())))
                check("and none of the bucket's", not [k for k in h if BUCKET_HEADERS.match(k)], str([k for k in h if BUCKET_HEADERS.match(k)]))
                async with http.get(f"{door}/blob/{keys.project}/{bid}", headers={"Range": "bytes=1000-1999"}) as r:
                    part = await r.read()
                check("a part of it, as asked", r.status == 206 and part == data[1000:2000], f"{r.status}, {len(part)} bytes")

                # what can't be done with it
                async with http.get(f"{door}{handed}") as r:
                    direct = r.status
                check("the internal location can't be asked for directly", direct == 404, str(direct))
                url = files.signed_get(f"{keys.project}/{bid}")
                async with http.get(url) as r:
                    ok = r.status == 200 and await r.read() == data
                other = url.replace(bid, os.urandom(16).hex())
                async with http.get(other) as r:
                    refused = r.status
                check("the signed address reads that file, and no other", ok and refused == 403, f"other: {refused}")
                short = files.signed_get(f"{keys.project}/{bid}", expires=1)
                await asyncio.sleep(2.5)
                async with http.get(short) as r:
                    late = r.status
                check("and runs out", late in (400, 403), str(late))
                async with http.get(f"{door}/blob/{keys.project}/{os.urandom(16).hex()}") as r:
                    missing = r.status
                check("a file that isn't stored: 404", missing == 404, str(missing))

                # no nginx saying it can take it: through the relay, as before
                async with http.get(f"{relay}/blob/{keys.project}/{bid}") as r:
                    plain = await r.read()
                check("straight to the relay, the file still comes (through it)", r.status == 200 and plain == data
                      and "X-Accel-Redirect" not in r.headers)
        finally:
            proc.terminate()
            _, err = proc.communicate(timeout=10)
            if proc.returncode not in (0, -15) and err:
                print(err.decode()[-2000:])
            await runner.cleanup()
            await files.close()


async def folder_cases(tmp: Path) -> None:
    with testdb.running() as db:
        runner, relay = await serve(FolderFiles(tmp / "files"), tmp, db)
        try:
            async with aiohttp.ClientSession() as http:
                keys = Keys.generate()
                data = os.urandom(2_000_000)
                bid = await upload(http, relay, keys, data)
                async with http.get(f"{relay}/blob/{keys.project}/{bid}", headers={"X-Texloom-Files": "accel"}) as r:
                    got, h = await r.read(), r.headers
                check("from a folder, the file arrives whole (sendfile), with the same headers",
                      r.status == 200 and got == data and h.get("Content-Disposition") == "attachment"
                      and h.get("Content-Type") == "application/octet-stream" and "X-Accel-Redirect" not in h, str(dict(h)))
                async with http.get(f"{relay}/blob/{keys.project}/{bid}", headers={"Range": "bytes=10-19"}) as r:
                    part = await r.read()
                check("and a part of it", r.status == 206 and part == data[10:20], f"{r.status}, {len(part)} bytes")
        finally:
            await runner.cleanup()


def main() -> None:
    print("folder:")
    with tempfile.TemporaryDirectory(prefix="texloom-dl-") as d:
        asyncio.run(folder_cases(Path(d)))
    if not (shutil.which("nginx") and shutil.which("garage")):
        print("bucket through nginx: needs nginx and garage, skipped")
    else:
        print("bucket through nginx:")
        with tempfile.TemporaryDirectory(prefix="texloom-dl-") as d:
            tmp = Path(d)
            (tmp / "garage").mkdir()
            with garage(tmp / "garage") as env:
                asyncio.run(bucket_cases(env, tmp))
    sys.exit(summary("downloads"))


if __name__ == "__main__":
    main()
