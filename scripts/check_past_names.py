#!/usr/bin/env python3
"""@mentions of you under names you went by before (issue 60), in the desktop app, `texloom comments`
and the comments language server, as in the web app (web/scripts/check-mentions.mjs):

- renaming yourself keeps the old name (texloom/listsync.py, past-names.json); renaming back takes it
  off; the list's "pastNames" setting (a JSON list, as browsers send it) replaces it;
- in a project, a mention of any of your names is of you, and of the name the owner gave your
  personal link, but not a past name a collaborator's personal link has now (comments.names_of_me);
- the app's counts and the comments overview use them all.

    uv run python scripts/check_past_names.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["TEXLOOM_HOME"] = tempfile.mkdtemp(prefix="texloom-past-names-")  # (before anything reads it)

from texloom import listsync  # noqa: E402
from texloom.comments import Comment, Reply, names_of_me, overview  # noqa: E402

failures: list[str] = []


def check(what: str, cond: object, detail: object = "") -> None:
    print(("✓ " if cond else "✗ ") + what + ("" if cond else f": {detail}"), flush=True)
    if not cond:
        failures.append(what)


def main() -> int:
    folder = Path(os.environ["TEXLOOM_HOME"]) / "no-project"
    check("no name: none", listsync.names_in(folder) == [], listsync.names_in(folder))
    listsync.remember_name("Sam")
    check("a first name leaves no past one", listsync.past_names() == [], listsync.past_names())
    listsync.remember_name("Samuel")
    listsync.remember_name("Sam Smith")
    check("renaming keeps the names before, newest first", listsync.names_in(folder) == ["Sam Smith", "Samuel", "Sam"],
          listsync.names_in(folder))
    listsync.remember_name("sam")
    check("renaming back to one (any case) takes it off", listsync.names_in(folder) == ["sam", "Sam Smith", "Samuel"],
          listsync.names_in(folder))
    listsync._remember_past(json.dumps(["Other", "Old"]), 5)
    check("the list's setting, as a browser sends it, replaces it", listsync.past_names() == ["Other", "Old"], listsync.past_names())
    listsync._remember_past("not json", 6)
    check("a damaged one is none", listsync.past_names() == [])

    r = SimpleNamespace(keys=SimpleNamespace(member_pub="me"), members={"me": {"name": "Dr Smith"}, "them": {"name": "Samuel"}})
    names = names_of_me(r, ["Sam Smith", "Samuel", "Sam"])
    check("in a project: your name, your link's, your past ones, not one a collaborator has now",
          names == ["Sam Smith", "Dr Smith", "Sam"], names)
    r.members["them"] = {"name": "Sam Smith"}
    check("the name you're shown as stays yours", names_of_me(r, ["Sam Smith"])[0] == "Sam Smith")

    def c(text: str, *replies: str) -> Comment:
        return Comment(id="c", kind="comment", file="main.tex", line=1, quote="", text=text, by="Alice", verified=False, at=0,
                       resolved=False, replies=[Reply(by="Bob", verified=False, at=0, text=t) for t in replies])
    check("a mention of a past name is of you", c("ask @Sam").mentions(names))
    check("in a reply too", c("hello", "@Dr Smith?").mentions(names))
    check("one of the collaborator's is not", not c("ask @Samuel").mentions(names))
    md = overview([c("ask @Sam"), c("nothing")], "Paper", names)
    check("the overview counts it, under the name you're shown as", "1 mention you (@Sam Smith)" in md and md.count("**mentions you**") == 1, md[:300])
    if failures:
        print(f"{len(failures)} failed", flush=True)
        return 1
    print("past names: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
