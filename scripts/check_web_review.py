#!/usr/bin/env python3
"""The web app's Review tab, in headless Chromium.

- Order: comments in a paper split across files are listed as the document reads (\\input,
  \\include and \\subfile from the main file), then files the document doesn't read, by name.
- Drafts: a comment is written in the list where it will be, among the comments on the text around
  it, and keeps its text and the cursor while the list is redrawn; a second can be started while
  another is half-written, and each is saved with its own text on its own selection.
- Others meanwhile: what's being typed in (a comment or a reply) stays still on screen as cards come
  and go above it; a comment resolved by someone else while you reply to it stays, with your reply,
  which reopens it when sent (or is discarded); resolving it yourself drops the reply. One deleted by
  someone else while you reply stays too, and sending the reply puts the whole thread back; a comment
  whose text is deleted while it's written says so, and is saved where that text was.
- Several at once (issues #34, #35): Resolve all resolves every open comment, and Undo reopens
  them all; ⌘/Ctrl-click and ⇧-click select cards; Select in text picks up the comments on the
  editor's selection; the bar's actions resolve and accept as one change, undone in one step.
- Last changed: a comment changes when the start page says the project last changed, as an edit does.
- Mentions (issue #3): typing @ in a reply offers the project's collaborators (and those in the
  project now, not the names edits were made under), and Enter puts the
  name in without sending the reply; a comment naming you gets an @ count on the Review tab, which
  shows just those.
- Mentions on the start page (issue 60): a collaborator's comment naming you, made while you weren't
  in the project, puts @1 on its row (the start page looks in projects the server says changed,
  without showing you as there); it opens the project on your mentions, and opening it clears it.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_review.py
"""

from __future__ import annotations

import webcheck
from webcheck import MOD, select

PAPER = {
    "main.tex": "\\documentclass{article}\n\\begin{document}\nMAINSTART text.\n\\input{zintro}\nMAINMIDDLE text.\n\\input{appendix}\nMAINEND text.\n\\end{document}\n",
    "zintro.tex": "INTROONE here.\nINTROTWO there.\n",
    "appendix.tex": "APPENDIXONE text.\n",
    "notes.tex": "UNUSED file.\n",
}


def comment_on(page, file: str, word: str) -> None:
    i = PAPER[file].index(word)
    select(page, file, i, i + len(word))
    page.keyboard.press(f"{MOD}+Alt+m")


def order(s: webcheck.Session) -> None:
    page = s.project(PAPER)
    jumbled = [("notes.tex", "UNUSED"), ("appendix.tex", "APPENDIXONE"), ("main.tex", "MAINEND"), ("zintro.tex", "INTROTWO"),
               ("main.tex", "MAINSTART"), ("zintro.tex", "INTROONE"), ("main.tex", "MAINMIDDLE")]
    for f, word in jumbled:
        comment_on(page, f, word)
        page.wait_for_selector(".rdraft textarea")
        page.keyboard.type(word)
        page.keyboard.press(f"{MOD}+Enter")
        page.wait_for_timeout(300)
    page.wait_for_timeout(500)
    got = page.eval_on_selector_all(".review-list .rquote", "qs => qs.map(q => q.textContent.trim())")
    want = ["MAINSTART", "INTROONE", "INTROTWO", "MAINMIDDLE", "APPENDIXONE", "MAINEND", "UNUSED"]
    s.check("comments are listed in reading order", got == want, f"got {got}")
    page.close()


def drafts(s: webcheck.Session) -> None:
    page = s.project(PAPER)
    comment_on(page, "main.tex", "MAINSTART")
    page.wait_for_selector(".rdraft textarea")
    page.keyboard.type("first, half-written")
    comment_on(page, "main.tex", "MAINEND")  # a second one while the first is open
    page.wait_for_function("() => document.querySelectorAll('.rdraft textarea').length === 2", timeout=5000)
    areas = page.locator(".rdraft textarea")
    s.check("a second draft opens beside the first", areas.count() == 2)
    s.check("the first draft keeps its text", "first, half-written" in [areas.nth(i).input_value() for i in range(areas.count())])
    focused = page.evaluate("() => document.activeElement?.closest('.rdraft') ? document.activeElement.value : null")
    s.check("the new draft has the focus, empty", focused == "")
    page.keyboard.type("second")
    page.keyboard.press(f"{MOD}+Enter")
    page.wait_for_timeout(300)
    first = page.locator(".rdraft textarea").first
    first.focus()
    page.keyboard.press(f"{MOD}+Enter")
    page.wait_for_timeout(500)
    pairs = page.eval_on_selector_all(".review-list .rquote", "qs => qs.map(q => [q.textContent.trim(), q.nextElementSibling?.textContent.trim()])")
    s.check("both are saved, each on its own selection with its own text",
            pairs == [["MAINSTART", "first, half-written"], ["MAINEND", "second"]], f"got {pairs}")
    s.check("no drafts are left open", page.locator(".rdraft textarea").count() == 0)
    page.close()


