#!/usr/bin/env python3
"""Fixes in the in-browser TeX engine (texlyre-busytex's release assets), applied after each
download and on every deploy. Each patch is idempotent and is skipped, with a warning, if
the engine's code has changed (then check whether the new release still needs it).

Usage: deploy/patch-busytex.py <tex-assets dir>
"""

import sys
from pathlib import Path

MARK = "texloom patch"

ORIGINAL = """        for (const { path, contents } of files)
            FS.writeFile(this.work_dir + '/' + basename(path), contents);
"""

# v2: biber looks for each data source the .bcf names (bib/own.bib, ../refs.bib, Bib/Own.bib)
# relative to the main file's folder, which the engine flattened away. Write each project
# file at every tail of its path, and each named data source exactly where biber will look,
# matched by path, else ignoring case, else by file name.
V2 = """        // texloom patch: bib files in folders v2 (\\addbibresource{bib/own.bib}, {../refs.bib})
        const parts_of = p => p.split('/').filter(s => s && s !== '.');
        const put = (target, contents) => {
            const abs = [];
            for (const seg of (target.startsWith('/') ? '' : this.work_dir + '/').concat(target).split('/')) {
                if (seg === '..') abs.pop(); else if (seg && seg !== '.') abs.push(seg);
            }
            let dir = '';
            for (const seg of abs.slice(0, -1)) {
                dir += '/' + seg;
                if (!FS.analyzePath(dir).exists) FS.mkdir(dir);
            }
            FS.writeFile('/' + abs.join('/'), contents);
        };
        for (const { path, contents } of files) {
            const parts = parts_of(path).filter(s => s !== '..');
            for (let i = 0; i < parts.length; i++) put(parts.slice(i).join('/'), contents);
        }
        const bcf_text = String((files.find(f => f.path === bcf_path) || {}).contents || '');
        for (const m of bcf_text.matchAll(/<bcf:datasource[^>]*>([^<]+)<\\/bcf:datasource>/g)) {
            const want = m[1].trim().replace(/&amp;/g, '&');
            const tail = parts_of(want).filter(s => s !== '..').join('/');
            const low = tail.toLowerCase(), name = basename(low);
            const ends = (p, t) => p === t || p.endsWith('/' + t);
            const f = files.find(x => ends(x.path, tail)) || files.find(x => ends(x.path.toLowerCase(), low))
                || files.find(x => basename(x.path.toLowerCase()) === name);
            if (f && f.path !== bcf_path) put(want, f.contents);
        }
"""

# Biber turns LaTeX accent macros ({\\'e}, \\v{c}) into Unicode, and the WebAssembly build gets
# the combining accents wrong: the .bbl gets stray control characters (U+0081 from \\', U+008C
# from \\v) and LaTeX stops with "Unicode character ^^c2^^8c not set up". Leave the macros to
# LaTeX instead (its font encoding typesets them; text already in UTF-8 is unaffected).
ARGV = """        const argv = [this.bin_biber, '--output-format=bbl', `--outfile=${bbl}`, '--nolog', ...verbose_args, bcf];
"""
ARGV_NODECODE = """        // texloom patch: biber accents (macros left to LaTeX: decoding them garbles the .bbl)
        const argv = [this.bin_biber, '--output-format=bbl', `--outfile=${bbl}`, '--nolog', '--decodecharsset=null', ...verbose_args, bcf];
"""

# The download's progress counted the bytes as fetch() hands them over (always decompressed) against the
# response's Content-Length, which is the compressed size when nginx sends the .gz copy (gzip_static): it went past
# 100% (issue 54). The package's own size, from its metadata, is the decompressed one: take it first.
TOTAL = """        const total = Number(headers.get('Content-Length') || packageSize);
"""
TOTAL_PACKAGE = """        // texloom patch: download size (the package's own, not a compressed response's Content-Length)
        const total = Number(packageSize || headers.get('Content-Length'));
"""

# A TeX Live file the engine lacks is fetched from the server one at a time, as TeX reaches it, with a blocking
# request inside the worker: a first compile can spend most of its time there while the page said only "Compiling…"
# (issue 55). Tell the page each one as it starts (web/src/compile.ts listens), so it can say what it's fetching.
FETCH = """              var url = endpoint + (endpoint.endsWith('/') ? '' : '/') + format + '/' + encodeURIComponent(name);
"""
FETCH_NOTICE = """              var url = endpoint + (endpoint.endsWith('/') ? '' : '/') + format + '/' + encodeURIComponent(name);
              // texloom patch: fetch notice (the page says which TeX file is being fetched)
              if (typeof WorkerGlobalScope !== 'undefined' && self instanceof WorkerGlobalScope) postMessage({ texlive_fetch: name });
"""

# TeX runs in the main file's folder, so a main file in a folder (paper/main.tex) that names files from the top of
# the project (\input{abstract} for abstract.tex, \bibliography{refs}), as Overleaf compiles, found nothing. kpathsea's
# "." in every search path (TeX's, BibTeX's, the .bst's, pictures) is TEXMFDOTDIR: the main file's folder first, then
# the project's top (texloom/paths.py project_dot_dirs does the same for latexmk). Biber finds them already (above).
ENV = """            TEXLIVE_REMOTE_ENDPOINT: ''
        };
"""
ENV_DOTDIR = """            TEXLIVE_REMOTE_ENDPOINT: '',
            // texloom patch: project top searched (a main file in a folder finds files named from the top)
            TEXMFDOTDIR: '.:' + this.project_dir
        };
"""

