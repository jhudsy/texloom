#!/usr/bin/env python3
"""Template links (Share → Template link; web/src/copyproject.ts, copyFromTemplate), in headless Chromium,
and the Share dialog they're in: each kind of link folded under who it's for, one open at a time.

A template link is the read-only link with c=1. Whoever opens it isn't shown the project: they're asked
for a name and get a new project of their own, with the template's files (text and binary) and settings,
and their own keys. The template isn't added to their project list and nothing of it stays in their
browser; the keys leave the address bar at once. Their copy and the template then go their own ways.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_template.py
"""

from __future__ import annotations

import webcheck
from webcheck import files_of

FILES = {"main.tex": "\\documentclass{article}\n\\begin{document}\nOur template.\n\\end{document}\n", "refs.bib": "@misc{a, title={A}}\n"}
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def main() -> None:
    with webcheck.Session() as s:
        owner = s.project(FILES, name="Owner")
        owner.evaluate("""async (bytes) => { const r = __texloom.r
          const h = await r.putBlob(new Uint8Array(bytes)); r.bin.set('logo.png', { h, size: bytes.length })
          r.meta.set('name', 'Lab paper'); r.meta.set('engine', 'xelatex') }""", list(PNG))
        owner.wait_for_timeout(1500)  # (stored on the server)
        template_project = owner.evaluate("() => __texloom.r.keys.project")

        owner.locator("button", has_text="Share").first.click()
        kinds = owner.evaluate("""() => [...document.querySelectorAll('dialog[open] details.link-kind')].map((d) => [d.className.split(' ')[1], d.open])""")
        s.check("Share: each kind of link folded, in order (personal, read-only, template, owner)",
                kinds == [["personal-links", False], ["read-only-link", False], ["template-link", False], ["owner-link", False]], kinds)
        text = owner.locator("dialog[open]").inner_text()
        s.check("no notes about Email… or the keys after #", "opens your own email app" not in text and "never sent to the server" not in text, text)
        owner.locator("dialog[open] details.read-only-link summary").click()
        owner.locator("dialog[open] details.template-link summary").click()
        opened = owner.evaluate("""() => [...document.querySelectorAll('dialog[open] details.link-kind')].filter((d) => d.open).map((d) => d.className)""")
        s.check("one open at a time", opened == ["link-kind template-link"], opened)
        link = owner.locator("dialog[open] details.template-link input.full").input_value()
        s.check("Share offers a template link: the read-only link with c=1", link.endswith("&c=1") and "&w=" not in link and "&m=" not in link, link)
        owner.locator("dialog[open] details.personal-links summary").click()
        s.check("how to shut someone out is with the personal links",
                "move the project to new keys" in owner.locator("dialog[open] details.personal-links").inner_text())
        owner.keyboard.press("Escape")

        viewer = s.page()
        viewer.goto(s.urls["texloom"] + "/")  # (a browser that has used TeXLoom: its name is known)
        viewer.evaluate("() => localStorage.setItem('texloom.name', 'Viewer')")
        viewer.goto(link)
        dlg = viewer.locator("dialog[open]", has_text="Start from a template")
        try:
            dlg.locator("input").wait_for(timeout=30000)
        except Exception:  # noqa: BLE001
            pass
        s.check("opening it asks for a name for a project of one's own, the template's by default",
                dlg.count() == 1 and dlg.locator("input").input_value() == "Lab paper", dlg.inner_text() if dlg.count() else "no dialog")
        s.check("the link's keys are out of the address bar at once", "k=" not in viewer.url, viewer.url)
        s.check("and the template isn't opened as a project", viewer.evaluate("() => !window.__texloom?.r"))

        dlg.locator("input").fill("My paper")
        dlg.locator("button", has_text="Create project").click()
        # the new project opens: its first-time setup, as for any project
        viewer.wait_for_selector("dialog[open] button:has-text('Start')", timeout=60000)
        viewer.locator("dialog[open] label.radio", has_text="Don’t compile here").last.click()
        viewer.click("dialog[open] button:has-text('Start')")
        viewer.wait_for_function("() => window.__texloom?.r?.synced", timeout=60000)
        mine = viewer.evaluate("() => ({ project: __texloom.r.keys.project, writable: __texloom.r.keys.writable, name: __texloom.r.meta.get('name'), engine: __texloom.r.meta.get('engine') })")
        got = files_of(viewer)
        s.check("it opens a new project of one's own, editable, with the name given",
                mine["project"] != template_project and mine["writable"] and mine["name"] == "My paper", str(mine))
        s.check("with the template's files, text and binary, and its settings",
                {k: v for k, v in got.items() if not k.startswith("BIN")} == {**FILES, "logo.png": f"BIN:{len(PNG)}"} and mine["engine"] == "xelatex", str(got))
        listed = viewer.evaluate("() => JSON.parse(localStorage.getItem('texloom.recent') || '[]').map(x => x.project)")
        s.check("the copy is on the project list, the template isn't", mine["project"] in listed and template_project not in listed, str(listed))
        viewer.wait_for_timeout(1000)
        dbs = viewer.evaluate("async () => (await indexedDB.databases()).map(d => d.name)")
        s.check("and nothing of the template stays in this browser", not [d for d in dbs if template_project in d], str(dbs))

        webcheck.set_files(viewer, {"main.tex": "\\documentclass{article}\n\\begin{document}\nMine now.\n\\end{document}\n"})
        viewer.wait_for_timeout(1500)
        s.check("the copy's changes don't touch the template", files_of(owner)["main.tex"] == FILES["main.tex"])
        s.done()


if __name__ == "__main__":
    main()
