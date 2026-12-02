#!/usr/bin/env python3
"""The arXiv / journal download's dialog (web/src/submitdialog.ts) and the keyboard shortcuts list
(web/src/shortcuts.ts), in headless Chromium (issue 21); and a project's first-time setup closing only with Start.

What goes in the .zip is checked by `npm run check-submission`; this is the dialog around it: it lists
what goes in and what's left out, and changes the list as its boxes are ticked; the .zip it downloads
holds those files (an image's content fetched for it), without comments or as one .tex as asked. The
shortcuts list opens with ? (not while typing) and from Settings.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_dialogs.py
"""

from __future__ import annotations

import io
import os
import zipfile

import webcheck
from webcheck import MOD

MAIN = ("\\documentclass{article}\n\\usepackage{graphicx}\n% a note to my co-author\n\\begin{document}\n"
        "\\input{intro}\nSee the figure. % really?\n\\includegraphics{fig}\n\\end{document}\n")
FILES = {"main.tex": MAIN, "intro.tex": "Introduction.\n", "old.tex": "An unused draft.\n", "notes.txt": "To do.\n"}
SHOTS = os.environ.get("SHOTS")  # a folder for screenshots of the divider's button, if set
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def main() -> None:
    with webcheck.Session() as s:
        page = s.project(FILES)
        page.evaluate("""async (bytes) => { const r = __texloom.r
          const h = await r.putBlob(new Uint8Array(bytes)); r.bin.set('fig.png', { h, size: bytes.length }) }""", list(PNG))

        # the arXiv / journal download, under Download
        page.locator("header button:visible", has_text="Download").first.click()
        page.locator(".ctxmenu [role=menuitem]", has_text="arXiv or a journal").click()
        dlg = page.locator("dialog[open]")
        dlg.wait_for(timeout=5000)

        def listed() -> tuple[list[str], list[str]]:
            groups = dlg.locator("details")
            names = [[li.strip() for li in groups.nth(i).locator("li").all_text_contents()] for i in range(groups.count())]
            return sorted(names[0]) if names else [], sorted(names[1]) if len(names) > 1 else []

        going, left = listed()
        s.check("the dialog lists the files the document uses", going == ["fig.png", "intro.tex", "main.tex"], str(going))
        s.check("and the ones left out", left == ["notes.txt", "old.tex"], str(left))
        s.check("saying how many", "3 files go in" in dlg.inner_text() and "2 files are left out" in dlg.inner_text(), dlg.inner_text())

        def download() -> dict[str, bytes]:
            with page.expect_download() as dl:
                dlg.locator("button", has_text="Download .zip").click()
            with zipfile.ZipFile(io.BytesIO(open(dl.value.path(), "rb").read())) as z:
                return {n: z.read(n) for n in z.namelist()}

        got = download()
        main_tex = got.get("main.tex", b"").decode()
        s.check("the .zip holds those files", sorted(got) == ["fig.png", "intro.tex", "main.tex"], str(sorted(got)))
        s.check("the image with its content", got.get("fig.png") == PNG, f"{len(got.get('fig.png', b''))} bytes")
        s.check("without comments by default (a comment after code keeps its %)",
                "co-author" not in main_tex and "really" not in main_tex and "See the figure. %" in main_tex, main_tex)
        s.check("the dialog closes", page.locator("dialog[open]").count() == 0)

        page.locator("header button:visible", has_text="Download").first.click()
        page.locator(".ctxmenu [role=menuitem]", has_text="arXiv or a journal").click()
        dlg.wait_for(timeout=5000)
        dlg.locator("label.check", has_text="Remove comments").locator("input").uncheck()
        dlg.locator("label.check", has_text="One .tex file").locator("input").check()
        going, _ = listed()
        s.check("ticking One .tex file: the list says so", going == ["fig.png", "main.tex"], str(going))
        got = download()
        main_tex = got.get("main.tex", b"").decode()
        s.check("and the .zip has one .tex, with intro.tex in it, comments kept",
                sorted(got) == ["fig.png", "main.tex"] and "Introduction." in main_tex and "\\input{intro}" not in main_tex and "co-author" in main_tex,
                f"{sorted(got)}\n{main_tex}")

        # the small button on the files/editor divider hides the file list, and stays to bring it back
        page.evaluate("() => __texloom.open('main.tex')")
        fold = page.locator("main > .split .foldbtn")
        editor_w = "() => document.querySelector('.editor-area').getBoundingClientRect().width"
        before = page.evaluate(editor_w)
        s.check("the divider has a button to hide the file list", fold.is_visible() and fold.get_attribute("title") == "Hide the file list")
        if SHOTS:
            page.screenshot(path=f"{SHOTS}/fold-open.png")
        fold.click()
        page.wait_for_timeout(300)
        s.check("it hides the list, and the editor takes the room",
                page.locator("main.no-left").count() == 1 and not page.locator("aside").is_visible() and page.evaluate(editor_w) > before + 100,
                f"{before} → {page.evaluate(editor_w)}")
        box = fold.bounding_box()
        s.check("the button stays, at the window's edge, to bring it back",
                fold.is_visible() and box is not None and box["x"] < 4 and fold.get_attribute("title") == "Show the file list", str(box))
        if SHOTS:
            page.screenshot(path=f"{SHOTS}/fold-hidden.png")
        fold.click()
        page.wait_for_timeout(300)
        s.check("which it does", page.locator("aside").is_visible() and abs(page.evaluate(editor_w) - before) < 2, f"{before} → {page.evaluate(editor_w)}")

        # the keyboard shortcuts list
        page.evaluate("() => __texloom.open('main.tex')")
        page.wait_for_timeout(300)
        page.evaluate("() => __texloom.view().focus()")
        page.keyboard.type("?")
        page.wait_for_timeout(300)
        s.check("? typed in the editor is typed, and opens nothing", page.locator("dialog.shortcuts").count() == 0
                and "?" in page.evaluate("() => __texloom.r.files.get('main.tex').toString()"))
        page.keyboard.press(f"{MOD}+z")

        # Tab in the editor indents (it moved to the next thing on the page); Esc, then Tab, leaves
        text = "() => __texloom.r.files.get('main.tex').toString()"
        in_editor = "() => !!document.activeElement?.closest('.cm-editor')"
        page.evaluate("() => __texloom.view().dispatch({ selection: { anchor: 0 } })")
        page.keyboard.press("Tab")
        page.wait_for_timeout(200)
        s.check("Tab in the editor types a tab, and the editor keeps the keyboard",
                page.evaluate(text).startswith("\t\\documentclass") and page.evaluate(in_editor), repr(page.evaluate(text)[:30]))
        page.keyboard.press("Shift+Tab")
        page.wait_for_timeout(200)
        s.check("Shift+Tab takes it away", page.evaluate(text) == MAIN, repr(page.evaluate(text)[:30]))
        page.evaluate("() => { const v = __texloom.view(); v.dispatch({ selection: { anchor: 0, head: v.state.doc.line(2).to } }) }")
        page.keyboard.press("Tab")
        page.wait_for_timeout(200)
        s.check("with lines selected, Tab indents each of them",
                page.evaluate(text).startswith("\t\\documentclass{article}\n\t\\usepackage"), repr(page.evaluate(text)[:40]))
        page.keyboard.press("Shift+Tab")
        page.wait_for_timeout(200)
        s.check("and Shift+Tab takes those away", page.evaluate(text) == MAIN, repr(page.evaluate(text)[:40]))
        page.evaluate("() => __texloom.view().dispatch({ selection: { anchor: 0 } })")
        page.keyboard.press("Escape")
        page.keyboard.press("Tab")
        page.wait_for_timeout(200)
        s.check("Esc, then Tab, moves on from the editor without typing", not page.evaluate(in_editor) and page.evaluate(text) == MAIN)

        page.locator(".pane.output").click(position={"x": 5, "y": 5})
        page.keyboard.press("?")
        short = page.locator("dialog.shortcuts[open]")
        try:
            short.wait_for(timeout=3000)
        except Exception:  # noqa: BLE001
            pass
        s.check("? elsewhere opens the keyboard shortcuts", short.count() == 1 and "Keyboard shortcuts" in short.inner_text())
        s.check("with the PDF's and the editor's", "once you’ve clicked the PDF" in short.inner_text() and "Suggest completions" in short.inner_text())
        short.locator("button", has_text="Done").click()
        page.wait_for_timeout(300)
        s.check("Done closes it", page.locator("dialog.shortcuts[open]").count() == 0)
        page.locator("button.gearbtn").click()
        page.locator("dialog[open] button", has_text="Keyboard shortcuts").click()
        try:
            short.wait_for(timeout=3000)
        except Exception:  # noqa: BLE001
            pass
        s.check("and Settings → Keyboard shortcuts opens it too", short.count() == 1)

        # a project's first-time setup: only Start closes it (Escape looked like skipping its choices, which it kept)
        from texloom.crypto import Keys
        fresh = s.page()
        fresh.goto(Keys.generate().link(s.urls["texloom"]))
        setup = fresh.locator("dialog[open].setup")
        setup.wait_for(timeout=30000)
        s.check("the first-time setup says where its choices can be changed later", "change all of these later, in Settings" in setup.inner_text())
        fresh.keyboard.press("Escape")
        fresh.wait_for_timeout(300)
        s.check("Escape doesn't close it", setup.count() == 1)
        setup.locator("input").first.fill("Ada")
        setup.locator("input").first.press("Enter")
        fresh.wait_for_timeout(500)
        s.check("Enter in the name starts the project, with the name kept", setup.count() == 0 and fresh.evaluate("() => localStorage.getItem('texloom.name')") == "Ada",
                str(fresh.evaluate("() => localStorage.getItem('texloom.name')")))
        s.done()


if __name__ == "__main__":
    main()