RESOLVE = """([word, on]) => __texloom.elsewhere((doc) => { const review = doc.getMap('review')
  review.get([...review.keys()].find(k => review.get(k).get('quote') === word)).set('resolved', on) })"""  # a collaborator's change, arriving
DELETE = "(id) => __texloom.elsewhere((doc) => doc.getMap('review').delete(id))"  # the same


def in_place(s: webcheck.Session) -> None:
    page = s.project(PAPER)
    add_comments(page, [("main.tex", "MAINSTART"), ("zintro.tex", "INTROTWO"), ("main.tex", "MAINEND")])
    rows = "() => [...document.querySelectorAll('.review-list > *')].map(c => c.classList.contains('rdraft') ? 'DRAFT' : c.querySelector('.rquote')?.textContent.trim())"
    comment_on(page, "zintro.tex", "INTROONE")
    page.wait_for_selector(".rdraft textarea")
    s.check("a new comment is written where it will be, not at the top", page.evaluate(rows) == ["MAINSTART", "DRAFT", "INTROTWO", "MAINEND"], str(page.evaluate(rows)))
    page.keyboard.type("half wr")
    page.keyboard.press("ArrowLeft")
    # someone else resolves a comment meanwhile: the list is drawn again
    page.evaluate(RESOLVE, ["MAINEND", True])
    page.wait_for_timeout(400)
    s.check("the list is redrawn around it", page.evaluate(rows) == ["MAINSTART", "DRAFT", "INTROTWO"], str(page.evaluate(rows)))
    page.keyboard.type("itten")
    s.check("which keeps its text, the focus and the cursor",
            page.locator(".rdraft textarea").input_value() == "half wittenr", page.locator(".rdraft textarea").input_value())
    page.keyboard.press(f"{MOD}+Enter")
    page.wait_for_timeout(500)
    s.check("saved, it stays in that place", page.evaluate(rows) == ["MAINSTART", "INTROONE", "INTROTWO"], str(page.evaluate(rows)))
    page.close()


def after_edits(s: webcheck.Session) -> None:
    """Clicking a comment shows its text as it is now: the list isn't redrawn as the text changes."""
    page = s.project(PAPER)
    add_comments(page, [("main.tex", "MAINMIDDLE")])
    page.evaluate("() => __texloom.open('main.tex')")
    shown = """() => { const v = __texloom.view(), m = v.state.selection.main; return [m.from, m.to, v.state.sliceDoc(m.from, m.to)] }"""
    cut = """(word) => { const t = __texloom.r.files.get('main.tex'), i = t.toString().indexOf(word); t.delete(i, word.length) }"""
    page.evaluate(cut, "MAINSTART text.\n")  # text before it goes
    page.wait_for_timeout(300)
    page.locator(".review-list .rcard .rhead").first.click()
    page.wait_for_timeout(300)
    got = page.evaluate(shown)
    s.check("text deleted before a comment: clicking it selects its text where it is now", got[2] == "MAINMIDDLE", str(got))
    page.evaluate(cut, "MAINMIDDLE")  # its own text goes
    page.wait_for_timeout(300)
    page.locator(".review-list .rcard .rhead").first.click()
    page.wait_for_timeout(300)
    got, at = page.evaluate(shown), page.evaluate("() => __texloom.r.files.get('main.tex').toString().indexOf(' text.\\n\\\\input{appendix}')")
    s.check("its text deleted: clicking it puts the cursor where that text was, selecting nothing", got[0] == got[1] == at, f"{got}, text was at {at}")
    page.close()


SHOWN = "() => { const v = __texloom.view(), m = v.state.selection.main; return v.state.sliceDoc(m.from, m.to) }"
MAIN = "() => __texloom.r.files.get('main.tex').toString()"


def shows(page) -> str:
    """What clicking the (first) comment selects in the editor."""
    page.locator(".review-list .rcard .rhead").first.click()
    page.wait_for_timeout(300)
    return page.evaluate(SHOWN)


def collaborator(s: webcheck.Session, page):
    """The project open in a second page, with main.tex and the Review tab."""
    other = s.page()
    other.goto(page.link)
    other.wait_for_selector("dialog[open] button:has-text('Start')", timeout=30000)
    other.locator("dialog[open] label.radio", has_text="Don’t compile here").last.click()
    other.click("dialog[open] button:has-text('Start')")
    other.wait_for_function("() => window.__texloom?.r?.synced", timeout=60000)
    other.evaluate("() => __texloom.open('main.tex')")
    other.locator("button.tab", has_text="Review").click()
    return other


