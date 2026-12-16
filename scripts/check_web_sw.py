#!/usr/bin/env python3
"""A deploy as the service worker (web/sw-template.js) takes it, in headless Chromium (issue 21).

Built files whose names carry a hash change name when they change; the others (PDF.js's /cmaps, the
icons, licenses.txt) keep theirs, so the service worker knows each file by a hash of its contents. A deploy
that changes only such a file must still reach the browser, with the file's new contents (never a copy the
browser's own HTTP cache kept: the web server says when a file was last changed, not how long to keep
it, so a browser may reuse what it has for a while), and the files that didn't change are copied from the
previous version's cache, not downloaded again.

The deploy is made in web/dist for the length of the check (put back afterwards): one /cmaps file
changed, sw.js given its new hash and a new version. The file is dated a month back first, as one
unchanged for a while would be. The page is opened as localhost, where the service worker is registered.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_sw.py
"""

from __future__ import annotations

import json
import os
import re
import time

import webcheck
from webcheck import ROOT

DIST = ROOT / "web" / "dist"
SW = DIST / "sw.js"
CHANGED = "/cmaps/78-H.bcmap"
VERSION = "check-sw-0001"


def old_texlive(s: webcheck.Session) -> None:
    """TeX Live files cached from another address (before /v2, an earlier release) go once the server says where its
    files are now, when a project that compiles in this browser is opened; those from the current address stay."""
    from texloom.crypto import Keys
    p = s.page(service_workers="block")  # (the server's info is answered here, as one serving TeX Live would)

    def info(route):
        r = route.fetch()
        route.fulfill(response=r, json={**r.json(), "texlive": {"endpoint": "/texlive/2026/v2", "year": 2026}})
    p.route("**/api/info", info)
    p.goto(s.urls["texloom"] + "/")
    paths = ["/texlive/2026/26/old.sty", "/texlive/2025/3/older.tfm", "/texlive/2026/v2/26/now.sty", "/texlive/2026/v2/11/now.map"]
    p.evaluate("""async (paths) => { const c = await caches.open('texloom-texlive')
      for (const path of paths) await c.put(path, new Response('x')) }""", paths)
    p.goto(Keys.generate().link(s.urls["texloom"]))
    p.wait_for_selector("dialog[open] button:has-text('Start')", timeout=30000)
    p.fill("dialog[open] input[placeholder='Shown to collaborators']", "Tester")
    p.locator("dialog[open] label.radio", has_text="In this browser").last.click()
    p.click("dialog[open] button:has-text('Start')")
    left = None
    for _ in range(40):
        p.wait_for_timeout(250)
        left = p.evaluate("""async () => (await (await caches.open('texloom-texlive')).keys()).map((r) => new URL(r.url).pathname).sort()""")
        if left == sorted(paths[2:]):  # (the old ones go one at a time: wait for all of them, not the first)
            break
    s.check("TeX Live files cached from an old address are deleted, the current ones kept", left == sorted(paths[2:]), str(left))
    p.close()


def main() -> None:
    sw, file = SW.read_text(), DIST / CHANGED[1:]
    data, stat = file.read_bytes(), file.stat()
    shell = json.loads(re.search(r"^const SHELL = (\{.*\})", sw, re.M).group(1))
    try:
        month = time.time() - 30 * 86400
        os.utime(file, (month, month))
        with webcheck.Session() as s:
            s.urls["texloom"] = s.urls["texloom"].replace("127.0.0.1", "localhost")
            page = s.project({"main.tex": "\\documentclass{article}\n\\begin{document}\nHi.\n\\end{document}\n"})
            page.wait_for_function("() => !!navigator.serviceWorker.controller", timeout=30000)
            page.wait_for_timeout(1000)
            s.check("installed, the service worker has every built file", page.evaluate("""async (n) => {
              const c = await caches.open((await caches.keys()).find((k) => k.startsWith('texloom-') && !['texloom-tex', 'texloom-texlive'].includes(k)))
              return (await c.keys()).length >= n }""", len(shell)))

            # the deploy: one unhashed file changed
            changed = data + b"\n% changed by check_web_sw.py\n"
            file.write_bytes(changed)
            new = sw.replace(re.search(r'^const VERSION = "[^"]*"', sw, re.M).group(0), f'const VERSION = "{VERSION}"')
            new = new.replace(f'"{CHANGED}":"{shell[CHANGED]}"', f'"{CHANGED}":"0000changed0000"')
            assert new.count("0000changed0000") == 1
            SW.write_text(new)
            s.served.clear()
            page.evaluate("async () => { const r = await navigator.serviceWorker.getRegistration(); await r.update() }")
            page.wait_for_selector(".update-notice", timeout=30000)  # the new version in charge
            page.wait_for_function("() => navigator.serviceWorker.controller?.state === 'activated'", timeout=30000)  # (and done activating)

            asked = [p for p, _ in s.served]
            s.check("the deploy reaches the browser: the changed file is fetched from the server", CHANGED in asked, str(s.served))
            cached = page.evaluate(f"""async () => {{
              const hit = await (await caches.open('texloom-{VERSION}')).match('{CHANGED}')
              return hit ? (await hit.arrayBuffer()).byteLength : -1 }}""")
            s.check("and the new version keeps its new contents, not a copy the browser had", cached == len(changed), f"{cached} bytes, the new file has {len(changed)}")
            again = sorted({p for p in asked if p in shell and p not in (CHANGED, "/", "/index.html")})
            s.check("the files that didn't change aren't downloaded again", not again, f"{len(again)} were: {again[:8]}")
            keys = page.evaluate("async () => (await caches.keys()).sort()")
            s.check("the old version's cache is gone", [k for k in keys if k not in ("texloom-tex", "texloom-texlive")] == [f"texloom-{VERSION}"], str(keys))
            old_texlive(s)
            s.done()
    finally:
        SW.write_text(sw)
        file.write_bytes(data)
        os.utime(file, (stat.st_atime, stat.st_mtime))


if __name__ == "__main__":
    main()
