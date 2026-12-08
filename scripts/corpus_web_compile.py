#!/usr/bin/env python3
"""Real documents compiled in the browser, with TeX Live on this computer as the reference: which ones fail in the
browser only, and why.

The documents (none of them are in the repo):
  - the samples and templates people submit with (acmart, IEEEtran, elsarticle, llncs, amsart, AASTeX, REVTeX, …)
    and heavy package documentation (the TikZ manual, beamer's guide, biblatex's examples, tcolorbox, memoir, …),
    from the local TeX Live's doc folder;
  - with --arxiv N, the sources of the N newest papers in each of a few arXiv categories, downloaded once.
The browser's engine gets TeX Live files from a local server that fetches packages on demand, as production does
(server/texlive.py), into a cache kept between runs. Nothing goes to production. The reference is latexmk with the
engine the browser used (no rc files, no shell escape: arXiv sources aren't ours).

    cd web && npm run build && cd ..
    uv run --extra server --with playwright python scripts/corpus_web_compile.py [--only TEXT[,TEXT…]] [--arxiv N] [--arxiv-only]
        [--again | --redo VERDICT,…] [--no-reference | --fresh-reference]

Results go to $TEXLOOM_CORPUS (default ~/.cache/texloom-corpus)/results.json, one entry per document, written as each
finishes: a second run skips documents already there (--again redoes them; --redo "BROWSER ONLY,fails both" those
with these verdicts). TeX on this computer's result is kept from the last run (--fresh-reference runs it again). The
table at the end lists the
browser-only failures first, with their errors and the files TeX couldn't find.
"""

from __future__ import annotations

import base64
import functools
import gzip
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import webcheck
from bench_web_compile import open_project

CACHE = Path(os.environ.get("TEXLOOM_CORPUS", Path.home() / ".cache" / "texloom-corpus"))
RESULTS = CACHE / "results.json"
DOC = Path(subprocess.run(["kpsewhich", "-var-value", "TEXMFDIST"], capture_output=True, text=True).stdout.strip() or "/nonexistent") / "doc"
ROOTS = [  # under the local TeX Live's doc folder: every document in them (a .tex with \documentclass and \begin{document})
    "latex/acmart/samples", "latex/IEEEtran", "latex/elsarticle", "latex/llncs", "latex/amscls", "latex/aastex",
    "latex/revtex", "latex/biblatex/examples", "latex/beamer", "generic/pgf", "latex/memoir", "latex/tcolorbox",
    "latex/pgfplots", "latex/moderncv", "latex/exam", "latex/tikzposter", "latex/beamerposter", "latex/algorithm2e",
    "latex/tikz-cd", "latex/circuitikz", "latex/chemfig", "latex/fontspec", "latex/polyglossia", "latex/koma-script-examples",
]
ARXIV = ["math.AG", "math.PR", "cs.LG", "cs.LO", "cs.AI", "hep-th", "astro-ph.GA", "cond-mat.str-el", "quant-ph", "stat.ME",
         "q-bio.NC", "econ.TH", "physics.optics", "eess.SY"]
SKIP = re.compile(r"(?i)(^readme|\.(log|aux|out|toc|lof|lot|blg|fls|fdb_latexmk|synctex\.gz|zip|tar\.gz|tar\.bz2|tgz|html|md)$|^makefile$)")
MAX_FILE, MAX_GROUP = 10 << 20, 40 << 20
DOCUMENT = re.compile(r"^[^%\n]*\\documentclass", re.M)
MAGIC = re.compile(r"^%\s*!\s*TE?X\s+(?:TS-)?program\s*=\s*(\w+)", re.M | re.I)


ROOT = re.compile(r"^[ \t]*%[ \t]*![ \t]*tex[ \t]+root[ \t]*=[ \t]*(\S(?:.*\S)?)", re.I | re.M)


def documents_in(text: str, name: str = "") -> bool:
    """A document: \\documentclass and \\begin{document}, and no `% !TeX root` naming another file (a chapter whose
    examples show a \\documentclass, as in tcolorbox's manual: the web app compiles the root)."""
    root = ROOT.search(text[:4000])
    if root and Path(root.group(1)).name != name:
        return False
    return bool(DOCUMENT.search(text)) and "\\begin{document}" in text


def read(p: Path) -> str:
    return p.read_bytes().decode("utf-8", "replace")