def undo_and_typing(s: webcheck.Session) -> None:
    """⌘Z is the shared text's undo: what it puts back takes its comments with it, for everyone; text typed
    inside a comment's text is part of it, at either end it isn't; a collaborator's change isn't undone."""
    page = s.project(PAPER)
    add_comments(page, [("main.tex", "MAINMIDDLE")])
    other = collaborator(s, page)
    i = PAPER["main.tex"].index("MAINMIDDLE")
    select(page, "main.tex", i, i + len("MAINMIDDLE"))
    page.keyboard.press("Backspace")
    page.wait_for_timeout(700)
    s.check("its text deleted, the comment selects nothing", shows(page) == "", repr(page.evaluate(SHOWN)))
    page.evaluate("() => __texloom.view().focus()")
    page.keyboard.press(f"{MOD}+z")
    page.wait_for_timeout(700)
    s.check("⌘Z puts the text back", page.evaluate(MAIN) == PAPER["main.tex"], page.evaluate(MAIN))
    s.check("and the comment is on it again", shows(page) == "MAINMIDDLE", repr(page.evaluate(SHOWN)))
    other.wait_for_timeout(500)
    s.check("for a collaborator too", shows(other) == "MAINMIDDLE", repr(other.evaluate(SHOWN)))

    # typing inside its text makes it part of it; typing at either end doesn't
    for at, typed in [(i + 4, "XX"), (i, "<"), (i + len("MAINXXMIDDLE"), ">")]:
        select(page, "main.tex", at + (1 if typed == ">" else 0), at + (1 if typed == ">" else 0))
        page.keyboard.type(typed)
        page.wait_for_timeout(200)
    s.check("text typed inside a comment's text is part of it, at either end it isn't",
            "<MAINXXMIDDLE>" in page.evaluate(MAIN) and shows(page) == "MAINXXMIDDLE", f"{page.evaluate(SHOWN)!r} in {page.evaluate(MAIN)[50:90]!r}")

    # a comment on text just typed: undoing the typing leaves it where the text was, redoing puts it back on it
    j = page.evaluate(MAIN).index("MAINEND")
    select(page, "main.tex", j, j)
    page.wait_for_timeout(700)  # (its own step to undo)
    page.keyboard.type("NEWWORDS ")
    page.wait_for_timeout(700)
    select(page, "main.tex", j, j + len("NEWWORDS"))
    page.keyboard.press(f"{MOD}+Alt+m")
    page.wait_for_selector(".rdraft textarea")
    page.keyboard.type("on new words")
    page.keyboard.press(f"{MOD}+Enter")
    page.wait_for_timeout(400)
    card = lambda p: p.locator(".review-list .rcard", has_text="on new words").locator(".rhead")
    page.evaluate("() => __texloom.view().focus()")
    page.keyboard.press(f"{MOD}+z")
    page.wait_for_timeout(700)
    card(page).click()
    page.wait_for_timeout(300)
    s.check("undoing the typing leaves its comment, where the text was", "NEWWORDS" not in page.evaluate(MAIN) and page.evaluate(SHOWN) == ""
            and page.locator(".review-list .rcard", has_text="on new words").count() == 1, page.evaluate(MAIN)[60:110])
    page.evaluate("() => __texloom.view().focus()")
    page.keyboard.press(f"{MOD}+Shift+KeyZ")  # (KeyZ: "Z", as from a keyboard; Playwright sends "z" with Shift on Linux, which CodeMirror reads as ⌃Z)
    page.wait_for_timeout(700)
    card(page).click()
    page.wait_for_timeout(300)
    s.check("redoing it puts the comment back on it", page.evaluate(SHOWN) == "NEWWORDS", repr(page.evaluate(SHOWN)))
    other.wait_for_timeout(500)
    card(other).click()
    other.wait_for_timeout(300)
    s.check("for a collaborator too", other.evaluate(SHOWN) == "NEWWORDS", repr(other.evaluate(SHOWN)))

    # ⌘Z undoes what was typed here, not what a collaborator typed meanwhile
    page.evaluate("() => __texloom.view().dispatch({ selection: { anchor: 0 } })")
    page.wait_for_timeout(700)
    page.keyboard.type("MINE")
    other.evaluate("() => __texloom.r.files.get('main.tex').insert(__texloom.r.files.get('main.tex').length, 'THEIRS')")
    page.wait_for_timeout(1000)
    page.keyboard.press(f"{MOD}+z")
    page.wait_for_timeout(700)
    s.check("⌘Z undoes what was typed here, not a collaborator's change", not page.evaluate(MAIN).startswith("MINE") and page.evaluate(MAIN).endswith("THEIRS"),
            repr(page.evaluate(MAIN)[:20] + "…" + page.evaluate(MAIN)[-20:]))

    # the Review tab's Undo, after accepting a suggestion that replaced a commented word: the comment is on it again
    a = page.evaluate(MAIN).index("MAINEND")
    select(page, "main.tex", a, a + len("MAINEND"))
    page.keyboard.press(f"{MOD}+Alt+m")
    page.wait_for_selector(".rdraft textarea")
    page.keyboard.type("on the end")
    page.keyboard.press(f"{MOD}+Enter")
    page.wait_for_timeout(400)
    page.evaluate("""() => { const r = __texloom.r, c = [...r.review.values()].find(m => m.get('text') === 'on the end'), m = new r.review.constructor()
      r.doc.transact(() => { for (const [k, v] of c) if (k !== 'replies' && k !== 's') m.set(k, v)
        m.set('kind', 'suggestion'); m.set('text', 'FINISH'); m.set('replies', new (c.get('replies').constructor)()); r.review.set('sugg', m) }) }""")
    page.wait_for_timeout(400)
    page.locator(".review-list .rcard.suggestion .rhead").click(modifiers=[MOD])
    page.once("dialog", lambda d: d.accept())
    page.locator(".rbulk button", has_text="Accept 1").click()
    page.wait_for_timeout(400)
    s.check("a suggestion accepted with the bar replaces the commented word", "FINISH text." in page.evaluate(MAIN) and "MAINEND" not in page.evaluate(MAIN), page.evaluate(MAIN)[-40:])
    page.get_by_role("button", name="Undo").click()
    page.wait_for_timeout(700)
    s.check("its Undo puts the word back", "MAINEND text." in page.evaluate(MAIN), page.evaluate(MAIN)[-40:])
    other.wait_for_timeout(500)
    other.locator(".review-list .rcard", has_text="on the end").locator(".rhead").click()
    other.wait_for_timeout(300)
    s.check("with the comment on it, for a collaborator too", other.evaluate(SHOWN) == "MAINEND", repr(other.evaluate(SHOWN)))
    other.close()
    page.close()



