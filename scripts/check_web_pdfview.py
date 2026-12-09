#!/usr/bin/env python3
"""The PDF view (web/src/pdfview.ts) and comments made from it, in headless Chromium (issue 21).

A real pdflatex PDF with its SyncTeX (scripts/pdfview-fixture: three pages, a link to the last one and a
web address; CI has no TeX, so they are kept built) is shown as a collaborator's compile:

- the zoom menu: a size below 50%, Fit page (a whole page in view), Fit width;
- the arrow keys turn pages, Home and End go to the first and last;
- a link inside the PDF moves within it without touching the page's address (whose #fragment holds the
  project's key), and Back returns; a web address opens in a new tab, never in place of the app;
- Copy in the right-click menu copies the selected text;
- text selected in the PDF and C: the comment box finds the words in the source (through SyncTeX), and
  the comment is made on them;
- a double-click on a word in a Beamer frame (scripts/pdfview-fixture/slides.tex) goes to that word in the
  source, not to the frame's \\end{frame}, which is all SyncTeX says for anything in a frame;
- a word of the title selected and commented on (scripts/pdfview-fixture/title.tex): the comment is on the
  preamble's \\title, not on the same word in the abstract (SyncTeX names \\maketitle's line, just above it),
  and it is shaded on the title.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_pdfview.py
"""

from __future__ import annotations

import webcheck
from webcheck import ROOT

FIXTURE = ROOT / "scripts" / "pdfview-fixture"
FILES = {"main.tex": (FIXTURE / "main.tex").read_text()}

# Selects `phrase` in the text layer of page `n` (0-based), as a drag would; returns the selection's middle.
SELECT = """([phrase, n]) => {
  const layer = document.querySelectorAll('.pane.output .page')[n]?.querySelector('.textLayer')
  if (!layer) return null
  const walk = document.createTreeWalker(layer, NodeFilter.SHOW_TEXT), nodes = []
  let all = ''
  while (walk.nextNode()) { nodes.push([walk.currentNode, all.length]); all += walk.currentNode.data }
  const re = new RegExp(phrase.split(' ').map((w) => w.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&')).join('\\\\s*'))
  const m = re.exec(all)
  if (!m) return null
  const at = (i, end) => { for (let k = nodes.length - 1; k >= 0; k--) if (end ? nodes[k][1] < i : nodes[k][1] <= i) return [nodes[k][0], i - nodes[k][1]] }
  const range = document.createRange()
  range.setStart(...at(m.index, false))
  range.setEnd(...at(m.index + m[0].length, true))
  const sel = getSelection()
  sel.removeAllRanges()
  sel.addRange(range)
  const r = range.getBoundingClientRect()
  return { x: r.left + r.width / 2, y: r.top + r.height / 2, text: sel.toString() }
}"""


# Where word `w` is (its middle) in the text layer of page `n` (0-based), in the page's coordinates.
WORD = """([w, n]) => {
  const layer = document.querySelectorAll('.pane.output .page')[n]?.querySelector('.textLayer')
  if (!layer) return null
  const walk = document.createTreeWalker(layer, NodeFilter.SHOW_TEXT)
  while (walk.nextNode()) {
    const node = walk.currentNode, m = new RegExp('(^|[^A-Za-z])' + w + '(?![A-Za-z])').exec(node.data)
    if (!m) continue
    const range = document.createRange(), i = m.index + m[1].length
    range.setStart(node, i); range.setEnd(node, i + w.length)
    const r = range.getBoundingClientRect()
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 }
  }
  return { text: layer.textContent }
}"""
# The editor's cursor: its line (1-based) and the text from there on that line.
CURSOR = "() => { const v = __texloom.view(), p = v.state.selection.main.head, l = v.state.doc.lineAt(p); return [l.number, v.state.sliceDoc(p, l.to)] }"


def show(page, name: str) -> None:
    """`name`.pdf and its SyncTeX from the fixture, as a collaborator's compile."""
    page.evaluate("""async ([name, pdf, stx]) => {
      const r = __texloom.r
      const [p, x, l] = await Promise.all([r.putBlob(new Uint8Array(pdf), 'output'), r.putBlob(new Uint8Array(stx), 'output'),
        r.putBlob(new TextEncoder().encode('This is a log.'), 'output')])
      r.out.set('latest', { pdf: p, synctex: x, log: l, ok: true, by: 'Compiler', at: Date.now() / 1000, main: name + '.tex' })
    }""", [name, list((FIXTURE / f"{name}.pdf").read_bytes()), list((FIXTURE / f"{name}.synctex.gz").read_bytes())])


