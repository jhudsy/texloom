#!/usr/bin/env python3
"""The web app's History tab, in headless Chromium, with each page's clock run forward: an automatic version is
saved a couple of minutes after typing stops, at most one a quarter of an hour.

- Automatic versions: typed, paused, saved, five times: each version opens to what the project held then.
- None the same as the newest: typing something and deleting it again saves no version, and neither does a
  second person whose computer's clock is minutes ahead (their page used to save again what the first had saved).
- Compare with: any two versions, the older one red, the newer green; the list marks the one compared with.
- Words: a word changed in a long line is marked within the line.
- Download this version: a .zip of the files as they were (a picture by its content), the project left as it is;
  Download the source still gives the files as they are now, an empty folder too.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_history.py
"""

from __future__ import annotations

import io
import re
import zipfile

import webcheck

START = 1_796_678_700_000  # the pages' clocks (ms), fixed so the run is the same each time
MIN = 60_000
MAIN = "\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n"
LONG = ("We study the problem in some depth, and give an account of what is known so far, and the method is "
        "simple and its cost is low, as the earlier work on the subject would lead one to expect.")
PICTURE, PICTURE2 = bytes(range(256)) * 3, bytes(range(255, -1, -1)) * 2


def put_picture(page, data: bytes) -> None:
    page.evaluate("""async (bytes) => { const r = __texloom.r
      const h = await r.putBlob(new Uint8Array(bytes)); r.bin.set('fig.png', { h, size: bytes.length }) }""", list(data))