def typing_stays(s: webcheck.Session) -> None:
    """What's being typed in is never taken out of the page as others' changes redraw the list: it keeps the
    focus, the browser's undo and a word being composed (Chinese, Japanese…), in a reply or a comment."""
    page = s.project(PAPER)
    add_comments(page, [("main.tex", "MAINSTART"), ("main.tex", "MAINMIDDLE"), ("main.tex", "MAINEND")])
    events = """() => { window.__ime = []; for (const k of ['compositionstart', 'compositionend']) document.addEventListener(k, (e) => __ime.push(k), true) }"""
    page.evaluate(events)
    cdp = page.context.new_cdp_session(page)
    same = "() => document.activeElement?.__mark === 1"
    for what, start in [("a reply", lambda: page.locator(".rcard", has=page.locator(".rquote", has_text="MAINEND")).locator("textarea.rreply-in").click()),
                        ("a comment being written", lambda: (comment_on(page, "zintro.tex", "INTROONE"), page.wait_for_selector(".rdraft textarea")))]:
        start()
        page.evaluate("() => { document.activeElement.__mark = 1 }")
        page.keyboard.type("first words")
        page.evaluate(RESOLVE, ["MAINSTART", True])  # a collaborator's change: the list is drawn again
        page.wait_for_timeout(400)
        s.check(f"{what}: the same box, still typed in, as others' changes redraw the list", page.evaluate(same), page.evaluate("() => document.activeElement?.outerHTML.slice(0, 80)"))
        page.keyboard.press(f"{MOD}+z")
        s.check(f"{what}: the browser's undo in it still works", page.evaluate("() => document.activeElement.value") != "first words", page.evaluate("() => document.activeElement.value"))
        page.evaluate("() => { document.activeElement.value = '' }")
        cdp.send("Input.imeSetComposition", {"text": "に", "selectionStart": 1, "selectionEnd": 1})
        page.evaluate(RESOLVE, ["MAINSTART", False])
        page.wait_for_timeout(400)
        cdp.send("Input.imeSetComposition", {"text": "にほん", "selectionStart": 3, "selectionEnd": 3})
        cdp.send("Input.insertText", {"text": "日本"})
        page.wait_for_timeout(200)
        got = [page.evaluate("() => document.activeElement.value"), page.evaluate("() => __ime.splice(0)")]
        s.check(f"{what}: a word being composed isn't interrupted by a redraw", got == ["日本", ["compositionstart", "compositionend"]], str(got))
        page.keyboard.press("Escape")
        page.evaluate("() => { document.activeElement.value = ''; document.activeElement.blur() }")
    page.close()