# --- the corpus: groups of files (a folder), each with the documents to compile in it ---------------------------------
def group_files(folder: Path) -> dict[str, Path]:
    """The folder's files (and its subfolders'), by path inside it, without build leftovers and the PDFs its documents
    make (other PDFs are figures)."""
    out: dict[str, Path] = {}
    stems = {p.with_suffix("") for p in folder.rglob("*.tex")}
    total = 0
    for p in sorted(folder.rglob("*")):
        if not p.is_file() or SKIP.search(p.name) or p.stat().st_size > MAX_FILE or any(x.startswith(".") for x in p.relative_to(folder).parts):
            continue
        if p.suffix.lower() == ".pdf" and p.with_suffix("") in stems:
            continue
        total += p.stat().st_size
        if total > MAX_GROUP:
            break
        out[p.relative_to(folder).as_posix()] = p
    return out


def tex_live_groups() -> list[tuple[str, Path, list[str]]]:
    groups = []
    for root in ROOTS:
        base = DOC / root
        if not base.is_dir():
            print(f"(no {root} in this TeX Live)")
            continue
        for folder in sorted({p.parent for p in base.rglob("*.tex")}):
            mains = [p.name for p in sorted(folder.glob("*.tex")) if documents_in(read(p), p.name)]
            if mains:
                groups.append((f"texlive/{folder.relative_to(DOC).as_posix()}", folder, mains))
    return groups


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "texloom-corpus-test/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def arxiv_groups(n: int) -> list[tuple[str, Path, list[str]]]:
    """The newest n papers per category (asked once; later runs use what's downloaded), their sources unpacked into the
    cache. Each paper is compiled with the main file the web app picks (detectMain), as a person's upload would be."""
    root = CACHE / "arxiv"
    listed = root / "ids.json"
    ids: dict[str, list[str]] = json.loads(listed.read_text()) if listed.exists() else {}
    for cat in ARXIV:
        if len(ids.get(cat, [])) >= n:
            continue
        feed = ET.fromstring(fetch(f"https://export.arxiv.org/api/query?search_query=cat:{cat}&sortBy=submittedDate&sortOrder=descending&max_results={n}"))
        ids[cat] = [e.findtext("{http://www.w3.org/2005/Atom}id").rsplit("/abs/", 1)[1] for e in feed.iter("{http://www.w3.org/2005/Atom}entry")]
        root.mkdir(parents=True, exist_ok=True)
        listed.write_text(json.dumps(ids, indent=1))
        time.sleep(3)  # arXiv asks for no more than one request every 3 seconds
    groups = []
    for cat, papers in ids.items():
        for pid in papers[:n]:
            folder = root / pid.replace("/", "_")
            if not folder.exists():
                try:
                    unpack(fetch(f"https://arxiv.org/e-print/{pid}"), folder)
                except Exception as e:  # noqa: BLE001 (a paper without sources, a network error: skipped)
                    print(f"arXiv {pid}: {e}")
                    continue
                finally:
                    time.sleep(3)
            pick = detect_main(folder)
            if pick:
                groups.append((f"arxiv/{cat}/{pid}", folder, [pick]))
    return groups


def detect_main(folder: Path) -> str | None:
    """The file the web app compiles when none is chosen (web/src/projectfiles.ts detectMain): main.tex, else the
    shallowest .tex, then by name, that has \\documentclass in it."""
    tex = sorted((p.relative_to(folder).as_posix() for p in folder.rglob("*.tex")),
                 key=lambda p: (p != "main.tex", p.count("/"), p))
    return next((p for p in tex if "\\documentclass" in read(folder / p)), None)


def real_main(folder: Path) -> str | None:
    """The document a person means: a .tex that is one (\\documentclass outside a comment, \\begin{document}), the
    biggest if several."""
    docs = [p for p in folder.rglob("*.tex") if documents_in(read(p), p.name)]
    return max(docs, key=lambda p: p.stat().st_size).relative_to(folder).as_posix() if docs else None


def unpack(data: bytes, folder: Path) -> None:
    """A paper's e-print: a gzipped tar of its files, or one gzipped .tex (or a PDF only: nothing to compile)."""
    tmp = folder.with_name(folder.name + ".part")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    raw = gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data
    try:
        with tarfile.open(fileobj=io.BytesIO(raw)) as t:
            t.extractall(tmp, filter="data")  # nothing outside the folder, no links out, no devices
    except tarfile.TarError:
        if raw.startswith(b"%PDF"):
            raise ValueError("PDF only") from None
        (tmp / "main.tex").write_bytes(raw)
    tmp.rename(folder)


