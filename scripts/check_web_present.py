#!/usr/bin/env python3
"""Presenting (web/src/present/), in headless Chromium, with real pdfLaTeX Beamer PDFs and their SyncTeX
(scripts/pdfview-fixture/talk*.tex: three frames, one with three overlay steps, \\note's in a frame and
after one; CI has no TeX, so they are kept built):

- a Beamer PDF has a Present button; the presenter view shows the current and next slide, where the talk
  is (frame and step), and each frame's notes from the source, found through SyncTeX: as the source is now (an edit
  shows without compiling), a \\note<2> on step 2 only, maths rendered;
- the talk's length: the time left beside the timer, amber near the end; a newer PDF compiled meanwhile is offered,
  and shown at the same frame and step;
- the audience window shows what the presenter view says; keys pressed in either move both; B blacks out
  the audience's screen; the overview goes to a frame; Esc ends it all, and the keys never reach the editor;
- a PDF made with `show notes on second screen`: the audience and the presenter see the slide half, and
  the presenter the notes half beside it; the Exit button ends presenting, as does Esc in the audience window;
- a PDF made with `show notes` (a notes page after each slide): the audience never sees the notes pages, and the
  presenter sees each slide's beside it; full screen skips them too;
- the PDF's transitions and movies (scripts/pdfview-fixture/media.tex: Beamer's \\trans... and multimedia's \\movie
  of clip.webm): going forward, the audience window and full screen animate each page on as the PDF says, and
  not going back; a movie that starts by itself plays in both windows (without its sound in the presenter
  view), pausing it in the presenter view pauses it for the audience, and one clicked in the audience window
  plays in both, as do its \\hyperlinkmovie links (play, pause, stop, a part of it); a page with a time on show (\\transduration) moves on by itself, the presenter seeing a countdown
  that a click holds;
- links, in either window: \\hyperlink to another slide, Beamer's back symbol, \\href opening the page; a number typed,
  then Enter, goes to that frame (in either window, and full screen), and Beamer's “go to page” symbol asks for one; the pointer (L) shows the audience a red dot where
  the presenter's mouse is on the slide;
- any PDF (scripts/pdfview-fixture/main.pdf, an article) has Full screen, and no Present button: its pages one at a
  time from the page on show, the arrows moving them, Esc or leaving full screen ending it;
- offline (the page reloaded with no network, through the service worker): the PDF kept from before is presented,
  notes and all, with the audience window, keys in it moving both.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_present.py
"""

from __future__ import annotations

import webcheck
from webcheck import ROOT

FIXTURE = ROOT / "scripts" / "pdfview-fixture"
BODY = (FIXTURE / "talkbody.tex").read_text()


def show(page, name: str, extra: bytes = b"") -> None:
    """`name`.pdf and its SyncTeX from the fixture, as a collaborator's compile of `name`.tex (`extra` after the PDF's end:
    other bytes, the same pages)."""
    page.evaluate("""async ([name, pdf, stx]) => {
      const r = __texloom.r
      const [p, x, l] = await Promise.all([r.putBlob(new Uint8Array(pdf), 'output'), r.putBlob(new Uint8Array(stx), 'output'),
        r.putBlob(new TextEncoder().encode('This is a log.'), 'output')])
      r.out.set('latest', { pdf: p, synctex: x, log: l, ok: true, by: 'Compiler', at: Date.now() / 1000, main: name + '.tex' })
    }""", [name, list((FIXTURE / f"{name}.pdf").read_bytes() + extra), list((FIXTURE / f"{name}.synctex.gz").read_bytes())])


# the red dot (L) on a page: shown, its centre in the page, and the mouse's pointer over the slide
dot = """() => { const l = document.querySelector('.present-laser'), r = l.getBoundingClientRect()
  const c = l.parentElement.querySelector(':scope > canvas:not(.present-before)')
  return { shown: !l.hidden, x: r.left + r.width / 2, y: r.top + r.height / 2, cursor: getComputedStyle(c).cursor } }"""


def shape(page, selector: str) -> float:
    """Width over height of a canvas as shown."""
    return page.evaluate("s => { const c = document.querySelector(s); return parseFloat(c.style.width) / parseFloat(c.style.height) }", selector)