def others_meanwhile(s: webcheck.Session) -> None:
    page = s.project(PAPER)
    page.set_viewport_size({"width": 1400, "height": 560})  # a list that scrolls
    add_comments(page, [("main.tex", w) for w in ("MAINSTART", "MAINMIDDLE", "MAINEND")] + [("zintro.tex", "INTROTWO"), ("appendix.tex", "APPENDIXONE"), ("notes.tex", "UNUSED")])
    page.evaluate(RESOLVE, ["MAINSTART", True])
    comment_on(page, "zintro.tex", "INTROONE")
    box = page.locator(".rdraft")
    box.wait_for()
    page.keyboard.type("mine")
    y = box.bounding_box()["y"]
    page.evaluate(RESOLVE, ["MAINSTART", False])  # a card comes back above the comment being written
    page.wait_for_timeout(400)
    above = page.evaluate("() => { const b = document.querySelector('.rdraft'); return !!b.previousElementSibling?.querySelector('.rquote') }")
    s.check("a card arriving above the comment being written leaves it where it is on screen",
            above and abs(box.bounding_box()["y"] - y) < 2, f"{y} → {box.bounding_box()['y']}")
    s.check("still being typed in", page.evaluate("() => document.activeElement?.closest('.rdraft') ? document.activeElement.value : null") == "mine")
    page.keyboard.press("Escape")  # (not empty: stays) — cancelled instead
    box.locator("button", has_text="Cancel").click()

    card = page.locator(".rcard", has=page.locator(".rquote", has_text="INTROTWO"))
    card.locator("textarea.rreply-in").click()
    page.keyboard.type("but wait")
    page.evaluate(RESOLVE, ["INTROTWO", True])
    page.wait_for_timeout(400)
    s.check("resolved by someone else while you reply: the card stays, saying so", card.count() == 1 and "Resolved while you were replying" in card.inner_text(), card.all_inner_texts())
    s.check("with your reply, still being typed in", card.locator("textarea.rreply-in").input_value() == "but wait"
            and page.evaluate("() => document.activeElement?.classList.contains('rreply-in')"))
    page.keyboard.press("Enter")
    page.wait_for_timeout(400)
    state = page.evaluate("""() => { const r = __texloom.r; const m = [...r.review.values()].find(m => m.get('quote') === 'INTROTWO')
      return [m.get('resolved'), m.get('replies').toArray().map(x => x.text)] }""")
    s.check("sending it reopens the comment, with the reply", state == [False, ["but wait"]], str(state))

    card = page.locator(".rcard", has=page.locator(".rquote", has_text="APPENDIXONE"))
    card.locator("textarea.rreply-in").click()
    page.keyboard.type("never mind")
    page.evaluate(RESOLVE, ["APPENDIXONE", True])
    page.wait_for_timeout(400)
    card.locator("button", has_text="Discard reply").click()
    page.wait_for_timeout(300)
    s.check("Discard reply lets it go, resolved", card.count() == 0 and page.evaluate(
        "() => [...__texloom.r.review.values()].find(m => m.get('quote') === 'APPENDIXONE').get('resolved')") is True)

    card = page.locator(".rcard", has=page.locator(".rquote", has_text="UNUSED"))
    card.locator("textarea.rreply-in").click()
    page.keyboard.type("half")
    card.locator("button", has_text="Resolve").click()
    page.wait_for_timeout(400)
    s.check("resolving it yourself, with a reply half-written: it goes", card.count() == 0)

    # resolved in this browser but not from its card (the PDF's notes do this): the reply goes too
    card = page.locator(".rcard", has=page.locator(".rquote", has_text="MAINMIDDLE"))
    card.locator("textarea.rreply-in").click()
    page.keyboard.type("half")
    page.evaluate("""() => { const r = __texloom.r; r.doc.transact(() => [...r.review.values()].find(m => m.get('quote') === 'MAINMIDDLE').set('resolved', true)) }""")
    page.wait_for_timeout(400)
    s.check("resolved elsewhere in this browser (the PDF's notes), with a reply half-written: it goes too", card.count() == 0)
    page.locator("label.check", has_text="Show resolved").locator("input").check()
    page.wait_for_timeout(300)
    s.check("and its reply with it", card.count() == 1 and card.locator("textarea.rreply-in").count() == 0 or card.locator("textarea.rreply-in").input_value() == "",
            card.all_inner_texts())
    page.close()


ITEM = """(word) => { const r = __texloom.r; const id = [...r.review.keys()].find(k => r.review.get(k).get('quote') === word)
  const m = id && r.review.get(id); return m ? { id, resolved: m.get('resolved'), text: m.get('text'), s: m.get('s') ?? null,
    replies: m.get('replies').toArray().map(x => x.text), at: m.get('at') } : null }"""


