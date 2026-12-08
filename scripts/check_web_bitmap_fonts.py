#!/usr/bin/env python3
"""Fonts only Metafont can draw (bbm, the blackboard bold many papers use), compiled in the browser: the engine asks the
server for each bitmap (<font>.<dpi>pk), which it draws with Metafont from the release's sources (server/texlive.py,
PK_FORMAT; deploy/patch-busytex.py, "bitmap fonts"). pdfLaTeX and XeLaTeX make the PDF, each in a fresh page (nothing
left from another compile); LuaLaTeX, which this engine's LuaTeX can't do, stops saying what to use instead.

Needs Metafont on this computer (texlive-binaries, or a TeX installation) and the TeX Live cache corpus_web_compile.py
keeps (built on the first run).

    cd web && npm run build && cd ..
    uv run --extra server --with playwright --with pypdf python scripts/check_web_bitmap_fonts.py
"""

from __future__ import annotations

import io
import shutil
import sys

import webcheck
from bench_web_compile import open_project
from corpus_web_compile import CACHE, compile_in_browser, summary, with_local_texlive

DOC = r"""\documentclass{article}
\usepackage{bbm}
\begin{document}
Sets $\mathbbm{R}$, $\mathbbm{1}_A$, {\large $\mathbbm{N}$} and $x_{\mathbbm{Z}}$.
\end{document}
"""


def type3_fonts(page) -> list[str]:
    """The Type 3 (bitmap) fonts in the PDF on show."""
    from pypdf import PdfReader
    data = page.evaluate("async () => { const r = __texloom.r; return Array.from(await r.getBlob(r.out.get('latest').pdf)) }")
    names = []
    for p in PdfReader(io.BytesIO(bytes(data))).pages:
        for f in (p.get("/Resources", {}).get("/Font", {}) or {}).values():
            f = f.get_object()
            if f.get("/Subtype") == "/Type3":
                names.append(str(f.get("/Name") or f.get("/BaseFont") or "?"))
    return names


def main() -> None:
    if not (shutil.which("mf-nowin") or shutil.which("mf")) or not shutil.which("gftopk"):
        sys.exit("No Metafont here (texlive-binaries, or a TeX installation): the server can't draw bitmap fonts")
    for f in (CACHE / "texlive" / "pk").glob("*pk"):
        f.unlink()  # drawn afresh
    with_local_texlive()
    with webcheck.Session() as s:
        for engine in ("pdflatex", "xelatex"):
            page = open_project(s)
            webcheck.set_files(page, {"main.tex": DOC})
            start = len(s.served)
            web = compile_in_browser(page, "main.tex", engine, 120)
            asked = sorted(p.rsplit("/", 1)[1] for p, st in s.served[start:] if "/v2/1/" in p and st == 200)
            got = summary(web["log"])
            fonts = type3_fonts(page) if web["published"] else []
            s.check(f"{engine}: bbm's bitmaps drawn by the server, the PDF made with them",
                    web["published"] and not got["errors"] and asked == ["bbm10.600pk", "bbm12.600pk", "bbm7.600pk"] and len(fonts) == 3,
                    f"{got['errors'][:2]} asked {asked} Type 3 fonts {fonts}")
            page.close()
        page = open_project(s)
        webcheck.set_files(page, {"main.tex": DOC})
        web = compile_in_browser(page, "main.tex", "lualatex", 120)
        s.check("lualatex: stops (its LuaTeX can't do bitmap fonts), saying to use pdfLaTeX or XeLaTeX",
                "bbm7 exists only as Metafont sources" in web["log"] and "pdfLaTeX or XeLaTeX" in web["log"], web["log"][:300])
        s.done()


if __name__ == "__main__":
    main()
