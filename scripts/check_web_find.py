#!/usr/bin/env python3
"""Find in the editor (⌘F / Ctrl+F; web/src/findasyoutype.ts), in headless Chromium: as you type, the
editor selects the first match from where the cursor was, wrapping round to the top; Enter goes on to
the next; no match leaves the selection where it is; opening the bar moves nothing.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_find.py
"""

from __future__ import annotations

import webcheck

TEXT = "alpha beta\ngamma beta\ndelta beta\n"  # "beta" at 6, 17 and 28; "alpha" at 0


def main() -> None:
    with webcheck.Session() as s:
        p = s.project({"main.tex": TEXT})
        p.wait_for_timeout(500)
        webcheck.select(p, "main.tex", 11, 11)  # the start of line 2

        def sel() -> list[int]:
            return p.evaluate("() => { const m = __texloom.view().state.selection.main; return [m.from, m.to] }")

        p.keyboard.press("ControlOrMeta+f")
        box = p.locator(".cm-search input[name='search']")
        box.wait_for()
        s.check("opening the find bar moves nothing", sel() == [11, 11], str(sel()))
        box.press_sequentially("be")
        p.wait_for_timeout(100)
        s.check("typing selects the first match from the cursor on", sel() == [17, 19], str(sel()))
        box.press_sequentially("ta")
        p.wait_for_timeout(100)
        s.check("typing more keeps that match while it still matches", sel() == [17, 21], str(sel()))
        box.press("Enter")
        p.wait_for_timeout(100)
        s.check("Enter goes on to the next", sel() == [28, 32], str(sel()))
        box.fill("")
        box.press_sequentially("zzz")  # (typed: the bar reads it on each key)
        p.wait_for_timeout(100)
        s.check("no match leaves the selection where it was", sel() == [28, 32], str(sel()))
        box.fill("")
        box.press_sequentially("alpha")
        p.wait_for_timeout(100)
        s.check("a match only before the cursor: found from the top", sel() == [0, 5], str(sel()))
        s.check("the find bar keeps the keyboard", p.evaluate("() => document.activeElement?.name") == "search")

        p.keyboard.press("Escape")
        webcheck.select(p, "main.tex", 20, 20)
        p.keyboard.press("ControlOrMeta+f")
        box.wait_for()
        p.wait_for_timeout(100)
        s.check("opening it again, with the last search in it, moves nothing", sel() == [20, 20], str(sel()))
        s.check("nothing in the text changed", webcheck.files_of(p)["main.tex"] == TEXT)
        s.done()


if __name__ == "__main__":
    main()