def deleted_meanwhile(s: webcheck.Session) -> None:
    page = s.project(PAPER)
    add_comments(page, [("main.tex", "MAINSTART"), ("zintro.tex", "INTROTWO"), ("appendix.tex", "APPENDIXONE")])
    card = page.locator(".rcard", has=page.locator(".rquote", has_text="INTROTWO"))
    card.locator("textarea.rreply-in").click()
    page.keyboard.type("an earlier reply")
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    before = page.evaluate(ITEM, "INTROTWO")
    card.locator("textarea.rreply-in").click()
    page.keyboard.type("hold on")
    page.evaluate(DELETE, before["id"])  # someone else deletes it
    page.wait_for_timeout(400)
    s.check("deleted by someone else while you reply: the card stays, saying so",
            card.count() == 1 and "Deleted while you were replying" in card.inner_text() and "gone" in (card.get_attribute("class") or ""), card.all_inner_texts())
    s.check("with your reply, still being typed in", card.locator("textarea.rreply-in").input_value() == "hold on"
            and page.evaluate("() => document.activeElement?.classList.contains('rreply-in')"))
    page.keyboard.press("Enter")
    page.wait_for_timeout(400)
    after = page.evaluate(ITEM, "INTROTWO")
    s.check("sending it puts the whole thread back, as it was, with the reply",
            after is not None and after["id"] == before["id"] and after["text"] == before["text"] and after["s"] == before["s"] and after["at"] == before["at"]
            and after["replies"] == ["an earlier reply", "hold on"] and after["resolved"] is False, str(after))
    s.check("in its place in the list", open_quotes(page) == ["MAINSTART", "INTROTWO", "APPENDIXONE"], str(open_quotes(page)))

    card = page.locator(".rcard", has=page.locator(".rquote", has_text="APPENDIXONE"))
    card.locator("textarea.rreply-in").click()
    page.keyboard.type("never mind")
    page.evaluate(DELETE, page.evaluate(ITEM, "APPENDIXONE")["id"])
    page.wait_for_timeout(400)
    card.locator("button", has_text="Discard reply").click()
    page.wait_for_timeout(300)
    s.check("Discard reply lets it go", card.count() == 0 and page.evaluate(ITEM, "APPENDIXONE") is None)

    card = page.locator(".rcard", has=page.locator(".rquote", has_text="MAINSTART"))
    card.locator("textarea.rreply-in").click()
    page.keyboard.type("half")
    page.once("dialog", lambda d: d.accept())
    card.locator("button[aria-label='Delete']").click()
    page.wait_for_timeout(400)
    s.check("deleting it yourself, with a reply half-written: it goes", card.count() == 0 and page.evaluate(ITEM, "MAINSTART") is None)

    # a suggestion its author takes back (by typing) while you reply: it says so, and isn't put back
    page.evaluate("""() => { const r = __texloom.r; const src = [...r.review.values()].find(m => !m.get('resolved')); const m = new r.review.constructor()
      r.doc.transact(() => { for (const [k, v] of src.entries()) m.set(k, k === 'replies' ? new v.constructor() : v)
        m.set('kind', 'suggestion'); m.set('text', 'Changed'); m.set('quote', 'INTROTWO'); m.set('typed', 'someone'); r.review.set('sugg-1', m) }) }""")
    page.wait_for_timeout(300)
    card = page.locator(".rcard[data-id='sugg-1']")
    card.locator("textarea.rreply-in").click()
    page.keyboard.type("hmm")
    page.evaluate(DELETE, "sugg-1")
    page.wait_for_timeout(400)
    s.check("a suggestion withdrawn while you reply says so, with no Put it back",
            card.count() == 1 and "Withdrawn while you were replying" in card.inner_text() and card.locator("button", has_text="Put it back").count() == 0, card.all_inner_texts())
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    s.check("and Enter doesn't bring it back", page.evaluate("() => __texloom.r.review.has('sugg-1')") is False and card.count() == 1)
    card.locator("button", has_text="Discard reply").click()

    comment_on(page, "zintro.tex", "INTROONE")
    box = page.locator(".rdraft")
    box.wait_for()
    page.keyboard.type("about this")
    page.evaluate("""() => { const yt = __texloom.r.files.get('zintro.tex'); const i = yt.toString().indexOf('INTROONE'); yt.delete(i, 'INTROONE'.length) }""")
    page.wait_for_timeout(300)
    s.check("its text deleted while a comment is written: it says so", "has been deleted" in box.inner_text() and "gone" in (box.get_attribute("class") or ""), box.inner_text())
    page.keyboard.press(f"{MOD}+Enter")
    page.wait_for_timeout(400)
    saved = page.evaluate(ITEM, "INTROONE")
    s.check("and it's saved where that text was, quoting it", saved is not None and saved["text"] == "about this" and "INTROONE" in open_quotes(page), str(saved))
    page.close()