def tick(page, ms: int) -> None:
    """Run the page's clock forward, half a minute at a time (with real time between for the network)."""
    for _ in range(max(1, ms // 30_000)):
        page.clock.run_for(min(ms, 30_000))
        page.wait_for_timeout(30)


def opened(s: webcheck.Session, at: int, link: str | None = None):
    """A page whose clock starts at `at`: a new project with main.tex, or the project at `link`."""
    from texloom.crypto import Keys
    page = s.page()
    page.clock.install(time=at / 1000)  # (seconds, in Python)
    page.link = link or Keys.generate().link(s.urls["texloom"])
    page.goto(page.link)
    page.wait_for_selector("dialog[open] button:has-text('Start')", timeout=30000)
    if not link:
        page.fill("dialog[open] input[placeholder='Shown to collaborators']", "Owner")
    page.locator("dialog[open] label.radio", has_text="Don’t compile here").last.click()
    page.click("dialog[open] button:has-text('Start')")
    page.wait_for_function("() => window.__texloom?.r?.synced", timeout=60000)
    if not link:
        webcheck.set_files(page, {"main.tex": MAIN})
    page.evaluate("() => __texloom.open('main.tex')")
    for _ in range(20):
        tick(page, 500)
        if page.evaluate("() => !!__texloom.view() && __texloom.r.files.has('main.tex')"):
            break
    return page


def type_at_end(page, text: str) -> None:
    page.evaluate("() => { const v = __texloom.view(); v.focus(); v.dispatch({ selection: { anchor: v.state.doc.length } }) }")
    page.keyboard.type(text)


def versions(page) -> list[dict]:
    return page.evaluate("() => __texloom.r.versions.toArray().map((v) => ({ at: v.at, by: v.by, link: v.link, sum: v.sum }))")


def history(page) -> None:
    page.click("button.tab:has-text('History')")
    tick(page, 500)


def pick(page, k: int) -> None:
    """Click the k-th version in the list (newest first), the days' automatic versions unfolded."""
    while (g := page.locator("ul.versions li.vgroup[aria-expanded='false']")).count():
        g.first.click()
        tick(page, 200)
    page.locator("ul.versions li:not(.vgroup)").nth(k).click()
    tick(page, 200)


def diff_of(page, path: str = "main.tex") -> list[tuple[str, str]]:
    """The diff shown for a file: (del/add/same/skip, text) per line."""
    page.locator("ul.vfiles li", has_text=path).click()
    tick(page, 200)
    out = page.evaluate("() => [...document.querySelectorAll('.diff.full .dl')].map((d) => [d.classList[1], d.querySelector('.lt')?.textContent ?? d.textContent])")
    page.click("button:has-text('← Files')")
    tick(page, 200)
    return [tuple(x) for x in out]


def changed(diff: list[tuple[str, str]], kind: str) -> list[str]:
    return [t for c, t in diff if c == kind]


def main() -> None:
    with webcheck.Session() as s:
        # one person typing, with pauses
        page = opened(s, START)
        tick(page, 17 * MIN)
        for i in range(5):
            type_at_end(page, f"\nEdit {i}.")
            tick(page, 17 * MIN)
        saved = versions(page)
        s.check("an automatic version after each pause", len(saved) == 6, f"{len(saved)} versions")
        history(page)
        ok = True
        for k in range(1, 6):  # the k-th newest lacks the last k edits
            pick(page, k)
            added = changed(diff_of(page), "add")
            ok &= added == [f"Edit {i}." for i in range(5 - k, 5)]
        s.check("each version opens to what the project held then", ok)

        type_at_end(page, " and something deleted again")
        for _ in range(len(" and something deleted again")):
            page.keyboard.press("Backspace")
        tick(page, 17 * MIN)
        s.check("typed and deleted again: no new version", len(versions(page)) == 6, f"{len(versions(page))} versions")

        # compare two versions: the older one red, the newer green, whichever is picked first
        pick(page, 1)  # lacks Edit 4
        page.select_option(".vcompare select", index=3)  # the 4th newest of the others: lacks Edit 2, 3, 4
        tick(page, 200)
        heading = page.locator(".version-detail p.muted").first.inner_text()
        d = diff_of(page)
        s.check("compare: the newer one's lines are added, from the older one",
                changed(d, "add") == ["Edit 2.", "Edit 3."] and not changed(d, "del"), f"{d}")
        s.check("compare: says which two", heading.startswith("Changed from"), heading)
        s.check("compare: the list marks the one compared with", page.locator("ul.versions li.compared").count() == 1)
        page.locator("ul.vfiles li").first.click()
        tick(page, 200)
        legend = page.locator(".version-detail p.muted").first.inner_text()
        s.check("compare: red and green are both versions", "Green: in the version from" in legend, legend)
        page.click("button:has-text('← Files')")
        page.select_option(".vcompare select", value="-1")
        tick(page, 200)
        s.check("compare with now again", changed(diff_of(page), "add") == ["Edit 4."])

        # download a version: its files as they were, a picture by its content; the project as it is now
        put_picture(page, PICTURE)
        tick(page, 17 * MIN)
        then = page.evaluate("() => __texloom.r.files.get('main.tex').toString()")
        put_picture(page, PICTURE2)
        webcheck.set_files(page, {"main.tex": then + "\nAfter.", "new.tex": "Added since."})
        tick(page, 1000)
        before = versions(page)
        pick(page, 0)
        with page.expect_download() as dl:
            page.click(".vhead button:has-text('Download .zip')")
        with zipfile.ZipFile(io.BytesIO(open(dl.value.path(), "rb").read())) as z:
            got = {n: z.read(n) for n in z.namelist()}
        s.check("download a version: its files, none added since", sorted(got) == ["fig.png", "main.tex"], f"{sorted(got)}")
        s.check("download a version: the text as it was", got.get("main.tex", b"").decode() == then)
        s.check("download a version: the picture as it was", got.get("fig.png") == PICTURE, f"{len(got.get('fig.png', b''))} bytes")
        name = dl.value.suggested_filename
        s.check("download a version: named by its date", re.fullmatch(r".+-\d{4}-\d\d-\d\d-\d{4}\.zip", name) is not None, name)
        now = webcheck.files_of(page)
        s.check("download a version: the project unchanged, no version saved",
                now.get("main.tex") == then + "\nAfter." and "new.tex" in now and versions(page) == before, f"{sorted(now)}")
        page.evaluate("() => __texloom.r.dirs.set('empty', true)")
        page.click("button:has-text('Download')[aria-haspopup='menu']")
        with page.expect_download() as dl:
            page.get_by_role("menuitem", name="Download the source (.zip)").click()
        with zipfile.ZipFile(io.BytesIO(open(dl.value.path(), "rb").read())) as z:
            got = {n: z.read(n) for n in z.namelist()}
        s.check("download the source: the files as they are now, an empty folder too",
                sorted(got) == ["empty/", "fig.png", "main.tex", "new.tex"] and got["fig.png"] == PICTURE2
                and got["main.tex"].decode() == then + "\nAfter.", f"{sorted(got)}")
        page.evaluate("() => __texloom.r.dirs.delete('empty')")

        # a word changed in a long line is marked within it
        webcheck.set_files(page, {"main.tex": MAIN.replace("Hello.", LONG)})
        tick(page, 17 * MIN)
        webcheck.set_files(page, {"main.tex": MAIN.replace("Hello.", LONG.replace("simple", "plain"))})
        tick(page, 1000)
        pick(page, 0)
        page.locator("ul.vfiles li", has_text="main.tex").click()
        tick(page, 200)
        marks = page.evaluate("() => [...document.querySelectorAll('.diff.full .dl del, .diff.full .dl ins')].map((e) => e.tagName + ':' + e.textContent)")
        s.check("words: only the changed word is marked", marks == ["DEL:simple", "INS:plain"], f"{marks}")

        # two people, the second one's clock five minutes ahead: the version the first saves has both edits
        a = opened(s, START)
        tick(a, 17 * MIN)  # its first version
        tick(a, 16 * MIN)  # and long enough after it for the next
        b = opened(s, a.evaluate("Date.now()") + 5 * MIN, a.link)
        type_at_end(b, "\nFrom B.")
        a.wait_for_function("() => __texloom.r.files.get('main.tex').toString().includes('From B.')", timeout=10000)
        type_at_end(a, "\nFrom A.")
        b.wait_for_function("() => __texloom.r.files.get('main.tex').toString().includes('From A.')", timeout=10000)
        before = len(versions(a))
        tick(a, 3 * MIN)  # A saves first
        b.wait_for_function(f"() => __texloom.r.versions.length > {before}", timeout=10000)
        tick(b, 17 * MIN)
        tick(a, 17 * MIN)
        b.wait_for_timeout(500)
        got = versions(a)
        s.check("two people, clocks apart: one version for their edits, not two the same",
                len(got) == before + 1, f"{len(got) - before} new: {got[before:]}")
        s.done()


if __name__ == "__main__":
    main()
