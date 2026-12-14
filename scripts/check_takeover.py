#!/usr/bin/env python3
"""Joining a project into a folder a browser keeps in sync with it (the web app's Sync to a
folder…): the app takes the folder over (cli.clone_project with takeover), end to end with a
throwaway server and a collaborator's `texloom run`.

Checked: such a folder is recognised and compared with the project (files there, files that
differ, files only in the folder); joining it without takeover is refused, as for any folder with
files; taken over, a file edited in the folder while apart keeps the folder's version (as the
browser's sync does) and reaches the collaborator, a file only in the folder is added, one only in
the project is written there, and files as in the project stay as they are.

    uv run --extra server python scripts/check_takeover.py
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from checklib import Computer, check, server, summary, wait  # noqa: E402

MAIN = "\\documentclass{article}\n\\begin{document}\n\\input{intro}\nHello.\n\\end{document}\n"


def main() -> int:
    if base := os.environ.get("CHECK_DIR"):
        Path(base).mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="takeover-", dir=os.environ.get("CHECK_DIR")))
    with server("takeover") as srv:
        a = Computer("a", "unix", tmp)
        a.texloom("new", str(a.dir), "--server", srv.url, "--name", "takeover")
        link = next(w for w in a.texloom("links", str(a.dir)).split() if "#p=" in w and "&w=" in w)
        a.save("main.tex", MAIN)
        a.save("intro.tex", "Intro, as synced.\n")
        a.save("only-project.tex", "Only in the project.\n")
        (a.dir / "pic.bin").write_bytes(b"\x00\x01binary")
        try:
            a.start()
            wait("a's files reach the server", lambda: all(f in a.log.read_text() for f in ("only-project.tex", "pic.bin")), 30)
            time.sleep(2)

            # the folder a browser synced: as last synced, then edited while the browser wasn't syncing it
            b = tmp / "browser"
            (b / ".texloom-browser").mkdir(parents=True)
            (b / ".texloom-browser" / "a-link-id").write_text("A browser keeps this folder in sync with a TeXLoom project.\n")
            (b / "main.tex").write_text(MAIN)
            (b / "intro.tex").write_text("Intro, edited in the folder.\n")
            (b / "only-folder.tex").write_text("Only in the folder.\n")
            (b / "pic.bin").write_bytes(b"\x00\x01binary")

            os.environ["TEXLOOM_HOME"] = str(tmp / "home-b")  # (its folder list: not the real one)
            (tmp / "home-b").mkdir()
            from texloom import cli
            check("a folder a browser syncs is recognised", cli.browser_folder(b))
            check("one the app syncs isn't", not cli.browser_folder(a.dir))
            found = asyncio.run(cli.compare_folder(link, b))
            check("compared: 3 of the project's 4 files there", (found["found"], found["files"]) == (3, 4), found)
            check("compared: the folder's edit found", found["differ"] == ["intro.tex"], found)
            check("compared: the folder's own file found", found["extra"] == ["only-folder.tex"], found)
            try:
                asyncio.run(cli.clone_project(link, b))
                check("joining it without takeover is refused", False)
            except cli.FolderProblem:
                check("joining it without takeover is refused", True)

            asyncio.run(cli.clone_project(link, b, takeover=True))
            check("taken over: the app syncs it now", not cli.browser_folder(b))
            check("the folder's edit kept", (b / "intro.tex").read_text() == "Intro, edited in the folder.\n")
            check("the project's file written to the folder", (b / "only-project.tex").read_text() == "Only in the project.\n")
            check("files as in the project unchanged", (b / "main.tex").read_text() == MAIN and (b / "pic.bin").read_bytes() == b"\x00\x01binary")
            wait("the folder's edit reaches the collaborator", lambda: a.has("intro.tex", "edited in the folder"), 30)
            wait("the folder's own file reaches the collaborator", lambda: a.has("only-folder.tex", "Only in the folder."), 30)
            check("the folder's edit and own file reach the collaborator", True)
            check("nothing else changed for the collaborator", a.read("main.tex") == MAIN and a.read("only-project.tex") == "Only in the project.\n")
        finally:
            a.stop()
    return summary("takeover")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
