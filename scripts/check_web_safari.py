#!/usr/bin/env python3
"""The start page's warning in Safari (web/src/storagenotice.ts, safariWarning), in headless Chromium
told it is Safari: Safari deletes a site's data after about 7 days without a visit, so the page says
what that would lose (the project list, if it isn't synced; projects with no copy on a server or in
the app) and how to keep it. Hidden: until something new is at risk. Not shown in other browsers,
with nothing at risk, or opened from the Home Screen.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_safari.py
"""

from __future__ import annotations

import json
import time

import webcheck

MAC_SAFARI = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
              "Version/18.2 Safari/605.1.15")
IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
          "Version/18.2 Mobile/15E148 Safari/604.1")
CHROME = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/131.0.0.0 Safari/537.36")


def entry(name: str, storage: str) -> dict:
    from texloom.crypto import Keys
    k = Keys.generate()
    now = int(time.time() * 1000)
    return {"project": k.project, "fragment": k.fragment(), "name": name, "at": now, "writable": True, "storage": storage}


def main() -> None:
    stored, relay, relay2 = entry("Stored", "server"), entry("Sync only", "relay"), entry("Another", "relay")
    with webcheck.Session() as s:
        url = s.urls["texloom"] + "/"

        def start(ua: str, recent: list[dict], extra: dict[str, str] | None = None, script: str = ""):
            p = s.page({"texloom.recent": json.dumps(recent), **(extra or {})}, user_agent=ua)
            if script:
                p.add_init_script(script)
            p.goto(url)
            p.wait_for_selector(".yours")
            p.wait_for_timeout(300)
            return p

        warning = ".risk.safari"
        p = start(MAC_SAFARI, [stored, relay])
        text = p.locator(warning).inner_text() if p.locator(warning).count() else ""
        s.check("Safari: the warning is shown", bool(text))
        s.check("it says Safari deletes data after about 7 days", "7 days" in text, text)
        s.check("it names the unsynced list", "project list is kept only in this browser" in text, text)
        s.check("it counts the project with no server copy (not the stored one)", "1 project has no copy" in text, text)
        s.check("it offers to sync the list", p.locator(f"{warning} button", has_text="Sync the list").count() == 1)
        s.check("no Home Screen advice on a Mac", "Home Screen" not in text, text)

        p.locator(f"{warning} button[aria-label='Hide this warning']").click()
        p.wait_for_timeout(100)
        s.check("✕ hides it", p.locator(warning).count() == 0)
        p.reload()
        p.wait_for_selector(".yours")
        p.wait_for_timeout(300)
        s.check("still hidden after a reload, with nothing new at risk", p.locator(warning).count() == 0)
        hidden = p.evaluate("() => localStorage.getItem('texloom.safariWarningHidden')")
        p.close()
        # (the page's set-up writes the list again on each load: a new page, with what hiding it kept)
        p = start(MAC_SAFARI, [stored, relay, relay2], {"texloom.safariWarningHidden": hidden})
        text = p.locator(warning).inner_text() if p.locator(warning).count() else ""
        s.check("back once another project is at risk, counting both", "2 projects have no copy" in text, text)
        p.close()

        p = start(MAC_SAFARI, [stored], {"texloom.listKey": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="})
        s.check("Safari, list synced and every project stored: nothing to warn of", p.locator(warning).count() == 0)
        p.close()

        p = start(MAC_SAFARI, [stored, relay], {"texloom.listKey": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="})
        text = p.locator(warning).inner_text() if p.locator(warning).count() else ""
        s.check("list synced, one project unstored: only that project is named",
                "1 project has no copy" in text and "project list" not in text
                and p.locator(f"{warning} button", has_text="Sync the list").count() == 0, text)
        p.close()

        p = start(IPHONE, [relay])
        text = p.locator(warning).inner_text() if p.locator(warning).count() else ""
        s.check("iPhone Safari: Home Screen advice", "Home Screen" in text, text)
        p.close()

        p = start(IPHONE, [relay], script="Object.defineProperty(navigator, 'standalone', { get: () => true })")
        s.check("opened from the Home Screen: no warning", p.locator(warning).count() == 0)
        p.close()

        p = start(CHROME, [relay])
        s.check("Chrome: no warning", p.locator(warning).count() == 0)
        p.close()
        s.done()


if __name__ == "__main__":
    main()
