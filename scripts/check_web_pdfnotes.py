#!/usr/bin/env python3
"""Comments shaded in the PDF (web/src/pdfnotes.ts), in headless Chromium.

A project's open comments are shaded over their words in the PDF; clicking the shading opens the
comment beside it, to read, reply to (@ offers the collaborators) and resolve without leaving the PDF. One button in the PDF's
toolbar hides or shows them and says how many there are. The download button then offers the PDF
with the comments in it as the PDF's own (highlights with a note), for any PDF reader. A comment on one
of the project's macros is shaded over the words it prints.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_pdfnotes.py
"""

from __future__ import annotations

import re
import zlib

import webcheck
from check_web_pdf import compile_as
from webcheck import MOD, select

TEXT = "Hello brave new world"
FILES = {"main.tex": f"\\documentclass{{article}}\n\\usepackage{{url}}\n\\begin{{document}}\n{TEXT}.\n\\end{{document}}\n"}
# the same text, its first three words from a macro of the project's (pdfanchor.ts reads it as it prints)
MACRO_FILES = {"main.tex": "\\documentclass{article}\n\\newcommand{\\hbn}{Hello brave new}\n\\begin{document}\n\\hbn world.\n\\end{document}\n"}


def pdf_objects(data: bytes) -> bytes:
    """The PDF's objects as text, those in compressed streams included (pdf-lib keeps most in object streams)."""
    out = [data]
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
        try:
            out.append(zlib.decompress(m.group(1)))
        except zlib.error:
            pass
    return b"\n".join(out)