# --- the browser --------------------------------------------------------------------------------------------------
def with_local_texlive() -> None:
    """The throwaway server serves the real engine and TeX Live files on demand from the cache (built here once)."""
    import server.app
    import server.texlive
    if not (webcheck.ROOT / "tex-assets" / "busytex" / "busytex.wasm").exists():
        sys.exit("No tex-assets/: the in-browser engine isn't here (npm run download-tex in web/, then deploy/patch-busytex.py tex-assets)")
    tl = CACHE / "texlive"
    meta = json.loads((tl / "repo.json").read_text()) if (tl / "repo.json").exists() else {}
    if not (tl / "index.db").exists() or meta.get("image") != server.texlive.IMAGE:  # (another release's image: built again)
        tl.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, "-m", "server.cli", "--texlive", str(tl), "--texlive-init"], check=True, cwd=webcheck.ROOT)
    server.texlive.INSTALLS_PER_ADDRESS = 100000  # every request is from this computer: no per-address limit
    server.texlive.INSTALL_BYTES_PER_ADDRESS = 1 << 50
    server.app.Settings = functools.partial(server.app.Settings, tex=webcheck.ROOT / "tex-assets", texlive=tl, texlive_max=8 << 30)


def put_files(page, files: dict[str, Path]) -> None:
    """The project's files become these, text or binary as the app takes them (as_text: the same rule as isText in
    web/src/projectfiles.ts, a Latin-1 .tex converted)."""
    from texloom.folderrules import as_text, lf
    text, binary = {}, {}
    for name, p in files.items():
        data = p.read_bytes()
        t = as_text(name, data)
        if t is not None:
            text[name] = lf(t)
        else:
            binary[name] = base64.b64encode(data).decode()
    page.evaluate("""() => { const r = __texloom.r; r.meta.delete('main'); r.meta.delete('engine')
      r.doc.transact(() => { for (const k of [...r.files.keys()]) r.files.delete(k); for (const k of [...r.bin.keys()]) r.bin.delete(k) }) }""")
    webcheck.set_files(page, text)
    page.evaluate("""async (files) => { const r = __texloom.r
      for (const [k, b64] of Object.entries(files)) { const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))
        const h = await r.putBlob(bytes); r.bin.set(k, { h, size: bytes.length }) } }""", binary)


def compile_in_browser(page, main: str, engine: str | None, timeout: float) -> dict:
    """Compile `main` (or the web app's own pick, if ""), as a person would: open it, press Compile."""
    page.evaluate("([m, e]) => { const r = __texloom.r; if (m) { r.meta.set('main', m); __texloom.open(m) } if (e) r.meta.set('engine', e); else r.meta.delete('engine') }", [main, engine or ""])
    page.wait_for_timeout(300)
    before = page.evaluate("() => { document.querySelector('.pdfinfo').textContent = ''; return __texloom.r.out.get('latest')?.at ?? 0 }")
    t0 = time.monotonic()
    page.get_by_role("button", name="Compile", exact=True).click()
    page.wait_for_function("(b) => (__texloom.r.out.get('latest')?.at ?? 0) !== b || /✗/.test(document.querySelector('.pdfinfo').textContent)",
                           arg=before, timeout=timeout * 1000, polling=100)
    secs = time.monotonic() - t0
    try:  # a PDF made despite errors ("✗") is published a moment after it's shown
        page.wait_for_function("(b) => (__texloom.r.out.get('latest')?.at ?? 0) !== b", arg=before, timeout=5000, polling=50)
    except Exception:  # noqa: BLE001 (none: the compile made no PDF)
        pass
    published = page.evaluate("(b) => (__texloom.r.out.get('latest')?.at ?? 0) !== b", before)
    log = page.evaluate("async () => { const r = __texloom.r; const b = await r.getBlob(r.out.get('latest').log); return new TextDecoder().decode(b) }") \
        if published else page.evaluate("() => document.querySelector('pre.log')?.textContent ?? document.querySelector('.pdfinfo')?.textContent ?? ''")
    return {"published": published, "secs": round(secs, 1), "log": log, "info": page.evaluate("() => document.querySelector('.pdfinfo')?.textContent ?? ''")}