def start(s: webcheck.Session, page, name: str):
    show(page, name)
    page.locator("button.tab", has_text="PDF").click()
    button = page.locator(".pane.output button.present-btn")
    button.wait_for(timeout=30000)
    s.check(f"{name}: a Beamer PDF has a Present button", button.is_visible())
    button.click()
    view = page.locator(".present")
    view.wait_for(timeout=10000)
    page.wait_for_function("() => document.querySelector('.present')?.dataset.page === '1'", timeout=10000)
    return view


def main() -> None:
    with webcheck.Session() as s:
        s.urls["texloom"] = s.urls["texloom"].replace("127.0.0.1", "localhost")  # (where the service worker runs: the offline part)
        files = {"talk.tex": (FIXTURE / "talk.tex").read_text(), "talkbody.tex": BODY}
        page = s.project(files)
        view = start(s, page, "talk")
        notes, where, label = view.locator(".present-notes"), view.locator(".present-where"), view.locator(".present-side .present-label").first
        page.wait_for_timeout(300)
        s.check("the presenter view: the title frame's note, from the source", notes.inner_text().strip() == "Welcome everyone, and say who you are.", notes.inner_text())
        s.check("  where the talk is", where.inner_text() == "Frame 1 of 3", where.inner_text())
        edit = "([a, b]) => { const y = __texloom.r.files.get('talkbody.tex'); const at = y.toString().indexOf(a); y.delete(at, a.length); y.insert(at, b) }"
        page.evaluate(edit, ["Welcome everyone", "Hello all"])
        page.wait_for_function("() => document.querySelector('.present-notes').innerText.includes('Hello all')", timeout=3000)
        s.check("  a note edited: shown at once, without compiling", True)
        page.evaluate(edit, ["Hello all", "Welcome everyone"])
        length = view.locator("input.present-length")
        length.fill("1")
        left = view.locator(".present-left")
        s.check("  the talk's length (a minute): the time left beside the timer, amber in the last minute",
                left.is_visible() and left.inner_text().endswith("left") and "warn" in (left.get_attribute("class") or ""), f"{left.inner_text()} {left.get_attribute('class')}")
        length.fill("")
        s.check("  no length, no time left", left.is_hidden())
        view.locator(".present-current").click()  # (the keys go to the slides again)
        page.keyboard.press("Home")
        s.check("  the slide drawn, a slide's shape", abs(shape(page, ".present-current canvas") - 363 / 272) < 0.02, str(shape(page, ".present-current canvas")))
        s.check("  with no second screen, no audience window yet, and it says how to open one", "Audience window" in view.locator(".present-status").inner_text(),
                view.locator(".present-status").inner_text())

        with page.context.expect_page() as opened:
            view.locator("button", has_text="Audience window").click()
        audience = opened.value
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '1'", timeout=15000)
        s.check("the audience window shows the first slide", abs(shape(audience, "#app canvas") - 363 / 272) < 0.02, str(shape(audience, "#app canvas")))
        s.check("  and the presenter view knows it's there", "on" in (view.locator("button", has_text="Audience window").get_attribute("class") or ""))

        page.keyboard.press("ArrowRight")
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '2'", timeout=5000)
        s.check("→ in the presenter view: the next slide, in both", page.evaluate("() => document.querySelector('.present').dataset.page") == "2")
        s.check("  where: the frame and its step", where.inner_text() == "Frame 2 of 3 · step 1 of 3", where.inner_text())
        s.check("  the next is the frame's next step", label.inner_text().lower() == "next: the frame’s next step", label.inner_text())
        items = notes.locator("li").all_inner_texts()
        s.check("  its notes: the \\note[item]s as a list (not the one for step 2)", items == ["Pause after each point.", "Ask about the second one."], str(items))
        page.keyboard.press("ArrowRight")
        page.wait_for_function("() => document.querySelectorAll('.present-notes li').length === 3", timeout=5000)
        s.check("  step 2: the \\note<2> too", notes.locator("li").nth(2).inner_text().startswith("On step two only"), notes.locator("li").nth(2).inner_text())
        page.wait_for_function("() => !!document.querySelector('.present-notes li .katex')", timeout=10000)
        s.check("  its maths rendered", "$" not in notes.locator("li").nth(2).inner_text(), notes.locator("li").nth(2).inner_text())

        show(page, "talk", b"\n% compiled again\n")  # (a compile meanwhile: the same pages, a new PDF)
        newer = view.locator(".present-newer")
        newer.wait_for(timeout=5000)
        s.check("a newer PDF: offered", newer.is_visible())
        newer.locator("button").click()
        page.wait_for_timeout(500)
        s.check("  shown at the same frame and step", newer.is_hidden() and where.inner_text() == "Frame 2 of 3 · step 2 of 3", where.inner_text())
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '3'", timeout=5000)
        audience.keyboard.press("PageDown")  # a clicker, with the audience window in front
        page.wait_for_function("() => document.querySelector('.present').dataset.page === '4'", timeout=5000)
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '4'", timeout=5000)
        s.check("Page Down in the audience window moves both", True)
        page.keyboard.press("b")
        audience.wait_for_function("() => document.querySelector('#app').dataset.blank === 'black'", timeout=5000)
        s.check("B: the audience's screen goes black, and the presenter is told", view.locator(".present-blanked").is_visible())
        page.keyboard.press("b")
        audience.wait_for_function("() => document.querySelector('#app').dataset.blank === ''", timeout=5000)
        s.check("  B again: the slide is back", view.locator(".present-blanked").is_hidden())
        page.keyboard.press("End")
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '5'", timeout=5000)
        s.check("End: the last slide, and a \\note after its frame is its note", notes.inner_text().strip() == "Stop the timer, then take questions.", notes.inner_text())
        s.check("  nothing next", label.inner_text().lower() == "end of the slides", label.inner_text())

        page.keyboard.press("o")
        thumbs = view.locator(".present-thumb")
        s.check("O: the overview, a frame each", thumbs.count() == 3, str(thumbs.count()))
        thumbs.nth(1).click()
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '2'", timeout=5000)
        s.check("  choosing a frame goes to its first step", view.locator(".present-overview").is_hidden())

        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
        s.check("Esc ends it: the presenter view goes, and the audience window closes", view.count() == 0 and audience.is_closed(),
                f"view {view.count()}, audience closed {audience.is_closed()}")
        text = page.evaluate("() => __texloom.r.files.get('talk.tex').toString()")
        s.check("the keys never reached the editor", text == files["talk.tex"], repr(text))

        # notes beside the slides (show notes on second screen)
        split = s.project({"talk-split.tex": (FIXTURE / "talk-split.tex").read_text(), "talkbody.tex": BODY})
        view2 = start(s, split, "talk-split")
        split.wait_for_timeout(300)
        s.check("notes beside the slides: the presenter sees the slide half", abs(shape(split, ".present-current canvas") - 363 / 272) < 0.02, str(shape(split, ".present-current canvas")))
        s.check("  and the notes half, beside it", view2.locator(".present-notes-area canvas").count() == 1
                and abs(shape(split, ".present-notes-area canvas") - 363 / 272) < 0.02)
        exit_ = view2.locator("button.present-exit")
        s.check("  an Exit button, plain to see", exit_.is_visible() and "Exit" in exit_.inner_text(), exit_.inner_text())
        exit_.click()
        split.wait_for_timeout(300)
        s.check("  which ends presenting", view2.count() == 0, f"{view2.count()} views")

        # Esc in the audience window (out of full screen) ends it too
        view2 = start(s, split, "talk-split")
        with split.context.expect_page() as opened:
            view2.locator("button", has_text="Audience window").click()
        audience = opened.value
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '1'", timeout=15000)
        audience.keyboard.down("Escape")  # (not press: the window closes on the key, before its key-up could go)
        split.wait_for_timeout(500)
        s.check("Esc in the audience window ends presenting too", view2.count() == 0 and audience.is_closed(), f"view {view2.count()}, closed {audience.is_closed()}")

        # notes on pages of their own (show notes): 1 2n 3 4n 5 6n 7 8n 9 10n, notes pages labelled with their own number
        pages = s.project({"talk-pages.tex": (FIXTURE / "talk-pages.tex").read_text(), "talkbody.tex": BODY})
        view3 = start(s, pages, "talk-pages")
        pages.wait_for_timeout(300)
        notes_canvas = view3.locator(".present-notes-area canvas")
        s.check("notes pages: the presenter sees the slide's notes page beside it", notes_canvas.is_visible() and view3.locator(".present-notes").is_hidden())
        with pages.context.expect_page() as opened:
            view3.locator("button", has_text="Audience window").click()
        audience = opened.value
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '1'", timeout=15000)
        seen = []
        for _ in range(4):
            pages.keyboard.press("ArrowRight")
            pages.wait_for_timeout(300)
            seen.append(audience.evaluate("() => document.querySelector('#app').dataset.page"))
        s.check("  the audience never sees them: slide after slide", seen == ["3", "5", "7", "9"], str(seen))
        s.check("  frames and steps as without them", view3.locator(".present-where").inner_text() == "Frame 3 of 3", view3.locator(".present-where").inner_text())
        pages.keyboard.press("Escape")
        pages.wait_for_timeout(300)
        pages.locator(".pane.output button.present-full").click()
        pages.wait_for_function("() => document.querySelector('.present-show')?.dataset.page === '1'", timeout=10000)
        pages.keyboard.press("ArrowRight")
        pages.wait_for_function("() => document.querySelector('.present-show')?.dataset.page !== '1'", timeout=5000)
        got = pages.evaluate("() => document.querySelector('.present-show').dataset.page")
        s.check("  full screen skips them too", got == "3", got)
        if pages.evaluate("() => !!document.fullscreenElement"):
            pages.evaluate("() => document.exitFullscreen()")
        else:
            pages.keyboard.press("Escape")

        # transitions and movies
        film = s.project({"media.tex": (FIXTURE / "media.tex").read_text()})
        film.evaluate("""async (bytes) => { const r = __texloom.r
          const h = await r.putBlob(new Uint8Array(bytes)); r.bin.set('clip.webm', { h, size: bytes.length }) }""", list((FIXTURE / "clip.webm").read_bytes()))
        view4 = start(s, film, "media")
        with film.context.expect_page() as opened:
            view4.locator("button", has_text="Audience window").click()
        audience = opened.value
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '1'", timeout=15000)
        moving = """() => document.getAnimations().map((a) => Object.keys(a.effect.getKeyframes()[0])
          .filter((k) => ['transform', 'clipPath', 'opacity'].includes(k)).join()).join(' ')"""
        film.keyboard.press("ArrowRight")
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '2'", timeout=5000)
        got = audience.evaluate(moving)
        s.check("transitions: \\transpush, the old page pushed out and the new one in", got == "transform transform", got)
        audience.wait_for_function("() => !document.querySelector('.present-before')", timeout=3000)
        film.keyboard.press("ArrowRight")
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '3'", timeout=5000)
        got = audience.evaluate(moving)
        s.check("  \\transboxout: a box growing from the middle", got == "clipPath", got)
        played = "() => { const v = document.querySelector('video.present-movie'); return !!v && v.classList.contains('on') && v.currentTime > 0.2 && !v.paused }"
        audience.wait_for_function(played, timeout=10000)
        film.wait_for_function(played, timeout=10000)
        s.check("movies: one that starts by itself plays for the audience and in the presenter view",
                film.evaluate("() => document.querySelector('.present-current video').muted"), "the presenter's has its sound")
        film.locator(".present-current video").click()
        audience.wait_for_function("() => document.querySelector('video.present-movie').paused", timeout=5000)
        s.check("  paused in the presenter view: paused for the audience", True)
        film.keyboard.press("ArrowLeft")
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '2'", timeout=5000)
        got = audience.evaluate(moving)
        s.check("  going back: no transition, and the movie gone", got == "" and audience.locator("video").count() == 0, f"{got!r}, {audience.locator('video').count()} videos")
        film.keyboard.press("ArrowRight")
        film.keyboard.press("ArrowRight")
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '4' && !!document.querySelector('video.present-movie')", timeout=5000)
        audience.wait_for_timeout(500)
        s.check("  one that waits to be clicked: its poster shows", not audience.evaluate("() => document.querySelector('video.present-movie').classList.contains('on')"))
        audience.locator("video.present-movie").click()
        audience.wait_for_function(played, timeout=10000)
        film.wait_for_function(played, timeout=10000)
        s.check("  clicked in the audience window: it plays there and in the presenter view", True)
        # \hyperlinkmovie: links that play, pause and stop it, in either window
        links, alinks = film.locator(".present-current .present-movie-link"), audience.locator(".present-movie-link")
        s.check("\\hyperlinkmovie: its four links, clickable in both windows", links.count() == 4 and alinks.count() == 4, f"{links.count()}, {alinks.count()}")
        links.nth(1).click()  # Pause, in the presenter view
        audience.wait_for_function("() => document.querySelector('video.present-movie').paused", timeout=5000)
        s.check("  [pause] in the presenter view: paused for the audience", True)
        alinks.nth(2).click()  # Stop, in the audience window
        stopped = "() => { const v = document.querySelector('video.present-movie'); return v.paused && !v.classList.contains('on') && v.currentTime < 0.1 }"
        film.wait_for_function(stopped, timeout=5000)
        audience.wait_for_function(stopped, timeout=5000)
        s.check("  [stop] in the audience window: stopped in both, back to the start, the poster showing", True)
        links.nth(3).click()  # a second from 1 s
        audience.wait_for_function(played, timeout=5000)
        part = "() => { const v = document.querySelector('video.present-movie'); return v.paused && v.currentTime > 1.8 && v.currentTime < 2.5 }"
        film.wait_for_function(part, timeout=5000)
        audience.wait_for_function(part, timeout=5000)
        s.check("  [start=1s,duration=1s]: a second of it from 1 s, in both", True)
        alinks.nth(0).click()  # Play, in the audience window
        film.wait_for_function(played, timeout=5000)
        audience.wait_for_function(played, timeout=5000)
        s.check("  and plain \\hyperlinkmovie in the audience window: playing in both", True)
        film.keyboard.press("ArrowRight")
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '5'", timeout=5000)
        got = audience.evaluate(moving)
        s.check("  \\transdissolve: the old page fading out", got == "opacity", got)
        countdown = film.locator(".present-auto")
        s.check("\\transduration{2}: the presenter sees a countdown", countdown.is_visible() and countdown.inner_text().startswith("Next slide in"), countdown.inner_text())
        countdown.click()
        film.wait_for_timeout(2800)
        s.check("  a click holds it: the slide stays", film.evaluate("() => document.querySelector('.present').dataset.page") == "5"
                and countdown.inner_text().startswith("Held"), countdown.inner_text())
        countdown.click()
        audience.wait_for_function("() => document.querySelector('#app').dataset.page === '6'", timeout=5000)
        s.check("  another goes on counting, and it moves on by itself, the countdown gone", countdown.is_hidden())
        got = audience.evaluate(moving)
        s.check("  \\transblindshorizontal: blinds closing", got == "clipPath", got)

        # links: \hyperlink to another slide, \href, back; in either window
        on = lambda p, n: p.wait_for_function(f"() => document.querySelector(document.querySelector('.present') ? '.present' : '#app').dataset.page === '{n}'", timeout=5000)
        film.keyboard.press("ArrowRight")
        on(audience, 7)
        audience.locator('.present-jump[data-to="2"]').wait_for(timeout=5000)
        here = film.locator(".present-current .present-jump")
        s.check("links: \\hyperlink, \\href and \\Acrobatmenu{GoBack} clickable in both windows (and Beamer's navigation symbols)",
                here.locator('xpath=self::*[@data-to="2"]').count() == 1 and here.locator('xpath=self::*[@data-to="https://example.org/"]').count() == 1
                and here.locator('xpath=self::*[@data-to="GoBack"]').count() == 2 and audience.locator(".present-jump").count() == here.count(), str(here.count()))
        audience.locator('.present-jump[data-to="2"]').click()
        on(film, 2)
        on(audience, 2)
        s.check("  \\hyperlink clicked in the audience window: to its slide, in both", True)
        film.locator('.present-current .present-jump[data-to="GoBack"]').first.click()  # (Beamer's own back symbol)
        on(audience, 7)
        s.check("  back: to the slide the link was on", film.evaluate("() => document.querySelector('.present').dataset.page") == "7")
        film.context.route("https://example.org/**", lambda r: r.fulfill(status=200, content_type="text/html", body="<title>An example</title>"))
        with film.context.expect_page() as opened_web:
            film.locator('.present-current .present-jump[data-to="https://example.org/"]').click()
        web = opened_web.value
        web.wait_for_load_state()
        s.check("  \\href: the web page opens, and the slide stays", web.url == "https://example.org/" and film.evaluate("() => document.querySelector('.present').dataset.page") == "7", web.url)
        web.close()

        # a number, then Enter: that frame
        film.keyboard.press("2")
        goto = film.locator(".present-current .present-goto")
        s.check("a number typed: shown to the presenter, nothing moved", goto.is_visible() and goto.inner_text() == "Frame 2: Enter to go there"
                and film.evaluate("() => document.querySelector('.present').dataset.page") == "7", goto.inner_text())
        film.keyboard.press("Enter")
        on(audience, 2)
        s.check("  then Enter: to that frame, in both", goto.is_hidden())
        audience.keyboard.press("7")
        audience.keyboard.press("Enter")
        on(film, 7)
        s.check("  typed in the audience window too", True)
        # a French (AZERTY) keyboard's 2 key, without Shift: é, still the digit 2 here; Esc lets go of it
        film.evaluate("() => dispatchEvent(new KeyboardEvent('keydown', { key: 'é', code: 'Digit2', bubbles: true, cancelable: true }))")
        film.wait_for_timeout(200)
        s.check("  the digit row's keys are digits on any keyboard (é on a French one is 2)", goto.is_visible() and goto.inner_text() == "Frame 2: Enter to go there", goto.inner_text())
        film.keyboard.press("Escape")
        film.wait_for_timeout(200)
        s.check("  and Esc forgets the number, nothing moved", goto.is_hidden() and film.evaluate("() => document.querySelector('.present').dataset.page") == "7")
        audience.locator('.present-jump[data-to="GoToPage"]').click()  # (Beamer's “go to page” symbol)
        goto.wait_for(timeout=5000)
        s.check("  Beamer's “go to page” symbol asks the presenter for a number", goto.inner_text() == "Go to frame: type its number, then Enter", goto.inner_text())
        audience.keyboard.press("6")
        audience.keyboard.press("Enter")
        on(film, 6)
        s.check("    and goes to the one typed", goto.is_hidden())

        # the pointer: a red dot for the audience where the presenter's mouse is on the slide
        box = film.locator(".present-current > canvas").bounding_box()
        film.mouse.move(box["x"] + box["width"] * 0.25, box["y"] + box["height"] * 0.5)
        film.keyboard.press("l")  # (the mouse not moved after: the dot there at once)
        audience.wait_for_function("() => !document.querySelector('.present-laser').hidden", timeout=5000)
        got = audience.evaluate("""() => { const l = document.querySelector('.present-laser'), c = document.querySelector('#app > canvas:not(.present-before)')
          return [(parseFloat(l.style.left) - c.offsetLeft) / c.offsetWidth, (parseFloat(l.style.top) - c.offsetTop) / c.offsetHeight] }""")
        s.check("the pointer (L): the audience sees a red dot where the mouse is on the slide",
                film.locator("button", has_text="Pointer").evaluate("b => b.classList.contains('on')") and abs(got[0] - 0.25) < 0.02 and abs(got[1] - 0.5) < 0.02, str(got))
        mine = film.evaluate(dot)
        s.check("  the presenter sees it too, drawn in place of the mouse's pointer",
                mine["shown"] and abs(mine["x"] - (box["x"] + box["width"] * 0.25)) < 2 and abs(mine["y"] - (box["y"] + box["height"] * 0.5)) < 2
                and mine["cursor"] == "none", str(mine))
        film.mouse.move(2, 2)
        audience.wait_for_function("() => document.querySelector('.present-laser').hidden", timeout=5000)
        s.check("  off the slide: gone", True)
        abox = audience.locator("#app > canvas:not(.present-before)").bounding_box()
        audience.mouse.move(abox["x"] + abox["width"] * 0.75, abox["y"] + abox["height"] * 0.25)
        theirs = audience.evaluate(dot)
        s.check("  the audience window's own mouse a red dot too (a talk given from that window)",
                theirs["shown"] and abs(theirs["x"] - (abox["x"] + abox["width"] * 0.75)) < 2 and abs(theirs["y"] - (abox["y"] + abox["height"] * 0.25)) < 2
                and theirs["cursor"] == "none", str(theirs))
        film.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
        audience.wait_for_function("() => !document.querySelector('.present-laser').hidden", timeout=5000)
        film.keyboard.press("l")
        audience.wait_for_function("() => document.querySelector('.present-laser').hidden", timeout=5000)
        s.check("  L again: gone, the mouse its own again", True)
        # L pressed in the audience window, the presenter view hidden behind it (as on one screen: no animation frames there)
        film.mouse.move(2, 2)
        film.evaluate("() => { window.rafWas = window.requestAnimationFrame; window.requestAnimationFrame = () => 0 }")
        audience.keyboard.press("l")
        audience.wait_for_function("() => !document.querySelector('.present-laser').hidden", timeout=5000)
        theirs = audience.evaluate(dot)
        s.check("  L in the audience window, the presenter view hidden: the dot at once where that window's mouse is",
                abs(theirs["x"] - (abox["x"] + abox["width"] * 0.75)) < 2 and abs(theirs["y"] - (abox["y"] + abox["height"] * 0.25)) < 2, str(theirs))
        audience.reload()
        audience.wait_for_function("() => document.querySelector('.present-audience > canvas')?.width > 0", timeout=10000)
        audience.mouse.move(abox["x"] + abox["width"] * 0.5, abox["y"] + abox["height"] * 0.5)
        audience.wait_for_function("() => !document.querySelector('.present-laser').hidden", timeout=5000)
        s.check("  an audience window opened again is told it's on", True)
        audience.keyboard.press("l")
        audience.wait_for_function("() => document.querySelector('.present-laser').hidden", timeout=5000)
        film.evaluate("() => { window.requestAnimationFrame = window.rafWas }")
        s.check("  and L there turns it off", True)
        film.keyboard.press("Escape")
        film.wait_for_timeout(300)

        film.locator(".pane.output button.present-full").click()
        film.wait_for_function("() => document.querySelector('.present-show')?.dataset.page === '1'", timeout=10000)
        film.keyboard.press("ArrowRight")
        film.wait_for_function("() => document.querySelector('.present-show').dataset.page === '2'", timeout=5000)
        got = film.evaluate(moving)
        s.check("full screen: transitions too", got == "transform transform", got)
        film.keyboard.press("ArrowRight")
        film.wait_for_function("() => document.querySelector('.present-show').dataset.page === '3'", timeout=5000)
        film.wait_for_function(played, timeout=10000)
        s.check("  and movies", True)
        # page 5 moves on after 2 s; blanked meanwhile it waits, and counts on once shown again
        film.keyboard.press("ArrowRight")
        film.keyboard.press("ArrowRight")
        film.wait_for_function("() => document.querySelector('.present-show').dataset.page === '5'", timeout=5000)
        film.keyboard.press("b")
        film.wait_for_timeout(3000)
        blanked = film.evaluate("() => document.querySelector('.present-show').dataset.page")
        film.keyboard.press("b")
        film.wait_for_function("() => document.querySelector('.present-show').dataset.page === '6'", timeout=5000)
        s.check("  a page that moves on by itself waits while the screen is blank, then goes on", blanked == "5", str(blanked))
        film.keyboard.press("2")
        film.keyboard.press("Enter")
        film.wait_for_function("() => document.querySelector('.present-show').dataset.page === '2'", timeout=5000)
        film.keyboard.press("l")
        fbox = film.locator(".present-show > canvas:not(.present-before)").bounding_box()
        film.mouse.move(fbox["x"] + fbox["width"] * 0.5, fbox["y"] + fbox["height"] * 0.5)
        film.wait_for_timeout(3500)  # (the mouse hidden when still: not the dot)
        mine = film.evaluate(dot)
        s.check("  a number, then Enter: to that page; L: the mouse a red dot, kept when still", film.locator(".present-show .present-goto").is_hidden()
                and mine["shown"] and abs(mine["x"] - (fbox["x"] + fbox["width"] * 0.5)) < 2 and abs(mine["y"] - (fbox["y"] + fbox["height"] * 0.5)) < 2, str(mine))
        if film.evaluate("() => !!document.fullscreenElement"):
            film.evaluate("() => document.exitFullscreen()")
        else:
            film.keyboard.press("Escape")
        film.wait_for_timeout(300)
        s.check("  which go when it ends", film.locator("video").count() == 0, f"{film.locator('video').count()} videos")

        # an ordinary PDF: Full screen
        paper = s.project({"main.tex": (FIXTURE / "main.tex").read_text()})
        show(paper, "main")
        paper.locator("button.tab", has_text="PDF").click()
        full = paper.locator(".pane.output button.present-full")
        full.wait_for(timeout=30000)
        s.check("an article's PDF: Full screen, and no Present button", full.is_visible() and paper.locator(".pane.output button.present-btn").is_hidden())
        paper.wait_for_function("() => document.querySelectorAll('.pane.output .page').length === 3", timeout=30000)
        paper.locator(".pane.output .pdf").focus()
        paper.keyboard.press("End")  # (the view at the last page: full screen starts there)
        paper.wait_for_timeout(500)
        full.click()
        shown = paper.locator(".present-show")
        paper.wait_for_function("() => document.querySelector('.present-show')?.dataset.page", timeout=10000)
        s.check("  it starts at the page on show", shown.get_attribute("data-page") == "3", str(shown.get_attribute("data-page")))
        s.check("  a whole letter-size page", abs(shape(paper, ".present-show canvas") - 612 / 792) < 0.02, str(shape(paper, ".present-show canvas")))
        paper.keyboard.press("ArrowLeft")
        paper.wait_for_function("() => document.querySelector('.present-show')?.dataset.page === '2'", timeout=5000)
        s.check("  ← goes back a page", True)
        if paper.evaluate("() => !!document.fullscreenElement"):
            paper.evaluate("() => document.exitFullscreen()")
            paper.wait_for_timeout(500)
            s.check("  leaving full screen (as Esc does) ends it", shown.count() == 0, f"{shown.count()} shown")
        else:
            paper.keyboard.press("Escape")
            paper.wait_for_timeout(300)
            s.check("  Esc ends it (no full screen here)", shown.count() == 0, f"{shown.count()} shown")
        full.click()
        paper.wait_for_function("() => document.querySelector('.present-show')?.dataset.page", timeout=10000)
        paper.mouse.move(10, 10)
        paper.locator(".present-show-exit").click()
        paper.wait_for_timeout(300)
        s.check("  and so does its ✕", shown.count() == 0, f"{shown.count()} shown")
        text = paper.evaluate("() => __texloom.r.files.get('main.tex').toString()")
        s.check("  the keys never reached the editor", text == (FIXTURE / "main.tex").read_text(), repr(text[:80]))

        # offline: reload the first project's page with no network
        page.wait_for_function("() => !!navigator.serviceWorker.controller", timeout=30000)
        page.wait_for_timeout(1000)
        page.context.set_offline(True)
        try:
            page.reload()
            page.wait_for_function("() => window.__texloom?.r", timeout=30000)
            # the PDF kept from before (nothing compiled or sent again)
            page.locator("button.tab", has_text="PDF").click()
            button = page.locator(".pane.output button.present-btn")
            button.wait_for(timeout=30000)
            s.check("offline: the PDF kept from before has its Present button", button.is_visible())
            button.click()
            view = page.locator(".present")
            page.wait_for_function("() => document.querySelector('.present')?.dataset.page === '1'", timeout=10000)
            page.wait_for_timeout(300)
            s.check("  presenting works, notes and all", view.locator(".present-notes").inner_text().strip() == "Welcome everyone, and say who you are.",
                    view.locator(".present-notes").inner_text())
            with page.context.expect_page() as opened:
                view.locator("button", has_text="Audience window").click()
            audience = opened.value
            audience.wait_for_function("() => document.querySelector('#app')?.dataset.page === '1'", timeout=15000)
            s.check("  the audience window opens and shows the first slide", True)
            audience.keyboard.press("PageDown")
            page.wait_for_function("() => document.querySelector('.present')?.dataset.page === '2'", timeout=5000)
            audience.wait_for_function("() => document.querySelector('#app').dataset.page === '2'", timeout=5000)
            s.check("  keys in it move both", True)
            page.keyboard.press("Escape")
            for _ in range(50):  # (polled: it may close before a wait for its "close" event begins)
                if audience.is_closed():
                    break
                page.wait_for_timeout(100)
            s.check("  Esc ends it, closing the audience window", audience.is_closed())
        finally:
            page.context.set_offline(False)
        s.done()


if __name__ == "__main__":
    main()