def add_comments(page, words: list[tuple[str, str]]) -> None:
    for f, word in words:
        comment_on(page, f, word)
        page.wait_for_selector(".rdraft textarea")
        page.keyboard.type(word.lower())
        page.keyboard.press(f"{MOD}+Enter")
        page.wait_for_timeout(250)
    page.wait_for_timeout(400)


def open_quotes(page) -> list[str]:
    return page.eval_on_selector_all(".review-list .rcard:not(.resolved) .rquote", "qs => qs.map(q => q.textContent.trim())")


def several(s: webcheck.Session) -> None:
    page = s.project(PAPER)
    add_comments(page, [("main.tex", "MAINSTART"), ("main.tex", "MAINMIDDLE"), ("main.tex", "MAINEND"), ("zintro.tex", "INTROONE")])
    s.check("four open comments to start with", len(open_quotes(page)) == 4, open_quotes(page))

    # Resolve all, then Undo
    page.once("dialog", lambda d: d.accept())
    page.get_by_role("button", name="Resolve all…").click()
    page.wait_for_timeout(400)
    s.check("Resolve all resolves every open comment", open_quotes(page) == [], open_quotes(page))
    page.get_by_role("button", name="Undo").click()
    page.wait_for_timeout(400)
    s.check("Undo reopens all of them, in one step", len(open_quotes(page)) == 4, open_quotes(page))

    # ⌘/Ctrl-click two cards, ⇧-click a range
    cards = page.locator(".review-list .rcard")
    cards.nth(0).locator(".rtext").click(modifiers=[MOD])
    cards.nth(2).locator(".rtext").click(modifiers=[MOD])
    picked = page.eval_on_selector_all(".rcard.selected .rquote", "qs => qs.map(q => q.textContent.trim())")
    s.check("⌘/Ctrl-click selects cards one by one", picked == ["MAINSTART", "MAINMIDDLE"], picked)
    cards.nth(3).locator(".rtext").click(modifiers=["Shift"])
    picked = page.eval_on_selector_all(".rcard.selected .rquote", "qs => qs.map(q => q.textContent.trim())")
    s.check("⇧-click selects from the last one clicked", picked == ["MAINSTART", "MAINMIDDLE", "MAINEND"], picked)
    s.check("the bar counts them", "3 selected" in page.locator(".rbulk").first.inner_text())
    page.get_by_role("button", name="Resolve 3 comments").click()
    page.wait_for_timeout(400)
    s.check("the bar's Resolve resolves just those", open_quotes(page) == ["INTROONE"], open_quotes(page))
    page.get_by_role("button", name="Undo").click()
    page.wait_for_timeout(400)
    s.check("and Undo brings all three back", len(open_quotes(page)) == 4, open_quotes(page))

    # Select in text: the comments on the editor's selection
    text = PAPER["main.tex"]
    select(page, "main.tex", text.index("MAINSTART"), text.index("MAINMIDDLE") + len("MAINMIDDLE"))
    page.get_by_role("button", name="Select in text").click()
    picked = page.eval_on_selector_all(".rcard.selected .rquote", "qs => qs.map(q => q.textContent.trim())")
    s.check("Select in text picks the comments on the selected text", picked == ["MAINSTART", "MAINMIDDLE"], picked)
    page.get_by_role("button", name="Clear").click()
    s.check("Clear empties the selection", page.locator(".rcard.selected").count() == 0)
    page.close()


