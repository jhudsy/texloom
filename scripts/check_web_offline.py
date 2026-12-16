#!/usr/bin/env python3
"""Getting ready to work offline (web/src/offline.ts), in headless Chromium, two browsers on one project:

- files a collaborator adds while the project is open here, and the PDF they publish while the PDF tab
  isn't showing, are fetched in the background; the top bar then says "Ready offline";
- offline, after a reload: that PDF is still shown, and the file is there;
- compiling in this browser with the TeX engine never downloaded: "Not ready offline", saying why, and
  marked as a warning when offline too;
- the browser is asked to keep the site's data (navigator.storage.persist) when a project opens.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_offline.py
"""

from __future__ import annotations

from pathlib import Path

import webcheck

ROOT = Path(__file__).resolve().parent.parent
PDF = (ROOT / "scripts" / "pdfview-fixture" / "main.pdf").read_bytes()
IMAGE = bytes(range(256)) * 40  # (any bytes: a "figure" nobody here has opened)

# what the page asked of navigator.storage.persist, counted (before the app's own scripts run)
COUNT_PERSIST = """{ const s = navigator.storage
  if (s?.persist) { const was = s.persist.bind(s); window.__persistAsked = 0
    s.persist = () => { window.__persistAsked++; return was() } } }"""


def join(s: webcheck.Session, link: str, compile_choice: str, name: str):
    """A collaborator opening `link` in a new browser, compiling as `compile_choice` (the setup dialog's label)."""
    p = s.page()
    p.add_init_script(COUNT_PERSIST)
    p.goto(link)
    p.wait_for_selector("dialog[open] button:has-text('Start')", timeout=30000)
    p.fill("dialog[open] input[placeholder='Shown to collaborators']", name)
    p.locator("dialog[open] label.radio", has_text=compile_choice).last.click()
    p.click("dialog[open] button:has-text('Start')")
    p.wait_for_function("() => window.__texloom?.r?.synced", timeout=60000)
    return p


def badge(p) -> dict:
    return p.evaluate("""() => { const b = document.querySelector('.offline-ready')
      return b ? { shown: !b.hidden, text: b.textContent, title: b.title, cls: b.className } : null }""")


def main() -> None:
    with webcheck.Session() as s:
        s.urls["texloom"] = s.urls["texloom"].replace("127.0.0.1", "localhost")  # (where the service worker runs)
        owner = s.project({"main.tex": "\\documentclass{article}\\begin{document}Hi\\end{document}\n"})
        viewer = join(s, owner.link, "Don’t compile here", "Viewer")
        s.check("the browser is asked to keep the site's data", viewer.evaluate("() => window.__persistAsked") >= 1,
                str(viewer.evaluate("() => window.__persistAsked")))

        # the owner adds a figure and publishes a PDF, while the viewer's PDF tab isn't showing
        owner.evaluate("""async ([img, pdf]) => { const r = __texloom.r
          const h = await r.putBlob(new Uint8Array(img))
          r.bin.set('figure.bin', { h, size: img.length })
          const [p, l] = await Promise.all([r.putBlob(new Uint8Array(pdf), 'output'), r.putBlob(new TextEncoder().encode('log'), 'output')])
          r.out.set('latest', { pdf: p, log: l, ok: true, by: 'Owner', at: Date.now() / 1000, main: 'main.tex' }) }""", [list(IMAGE), list(PDF)])
        viewer.wait_for_function("() => __texloom.r.bin.has('figure.bin') && __texloom.r.out.get('latest')", timeout=20000)
        viewer.wait_for_function("async () => (await __texloom.r.notHere()).length === 0", timeout=30000, polling=500)
        s.check("the figure and the PDF are fetched in the background", True)
        viewer.wait_for_function("() => document.querySelector('.offline-ready')?.classList.contains('ready')", timeout=10000)
        b = badge(viewer)
        s.check("  the top bar says Ready offline", b["shown"] and b["text"] == "Ready offline", str(b))
        s.check("  its tooltip says what that means", "every file and the latest PDF" in b["title"], b["title"])

        viewer.wait_for_function("() => !!navigator.serviceWorker.controller", timeout=30000)
        viewer.wait_for_timeout(1000)
        viewer.context.set_offline(True)
        try:
            viewer.reload()
            viewer.wait_for_function("() => window.__texloom?.r", timeout=30000)
            viewer.locator("button.tab", has_text="PDF").click()
            viewer.wait_for_function("() => document.querySelectorAll('.pane.output canvas').length > 0", timeout=20000)
            s.check("offline, after a reload: the PDF is shown", True)
            n = viewer.evaluate("async () => (await __texloom.r.getBlob(__texloom.r.bin.get('figure.bin').h)).length")
            s.check("  and the figure is here", n == len(IMAGE), str(n))
            viewer.wait_for_function("() => document.querySelector('.offline-ready')?.textContent === 'Ready offline'", timeout=10000)
            s.check("  still Ready offline", "warn" not in badge(viewer)["cls"], str(badge(viewer)))
        finally:
            viewer.context.set_offline(False)

        # compiling here, the engine never downloaded (none in this check): not ready, and why
        compiler = join(s, owner.link, "In this browser", "Compiler")
        compiler.wait_for_function("() => document.querySelector('.offline-ready')?.textContent === 'Not ready offline'", timeout=20000)
        b = badge(compiler)
        s.check("compiling here, no engine yet: Not ready offline", True)
        s.check("  the tooltip says the engine isn't downloaded, and that a click gets it ready",
                "TeX engine isn’t downloaded" in b["title"] and "Click to get it ready" in b["title"], b["title"])
        s.check("  not a warning while online", "warn" not in b["cls"], b["cls"])
        compiler.context.set_offline(True)
        try:
            compiler.wait_for_function("() => document.querySelector('.offline-ready')?.classList.contains('warn')", timeout=20000)
            s.check("  a warning once offline", "Connect to the internet" in badge(compiler)["title"], badge(compiler)["title"])
        finally:
            compiler.context.set_offline(False)
        s.done()


if __name__ == "__main__":
    main()
