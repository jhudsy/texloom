#!/usr/bin/env python3
"""EPS figures compiled in the browser: Ghostscript in WebAssembly turns each EPS figure a document uses into the PDF
epstopdf would make (web/src/eps.ts), which pdfLaTeX and LuaLaTeX include through epstopdf-base and XeLaTeX's xdvipdfmx
in the figure's place (deploy/patch-busytex.py, "EPS for xdvipdfmx"). A document with no EPS figure doesn't download
Ghostscript; one that does keeps it for offline use. A figure Ghostscript can't convert, or one that never ends, is
named in a note, and the next compile works.

Needs the TeX Live cache corpus_web_compile.py keeps (built on the first run).

    cd web && npm run build && cd ..
    uv run --extra server --with playwright --with pypdf python scripts/check_web_eps.py
"""

from __future__ import annotations

import io
import tempfile
from pathlib import Path

import webcheck
from bench_web_compile import open_project
from corpus_web_compile import compile_in_browser, put_files, summary, with_local_texlive

FIGURE = b"""%!PS-Adobe-3.0 EPSF-3.0
%%BoundingBox: 0 0 120 40
/Times-Roman findfont 18 scalefont setfont
10 14 moveto (EPSFIGURE) show
0 0 moveto 120 40 lineto stroke
showpage
"""
BROKEN = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\nnosuchoperator\n"
ENDLESS = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n{} loop\n"


def doc(figure: str) -> str:
    return "\\documentclass{article}\n\\usepackage{graphicx}\n\\begin{document}\nA figure: \\includegraphics{" + figure + "}\n\\end{document}\n"


def pdf_text(page) -> str:
    from pypdf import PdfReader
    data = page.evaluate("async () => { const r = __texloom.r; const b = await r.getBlob(r.out.get('latest').pdf); return Array.from(b instanceof Uint8Array ? b : new Uint8Array(await b.arrayBuffer())) }")
    return "".join(p.extract_text() for p in PdfReader(io.BytesIO(bytes(data))).pages)


def main() -> None:
    with_local_texlive()
    with tempfile.TemporaryDirectory() as tmp, webcheck.Session() as s:
        d = Path(tmp)
        (d / "figs").mkdir()
        for name, data in {"main.tex": doc("figs/pic").encode(), "plain.tex": doc("x").replace("\\includegraphics{x}", "no figure"),
                           "broken.tex": doc("broken.eps").encode(), "endless.tex": doc("endless").encode(),
                           "figs/pic.eps": FIGURE, "broken.eps": BROKEN, "endless.eps": ENDLESS}.items():
            (d / name).write_bytes(data if isinstance(data, bytes) else data.encode())
        files = {str(p.relative_to(d)): p for p in d.rglob("*") if p.is_file()}
        gs = lambda start: [p for p, _ in s.served[start:] if p.startswith("/assets/gs")]

        s.urls["texloom"] = s.urls["texloom"].replace("127.0.0.1", "localhost")  # (where the service worker is registered)
        page = open_project(s)
        page.wait_for_function("() => !!navigator.serviceWorker.controller", timeout=30000)
        put_files(page, files)
        start = len(s.served)
        web = compile_in_browser(page, "plain.tex", "pdflatex", 120)
        s.check("a document with no EPS figure: Ghostscript isn't downloaded", web["published"] and not gs(start), str(gs(start)))

        for engine in ("pdflatex", "lualatex", "xelatex"):
            start = len(s.served)
            web = compile_in_browser(page, "main.tex", engine, 120)
            got = summary(web["log"])
            text = pdf_text(page) if web["published"] else ""
            s.check(f"{engine}: the EPS figure converted and in the PDF", web["published"] and not got["errors"] and "EPSFIGURE" in text,
                    f"{got['errors'][:2]} {text[:80]!r}")
            if engine == "pdflatex":
                s.check("Ghostscript downloaded for it", any(p.endswith(".wasm") for p in gs(start)), str(gs(start)))
        s.check("Ghostscript kept for offline use (its own cache)",
                page.evaluate("async () => { const c = await caches.open('texloom-ghostscript'); return (await c.keys()).map((r) => new URL(r.url).pathname) }")
                == [p for p, _ in s.served if p.startswith("/assets/gs-") and p.endswith(".wasm")][:1], "")

        web = compile_in_browser(page, "broken.tex", "pdflatex", 120)
        s.check("a figure Ghostscript can't read: its error named", "Ghostscript couldn’t turn broken.eps into a PDF: Error: /undefined in nosuchoperator" in web["log"], web["log"][:300])
        web = compile_in_browser(page, "endless.tex", "pdflatex", 180)
        s.check("a figure that never ends: given up on after a minute", "Ghostscript couldn’t turn endless.eps into a PDF: no result after 60 s" in web["log"], web["log"][:300])
        web = compile_in_browser(page, "broken.tex", "pdflatex", 120)
        s.check("and Ghostscript runs again for the next compile", "Error: /undefined in nosuchoperator" in web["log"], web["log"][:300])
        s.done()


if __name__ == "__main__":
    main()
