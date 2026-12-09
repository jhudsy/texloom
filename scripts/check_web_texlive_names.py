#!/usr/bin/env python3
"""The server sees nothing of a project, its files' names included: a file TeX can't find in the project (a figure
graphicx looks for with each extension, a chapter not written yet) is asked of the server only if TeX Live has a file
of that name (server/texlive.py names.txt; deploy/patch-busytex.py, "TeX Live's names only"). TeX Live's own files and
bitmap fonts are still fetched.

Needs Metafont on this computer (as check_web_bitmap_fonts.py) and the TeX Live cache corpus_web_compile.py keeps (built
on the first run).

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/check_web_texlive_names.py
"""

from __future__ import annotations

import webcheck
from bench_web_compile import open_project
from corpus_web_compile import compile_in_browser, summary, with_local_texlive

DOC = r"""\documentclass{article}
\usepackage{graphicx}
\usepackage{bbm}
\graphicspath{{figs/}{../shared/}}
\begin{document}
\InputIfFileExists{chapters/zqxprivatechapter}{}{}
\IfFileExists{zqxnotes.tex}{}{}
Reals: $\mathbbm{R}$.
\IfFileExists{figs/zqxtransistor.pdf}{}{no figure}
\includegraphics{zqxcircuit}
\end{document}
"""
PRIVATE = ("zqx", "figs", "shared", "chapters")


def main() -> None:
    with_local_texlive()
    with webcheck.Session() as s:
        page = open_project(s)
        webcheck.set_files(page, {"main.tex": DOC})
        start = len(s.served)
        web = compile_in_browser(page, "main.tex", "pdflatex", 180)
        asked = [(p, st) for p, st in s.served[start:] if p.startswith("/texlive/")]
        lists = [p for p, _ in s.served if p.endswith("/names.txt")]  # (from opening the project on: it warms the engine up)
        got = summary(web["log"])
        s.check("TeX Live's names fetched once", len(lists) == 1, str(lists))
        s.check("TeX Live's files still fetched (bbm.sty)", any(p.endswith("/bbm.sty") and st == 200 for p, st in asked), str(asked[:10]))
        s.check("and bitmap fonts drawn by the server", any("/v2/1/bbm" in p and st == 200 for p, st in asked), str(asked[:10]))
        s.check("the figure that isn't there is the only error", got["errors"] and all("zqxcircuit" in e for e in got["errors"]),
                str(got["errors"][:3]))
        leaked = [p for p, _ in s.served if p.startswith("/texlive/") and any(w in p for w in PRIVATE)]
        s.check("no project file's name reached the server", not leaked, str(leaked))

        start = len(s.served)
        compile_in_browser(page, "main.tex", "pdflatex", 180)
        again = [p for p, _ in s.served[start:] if p.startswith("/texlive/")]
        s.check("the next compile asks the server for nothing (names and files kept)", not again, str(again))
        s.done()


if __name__ == "__main__":
    main()