# --- reading a log -------------------------------------------------------------------------------------------------
def last_tex_run(log: str) -> str:
    """As web/src/latexlog.ts lastTexRun: the last TeX run of a log listing several ($ command lines)."""
    runs = re.split(r"^(?=\$ )", log, flags=re.M)
    tex = [i for i, r in enumerate(runs) if re.match(r"\$ \S*latex\s", r)]
    return runs[tex[-1]] if tex else log


def summary(log: str) -> dict:
    last = last_tex_run(log)
    pages = re.findall(r"Output written on .*?\((\d+) pages?", last.replace("\n", ""))
    errors = [line.strip() for line in last.splitlines() if line.startswith(("! ", "!pdfTeX error", "!LuaTeX error")) or re.match(r"^\S+:\d+: ", line)]
    missing = sorted(set(re.findall(r"(?:File|file) `([^']+)' not found|I can't find file `([^']+)'", log)) - {("", "")})
    return {"pages": int(pages[-1]) if pages else 0, "errors": errors[:8], "n_errors": len(errors),
            "missing": sorted({a or b for a, b in missing}), "fatal": "Fatal error occurred" in last or "Emergency stop" in last}


def engine_of(log: str) -> str | None:
    m = re.search(r"^\$ (\S*?)(?:pdflatex|xelatex|lualatex|luahblatex)\b", log, re.M)
    return re.search(r"(pdflatex|xelatex|lualatex|luahblatex)", m.group(0)).group(1) if m else None


def main_of(log: str) -> str | None:
    m = re.search(r"^\$ \S*latex\s.*?(\S+\.tex)\s*$", log, re.M)
    return m.group(1) if m else None


# --- the reference ---------------------------------------------------------------------------------------------------
def reference(folder: Path, files: dict[str, Path], main: str, engine: str, timeout: float) -> dict:
    flag = {"pdflatex": "-pdf", "xelatex": "-pdfxe", "lualatex": "-pdflua", "luahblatex": "-pdflua"}.get(engine, "-pdf")
    with tempfile.TemporaryDirectory() as tmp:
        for name, p in files.items():
            (Path(tmp) / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, Path(tmp) / name)
        t0 = time.monotonic()
        try:
            subprocess.run(["latexmk", "-norc", flag, "-f", "-interaction=nonstopmode", "-no-shell-escape", main],
                           cwd=tmp, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"ok": False, "timeout": True, "pages": 0, "errors": ["(timed out)"], "n_errors": 1, "missing": []}
        log_file = Path(tmp) / Path(main).with_suffix(".log")
        out = summary(log_file.read_text(errors="replace") if log_file.exists() else "")
        out["pdf"] = (Path(tmp) / Path(main).with_suffix(".pdf")).exists()
        out["ok"] = out["pdf"] and not out["n_errors"]
        out["secs"] = round(time.monotonic() - t0, 1)
        return out


