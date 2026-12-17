#!/usr/bin/env python3
"""The web app's file list: selecting several files and folders and moving or deleting them together, in headless
Chromium, with real clicks and drags.

- Ctrl/⌘-click adds to the selection, starting from the row last clicked (a file or a folder); Shift-click takes
  everything shown between.
- Dragging a selected row moves the whole selection into the folder dropped on (or the top of the project); a plain
  drag of an unselected row moves just that row, as before.
- The open file follows when it moves.
- A name already in the folder: that one stays, the others move, and a message says which.
- A folder and something inside it, both selected: the folder moves, with what's in it.
- Right-click on the selection: Move to… (a folder that doesn't exist yet is made) and Delete.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_filetree.py
"""

from __future__ import annotations

import webcheck

MAIN = "\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n"


def opened(s: webcheck.Session):
    from texloom.crypto import Keys
    page = s.page()
    page.goto(Keys.generate().link(s.urls["texloom"]))
    page.wait_for_selector("dialog[open] button:has-text('Start')", timeout=30000)
    page.fill("dialog[open] input[placeholder='Shown to collaborators']", "Owner")
    page.locator("dialog[open] label.radio", has_text="Don’t compile here").last.click()
    page.click("dialog[open] button:has-text('Start')")
    page.wait_for_function("() => window.__texloom?.r?.synced", timeout=60000)
    webcheck.set_files(page, {"main.tex": MAIN, "a.tex": "A", "b.tex": "B", "c.tex": "C", "d.tex": "D"})
    page.evaluate("() => __texloom.r.dirs.set('sections', true)")
    page.wait_for_selector("ul.files li[title='d.tex']")
    return page


def row(page, path: str):
    return page.locator(f"ul.files li[title='{path}']")


def picked(page) -> list[str]:
    return page.evaluate("() => [...document.querySelectorAll('ul.files li.picked')].map((li) => li.title)")


def files(page) -> list[str]:
    return sorted(webcheck.files_of(page))


def open_file(page) -> str | None:
    return page.evaluate("() => document.querySelector('ul.files li.active')?.title ?? null")


def main() -> None:
    with webcheck.Session() as s:
        page = opened(s)
        alerts: list[str] = []
        page.on("dialog", lambda d: (alerts.append(d.message), d.accept()))

        # select: Ctrl/⌘-click starts from the open file, Shift-click takes a range
        row(page, "a.tex").click()
        row(page, "b.tex").click(modifiers=["ControlOrMeta"])
        s.check("Ctrl/⌘-click: the open file and the one clicked", picked(page) == ["a.tex", "b.tex"], f"{picked(page)}")
        where = page.locator(".filetree .where").inner_text()
        s.check("says how many are selected", where == "2 selected", where)
        row(page, "d.tex").click(modifiers=["Shift"])
        s.check("Shift-click: everything from the last one clicked", picked(page) == ["b.tex", "c.tex", "d.tex"], f"{picked(page)}")
        row(page, "c.tex").click(modifiers=["ControlOrMeta"])
        s.check("Ctrl/⌘-click on a selected one takes it away", picked(page) == ["b.tex", "d.tex"], f"{picked(page)}")
        s.check("selecting doesn't open anything", open_file(page) == "a.tex", f"{open_file(page)}")

        # drag the selection onto a folder
        row(page, "b.tex").drag_to(row(page, "sections"))
        page.wait_for_selector("ul.files li[title='sections/d.tex']", timeout=5000)
        s.check("dragged together into the folder", files(page) == ["a.tex", "c.tex", "main.tex", "sections/b.tex", "sections/d.tex"], f"{files(page)}")
        s.check("the selection is cleared", picked(page) == [], f"{picked(page)}")

        # the open file follows when it moves, dropped on the list's empty space (the top of the project)
        row(page, "sections/b.tex").click()
        row(page, "sections/d.tex").click(modifiers=["ControlOrMeta"])
        row(page, "sections/b.tex").drag_to(page.locator("ul.files"), target_position={"x": 20, "y": page.locator("ul.files").bounding_box()["height"] - 4})
        page.wait_for_selector("ul.files li[title='b.tex']", timeout=5000)
        s.check("dropped on the empty space: to the top of the project", files(page) == ["a.tex", "b.tex", "c.tex", "d.tex", "main.tex"], f"{files(page)}")
        s.check("the open file follows (not the main file opened instead)", open_file(page) == "b.tex", f"{open_file(page)}")

        # a plain drag of a row that isn't selected moves just that row
        row(page, "a.tex").click()
        row(page, "b.tex").click(modifiers=["ControlOrMeta"])
        row(page, "c.tex").drag_to(row(page, "sections"))
        page.wait_for_selector("ul.files li[title='sections/c.tex']", timeout=5000)
        s.check("an unselected row dragged: only it moves", files(page) == ["a.tex", "b.tex", "d.tex", "main.tex", "sections/c.tex"], f"{files(page)}")

        # a name already there: that one stays, the others move, and the message says which
        webcheck.set_files(page, {"sections/a.tex": "other A"})
        row(page, "a.tex").click()
        row(page, "b.tex").click(modifiers=["ControlOrMeta"])
        alerts.clear()
        row(page, "a.tex").drag_to(row(page, "sections"))
        page.wait_for_selector("ul.files li[title='sections/b.tex']", timeout=5000)
        s.check("a clash: the others move, it stays", files(page) == ["a.tex", "d.tex", "main.tex", "sections/a.tex", "sections/b.tex", "sections/c.tex"], f"{files(page)}")
        s.check("and says so", alerts == ["sections/a.tex already exists."], f"{alerts}")
        s.check("the one already there unchanged", webcheck.files_of(page)["sections/a.tex"] == "other A")

        # right-click: Move to… a folder that doesn't exist yet, a folder and a file inside it selected
        row(page, "sections").click()  # (folds it: its rows go)
        row(page, "sections").click()
        row(page, "sections/c.tex").click(modifiers=["ControlOrMeta"])
        s.check("a folder clicked, then a file in it Ctrl/⌘-clicked: both selected", sorted(picked(page)) == ["sections", "sections/c.tex"], f"{picked(page)}")
        row(page, "sections").click(button="right")
        page.get_by_role("menuitem", name="Move 1 item to…").click()
        page.fill("dialog[open] input.ask-input", "part/one")
        page.click("dialog[open] button:has-text('OK')")
        page.wait_for_selector("ul.files li[title='part/one/sections']", timeout=5000)
        s.check("Move to…: the folder made, the folder moved with what's in it",
                files(page) == ["a.tex", "d.tex", "main.tex", "part/one/sections/a.tex", "part/one/sections/b.tex", "part/one/sections/c.tex"], f"{files(page)}")

        # right-click: Delete
        row(page, "a.tex").click()
        row(page, "d.tex").click(modifiers=["ControlOrMeta"])
        alerts.clear()
        row(page, "d.tex").click(button="right")
        page.get_by_role("menuitem", name="Delete 2 items…").click()
        page.wait_for_function("() => !__texloom.r.files.has('d.tex')", timeout=5000)
        s.check("Delete: both gone, after asking", files(page) == ["main.tex", "part/one/sections/a.tex", "part/one/sections/b.tex", "part/one/sections/c.tex"]
                and alerts == ["Delete 2 items? (They stay in history.)"], f"{files(page)} {alerts}")
        s.check("the open file gone: the main file opens", open_file(page) == "main.tex", f"{open_file(page)}")
        s.done()


if __name__ == "__main__":
    main()