# The engine's pdftex.map (which XeLaTeX's xdvipdfmx reads too) was made with updmap from the release's first image,
# but files fetched from the server come from TeX Live as it is now: a font package updated since (sourcesans 3.2,
# whose fonts are now SourceSans3-…) has metrics pdfTeX finds and no map line for them, so pdfTeX looks for a bitmap
# font, can't make one ("mktexpk … fork(): Function not implemented") and stops. The server names the font maps a file's package adds
# (X-TeXLive-Maps, from TeX Live's index); fetch each once and put its lines in pdftex.map, in place of any for the same
# fonts. The bundled tree can't be written to, so the new pdftex.map is a copy in /tmp/texloom_maps, which kpathsea
# looks in first (TEXFONTMAPS, below). pdfTeX looks fonts up in it as it writes them out, at the end, so even a package
# first used on the last page is in time.
SAVED = """              if (xhr.status === 200 && xhr.response && xhr.response.byteLength > 0)
                  return KPSE_REMOTE.register(name, format, new Uint8Array(xhr.response));
"""
SAVED_MAPS = """              if (xhr.status === 200 && xhr.response && xhr.response.byteLength > 0) {
                  var saved = KPSE_REMOTE.register(name, format, new Uint8Array(xhr.response));
                  // texloom patch: font maps (a package's current maps put in pdftex.map)
                  var mapsDone = KPSE_REMOTE.texloomMaps = KPSE_REMOTE.texloomMaps || {};
                  var bundledMap = '/texlive/texmf-dist/texmf-var/fonts/map/pdftex/updmap/pdftex.map', pdftexMap = '/tmp/texloom_maps/pdftex.map';
                  var firstField = function (line) { var f = line.trim().split(/\\s+/)[0]; return f && !/^[%#*;]/.test(f) ? f : null; };
                  var toBytes = function (text) { var out = new Uint8Array(text.length); for (var i = 0; i < text.length; i++) out[i] = text.charCodeAt(i) & 255; return out; };
                  var toText = function (bytes) { var text = ''; for (var i = 0; i < bytes.length; i += 8192) text += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192)); return text; };
                  (xhr.getResponseHeader('X-TeXLive-Maps') || '').split(/\\s+/).forEach(function (map) {
                      if (!/^[A-Za-z0-9._+-]+\\.map$/.test(map) || mapsDone[map]) return;
                      mapsDone[map] = 1;
                      var req = new XMLHttpRequest();
                      req.open('GET', endpoint + (endpoint.endsWith('/') ? '' : '/') + '11/' + encodeURIComponent(map), false);
                      req.timeout = 30000;
                      req.overrideMimeType('text/plain; charset=x-user-defined');
                      try { req.send(); } catch (e) { return; }
                      if (req.status !== 200 || !req.responseText) return;
                      var lines = req.responseText.split('\\n'), fonts = {};
                      lines.forEach(function (line) { var f = firstField(line); if (f) fonts[f] = 1; });
                      try {
                          if (!FS.analyzePath(pdftexMap).exists) { try { FS.mkdir('/tmp/texloom_maps'); } catch (e) { } FS.writeFile(pdftexMap, FS.readFile(bundledMap)); }
                          var old = toText(FS.readFile(pdftexMap)).split('\\n');
                          var kept = old.filter(function (line) { var f = firstField(line); return !f || !(f in fonts); });
                          FS.writeFile(pdftexMap, toBytes(kept.join('\\n') + '\\n% ' + map + ' (texloom: as TeX Live has it now)\\n' + lines.join('\\n') + '\\n'));
                      } catch (e) { }
                  });
                  return saved;
              }
"""

# Where kpathsea looks for font maps: the updated pdftex.map above first, then as before (the trailing ":" stands for
# texmf.cnf's TEXFONTMAPS).
ENV_MAPS = """            TEXMFDOTDIR: '.:' + this.project_dir
        };
"""
ENV_MAPS_PATH = """            TEXMFDOTDIR: '.:' + this.project_dir,
            // texloom patch: font maps path (the updated pdftex.map first)
            TEXFONTMAPS: '/tmp/texloom_maps:'
        };
"""

PATCHES = [
    # (file, name, [texts it replaces], new text)
    ("busytex/busytex_biber.js", "bib files in folders v2", [ORIGINAL], V2),
    ("busytex/busytex_biber.js", "biber accents", [ARGV], ARGV_NODECODE),
    ("busytex/busytex.js", "fetch notice", [FETCH], FETCH_NOTICE),
    ("busytex/busytex.js", "font maps", [SAVED], SAVED_MAPS),
    ("busytex/busytex_pipeline.js", "project top searched", [ENV], ENV_DOTDIR),
    ("busytex/busytex_pipeline.js", "font maps path", [ENV_MAPS], ENV_MAPS_PATH),
] + [(f"busytex/texlive-{level}.js", "download size", [TOTAL], TOTAL_PACKAGE) for level in ("basic", "recommended", "extra")]


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__.strip().splitlines()[-1])
        return 2
    root = Path(sys.argv[1])
    for rel, name, olds, new in PATCHES:
        f = root / rel
        if not f.is_file():
            print(f"    busytex patch '{name}': {rel} not found, skipped")
            continue
        src = f.read_text(encoding="utf-8")
        if f"{MARK}: {name}" in src:
            continue
        old = next((o for o in olds if o in src), None)
        if old is None:
            print(f"    busytex patch '{name}': the engine's code changed, not applied (check whether it's still needed)")
            continue
        f.write_text(src.replace(old, new, 1), encoding="utf-8")
        print(f"    busytex patch applied: {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
