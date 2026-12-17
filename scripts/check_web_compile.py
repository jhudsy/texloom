#!/usr/bin/env python3
"""In-browser compiles that start from the last compile's files (.aux, .toc, .bbl, …), in headless Chromium against
the real engine (tex-assets/, deploy/patch-busytex.py "earlier files").

After an ordinary edit one TeX run is enough. After edits that move numbers, citations and pages about, or that leave a
kept file out of date (a package taken out that wrote to the .aux), the PDF reads exactly as one compiled from scratch,
with nothing unresolved. An error still makes the PDF (TeX goes on, as on a computer), marked as having errors, and
the compile after it is right again. A bibliography is made however biblatex is loaded, with biber or BibTeX.

    cd web && npm run build && cd ..
    uv run --extra server --with playwright --with pypdf python scripts/check_web_compile.py
"""

from __future__ import annotations

import io
import re

import webcheck
from bench_web_compile import compile_once, open_project, use, with_engine

PARA = "We study the problem in some depth, and give an account of what is known so far. "
BIB = "".join(f"@article{{ref{i}, author = {{Author, A.}}, title = {{A paper on topic {i}}}, journal = {{Journal}}, "
              f"year = {{{2000 + i}}}}}\n" for i in range(1, 6))


def doc(preamble: str, body: str, cls: str = "article") -> str:
    return f"\\documentclass{{{cls}}}\n{preamble}\n\\begin{{document}}\n{body}\n\\end{{document}}\n"


def sections(n: int, cite: str = "") -> str:
    return "".join(f"\\section{{Part {i}}}\\label{{sec:{i}}}\n{PARA * 6}See Section~\\ref{{sec:{n + 1 - i}}} on "
                   f"page~\\pageref{{sec:{n + 1 - i}}}{cite}.\n\n" for i in range(1, n + 1))


NATBIB = "\\usepackage{natbib}\n\\usepackage{hyperref}"
BIBTEX_BODY = "\\tableofcontents\n" + sections(6, " \\citep{ref1}") + "\\nocite{*}\\bibliographystyle{plainnat}\\bibliography{refs}"
BIBLATEX = "\\usepackage[style=authoryear]{biblatex}\n\\addbibresource{refs.bib}"
BIBLATEX_BODY = "\\tableofcontents\n" + sections(6, " \\parencite{ref1}") + "\\nocite{*}\\printbibliography"
AUXWRITE = "\\newcommand\\mything{}\n\\makeatletter\\AtBeginDocument{\\immediate\\write\\@auxout{\\string\\mything}}\\makeatother"


def text_of(page) -> str:
    """The text of the PDF on show, spaces evened out."""
    from pypdf import PdfReader
    data = page.evaluate("async () => { const r = __texloom.r; return Array.from(await r.getBlob(r.out.get('latest').pdf)) }")
    return re.sub(r"\s+", " ", " ".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(bytes(data))).pages)).strip()


