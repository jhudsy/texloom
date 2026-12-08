#!/usr/bin/env python3
"""How long an in-browser compile takes, in headless Chromium against the real engine (tex-assets/).

For a few kinds of document (an article with BibTeX, one with biblatex and biber, Beamer slides, XeLaTeX, a long
one with TikZ), in one project: a first compile, then several compiles each after a small edit, as when typing.
Prints each compile's time (from pressing Compile to its PDF being published) and the number of TeX runs its log lists.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/bench_web_compile.py [--edits N] [kind ...]
"""

from __future__ import annotations

import functools
import re
import sys
import time

import webcheck

PARA = ("We study the problem in some depth, and give an account of what is known so far. The method is simple and "
        "its cost is low; the results are close to what one would expect from the earlier work on the subject. ")


def body(sections: int, cite: str = "") -> str:
    out = []
    for i in range(1, sections + 1):
        out.append(f"\\section{{Part {i}}}\\label{{sec:{i}}}\n")
        out.append((PARA * 4) + f"As Section~\\ref{{sec:{max(1, i - 1)}}} shows{cite}.\n\n")
        out.append(f"\\begin{{equation}}\\label{{eq:{i}}} e^{{i\\pi}} + {i} = {i + 1} \\end{{equation}}\n")
        out.append((PARA * 3) + f"See Equation~\\eqref{{eq:{i}}} and page~\\pageref{{sec:{i}}}.\n\n")
    return "".join(out)


BIB = "".join(f"@article{{ref{i}, author = {{Author, A. and Other, B.}}, title = {{A paper on topic {i}}}, "
              f"journal = {{Journal}}, year = {{{2000 + i}}}, volume = {{{i}}}, pages = {{1--10}}}}\n" for i in range(1, 9))

KINDS: dict[str, tuple[str, dict[str, str]]] = {
    "article-bibtex": ("pdflatex", {
        "main.tex": "\\documentclass{article}\n\\usepackage{amsmath}\n\\usepackage{natbib}\n\\usepackage{hyperref}\n"
                    "\\begin{document}\n\\title{A paper}\\author{Someone}\\maketitle\n\\tableofcontents\n"
                    + body(8, " \\citep{ref1,ref2}") + "\\nocite{*}\n\\bibliographystyle{plainnat}\n\\bibliography{refs}\n\\end{document}\n",
        "refs.bib": BIB}),
    "article-biber": ("pdflatex", {
        "main.tex": "\\documentclass{article}\n\\usepackage{amsmath}\n\\usepackage[style=authoryear]{biblatex}\n"
                    "\\addbibresource{refs.bib}\n\\usepackage{hyperref}\n\\begin{document}\n\\tableofcontents\n"
                    + body(8, " \\parencite{ref1,ref2}") + "\\nocite{*}\n\\printbibliography\n\\end{document}\n",
        "refs.bib": BIB}),
    "beamer": ("pdflatex", {
        "main.tex": "\\documentclass{beamer}\n\\usetheme{Madrid}\n\\begin{document}\n"
                    + "".join(f"\\section{{S{i}}}\\begin{{frame}}{{Frame {i}}}\\label{{f{i}}}\\begin{{itemize}}\\item One \\pause\\item Two, see \\ref{{f{max(1, i - 1)}}}"
                              f"\\item Three\\end{{itemize}}\\end{{frame}}\n" for i in range(1, 16)) + "\\end{document}\n"}),
    "xelatex": ("xelatex", {
        "main.tex": "\\documentclass{article}\n\\usepackage{fontspec}\n\\usepackage{amsmath}\n\\usepackage{hyperref}\n"
                    "\\begin{document}\n\\tableofcontents\n" + body(8) + "\\end{document}\n"}),
    "long-tikz": ("pdflatex", {
        "main.tex": "\\documentclass{report}\n\\usepackage{amsmath}\n\\usepackage{tikz}\n\\usepackage{hyperref}\n"
                    "\\begin{document}\n\\tableofcontents\n"
                    + "".join(f"\\chapter{{Chapter {c}}}\n" + body(6) + "\\begin{tikzpicture}\\draw (0,0) circle (1); \\foreach \\x in {1,...,20} "
                              "\\draw (\\x/5,0) -- (\\x/5,{sin(\\x*18)});\\end{tikzpicture}\n" for c in range(1, 7)) + "\\end{document}\n"}),
}