def main() -> None:
    with webcheck.Session() as s:
        page = s.project(FILES)
        notes = page.locator(".pane.output .pdf-note:not(.pin)")
        pins = page.locator(".pane.output .pdf-note.pin")
        button = page.locator(".pane.output .pdfnotes-btn")
        compile_as(page, TEXT)
        page.wait_for_selector(".pane.output canvas", timeout=20000)
        s.check("with no comments there's no comments button", button.is_hidden())

        i = FILES["main.tex"].index("brave new world")  # (three words: this PDF has no SyncTeX to say where to look)
        select(page, "main.tex", i, i + len("brave new world"))
        page.keyboard.press(f"{MOD}+Alt+m")
        page.wait_for_selector(".rdraft textarea")
        page.keyboard.type("Too dramatic?")
        page.keyboard.press(f"{MOD}+Enter")
        page.locator("button.tab", has_text="PDF").click()
        try:
            notes.first.wait_for(timeout=10000)
        except Exception:  # noqa: BLE001
            pass
        s.check("a comment is shaded in the PDF", notes.count() == 1, f"{notes.count()} shaded")
        s.check("and the button says there is one, shown", button.inner_text().strip().endswith("1") and button.get_attribute("aria-pressed") == "true",
                f"{button.inner_text()!r} pressed={button.get_attribute('aria-pressed')}")
        # over its words: about as wide as "brave new world" in "Hello brave new world." (Helvetica, 18 pt)
        box, words = notes.first.bounding_box(), page.locator(".pane.output .page").first.bounding_box()
        share = box["width"] / words["width"] if box and words else 0
        s.check("over its words, not the whole line", 0.4 < share < 0.75, f"{share:.2f} of the page's width")

        # a comment on the preamble whose words aren't in the PDF: a marker in the first page's top-left margin, not on its first line
        i = FILES["main.tex"].index("\\usepackage{url}")
        select(page, "main.tex", i, i + len("\\usepackage{url}"))
        page.keyboard.press(f"{MOD}+Alt+m")
        page.wait_for_selector(".rdraft textarea")
        page.keyboard.type("Do we need this?")
        page.keyboard.press(f"{MOD}+Enter")
        page.locator("button.tab", has_text="PDF").click()
        page.wait_for_timeout(1000)
        pin, first = pins.first.bounding_box() if pins.count() else None, page.locator(".pane.output .page").first.bounding_box()
        s.check("a comment on the preamble is a marker in the first page's top-left margin, not shading its text",
                notes.count() == 1 and pins.count() == 1 and pin is not None and pin["x"] - first["x"] < 0.1 * first["width"] and pin["y"] - first["y"] < 0.1 * first["height"],
                f"{notes.count()} shaded, {pins.count()} markers at {pin} on {first}")
        s.check("the button counts both", button.inner_text().strip().endswith("2"), button.inner_text())
        box = notes.first.bounding_box()

        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        card = page.locator(".pdf-note-card")
        try:
            card.wait_for(timeout=5000)
        except Exception:  # noqa: BLE001
            pass
        s.check("clicking it opens the comment beside it", card.is_visible() and "Too dramatic?" in card.inner_text(), card.inner_text() if card.count() else "no card")
        # @ in its reply box offers the collaborators, as in the Review tab: here someone seen in the project
        # before who hasn't commented (the start page's "Shared with")
        page.evaluate("""() => { const l = JSON.parse(localStorage.getItem('texloom.recent'))
            l.find((x) => x.project === __texloom.r.keys.project).people = ['Bruno Yun']
            localStorage.setItem('texloom.recent', JSON.stringify(l)) }""")
        card.locator("textarea").click()
        page.keyboard.type("@Br")
        try:
            page.wait_for_selector(".mention-menu", timeout=3000)
        except Exception:  # noqa: BLE001
            pass
        offered = page.eval_on_selector_all(".mention-choice", "cs => cs.map(c => c.textContent)")
        s.check("@ in a reply on the PDF offers the collaborators, those seen in the project before too", offered == ["@Bruno Yun"], offered)
        card.locator("textarea").fill("Fair, I'll tone it down.")
        card.locator("textarea").press("Enter")
        page.wait_for_timeout(500)
        replies = page.evaluate("() => [...__texloom.r.review.values()].map(m => m.get('replies').toArray().map(x => x.text))")
        s.check("a reply written there is the comment's reply", sorted(replies) == [[], ["Fair, I'll tone it down."]], str(replies))
        s.check("and the card shows it", "Fair, I'll tone it down." in card.inner_text())

        # the PDF with its comments, for any PDF reader
        page.keyboard.press("Escape")
        page.locator(".pane.output button[aria-label='Download the PDF']").click()
        item = page.locator(".contextmenu button, [role=menu] [role=menuitem]", has_text="comment")
        with page.expect_download() as dl:
            item.first.click()
        data = open(dl.value.path(), "rb").read()
        objs = pdf_objects(data)
        hexed = "Too dramatic?".encode("utf-16-be").hex().upper().encode()
        s.check("downloading with the comments: a PDF", data.startswith(b"%PDF-"), str(data[:8]))
        s.check("with a highlight on the page, the comment and its reply as its note",
                b"/Highlight" in objs and hexed in objs.upper(), f"highlight={b'/Highlight' in objs} text={hexed in objs.upper()}")
        s.check("and the preamble's comment as a sticky note", re.search(rb"/Subtype\s*/Text\b", objs) is not None)
        s.check("named so as not to replace the plain one", "(comments)" in dl.value.suggested_filename, dl.value.suggested_filename)

        button.click()
        s.check("the button hides them, markers too", notes.count() == 0 and pins.count() == 0 and button.get_attribute("aria-pressed") == "false")
        button.click()
        notes.first.wait_for(timeout=5000)
        b = notes.first.bounding_box()
        page.mouse.click(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)
        card.locator("button", has_text="Resolve").click()
        page.wait_for_timeout(800)
        s.check("resolving it there resolves the comment, and its shading goes", notes.count() == 0
                and page.evaluate("() => [...__texloom.r.review.values()].filter(m => m.get('resolved')).length") == 1)

        # a comment on one of the project's macros: shaded over the words it prints
        macro = s.project(MACRO_FILES)
        compile_as(macro, TEXT)
        macro.wait_for_selector(".pane.output canvas", timeout=20000)
        i = MACRO_FILES["main.tex"].index("\\hbn world")
        select(macro, "main.tex", i, i + len("\\hbn"))
        macro.keyboard.press(f"{MOD}+Alt+m")
        macro.wait_for_selector(".rdraft textarea")
        macro.keyboard.type("Which three?")
        macro.keyboard.press(f"{MOD}+Enter")
        macro.locator("button.tab", has_text="PDF").click()
        shaded = macro.locator(".pane.output .pdf-note:not(.pin)")
        try:
            shaded.first.wait_for(timeout=10000)
        except Exception:  # noqa: BLE001
            pass
        box, words = (shaded.first.bounding_box() if shaded.count() else None), macro.locator(".pane.output .page").first.bounding_box()
        share = box["width"] / words["width"] if box and words else 0
        s.check("a comment on a macro (\\hbn, for “Hello brave new”) is shaded over what it prints", shaded.count() == 1 and share > 0.5,
                f"{shaded.count()} shaded, {share:.2f} of the page's width")
        s.done()


if __name__ == "__main__":
    main()