def main() -> None:
    with webcheck.Session() as s:
        page = s.project(FILES, permissions=["clipboard-read", "clipboard-write"])
        show(page, "main")
        page.locator("button.tab", has_text="PDF").click()
        out = page.locator(".pane.output")
        view, pages, box = out.locator(".pdf"), out.locator(".page"), out.locator(".pagebox")
        page.wait_for_function("() => document.querySelectorAll('.pane.output .page').length === 3"
                               " && document.querySelector('.pane.output .textLayer')?.textContent.includes('quick')", timeout=30000)
        s.check("the PDF's three pages are shown, from the first", pages.count() == 3 and box.input_value() == "1", f"{pages.count()} pages, at {box.input_value()}")

        def at() -> str:
            page.wait_for_timeout(400)
            return box.input_value()

        def width() -> float:
            return pages.first.bounding_box()["width"]

        # turning pages from the keyboard, once the PDF has the focus
        view.focus()
        page.keyboard.press("ArrowRight")
        s.check("→ turns to the next page", at() == "2", at())
        page.keyboard.press("End")
        s.check("End goes to the last page", at() == "3", at())
        page.keyboard.press("Home")
        s.check("Home goes to the first", at() == "1", at())
        page.keyboard.press("ArrowLeft")
        s.check("← on the first page stays there", at() == "1", at())

        # the zoom menu
        pct, menu = out.locator("button.pct"), page.locator("[role=menu] [role=menuitem]")
        full = width()

        def choose(label: str) -> None:
            pct.click()
            menu.filter(has_text=label).first.click()
            page.wait_for_timeout(800)

        choose("25%")
        s.check("25% (below 50%): the pages a quarter as wide", abs(width() / full - 0.25) < 0.03 and pct.inner_text().startswith("25%"),
                f"{width() / full:.2f} of the width, the button says {pct.inner_text()!r}")
        s.check("with every page in view, the page box says the first (the one at the top)", at() == "1", at())
        choose("Fit page")
        b, v = pages.first.bounding_box(), view.bounding_box()
        s.check("Fit page from there: the whole of the first page in view", at() == "1" and v["y"] <= b["y"] and b["y"] + b["height"] <= v["y"] + v["height"]
                and "fit-page" in (pct.get_attribute("class") or ""), f"at {at()}, page {b} in the view {v}")
        view.focus()
        before = at()
        page.keyboard.press("ArrowDown")
        now = at()
        s.check("and there ↓ turns the page too", now == "2", f"from {before!r} to {now!r}, focus on {page.evaluate('() => document.activeElement.className')}")
        choose("Fit width")
        s.check("Fit width: back to the pane's width", abs(width() / full - 1) < 0.02, f"{width() / full:.2f}")
        view.focus()
        page.keyboard.press("Home")
        at()

        # links
        address = page.url
        inside = pages.first.locator(".annotationLayer a:not([target])")
        web = pages.first.locator(".annotationLayer a[target]")
        s.check("the PDF's links are there: one inside it, one to a web address", inside.count() == 1 and web.count() == 1,
                f"{inside.count()} inside, {web.count()} web")
        inside.click()
        s.check("a link inside the PDF goes to its page", at() == "3", at())
        s.check("without touching the page's address", page.url == address, page.url)
        back = out.locator("button.pdfback")
        s.check("and Back is offered", back.is_visible())
        back.click()
        s.check("Back returns to where it was, and goes", at() == "1" and back.is_hidden(), f"at {at()}, back shown={back.is_visible()}")

        page.context.route("https://example.org/**", lambda r: r.fulfill(body="<p>elsewhere</p>", content_type="text/html"))
        s.check("a web address opens in a new tab, with nothing of the app's",
                web.get_attribute("href") == "https://example.org/texloom" and web.get_attribute("target") == "_blank"
                and "noopener" in (web.get_attribute("rel") or ""), f"{web.get_attribute('href')} {web.get_attribute('target')} {web.get_attribute('rel')}")
        with page.context.expect_page() as tab:
            web.click()
        tab.value.wait_for_load_state()
        s.check("following it: the new tab has it, the app stays", tab.value.url == "https://example.org/texloom" and page.url == address, f"{tab.value.url} / {page.url}")
        tab.value.close()

        # Copy
        sel = page.evaluate(SELECT, ["lazy dog", 0])
        page.mouse.click(sel["x"], sel["y"], button="right")
        menu.filter(has_text="Copy").first.click()
        page.wait_for_timeout(300)
        copied = page.evaluate("() => navigator.clipboard.readText()")
        s.check("Copy in the right-click menu copies the selected text", copied.strip() == "lazy dog", repr(copied))

        # a comment on text selected in the PDF
        sel = page.evaluate(SELECT, ["quick brown fox jumps", 0])
        view.focus()
        page.keyboard.press("c")
        card = page.locator(".pdf-comment")
        quote = card.locator("blockquote")
        try:
            page.wait_for_function("() => { const q = document.querySelector('.pdf-comment blockquote'); return q && !q.textContent.includes('…') }", timeout=10000)
        except Exception:  # noqa: BLE001
            pass
        s.check("C on selected text opens a comment box, which finds the words in the source", quote.inner_text() == "quick brown fox jumps",
                quote.inner_text() if quote.count() else "no box")
        s.check("the text stays marked meanwhile", page.locator(".pdf-pending").count() >= 1)
        page.keyboard.type("Too many animals?")
        page.keyboard.press(f"{webcheck.MOD}+Enter")
        page.wait_for_timeout(800)
        items = page.evaluate("() => [...__texloom.r.review.values()].map(m => [m.get('file'), m.get('text')])")
        s.check("saving makes the comment, on main.tex", items == [["main.tex", "Too many animals?"]], str(items))
        s.check("the box and its marks go", card.count() == 0 and page.locator(".pdf-pending").count() == 0)
        page.locator("button.tab", has_text="Review").click()
        rq = page.locator(".review-list .rcard .rquote")
        rq.first.wait_for(timeout=5000)
        s.check("and the Review tab shows it on those words", rq.first.inner_text().strip() == "quick brown fox jumps", rq.first.inner_text())

        # Beamer: SyncTeX gives a frame's \end{frame} line for everything in it; a double-click finds the word
        slides = s.project({"slides.tex": (FIXTURE / "slides.tex").read_text()})
        show(slides, "slides")
        slides.locator("button.tab", has_text="PDF").click()
        slides.wait_for_function("() => document.querySelector('.pane.output .textLayer')?.textContent.includes('second')", timeout=30000)
        lines = (FIXTURE / "slides.tex").read_text().split("\n")
        for word, n, line, rest in [("second", 0, "\\item The \\alert{second}", "second} point"),
                                    ("Closing", 0, "Closing words", "Closing words: the point."),
                                    ("first", 0, "{A first frame}", "first frame}"),
                                    ("Plain", 1, "Plain text", "Plain text here.")]:
            slides.locator(".pane.output .page").nth(n).scroll_into_view_if_needed()
            slides.wait_for_function("n => document.querySelectorAll('.pane.output .page')[n]?.querySelector('.textLayer')?.textContent", arg=n, timeout=10000)
            at = slides.evaluate(WORD, [word, n])
            if not s.check(f"a double-click on {word!r} on slide {n + 1}", at is not None and "x" in at, f"not in the text layer: {at}"):
                continue
            slides.mouse.dblclick(at["x"], at["y"])
            slides.wait_for_timeout(600)
            got = slides.evaluate(CURSOR)
            want = next(i + 1 for i, text in enumerate(lines) if line in text)
            s.check(f"  goes to that word in the source, line {want}", got == [want, rest], f"at line {got[0]}: {got[1]!r}")

        # a word of the title: SyncTeX names \maketitle's line for the title, and the abstract just below has the word too
        title = s.project({"title.tex": (FIXTURE / "title.tex").read_text()})
        show(title, "title")
        title.locator("button.tab", has_text="PDF").click()
        title.wait_for_function("() => document.querySelector('.pane.output .textLayer')?.textContent.includes('Discovery')", timeout=30000)
        sel = title.evaluate(SELECT, ["Discovery", 0])  # (the title's: the abstract's is "discovery")
        title.locator(".pane.output .pdf").focus()
        title.keyboard.press("c")
        try:
            title.wait_for_function("() => { const q = document.querySelector('.pdf-comment blockquote'); return q && !q.textContent.includes('…') }", timeout=10000)
        except Exception:  # noqa: BLE001
            pass
        q = title.locator(".pdf-comment blockquote")
        s.check("a word selected in the title: the comment is on the title's, not the abstract's", q.count() == 1 and q.inner_text() == "Discovery",
                q.inner_text() if q.count() else "no box")
        title.keyboard.type("A better word?")
        title.keyboard.press(f"{webcheck.MOD}+Enter")
        mark = title.locator(".pane.output .pdf-note")
        try:
            mark.first.wait_for(timeout=10000)
        except Exception:  # noqa: BLE001
            pass
        box, word = mark.first.bounding_box() if mark.count() else None, title.evaluate(WORD, ["Discovery", 0])  # (where it is now: a line above the PDF says the comment was added)
        s.check("  and it's shaded on the title", box is not None and abs(box["y"] + box["height"] / 2 - word["y"]) < 6 and abs(box["x"] + box["width"] / 2 - word["x"]) < 6,
                f"{box} for the word at {word['x']:.0f},{word['y']:.0f}")
        s.done()


if __name__ == "__main__":
    main()