def with_engine() -> None:
    """The throwaway server serves the real engine (tex-assets/, which deploy/install.sh downloads and patches)."""
    import server.app
    if not (webcheck.ROOT / "tex-assets" / "busytex" / "busytex.wasm").exists():
        sys.exit("No tex-assets/: the in-browser engine isn't here (deploy/install.sh downloads it)")
    server.app.Settings = functools.partial(server.app.Settings, tex=webcheck.ROOT / "tex-assets")


def open_project(s: webcheck.Session):
    """A new project compiled in this browser, its engine started (that first start isn't what is measured)."""
    from texloom.crypto import Keys
    page = s.page()
    page.goto(Keys.generate().link(s.urls["texloom"]))
    page.wait_for_selector("dialog[open] button:has-text('Start')", timeout=30000)
    page.fill("dialog[open] input[placeholder='Shown to collaborators']", "Bench")
    page.locator("dialog[open] label.radio", has_text="In this browser").last.click()
    page.click("dialog[open] button:has-text('Start')")
    page.wait_for_function("() => window.__texloom?.r?.synced", timeout=60000)
    webcheck.set_files(page, {"main.tex": "\\documentclass{article}\\begin{document}Warm.\\end{document}"})
    compile_once(page)
    return page


def use(page, engine: str, files: dict[str, str]) -> None:
    """The project's files become these (others removed), compiled with this engine."""
    page.evaluate("(files) => { const r = __texloom.r; r.doc.transact(() => { for (const k of [...r.files.keys()]) if (!(k in files)) r.files.delete(k) }) }", files)
    page.evaluate("(e) => __texloom.r.meta.set('engine', e)", engine)
    webcheck.set_files(page, files)


def compile_once(page, scratch: bool = False) -> tuple[float, int, bool]:
    """Compile (from scratch: with the log's button), as a person would. Returns the seconds from the click to the PDF
    being shown, the TeX runs the log lists, and whether it made a PDF (published, errors or not)."""
    before = page.evaluate("() => { document.querySelector('.pdfinfo').textContent = ''; return __texloom.r.out.get('latest')?.at ?? 0 }")
    t0 = time.monotonic()
    if scratch:
        page.evaluate("() => document.querySelector('button.scratch').click()")
    else:
        page.get_by_role("button", name="Compile", exact=True).click()
    page.wait_for_function("(b) => (__texloom.r.out.get('latest')?.at ?? 0) !== b || /✗/.test(document.querySelector('.pdfinfo').textContent)",
                           arg=before, timeout=600000, polling=20)
    secs = time.monotonic() - t0
    try:  # a PDF made despite errors ("✗") is published a moment after it's shown
        page.wait_for_function("(b) => (__texloom.r.out.get('latest')?.at ?? 0) !== b", arg=before, timeout=5000, polling=50)
    except Exception:  # noqa: BLE001 (none: the compile made no PDF)
        pass
    ok = page.evaluate("(b) => (__texloom.r.out.get('latest')?.at ?? 0) !== b", before)
    log = page.evaluate("() => document.querySelector('pre.log')?.textContent ?? ''") if not ok else \
        page.evaluate("async () => { const r = __texloom.r; const b = await r.getBlob(r.out.get('latest').log); return new TextDecoder().decode(b) }")
    runs = len(re.findall(r"^\$ (?:pdflatex|xelatex|lualatex|luahblatex) ", log, re.MULTILINE))
    return secs, runs, ok


def main() -> None:
    args = sys.argv[1:]
    edits = 3
    if "--edits" in args:
        i = args.index("--edits")
        edits = int(args[i + 1])
        del args[i:i + 2]
    kinds = args or list(KINDS)
    with_engine()
    with webcheck.Session() as s:
        page = open_project(s)
        for kind in kinds:
            use(page, *KINDS[kind])
            times = []
            for n in range(edits + 1):
                if n:  # a small edit in the middle, as when typing
                    page.evaluate("(n) => { const t = __texloom.r.files.get('main.tex'); const s = t.toString(); "
                                  "const at = [s.indexOf('We study', s.length / 2), s.indexOf('Three', s.length / 2)].find((i) => i > 0); "
                                  "t.insert(at, 'Edit ' + n + '. ') }", n)
                times.append(compile_once(page))
            print(f"{kind:15} " + "  ".join(f"{s:5.1f}s/{r}{'' if ok else '✗'}" for s, r, ok in times), flush=True)
        print("\n(first compile, then one per edit: seconds / TeX runs; ✗ marks a failed compile)")


if __name__ == "__main__":
    main()