def verdict(web: dict, ref: dict | None) -> str:
    """Whether the browser made the PDF TeX on this computer makes. TeX goes on past errors in both (latexmk -f;
    the engine's "errors carry on" patch), so a PDF with errors counts; more errors than here is told apart."""
    web_pdf = web["published"] and web["pages"] > 0
    ref_pdf = bool(ref and ref["pdf"] and ref["pages"])
    if not web_pdf:
        return "BROWSER ONLY" if ref_pdf else "fails both" if ref else "browser fails"
    if not ref_pdf:
        return "ok (local fails)" if ref else ("ok" if not web["n_errors"] else "ok, with errors")
    if abs(web["pages"] - ref["pages"]) > max(1, ref["pages"] // 20):
        return "pages differ"
    return "more errors" if web["n_errors"] > ref["n_errors"] else "ok"


# --- the run ---------------------------------------------------------------------------------------------------------
def main() -> None:
    args = sys.argv[1:]
    only = args[args.index("--only") + 1] if "--only" in args else ""
    arxiv = int(args[args.index("--arxiv") + 1]) if "--arxiv" in args else 0
    again, with_ref, fresh_ref = "--again" in args, "--no-reference" not in args, "--fresh-reference" in args
    timeout = 900.0
    CACHE.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict] = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    groups = ([] if "--arxiv-only" in args else tex_live_groups()) + (arxiv_groups(arxiv) if arxiv else [])
    redo = set(args[args.index("--redo") + 1].split(",")) if "--redo" in args else set()
    todo = [(g, folder, m) for g, folder, mains in groups for m in mains if any(o in f"{g}/{m}" for o in only.split(",")) and (
            again or f"{g}/{m}".rstrip("/") not in results or results[f"{g}/{m}".rstrip("/")]["verdict"] in redo)]
    print(f"{len(todo)} documents to compile ({len(results)} done before)", flush=True)
    if not todo:
        return report(results)
    with_local_texlive()
    with webcheck.Session() as s:
        page = open_project(s)
        loaded = None
        for n, (g, folder, main) in enumerate(todo, 1):
            key = f"{g}/{main}".rstrip("/")
            files = group_files(folder)
            if loaded != folder:
                put_files(page, files)
                loaded = folder
            text = read(folder / main) if main else ""
            magic = MAGIC.search(text)
            engine = magic.group(1).lower() if magic else ("xelatex" if "xelatex" in main else "lualatex" if "lualatex" in main else None)
            start = len(s.served)
            try:
                web = compile_in_browser(page, main, engine, timeout)
            except Exception as e:  # noqa: BLE001 (a compile that never ends: start again in a new page)
                web = {"published": False, "secs": timeout, "log": f"(no result: {type(e).__name__})", "info": ""}
                page.close()
                page, loaded = open_project(s), None
            fetched = [p for p, st in s.served[start:] if p.startswith("/texlive/")]
            web.update(summary(web["log"]), fetched=len(fetched),
                       not_served=sorted({p.rsplit("/", 1)[1] for p, st in s.served[start:] if p.startswith("/texlive/") and st == 404})[:40])
            used_engine = engine_of(web["log"]) or engine or "pdflatex"
            used_main = main or main_of(web["log"]) or ""
            before = results.get(key, {})
            if with_ref and used_main and not fresh_ref and before.get("ref") and (before["main"], before["engine"]) == (used_main, used_engine):
                ref = before["ref"]  # TeX on this computer gives what it gave before
            else:
                ref = reference(folder, files, used_main, used_engine, timeout) if with_ref and used_main else None
            meant = real_main(folder) if g.startswith("arxiv/") else main
            results[key] = {"engine": used_engine, "main": used_main, "magic": bool(magic), "meant": meant, "verdict": verdict(web, ref),
                            "web": {k: v for k, v in web.items() if k != "log"}, "ref": ref}
            (CACHE / "logs").mkdir(exist_ok=True)
            (CACHE / "logs" / (re.sub(r"[^\w.-]+", "_", key) + ".log")).write_text(web["log"])
            RESULTS.write_text(json.dumps(results, indent=1))
            r = results[key]
            print(f"[{n}/{len(todo)}] {r['verdict']:16} {key}  ({used_engine}, {web['secs']}s, {web['pages']}p"
                  + (f" vs {ref['pages']}p local" if ref else "") + (f", {len(fetched)} files fetched" if fetched else "") + ")", flush=True)
    report(results)


def report(results: dict[str, dict]) -> None:
    order = ["BROWSER ONLY", "browser fails", "more errors", "pages differ", "fails both", "ok, with errors", "ok (local fails)", "ok"]
    counts = {v: sum(r["verdict"] == v for r in results.values()) for v in order}
    print("\n" + ", ".join(f"{n} {v}" for v, n in counts.items() if n))
    for key, r in sorted(results.items(), key=lambda kv: order.index(kv[1]["verdict"])):
        if r["verdict"] not in ("BROWSER ONLY", "browser fails", "more errors", "pages differ"):
            continue
        w = r["web"]
        print(f"\n{r['verdict']}: {key} ({r['engine']}{', magic comment' if r['magic'] else ''})")
        if r.get("meant") and r["meant"] != r["main"]:
            print(f"  compiled {r['main']}, but the document is {r['meant']}")
        print(f"  browser: {w['pages']} pages, {w['n_errors']} errors" + (f"; local: {r['ref']['pages']} pages" if r["ref"] else ""))
        for e in w["errors"][:4]:
            print(f"    {e[:160]}")
        if w["missing"]:
            print(f"  not found: {', '.join(w['missing'][:10])}")
        if w["not_served"]:
            print(f"  asked of the server, none there: {', '.join(w['not_served'][:15])}")
    print(f"\nlogs: {CACHE / 'logs'}")


if __name__ == "__main__":
    main()