def mentions(s: webcheck.Session) -> None:
    page = s.project(PAPER)  # as "Tester"
    # a collaborator the project knows: a personal link's name, as the owner granted it
    page.evaluate("() => window.__texloom.r.members.set('somekey', { name: 'Bob Jones', at: 0, by: 'Tester' })")
    add_comments(page, [("main.tex", "MAINSTART")])
    reply = page.locator(".review-list .rreply-in").first
    reply.click()
    page.keyboard.type("thanks @bo")
    page.wait_for_selector(".mention-menu", timeout=3000)
    offered = page.eval_on_selector_all(".mention-choice", "cs => cs.map(c => c.textContent)")
    s.check("typing @ offers the collaborators whose names start so", offered == ["@Bob Jones"], offered)
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    s.check("Enter puts the name in, and doesn't send the reply", reply.input_value() == "thanks @Bob Jones " and page.locator(".rreply").count() == 0,
            (reply.input_value(), page.locator(".rreply").count()))
    page.keyboard.press("Enter")  # now it sends
    page.wait_for_timeout(400)
    s.check("the next Enter sends it", page.locator(".rreply").count() == 1)
    # someone here now who hasn't commented (a shared edit link), and an AI agent here: only the person
    other = collaborator(s, page)
    other.evaluate("() => __texloom.r.awareness.setLocalStateField('user', { name: 'Bruno Silva', color: '#336699' })")
    page.evaluate("() => window.__texloom.r.clients.set('4242', 'Claude (checking compile)')")  # (edits made under a name: not offered)
    page.wait_for_function("() => [...__texloom.r.awareness.getStates().values()].some((x) => x?.user?.name === 'Bruno Silva')", timeout=10000)
    reply.click()
    page.keyboard.type("and @")
    page.wait_for_selector(".mention-menu", timeout=3000)
    offered = page.eval_on_selector_all(".mention-choice", "cs => cs.map(c => c.textContent)")
    s.check("and those here now, not the names edits were made under", "@Bruno Silva" in offered and not any("Claude" in o for o in offered), offered)
    page.keyboard.press("Escape")
    reply.fill("")
    other.close()

    s.check("nothing mentions you yet: no @ on the Review tab", page.locator(".mention-badge").count() == 0)
    add_comments(page, [("main.tex", "MAINEND")])
    last = page.locator(".review-list .rreply-in").last
    last.click()
    page.keyboard.type("@Tester can you check this")
    page.keyboard.press("Escape")
    page.keyboard.press("Enter")
    page.wait_for_timeout(500)
    badge = page.locator(".mention-badge")
    s.check("a comment naming you puts @1 on the Review tab", badge.count() == 1 and badge.inner_text() == "@1", badge.all_inner_texts())
    s.check("its card is marked", page.locator(".rcard.mentions-me").count() == 1)
    badge.click()
    shown = page.eval_on_selector_all(".review-list .rquote", "qs => qs.map(q => q.textContent.trim())")
    s.check("the @ shows just the ones that mention you", shown == ["MAINEND"], shown)
    page.close()


def start_page_mentions(s: webcheck.Session) -> None:
    page = s.project(PAPER)  # as "Tester"
    page.wait_for_timeout(500)
    page.goto(s.urls["texloom"] + "/")
    row = page.locator("ul.recent li").first
    row.wait_for(timeout=10000)
    page.wait_for_function("() => !!localStorage.getItem('texloom.mentionsSeen')", timeout=30000)  # looked in once
    s.check("nothing mentions you: no @ on the start page", row.locator(".mention-badge").count() == 0)
    other = collaborator(s, page)
    add_comments(other, [("main.tex", "MAINEND")])
    other.locator(".review-list .rreply-in").last.click()
    other.keyboard.type("@Tester can you check this")
    other.keyboard.press("Escape")
    other.keyboard.press("Enter")
    other.wait_for_timeout(1500)
    present = other.evaluate("() => [...__texloom.r.awareness.getStates().values()].filter((x) => x?.user).length")
    page.reload()
    badge = page.locator("ul.recent li .mention-badge")
    badge.first.wait_for(timeout=30000)
    s.check("a comment naming you, made while you were away, puts @1 on the project's row", badge.inner_text() == "@1", badge.all_inner_texts())
    s.check("looking in didn't show you as there", other.evaluate(
        "() => [...__texloom.r.awareness.getStates().values()].filter((x) => x?.user).length") == present == 1, str(present))
    badge.click()
    page.wait_for_function("() => window.__texloom?.r?.synced", timeout=60000)
    page.wait_for_timeout(800)
    shown = page.eval_on_selector_all(".review-list .rquote", "qs => qs.map(q => q.textContent.trim())")
    s.check("it opens the project on the comments that mention you", shown == ["MAINEND"], shown)
    page.goto(s.urls["texloom"] + "/")
    page.locator("ul.recent li").first.wait_for(timeout=10000)
    page.wait_for_timeout(1500)
    s.check("opening the project cleared it", page.locator("ul.recent li .mention-badge").count() == 0)
    other.close()
    page.close()


def last_changed(s: webcheck.Session) -> None:
    start = 1_796_678_700_000
    page = s.project(PAPER, at=start)
    changed = "() => JSON.parse(localStorage.getItem('texloom.recent'))[0].modified"
    page.wait_for_function(f"() => ({changed})() >= {start}", timeout=10000)  # the files, put in
    page.clock.run_for(10 * 60_000)  # (it's noted at most every five minutes)
    page.click("button.tab:has-text('Review')")
    add_comments(page, [("main.tex", "MAINMIDDLE")])
    got = page.evaluate(changed)
    s.check("a comment counts as a change on the start page", got >= start + 10 * 60_000, f"{(got - start) / 60_000:.1f} min after the files")
    page.close()


if __name__ == "__main__":
    with webcheck.Session() as s:
        order(s)
        in_place(s)
        after_edits(s)
        undo_and_typing(s)
        others_meanwhile(s)
        typing_stays(s)
        deleted_meanwhile(s)
        drafts(s)
        several(s)
        mentions(s)
        start_page_mentions(s)
        last_changed(s)
    s.done()
