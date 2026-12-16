#!/usr/bin/env python3
"""Compiling offline with the real in-browser engine (tex-assets/; not in CI, which hasn't it), in headless Chromium:

- after a compile here, the top bar says Ready offline; a package the document starts using makes it Not ready
  offline (compile once while online), and compiling again makes it ready;
- offline, with the engine here: Compile isn't greyed out, and compiles;
- offline, a package from a TeX Live bundle this browser never downloaded (this server has no TeX Live files on
  demand, so the engine fetches bundles): the compile ends, saying so plainly, rather than waiting forever on a
  download that can't come. (With TeX Live files on demand, as app.texloom.org has, TeX says "File `….sty' not
  found" and the problem is explained instead: web/src/output.ts, offlineNote.)

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_offline_compile.py
"""

from __future__ import annotations

import webcheck
from bench_web_compile import compile_once, with_engine

DOC = "\\documentclass{article}\n%s\\begin{document}\nHello.\n\\end{document}\n"


def label(p) -> str:
    return p.evaluate("() => document.querySelector('.offline-ready')?.textContent ?? ''")


def main() -> None:
    with_engine()
    with webcheck.Session() as s:
        s.urls["texloom"] = s.urls["texloom"].replace("127.0.0.1", "localhost")  # (where the service worker runs)
        from texloom.crypto import Keys
        p = s.page()
        p.goto(Keys.generate().link(s.urls["texloom"]))
        p.wait_for_selector("dialog[open] button:has-text('Start')", timeout=30000)
        p.fill("dialog[open] input[placeholder='Shown to collaborators']", "Tester")
        p.locator("dialog[open] label.radio", has_text="In this browser").last.click()
        p.click("dialog[open] button:has-text('Start')")
        p.wait_for_function("() => window.__texloom?.r?.synced", timeout=60000)
        webcheck.set_files(p, {"main.tex": DOC % ""})
        _, _, made = compile_once(p)
        s.check("a compile here (online) makes a PDF", made)
        p.wait_for_function("() => document.querySelector('.offline-ready')?.textContent === 'Ready offline'", timeout=30000)
        s.check("  then: Ready offline", True)

        webcheck.set_files(p, {"main.tex": DOC % "\\usepackage{tikz}\n"})
        p.wait_for_function("() => document.querySelector('.offline-ready')?.textContent === 'Not ready offline'", timeout=10000)
        title = p.evaluate("() => document.querySelector('.offline-ready').title")
        s.check("a package it hasn't been compiled with: Not ready offline, saying so", "packages it uses now" in title, title)

        p.wait_for_function("() => !!navigator.serviceWorker.controller", timeout=30000)
        p.context.set_offline(True)
        try:
            p.wait_for_timeout(1500)
            btn = p.locator("header button", has_text="Compile")
            s.check("offline, the engine here: Compile isn't greyed out", btn.get_attribute("aria-disabled") != "true",
                    str(btn.get_attribute("aria-disabled")))
            said: list[str] = []
            p.once("dialog", lambda d: (said.append(d.message), d.dismiss()))
            btn.click()
            for _ in range(240):  # (the compile's message comes as an alert; up to two minutes)
                if said:
                    break
                p.wait_for_timeout(500)
            s.check("  a package from a bundle never downloaded: the compile ends (no hang), saying so plainly",
                    bool(said) and "needs more of TeX Live than this browser has downloaded" in said[0], str(said))
        finally:
            p.context.set_offline(False)

        p.wait_for_timeout(1500)
        _, _, made = compile_once(p)
        s.check("online again: it compiles with the package", made)
        p.wait_for_function("() => document.querySelector('.offline-ready')?.textContent === 'Ready offline'", timeout=30000)
        s.check("  and it's Ready offline again", True)
        s.done()


if __name__ == "__main__":
    main()
