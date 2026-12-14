#!/usr/bin/env python3
"""The arXiv / journal download's dialog (web/src/submitdialog.ts) and the keyboard shortcuts list
(web/src/shortcuts.ts), in headless Chromium (issue 21); a project's first-time setup closing only with Start; and the
right-hand panel: a project opens on the PDF, and the Assistant tab is there only once an assistant is set up in this
browser (in Settings ▸ Integrations), as are the ways to ask it.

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

        # commenting lines out: ⌘/ (CodeMirror's), and ⌘⌥C / Ctrl+Alt+C for keyboards where / needs Shift
        # (on a French Mac ⌘⇧: is ⌘⇧/, which opens the Help menu before the page sees it)
        page.evaluate("() => { const v = __texloom.view(); v.focus(); v.dispatch({ selection: { anchor: 0 } }) }")
        for combo in (f"{MOD}+/", f"{MOD}+Alt+c"):
            page.keyboard.press(combo)
            page.wait_for_timeout(200)
            s.check(f"{combo} comments the line out", page.evaluate(text).startswith("% \\documentclass"), repr(page.evaluate(text)[:30]))
            page.keyboard.press(combo)
            page.wait_for_timeout(200)
            s.check("and back in", page.evaluate(text) == MAIN, repr(page.evaluate(text)[:30]))
        # as other keyboards send them: ⌥C types ç or © (French) on a Mac; elsewhere Ctrl+Shift+7 is Ctrl+/ on a
        # German keyboard (on a Mac ⌘⇧7 isn't: CodeMirror reads ⌘⇧ keys as US ones, and it's the Help menu's)
        mod = "metaKey" if MOD == "Meta" else "ctrlKey"
        sent = [("ç", "KeyC", 67, "altKey", "⌘⌥C as a US or German Mac sends it (ç)"), ("©", "KeyC", 67, "altKey", "⌘⌥C as a French Mac sends it (©)")]
        if MOD == "Control":
            sent.append(("/", "Digit7", 55, "shiftKey", "Ctrl+Shift+7 on a German keyboard (/)"))
        for key, code, keycode, extra, what in sent:
            send = """([key, code, keyCode, mod, extra]) => { const e = new KeyboardEvent('keydown', { key, code, [mod]: true, [extra]: true, bubbles: true, cancelable: true })
              Object.defineProperty(e, 'keyCode', { get: () => keyCode }); __texloom.view().contentDOM.dispatchEvent(e) }"""
            page.evaluate(send, [key, code, keycode, mod, extra])
            page.wait_for_timeout(200)
            s.check(f"{what} comments the line out", page.evaluate(text).startswith("% \\documentclass"), repr(page.evaluate(text)[:30]))
            page.evaluate(send, [key, code, keycode, mod, extra])
            page.wait_for_timeout(200)
            s.check("and back in", page.evaluate(text) == MAIN, repr(page.evaluate(text)[:30]))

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
        page.locator("dialog[open] [role=tab]", has_text="Editor").click()  # (beside the Keys choice)
        page.locator("dialog[open] button", has_text="Keyboard shortcuts").click()
        try:
            short.wait_for(timeout=3000)
        except Exception:  # noqa: BLE001
            pass
        s.check("and Settings ▸ Editor ▸ Keyboard shortcuts opens it too", short.count() == 1)
        short.locator("button", has_text="Done").click()
        page.wait_for_timeout(300)
        s.check("and its Done comes back to Settings, on the Editor tab", short.count() == 0
                and page.locator("dialog.settings[open] [role=tab][aria-selected=true]", has_text="Editor").count() == 1)
        page.locator("dialog.settings[open] button", has_text="Keyboard shortcuts").click()
        short.wait_for(timeout=3000)
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        s.check("Escape there closes only the list too", short.count() == 0 and page.locator("dialog.settings[open]").count() == 1)
        page.locator("dialog.settings[open] button", has_text="Done").click()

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

        panel_and_assistant(s)
        s.done()


def panel_and_assistant(s: webcheck.Session) -> None:
    page = s.project(FILES)
    tab = lambda name: page.locator("section.right button.tab", has_text=name)
    active = lambda: page.locator("section.right button.tab.active").inner_text()
    ai = tab("Assistant")
    s.check("a project opens on the PDF", active() == "PDF", active())
    s.check("with no assistant set up, there's no Assistant tab", ai.is_hidden())

    def ask_in_menu() -> bool:
        page.locator(".cm-content").click()
        page.keyboard.press(f"{MOD}+a")
        page.locator(".cm-content").click(button="right", position={"x": 20, "y": 8})
        page.locator(".ctxmenu").wait_for(timeout=3000)
        there = page.locator(".ctxmenu [role=menuitem]", has_text="Ask the assistant").count() == 1
        page.keyboard.press("Escape")
        return there
    s.check("nor Ask the assistant in the editor's menu", not ask_in_menu())

    tab("History").click()
    page.reload()
    page.wait_for_function("() => window.__texloom?.r?.synced", timeout=60000)
    s.check("opened again after another tab was left showing, it's on the PDF again", active() == "PDF", active())

    # set up in Settings ▸ Integrations: a model server of one's own (answered here)
    page.route("https://models.test/**", lambda route: route.fulfill(
        json={"data": [{"id": "tiny-model"}]}, headers={"Access-Control-Allow-Origin": "*"}))
    page.locator("button.gearbtn").click()
    settings = page.locator("dialog[open]").last
    settings.locator("button", has_text="Integrations").click()
    names = settings.locator("details.icard .iname").all_inner_texts()
    s.check("the integrations are in alphabetical order", names == sorted(names) and names[0] == "AI", str(names))
    card = settings.locator("details.icard").filter(has=page.locator(".iname", has_text="AI"))
    s.check("Settings ▸ Integrations ▸ AI: the assistant, not set up", "Assistant: Not set up" in card.locator("summary").inner_text(), card.locator("summary").inner_text())
    card.locator("summary").click()
    ways = card.locator(".ai-way h5").all_inner_texts()
    s.check("two ways side by side: the assistant here, and your own AI app", ways == ["Assistant in TeXLoom", "Your own AI app"], str(ways))
    card.locator("button", has_text="Connect your own AI app").click()
    own = page.locator("dialog[open]", has_text="Connect your own AI app").last
    own.wait_for(timeout=3000)
    s.check("its button opens Connect your own AI app, with the lines for Claude Code", "claude mcp add texloom" in own.inner_text(), own.inner_text()[:300])
    own.locator("button", has_text="Close").click()
    card.locator("button", has_text="Set up the assistant").click()
    dlg = page.locator("dialog[open]:not(.tabbed)", has_text="Assistant settings")
    dlg.wait_for(timeout=3000)
    s.check("the assistant's settings are only the assistant's: no other way there, its extra tools folded away",
            dlg.locator("button.connect-tool").count() == 0 and dlg.locator("details.tool-servers-section:not([open])", has_text="Extra tools for the Assistant").count() == 1)
    dlg.locator("select[aria-label=Provider]").select_option("selfhosted")
    dlg.locator(".provider-box input").first.fill("https://models.test/v1")
    dlg.locator("button", has_text="Connect").click()
    try:
        dlg.locator(".provider-box", has_text="Set up: 1 model").wait_for(timeout=5000)
    except Exception:  # noqa: BLE001
        pass
    s.check("set up there", "Set up: 1 model" in dlg.inner_text(), dlg.inner_text()[:400])
    dlg.locator("button", has_text="Save").click()
    page.wait_for_timeout(1200)  # (a card's status line is asked again each second)
    s.check("the card says which", "Self-hosted" in card.locator("summary").inner_text() and "Assistant settings" in card.inner_text(),
            card.inner_text()[:300])
    s.check("and the Assistant tab is there", ai.is_visible())

    # turned off and on again from the card: the tab goes and comes back, with what was set up kept
    card.locator("button", has_text="Turn off").click()
    page.wait_for_timeout(1200)
    s.check("turned off: the tab goes, and the card says so", ai.is_hidden() and "Turned off" in card.locator("summary").inner_text(),
            card.locator("summary").inner_text())
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    s.check("and Ask the assistant leaves the editor's menu", not ask_in_menu())
    page.locator("button.gearbtn").click()
    settings.locator("button", has_text="Integrations").click()
    card.locator("summary").click()
    card.locator("button", has_text="Turn on").click()
    page.wait_for_timeout(1200)
    s.check("turned on again: the tab is back, set up as it was", ai.is_visible() and "Self-hosted" in card.locator("summary").inner_text(),
            card.locator("summary").inner_text())
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    s.check("and Ask the assistant in the editor's menu", ask_in_menu())
    ai.click()
    s.check("the tab offers its model", "tiny-model" in page.locator("select.model").inner_text())

    # removed from the tab's own ⚙: the tab goes, and the PDF shows
    page.locator("button[aria-label='Assistant settings']").click()
    dlg.wait_for(timeout=3000)
    dlg.locator("button", has_text="Remove").click()
    page.wait_for_timeout(200)
    s.check("removing the only one set up takes the tab away, back to the PDF", ai.is_hidden() and active() == "PDF", active())
    dlg.locator("button", has_text="Cancel").last.click()


if __name__ == "__main__":
    main()