def main() -> None:
    with_engine()
    with webcheck.Session() as s:
        page = open_project(s)

        def edit(old: str, new: str, file: str = "main.tex", every: bool = False) -> None:
            page.evaluate("([f, a, b, every]) => { const t = __texloom.r.files.get(f); let i = t.toString().indexOf(a); "
                          "if (i < 0) throw new Error('not found: ' + a); "
                          "do { t.delete(i, a.length); t.insert(i, b); i = t.toString().indexOf(a, i + b.length) } while (every && i >= 0) }",
                          [file, old, new, every])

        def same_as_fresh(what: str, expect: list[str] = (), runs: int | None = None) -> None:
            """Compile (with the last compile's files), then from scratch: the same PDF text, everything resolved."""
            _, n, ok = compile_once(page)
            kept = text_of(page) if ok else ""
            _, _, fresh_ok = compile_once(page, scratch=True)
            fresh = text_of(page) if fresh_ok else ""
            problems = [f"compiled: {ok} (from scratch: {fresh_ok})"] if not (ok and fresh_ok) else []
            if kept != fresh:
                at = next((i for i, (a, b) in enumerate(zip(kept, fresh)) if a != b), min(len(kept), len(fresh)))
                problems.append(f"differs from a compile from scratch at {at}: …{kept[max(0, at - 60):at + 60]}… vs …{fresh[max(0, at - 60):at + 60]}…")
            if "??" in kept or "(?)" in kept or "[?]" in kept:
                problems.append("something is unresolved (?? or [?])")
            problems += [f"missing: {e}" for e in expect if e not in kept]
            if runs is not None and n != runs:
                problems.append(f"{n} TeX runs, not {runs}")
            s.check(what, not problems, "; ".join(problems))

        # pdfLaTeX, natbib and BibTeX, hyperref, a table of contents
        use(page, "pdflatex", {"main.tex": doc(NATBIB, BIBTEX_BODY), "refs.bib": BIB})
        compile_once(page)
        edit("See Section~\\ref{sec:3}", "Edited. See Section~\\ref{sec:3}")
        same_as_fresh("an ordinary edit: one TeX run, BibTeX not run again, the same PDF", ["Edited."], runs=1)
        edit("\\section{Part 1}", "\\section{A new first part}\\label{sec:new} Forward to Section~\\ref{sec:6}.\n\\section{Part 1}")
        same_as_fresh("a section added at the start: the contents, every number and reference move, as from scratch",
                      ["1 A new first part", "Forward to Section 7"])
        edit("@article{ref1,", "@article{ref9, author = {Newcomer, N.}, title = {Fresh results}, journal = {J}, year = {2024}}\n@article{ref1,", "refs.bib")
        same_as_fresh("an entry added to the .bib: the bibliography has it", ["Fresh results"])
        edit("A paper on topic 2", "Retitled work", "refs.bib")
        same_as_fresh("an entry changed in the .bib, the same citations: the bibliography follows", ["Retitled work"])
        edit("\\citep{ref1}", "\\citep{ref1} and \\citet{ref9}")
        same_as_fresh("a new citation in the text", ["and Newcomer [2024]"])
        edit("\\usepackage{hyperref}", "")
        same_as_fresh("hyperref taken out (its lines stay in the kept .aux)")

        # an error, then the fix
        edit("Edited.", "Edited. \\undefinedmacro")
        _, _, made = compile_once(page)
        latest = page.evaluate("() => __texloom.r.out.get('latest')")
        s.check("an error: TeX goes on, the PDF is made and shown marked as having errors, as on a computer",
                made and latest.get("ok") is False and "✗" in page.locator(".pdfinfo").inner_text() and "Edited." in text_of(page),
                f"{made} {latest.get('ok')} {page.locator('.pdfinfo').inner_text()!r}")
        edit("\\undefinedmacro", "")
        same_as_fresh("fixed, the next compile is right")

        # a kept file a package no longer loaded wrote to: the error it causes isn't the author's
        use(page, "pdflatex", {"main.tex": doc(AUXWRITE, sections(3))})
        compile_once(page)
        edit("\\newcommand\\mything{}", "")
        edit("\\makeatletter\\AtBeginDocument{\\immediate\\write\\@auxout{\\string\\mything}}\\makeatother", "")
        same_as_fresh("an out-of-date kept .aux that stops TeX: compiled again without it")
        use(page, "pdflatex", {"main.tex": doc(BIBLATEX, BIBLATEX_BODY), "refs.bib": BIB})
        compile_once(page)
        edit(BIBLATEX, NATBIB)
        edit("\\printbibliography", "\\bibliographystyle{plainnat}\\bibliography{refs}")
        edit("\\parencite{ref1}", "\\citep{ref1}", every=True)
        same_as_fresh("biblatex swapped for natbib (biblatex's lines stay in the kept .aux)")

        # biblatex and biber
        use(page, "pdflatex", {"main.tex": doc(BIBLATEX, BIBLATEX_BODY), "refs.bib": BIB})
        compile_once(page)
        edit("See Section~\\ref{sec:2}", "Edited. See Section~\\ref{sec:2}")
        same_as_fresh("biblatex: an ordinary edit, one TeX run, biber not run again", ["Edited."], runs=1)
        edit("A paper on topic 3", "Another title", "refs.bib")
        same_as_fresh("biblatex: an entry changed in the .bib", ["Another title"])

        # biblatex however it's loaded (a journal's template: \RequirePackage, its options over several lines), and with
        # BibTeX as its backend; \bibliography with a space before its brace
        use(page, "pdflatex", {"main.tex": doc("\\RequirePackage[\n  style=authoryear,\n  backend=biber\n  ]{biblatex}\n\\addbibresource{refs.bib}",
                                               BIBLATEX_BODY), "refs.bib": BIB})
        same_as_fresh("biblatex by \\RequirePackage, options over several lines: biber makes the bibliography", ["A paper on topic 1"])
        use(page, "pdflatex", {"main.tex": doc("\\usepackage[backend=bibtex]{biblatex}\n\\addbibresource{refs.bib}", BIBLATEX_BODY), "refs.bib": BIB})
        same_as_fresh("biblatex with backend=bibtex: BibTeX makes the bibliography", ["A paper on topic 1"])
        use(page, "pdflatex", {"main.tex": doc(NATBIB, BIBTEX_BODY.replace("\\bibliography{refs}", "\\bibliography {refs}")), "refs.bib": BIB})
        same_as_fresh("\\bibliography {refs}, a space before the brace: BibTeX runs", ["A paper on topic 1"])

        # a bibliography that can't be made (biber finds no .bib): TeX runs on, so references settle, and its log is kept
        use(page, "pdflatex", {"main.tex": doc("\\usepackage{biblatex}\n\\addbibresource{missing.bib}", sections(4, " \\cite{ref1}") + "\\printbibliography")})
        _, _, made = compile_once(page, scratch=True)
        latest = page.evaluate("() => __texloom.r.out.get('latest')")
        text = text_of(page) if made else ""
        log = page.evaluate("async () => { const r = __texloom.r; return new TextDecoder().decode(await r.getBlob(r.out.get('latest').log)) }") if made else ""
        s.check("biber fails: the PDF is made, marked as having errors, its references resolved, TeX's own log kept",
                made and latest.get("ok") is False and "??" not in text and "Output written on main.pdf" in log,
                f"{made} {latest.get('ok')} {'??' in text} {'Output written on main.pdf' in log}")

        # arXiv's way: the project brings its .bbl and no .bib, which is used as it is (BibTeX would make it empty)
        bbl = ("\\begin{thebibliography}{1}\n\\bibitem[Given(2020)]{ref1} A.~Given.\n\\newblock A reference given in the .bbl.\n"
               "\\newblock {\\em Journal}, 2020.\n\\end{thebibliography}\n")
        notes = "\\newwrite\\notes\\immediate\\openout\\notes=\\jobname Notes.bib\\immediate\\write\\notes{@CONTROL{x}}\\immediate\\closeout\\notes"
        use(page, "pdflatex", {"main.tex": doc(NATBIB + "\n" + notes, sections(3, " \\citep{ref1}") + "\\bibliographystyle{plainnat}\\bibliography{refs}"),
                               "main.bbl": bbl})
        compile_once(page)  # it writes mainNotes.bib, as revtex does, given back with the next compile's files
        edit("\\section{Part 1}", "\\section{Prologue}\\label{sec:pro} See Section~\\ref{sec:3}.\n\\section{Part 1}")  # so TeX runs again
        same_as_fresh("a .bbl the project brings, with no .bib: used as it is (a .bib the compile wrote doesn't count)",
                      ["A reference given in the .bbl", "Given, 2020", "1 Prologue"])

        # an index, chapters in their own files (each with its own .aux, in a folder)
        use(page, "pdflatex", {
            "main.tex": doc("\\usepackage{makeidx}\\makeindex", "\\tableofcontents\\include{ch/one}\\include{ch/two}\\printindex", "report"),
            "ch/one.tex": "\\chapter{One}\\label{ch:one}\\index{alpha}" + PARA * 8 + "See Chapter~\\ref{ch:two}.",
            "ch/two.tex": "\\chapter{Two}\\label{ch:two}\\index{gamma}" + PARA * 8 + "See Chapter~\\ref{ch:one}."})
        compile_once(page)
        edit("\\chapter{One}", "\\chapter{Zero}\\label{ch:zero}\\index{beta}" + PARA * 8 + "\\chapter{One}", "ch/one.tex")
        same_as_fresh("a chapter added in an \\include'd file, with an index entry: numbers and the index follow",
                      ["See Chapter 3", "beta"])

        # XeLaTeX
        use(page, "xelatex", {"main.tex": doc("\\usepackage{fontspec}", "\\tableofcontents\n" + sections(5))})
        compile_once(page)
        edit("\\section{Part 1}", "\\section{Prologue}\n\\section{Part 1}")
        same_as_fresh("XeLaTeX: a section added at the start", ["1 Prologue"])

        # LuaLaTeX
        use(page, "lualatex", {"main.tex": doc("\\usepackage{hyperref}", "\\tableofcontents\n" + sections(5))})
        compile_once(page)
        edit("See Section~\\ref{sec:2}", "Edited. See Section~\\ref{sec:2}")
        same_as_fresh("LuaLaTeX: an ordinary edit, one TeX run", ["Edited."], runs=1)
        edit("\\section{Part 1}", "\\section{Prologue}\n\\section{Part 1}")
        same_as_fresh("LuaLaTeX: a section added at the start", ["1 Prologue"])
        s.done()


if __name__ == "__main__":
    main()
