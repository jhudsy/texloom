#!/usr/bin/env python3
"""Short links in the web app (web/src/shortlinks.ts), in headless Chromium: Share makes one for a
link when asked (the full link stays), it opens the project in another browser with the same
access, from the address or pasted on the start page; Delete makes every short link to the project stop
opening; revoking a personal link deletes its short link; and only owners get the Short link button.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_shortlinks.py
"""

from __future__ import annotations

import re
from urllib.parse import unquote

import webcheck

SHORT = re.compile(r"^https?://[^/#]+/#[1-9A-HJ-NP-Za-km-z]{12}$")


def started(p) -> None:
    """Past a newcomer's first-time setup, and synced."""
    p.wait_for_selector("dialog[open] button:has-text('Start')", timeout=60000)
    p.locator("dialog[open] label.radio", has_text="Don’t compile here").last.click()
    p.click("dialog[open] button:has-text('Start')")
    p.wait_for_function("() => window.__texloom?.r?.synced", timeout=60000)


def main() -> None:
    with webcheck.Session() as s:
        page = s.project({"main.tex": "\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n"})
        project = page.evaluate("() => __texloom.r.keys.project")
        answers: list[bool] = []  # what to answer the next confirm()s; alerts are noted
        alerts: list[str] = []

        def on_dialog(d) -> None:
            if d.type == "alert":
                alerts.append(d.message)
                d.accept()
            elif answers.pop(0) if answers else True:
                d.accept()
            else:
                d.dismiss()
        page.on("dialog", on_dialog)

        page.locator("header button:visible", has_text="Share").first.click()
        dlg = page.locator("dialog[open]")
        dlg.wait_for(timeout=5000)
        read = dlg.locator("details.read-only-link")
        read.locator("summary").first.click()
        short_in = read.locator("input.short")
        short_in.wait_for(timeout=30000)
        short = short_in.input_value()
        full = read.locator("input.full").input_value()
        s.check("opening the read-only link's part makes its short link, shown first", bool(SHORT.match(short)), short)
        s.check("the full link is folded under it", "k=" in full and not read.locator("input.full").is_visible()
                and read.locator("details.full-link summary").is_visible(), full)
        s.check("Email… sends the short link", short in unquote(read.locator("a.mail").get_attribute("href") or ""))
        s.check("and there's no Short link button while it has one", read.locator("button", has_text="Short link").count() == 0)

        # opened in another browser: the same project, read-only, the keys out of the address
        other = s.page()
        other.goto(short)
        started(other)
        got = other.evaluate("() => [__texloom.r.keys.project, __texloom.r.keys.writable]")
        s.check("the short link opens the project in another browser, read-only as its link", got == [project, False], str(got))
        s.check("with no keys in the address", other.url.endswith(f"#p={project}"), other.url)
        other.close()

        # pasted on another browser's start page
        other = s.page()
        other.goto(s.urls["texloom"] + "/")
        other.fill("#openlink", short)
        other.locator("button", has_text="Open").first.click()
        started(other)
        s.check("pasted on the start page, it opens too", other.evaluate("() => __texloom.r.keys.project") == project)
        other.close()

        # Delete: every short link to the project stops opening, the template link's too
        template = dlg.locator("details.template-link")
        template.locator("summary").first.click()
        template.locator("input.short").wait_for(timeout=30000)
        template_short = template.locator("input.short").input_value()
        s.check("the template link's part makes its own", bool(SHORT.match(template_short)) and template_short != short, template_short)
        mine = dlg.locator("details.owner-link")
        mine.locator("summary").click()
        page.wait_for_timeout(1500)
        s.check("the owner link's short link is made only when asked", mine.locator("input.short").count() == 0
                and mine.locator("button", has_text="Short link").count() == 1)
        read.locator("summary").first.click()
        answers.append(True)
        read.locator("button", has_text="Delete").click()
        read.locator("button", has_text="Short link").wait_for(timeout=30000)
        s.check("Delete shows the full link again, with a Short link button to make a new one",
                read.locator("input.short").count() == 0 and read.locator("input.full").is_visible())
        template.locator("summary").first.click()
        page.wait_for_timeout(1500)
        s.check("the template link's short link goes too, and isn't made again unasked", template.locator("input.short").count() == 0
                and template.locator("button", has_text="Short link").count() == 1)
        other = s.page()
        said: list[str] = []
        other.on("dialog", lambda d: (said.append(d.message), d.accept()))
        other.goto(short)
        other.wait_for_selector("#openlink", timeout=60000)
        other.wait_for_timeout(500)
        s.check("a deleted short link says it doesn't work, and the start page opens", any("doesn’t work" in m for m in said), str(said))
        other.close()
        other = s.page()
        said = []
        other.on("dialog", lambda d: (said.append(d.message), d.accept()))
        other.goto(template_short)
        other.wait_for_selector("#openlink", timeout=60000)
        other.wait_for_timeout(500)
        s.check("nor does the template link's", any("doesn’t work" in m for m in said), str(said))
        other.close()

        # a personal link's short link goes when the link is revoked
        owner = dlg.locator("details.personal-links")
        owner.locator("summary").click()
        owner.locator("input[aria-label='Name for the personal link']").fill("Alice")
        owner.locator("button", has_text="Create link").click()
        alice_in = owner.locator("input.short")
        alice_in.wait_for(timeout=30000)
        alice = alice_in.input_value()
        s.check("a new personal link gets its short link straight away", bool(SHORT.match(alice)), alice)
        owner.locator("li", has_text="Alice").locator("button", has_text="Copy short link").wait_for(timeout=10000)
        s.check("and the list of personal links can copy it", True)
        answers.extend([True, False])  # revoke: yes; move to new keys: not now
        owner.locator("li", has_text="Alice").locator("button", has_text="Revoke").click()
        page.wait_for_timeout(2000)
        other = s.page()
        said = []
        other.on("dialog", lambda d: (said.append(d.message), d.accept()))
        other.goto(alice)
        other.wait_for_selector("#openlink", timeout=60000)
        other.wait_for_timeout(500)
        s.check("revoking the personal link deleted its short link", any("doesn’t work" in m for m in said), str(said))
        other.close()

        # only owners make short links: someone with a personal link gets no Short link button
        owner.locator("input[aria-label='Name for the personal link']").fill("Bob")
        owner.locator("button", has_text="Create link").click()
        owner.locator("input.short").wait_for(timeout=30000)
        bob = owner.locator("input.full").first.input_value()
        other = s.page()
        other.goto(bob)
        started(other)
        other.locator("header button:visible", has_text="Share").first.click()
        theirs = other.locator("dialog[open]")
        theirs.wait_for(timeout=5000)
        theirs.locator("details.own-link summary").click()
        s.check("someone with a personal link gets no Short link button", other.evaluate("() => __texloom.r.keys.writable")
                and theirs.locator("button", has_text="Short link").count() == 0)
        other.close()
        s.check("no alerts in the owner's page", not alerts, str(alerts))
        s.done()


if __name__ == "__main__":
    main()
