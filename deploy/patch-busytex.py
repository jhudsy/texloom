#!/usr/bin/env python3
"""Fixes in the in-browser TeX engine (texlyre-busytex's release assets), applied after each
download and on every deploy. Each patch is idempotent. One that no longer fits the engine's code
(a new release changed what it replaces) stops with an error, and deploy/install.sh with it: update
the patch for the new release (DESIGN.md, "Moving to a new TeX Live release"), or drop it if the
release fixed the problem itself.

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

# markdown.sty does \input markdown/markdown: a name with a folder in it, which the engine never asked the server
# for (it took any '/' for a path of its own). The server finds such a name in a folder ending so (server/texlive.py);
# the engine keeps what it fetched under a flattened name already (KPSE_REMOTE.pathFor). Names from the top of the
# file system, or with a part starting with a dot (.., .git), are still not asked for.
REMOTE_NAME = """          if (!name || name.indexOf('/') !== -1 || name.length > 255) return 0;
"""
REMOTE_NAME_FOLDERS = """          // texloom patch: names with folders
          if (!name || name.length > 255 || name.split('/').some(function (p) { return !p || p.charAt(0) === '.'; })) return 0;
"""

# A file TeX can't find in the project was asked of the server by name: a figure graphicx looks for with each extension
# (figs/transistor.pdf, .png, .jpg…), a file \input before it is written, a class a co-author has and you don't. The
# server should see nothing of a project, its files' names included. It lists every name TeX Live has (server/texlive.py
# names.txt, fetched once, cached like the files); the engine asks only for a name whose last part is one of them, alone
# or with an extension (the server tries the format's ones), and a bitmap font only if TeX Live has its font. Asking
# for a hash of the name instead would hide nothing: names are easy to guess, and the server would have to know every
# hash it answers for. If the list can't be had, nothing is asked for (tried again after a minute).
FETCH_START = """              var endpoint = Module.ENV['TEXLIVE_REMOTE_ENDPOINT'];
              if (!endpoint) return null;
"""
FETCH_KNOWN = """              var endpoint = Module.ENV['TEXLIVE_REMOTE_ENDPOINT'];
              if (!endpoint) return null;
              // texloom patch: TeX Live's names only (a project's own file names never reach the server)
              var known = KPSE_REMOTE.texloomNames;
              if (!Array.isArray(known) && !(known && Date.now() - known.failed < 60000)) {
                  var list = new XMLHttpRequest();
                  list.open('GET', endpoint + (endpoint.endsWith('/') ? '' : '/') + 'names.txt', false);
                  list.timeout = 60000;
                  try { list.send(); } catch (e) { }
                  known = KPSE_REMOTE.texloomNames = list.status === 200 && list.responseText ? list.responseText.split('\\n') : { failed: Date.now() };
              }
              if (!Array.isArray(known)) return null;
              var first = function (x) { var lo = 0, hi = known.length; while (lo < hi) { var mid = (lo + hi) >> 1; if (known[mid] < x) lo = mid + 1; else hi = mid; } return known[lo] || ''; };
              var stem = format === 1 ? name.replace(/\\.\\d+pk$/, '') : name.slice(name.lastIndexOf('/') + 1);
              if (first(stem) !== stem && first(stem + '.').lastIndexOf(stem + '.', 0) !== 0) {
                  KPSE_REMOTE.misses[format + '/' + name] = 1;
                  return null;
              }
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

PASSES = """        let exit_code = 0;
        let last_log = '';

        ({ exit_code, log: last_log } = run(initial, this.error_messages_fatal));

        if (exit_code == 0 && bibtex) {
            if (bib_backend == 'biber' && this.biber != null)
                exit_code = await this._run_biber(FS, tex_path, files, verbose_args_for('biber'), logs);
            else
                ({ exit_code } = run(bibtex8_cmd, this.error_messages_fatal));

            if (exit_code == 0 && this.read_all_text(FS, bbl_path).trim() == '') {
                this.print('$ # bibtex found no citation commands, skipping extra passes');
                bibtex = false;
            }
        }

        const makeindex_enabled = makeindex === null ? true : makeindex;
        let makeindex_active = makeindex_enabled && exit_code == 0 && FS.analyzePath(idx_path).exists && this.read_all_text(FS, idx_path).trim() != '';
        if (makeindex_active) {
            ({ exit_code } = run(makeindex_cmd, this.error_messages_fatal));
            if (exit_code == 0 && this.read_all_text(FS, ind_path).trim() == '') {
                this.print('$ # makeindex produced no index entries, skipping extra passes');
                makeindex_active = false;
            }
        } else if (makeindex === false) {
            this.print('$ # makeindex disabled by caller');
        }

        const rerun_enabled = rerun === null ? true : rerun;
        if (exit_code == 0) {
            if (rerun_enabled) {
                for (let pass = 0; pass < this.max_tex_passes; pass++) {
                    const is_last_pass = pass === this.max_tex_passes - 1;
                    const cmd = is_last_pass ? final_cmd : nonfinal;
                    const error_messages = is_last_pass ? this.error_messages_all : this.error_messages_fatal;

                    ({ exit_code, log: last_log } = run(cmd, error_messages));

                    if (exit_code != 0)
                        break;

                    if (!this._needs_rerun(last_log)) {
                        if (cmd !== final_cmd) {
                            ({ exit_code, log: last_log } = run(final_cmd, this.error_messages_all));
                        }
                        break;
                    }
                }
            } else {
                this.print('$ # rerun disabled by caller, running final pass only');
                // ({ exit_code, log: last_log } = run(final_cmd, this.error_messages_all));
            }
        }

"""

PASSES_KEPT = r"""        let exit_code = 0;
        let last_log = '';

        // texloom patch: earlier files v1. The caller may give the last compile's .aux, .toc, .bbl, … with the project
        // (rerun = { kept: [their paths] }), so one TeX run is usually enough. TeX runs again while a file it reads back
        // changed (or the log asks), BibTeX/biber only when the citations or the bibliography files changed, and an error
        // inside a kept file starts again without them. Clean compiles stop as soon as nothing changes too.
        const kept = rerun && typeof rerun === 'object' && Array.isArray(rerun.kept) ? new Set(rerun.kept) : new Set();
        const sources = new Set(files.filter(f => f.contents != null && !kept.has(f.path)).map(f => f.path));
        this.texloom_sources = sources; // read_project_files leaves them out: the caller has them
        const key_path = tex_path.replace('.tex', '.texloom-bib');
        const not_reread = /\.(pdf|log|synctex|synctex\.gz|xdv|dvi|blg|ilg|fls|texloom-bib)$/i;
        const written = () => { // the files TeX made, which it may read back
            const out = new Map();
            const walk = d => {
                for (const n of FS.readdir(d)) {
                    if (n === '.' || n === '..') continue;
                    const f = PATH.join(d, n);
                    if (FS.isDir(FS.stat(f).mode)) walk(f);
                    else if (!sources.has(f.slice(this.project_dir.length + 1)) && !not_reread.test(n)) out.set(f, FS.readFile(f));
                }
            };
            walk(this.project_dir);
            return out;
        };
        const same = (a, b) => a.size === b.size && [...a].every(([k, v]) => { const w = b.get(k); return w != null && w.length === v.length && w.every((x, i) => x === v[i]); });
        const asks_rerun = log => ['Rerun to get', 'Rerun LaTeX', 'Label(s) may have changed', 'run LaTeX again', 'Please rerun LaTeX'].some(p => log.includes(p));
        const text_of = c => typeof c === 'string' ? c : new TextDecoder().decode(c);
        const bib_key = async () => { // what the bibliography is made from: the citations and styles TeX wrote, and the .bib/.bst files
            const parts = [bib_backend];
            if (bib_backend == 'biber')
                parts.push(FS.analyzePath(tex_path.replace('.tex', '.bcf')).exists ? this.read_all_text(FS, tex_path.replace('.tex', '.bcf')) : '');
            else
                for (const [p, v] of written()) if (p.endsWith('.aux')) parts.push(p, ...text_of(v).split('\n').filter(l => /^\\(citation|bibdata|bibstyle)\{/.test(l)));
            for (const f of files) if (f.contents != null && /\.(bib|bst)$/i.test(f.path)) parts.push(f.path, text_of(f.contents));
            const all = new TextEncoder().encode(parts.join('\n'));
            if (!(self.crypto && crypto.subtle)) return String(all.length) + ':' + parts.join('\n').slice(0, 100000);
            return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', all)), b => b.toString(16).padStart(2, '0')).join('');
        };
        const error_in_kept = log => { // was the first error raised while TeX read a kept file (one a package no longer loaded wrote to, say)?
            const e = log.search(/^! /m);
            if (e < 0) return false;
            const before = log.slice(0, e);
            for (const p of kept) {
                const name = p.slice(p.lastIndexOf('/') + 1);
                const at = before.lastIndexOf(name);
                if (at < 0) continue;
                let depth = 1;
                for (let i = at; i < before.length && depth > 0; i++) depth += before[i] == '(' ? 1 : before[i] == ')' ? -1 : 0;
                if (depth > 0) return true;
            }
            return false;
        };
        const makeindex_enabled = makeindex === null ? true : makeindex;
        const max_runs = rerun === false ? 1 : this.max_tex_passes + 1;
        const passes = async () => {
            let code = 0, log = '', bib_checked = !bibtex;
            for (let pass = 0; pass < max_runs; pass++) {
                const before = written();
                ({ exit_code: code, log } = run(final_cmd, this.error_messages_all));
                if (code != 0) break;
                if (!bib_checked) {
                    bib_checked = true;
                    const key = await bib_key();
                    if (key !== this.read_all_text(FS, key_path) || !FS.analyzePath(bbl_path).exists || /Please \(re\)run (Biber|BibTeX)/.test(log)) {
                        if (bib_backend == 'biber' && this.biber != null)
                            code = await this._run_biber(FS, tex_path, files, verbose_args_for('biber'), logs);
                        else
                            ({ exit_code: code } = run(bibtex8_cmd, this.error_messages_fatal));
                        if (code != 0) break;
                        FS.writeFile(key_path, key);
                    }
                }
                if (makeindex_enabled && FS.analyzePath(idx_path).exists && this.read_all_text(FS, idx_path).trim() != '') {
                    ({ exit_code: code } = run(makeindex_cmd, this.error_messages_fatal));
                    if (code != 0) break;
                }
                if (!asks_rerun(log) && same(before, written())) break;
            }
            return { code, log };
        };
        ({ code: exit_code, log: last_log } = await passes());
        if (exit_code != 0 && kept.size && error_in_kept(last_log)) {
            this.print('$ # the error is in a file kept from the last compile: compiling again without them');
            for (const f of written().keys()) this.remove(FS, f);
            this.remove(FS, key_path);
            kept.clear();
            logs.length = 0;
            ({ code: exit_code, log: last_log } = await passes());
        }

"""

READ = """                } else {
                    results.push({ path: full.slice(root.length + 1), contents: this.read_all_bytes(FS, full) });
"""

READ_MADE = """                } else if (!(root === this.project_dir && this.texloom_sources && this.texloom_sources.has(full.slice(root.length + 1)))) {
                    // texloom patch: the compile's own files (only what TeX made: the caller has the project's files)
                    results.push({ path: full.slice(root.length + 1), contents: this.read_all_bytes(FS, full) });
"""

BIB_INPUTS = """        for (const f of files) {
            if (f.path.endsWith('.bib') && f.contents != null)
                inputs.push({ path: f.path, contents: f.contents });
        }
"""

# biber runs in its own module, given the project's .bib files: one the document writes as it runs
# (\\begin{filecontents}{\\jobname.bib}) wasn't there ("Cannot find 'x.bib'", no bibliography). BibTeX
# runs in TeX's own file system and always saw it.
BIB_INPUTS_MADE = BIB_INPUTS + """        // texloom patch: bib files TeX wrote (filecontents)
        const here = FS.cwd().slice(this.project_dir.length + 1);
        for (const m of String(inputs[0].contents).matchAll(/<bcf:datasource[^>]*>([^<]+)<\\/bcf:datasource>/g)) {
            const want = m[1].trim().replace(/&amp;/g, '&');
            if (want.startsWith('/') || want.split('/').includes('..')) continue;
            const path = here ? here + '/' + want : want;
            if (files.some(f => f.path === path) || inputs.some(i => i.path === path)) continue;
            try {
                if (FS.analyzePath(want).exists && FS.isFile(FS.stat(want).mode))
                    inputs.push({ path, contents: FS.readFile(want, { encoding: 'utf8' }) });
            } catch (e) { /* not readable: biber says it can't find it */ }
        }
"""

# TeX ran with --halt-on-error, so the first error (even one TeX recovers from) ended the compile with no PDF,
# where TeX on a computer and Overleaf go on and make it, listing the errors. Now TeX goes on (nonstopmode still
# stops after 100 errors); a run that made its output carries on with BibTeX, biber and the reruns; the PDF is
# returned with the exit code saying there were errors. Only a run with no output (a fatal error) stops.
CMDS = """        const xetex_cmd = ['xelatex', '-synctex=1', ...shell_escape_args, '--interaction=batchmode', '--halt-on-error', '--no-pdf', '--fmt', this.fmt.xetex, tex_path].concat(verbose_args_for('xetex'));
        const pdftex_final = ['pdflatex', '-synctex=1', ...shell_escape_args, '--interaction=nonstopmode', '--halt-on-error', '--output-format=pdf', '--fmt', this.fmt.pdftex, tex_path].concat(verbose_args_for('pdftex'));
        const pdftex_nonfinal = ['pdflatex', '-synctex=1', ...shell_escape_args, '--interaction=batchmode', '--halt-on-error', '--fmt', this.fmt.pdftex, tex_path].concat(verbose_args_for('pdftex'));
        const luahbtex_final = ['luahblatex', '-synctex=1', ...shell_escape_args, '--interaction=nonstopmode', '--halt-on-error', '--output-format=pdf', '--fmt', this.fmt.luahbtex, '--nosocket', tex_path].concat(verbose_args_for('luahbtex'));
        const luahbtex_nonfinal = ['luahblatex', '-synctex=1', ...shell_escape_args, '--interaction=nonstopmode', '--halt-on-error', '--fmt', this.fmt.luahbtex, '--nosocket', tex_path].concat(verbose_args_for('luahbtex'));
        const luatex_final = ['lualatex', '-synctex=1', ...shell_escape_args, '--interaction=nonstopmode', '--halt-on-error', '--output-format=pdf', '--fmt', this.fmt.luatex, '--nosocket', tex_path].concat(verbose_args_for('luahbtex'));
        const luatex_nonfinal = ['lualatex', '-synctex=1', ...shell_escape_args, '--interaction=nonstopmode', '--halt-on-error', '--fmt', this.fmt.luatex, '--nosocket', tex_path].concat(verbose_args_for('luahbtex'));
"""

CMDS_GO_ON = """        // texloom patch: errors carry on (commands): no --halt-on-error, so TeX goes past an error and still makes the PDF
        const xetex_cmd = ['xelatex', '-synctex=1', ...shell_escape_args, '--interaction=batchmode', '--no-pdf', '--fmt', this.fmt.xetex, tex_path].concat(verbose_args_for('xetex'));
        const pdftex_final = ['pdflatex', '-synctex=1', ...shell_escape_args, '--interaction=nonstopmode', '--output-format=pdf', '--fmt', this.fmt.pdftex, tex_path].concat(verbose_args_for('pdftex'));
        const pdftex_nonfinal = ['pdflatex', '-synctex=1', ...shell_escape_args, '--interaction=batchmode', '--fmt', this.fmt.pdftex, tex_path].concat(verbose_args_for('pdftex'));
        const luahbtex_final = ['luahblatex', '-synctex=1', ...shell_escape_args, '--interaction=nonstopmode', '--output-format=pdf', '--fmt', this.fmt.luahbtex, '--nosocket', tex_path].concat(verbose_args_for('luahbtex'));
        const luahbtex_nonfinal = ['luahblatex', '-synctex=1', ...shell_escape_args, '--interaction=nonstopmode', '--fmt', this.fmt.luahbtex, '--nosocket', tex_path].concat(verbose_args_for('luahbtex'));
        const luatex_final = ['lualatex', '-synctex=1', ...shell_escape_args, '--interaction=nonstopmode', '--output-format=pdf', '--fmt', this.fmt.luatex, '--nosocket', tex_path].concat(verbose_args_for('luahbtex'));
        const luatex_nonfinal = ['lualatex', '-synctex=1', ...shell_escape_args, '--interaction=nonstopmode', '--fmt', this.fmt.luatex, '--nosocket', tex_path].concat(verbose_args_for('luahbtex'));
"""

PASS = """                const before = written();
                ({ exit_code: code, log } = run(final_cmd, this.error_messages_all));
                if (code != 0) break;
"""

PASS_GO_ON = """                const before = written();
                // texloom patch: errors carry on (passes): only a run that made no output stops here
                for (const p of [pdf_path, xdv_path]) this.remove(FS, p);
                ({ exit_code: code, log } = run(final_cmd, this.error_messages_all));
                if (code != 0 && ![pdf_path, xdv_path].some(p => FS.analyzePath(p).exists && FS.stat(p).size > 0)) break;
"""

DVI = """        if (exit_code == 0 && dvi) {
            ({ exit_code } = run(dvi, this.error_messages_all));
        }
"""

DVI_GO_ON = """        // texloom patch: errors carry on (dvi): XeTeX's output made into a PDF whenever there is some
        if (dvi && FS.analyzePath(xdv_path).exists && FS.stat(xdv_path).size > 0) {
            const tex_code = exit_code;
            ({ exit_code } = run(dvi, this.error_messages_all));
            if (exit_code == 0) exit_code = tex_code;
        }
"""

# XeLaTeX's xdvipdfmx runs Ghostscript (rungs) for an EPS figure, which the browser can't. The web app converts each
# EPS figure beforehand with Ghostscript in WebAssembly (web/src/eps.ts) to <figure>-eps-converted-to.pdf, as epstopdf
# names it for pdfLaTeX. XeTeX has read the figure's bounding box by the time xdvipdfmx runs: the figure is then replaced
# by its PDF (in the engine's copy only), which xdvipdfmx recognises by its contents and includes in its place, as it
# would Ghostscript's -dEPSCrop output.
DVI_EPS = DVI_GO_ON.replace("""            const tex_code = exit_code;
""", """            // texloom patch: EPS for xdvipdfmx
            for (const f of files) {
                if (f.contents == null || !/\\.eps$/.test(f.path)) continue;
                const pdf = PATH.join(this.project_dir, f.path.replace(/\\.eps$/, '-eps-converted-to.pdf'));
                if (FS.analyzePath(pdf).exists) FS.writeFile(PATH.join(this.project_dir, f.path), FS.readFile(pdf));
            }
            const tex_code = exit_code;
""")

RESULT = """        const pdf = exit_code == 0 ? this.read_all_bytes(FS, pdf_path) : null;
        const synctex = exit_code == 0 ? this.read_all_bytes(FS, tex_path.replace('.tex', '.synctex.gz')) : null;
"""

RESULT_GO_ON = """        // texloom patch: errors carry on (result): the PDF TeX made, errors or not (exit_code says which)
        const made_pdf = FS.analyzePath(pdf_path).exists && FS.stat(pdf_path).size > 0;
        const pdf = made_pdf ? this.read_all_bytes(FS, pdf_path) : null;
        const synctex = made_pdf ? this.read_all_bytes(FS, tex_path.replace('.tex', '.synctex.gz')) : null;
"""

BIB_STEP = """            let code = 0, log = '', bib_checked = !bibtex;
"""

BIB_STEP_GO_ON = """            // texloom patch: bibliography carries on (given): a .bbl the project brings with no .bib (as arXiv's sources do) is
            // used as it is, as latexmk does, rather than BibTeX making an empty one; and a BibTeX or biber error doesn't
            // stop TeX's runs (references still settle), though the compile still ends with errors.
            const main_bbl = (dirname === '.' ? '' : dirname + '/') + bbl_path;
            const bbl_given = sources.has(main_bbl) && !files.some(f => f.contents != null && /\\.bib$/i.test(f.path));
            let code = 0, log = '', bib_checked = !bibtex || bbl_given, bib_code = 0;
            if (bbl_given && bibtex) this.print('$ # the project brings its .bbl and no .bib: it is used as it is');
"""

BIB_STOP = """                        if (code != 0) break;
                        FS.writeFile(key_path, key);
"""

BIB_STOP_GO_ON = """                        // texloom patch: bibliography carries on (error): TeX runs on; the bibliography is made again next time
                        if (code != 0) { bib_code = code; code = 0; } else FS.writeFile(key_path, key);
"""

PASSES_END = """                if (!asks_rerun(log) && same(before, written())) break;
            }
            return { code, log };
"""

PASSES_END_GO_ON = """                if (!asks_rerun(log) && same(before, written())) break;
            }
            return { code: code || bib_code, log }; // texloom patch: bibliography carries on (result)
"""

TEX_LOG = """        const is_tex_log = entry => !entry.cmd.startsWith('bibtex') && !entry.cmd.startsWith('makeindex') && !entry.cmd.startsWith('xdvipdfmx');
"""

TEX_LOG_BIBER = """        // texloom patch: biber's log isn't TeX's: TeX's last log is kept when biber ran after it
        const is_tex_log = entry => !entry.cmd.startsWith('bibtex') && !entry.cmd.startsWith('biber') && !entry.cmd.startsWith('makeindex') && !entry.cmd.startsWith('xdvipdfmx');
"""

BBL_GIVEN = """            const bbl_given = sources.has(main_bbl) && !files.some(f => f.contents != null && /\\.bib$/i.test(f.path));
"""

BBL_GIVEN_V2 = """            // texloom patch: bibliography given v2: only the project's own .bib files count, not one a compile wrote (revtex's
            // <main>Notes.bib, given back with the next compile's files)
            const bbl_given = sources.has(main_bbl) && ![...sources].some(p => /\\.bib$/i.test(p));
"""

# Fonts that exist only as Metafont sources (bbm, the blackboard bold many papers use): TeX has their metrics, but the
# PDF needs bitmaps of them, which TeX on a computer has Metafont draw (mktexpk). The engine has no Metafont, so pdfTeX
# stopped ("Font bbm10 at 600 not found"). kpathsea now looks for bitmaps in /tmp/texloom_pk first (PKFONTS, below);
# a look there for <font>.<dpi>pk that isn't there asks the server, which draws it (server/texlive.py, PK_FORMAT), and
# puts it there. Every look at a file passes FS.lookupPath, so that is where it is caught.
LOOKUP = """  lookupPath(path, opts = {}) {
        if (!path) {
          throw new FS.ErrnoError(44);
        }
        opts.follow_mount ??= true
  
        if (!PATH.isAbs(path)) {
          path = FS.cwd() + '/' + path;
        }
"""
LOOKUP_PK = LOOKUP + """        // texloom patch: bitmap fonts (one only Metafont can draw, such as bbm's: drawn by the server, fetched once)
        if (path.startsWith('/tmp/texloom_pk') && !FS.texloomPk && typeof KPSE_REMOTE !== 'undefined') {
          FS.texloomPk = true;
          try {
            if (!FS.analyzePath('/tmp/texloom_pk').exists) FS.mkdirTree('/tmp/texloom_pk');
            var pk = /^\\/tmp\\/texloom_pk\\/([A-Za-z0-9_+-]{1,64}\\.\\d{2,4}pk)$/.exec(path);
            // (Not for LuaTeX, the one that asks for 3_<font>: it names a font after its metrics file, which the engine
            // keeps as 3_<font>.tfm. This engine's LuaTeX aborts on any bitmap font, "Stack cookie has been
            // overwritten", so it stops with "font … not found" instead, as before.)
            if (pk && !/^(?:3|20)_/.test(pk[1]) && !FS.analyzePath(path).exists && !KPSE_REMOTE.isMiss(pk[1], 1)) {
              var got = KPSE_REMOTE.lookup(pk[1], 1) || KPSE_REMOTE.fetch(pk[1], 1);
              if (got) FS.symlink(got, path);
            }
          } catch (e) { } finally { FS.texloomPk = false; }
        }
"""

# Where kpathsea looks for bitmap fonts: the folder above first, then as before (the trailing ":" stands for
# texmf.cnf's PKFONTS).
ENV_PK = """            TEXFONTMAPS: '/tmp/texloom_maps:'
        };
"""
ENV_PK_PATH = """            TEXFONTMAPS: '/tmp/texloom_maps:',
            // texloom patch: bitmap fonts path (those the server drew first)
            PKFONTS: '/tmp/texloom_pk:'
        };
"""

# A bundle the engine fetches only when TeX needs it (texlive-recommended.data) that can't be fetched (offline) throws in
# the worker's own promise, where nothing catches it and nothing tells the page: the compile waited forever. Say so to
# the page first (web/src/compile.ts listens), which ends the compile and says why.
BUNDLE_FETCH = """        } catch (e) {
          throw new Error(`Network Error: ${packageName}`, {e});
"""
BUNDLE_FETCH_TOLD = """        } catch (e) {
          // texloom patch: bundle unreachable (the page ends the compile, rather than wait forever)
          if (typeof WorkerGlobalScope !== 'undefined' && self instanceof WorkerGlobalScope) postMessage({ texloom_bundle_missing: String(packageName) });
          throw new Error(`Network Error: ${packageName}`, {e});
"""

PATCHES = [
    # (file, name, [texts it replaces], new text)
    ("busytex/busytex_biber.js", "bib files in folders v2", [ORIGINAL], V2),
    ("busytex/busytex_biber.js", "biber accents", [ARGV], ARGV_NODECODE),
    ("busytex/busytex.js", "TeX Live's names only", [FETCH_START], FETCH_KNOWN),
    ("busytex/busytex.js", "fetch notice", [FETCH], FETCH_NOTICE),
    ("busytex/busytex.js", "names with folders", [REMOTE_NAME], REMOTE_NAME_FOLDERS),
    ("busytex/busytex.js", "font maps", [SAVED], SAVED_MAPS),
    ("busytex/busytex_pipeline.js", "project top searched", [ENV], ENV_DOTDIR),
    ("busytex/busytex_pipeline.js", "font maps path", [ENV_MAPS], ENV_MAPS_PATH),
    ("busytex/busytex_pipeline.js", "earlier files v1", [PASSES], PASSES_KEPT),
    ("busytex/busytex_pipeline.js", "the compile's own files", [READ], READ_MADE),
    ("busytex/busytex_pipeline.js", "bib files TeX wrote", [BIB_INPUTS], BIB_INPUTS_MADE),
    ("busytex/busytex_pipeline.js", "errors carry on (commands)", [CMDS], CMDS_GO_ON),
    ("busytex/busytex_pipeline.js", "errors carry on (passes)", [PASS], PASS_GO_ON),
    ("busytex/busytex_pipeline.js", "errors carry on (dvi)", [DVI], DVI_GO_ON),
    ("busytex/busytex_pipeline.js", "errors carry on (result)", [RESULT], RESULT_GO_ON),
    ("busytex/busytex_pipeline.js", "bibliography carries on (given)", [BIB_STEP], BIB_STEP_GO_ON),
    ("busytex/busytex_pipeline.js", "bibliography carries on (error)", [BIB_STOP], BIB_STOP_GO_ON),
    ("busytex/busytex_pipeline.js", "bibliography carries on (result)", [PASSES_END], PASSES_END_GO_ON),
    ("busytex/busytex_pipeline.js", "biber's log isn't TeX's", [TEX_LOG], TEX_LOG_BIBER),
    ("busytex/busytex_pipeline.js", "bibliography given v2", [BBL_GIVEN], BBL_GIVEN_V2),
    ("busytex/busytex.js", "bitmap fonts", [LOOKUP], LOOKUP_PK),
    ("busytex/busytex_pipeline.js", "bitmap fonts path", [ENV_PK], ENV_PK_PATH),
    ("busytex/busytex_pipeline.js", "EPS for xdvipdfmx", [DVI_GO_ON], DVI_EPS),
] + [(f"busytex/texlive-{level}.js", "download size", [TOTAL], TOTAL_PACKAGE) for level in ("basic", "recommended", "extra")] \
  + [(f"busytex/texlive-{level}.js", "bundle unreachable", [BUNDLE_FETCH], BUNDLE_FETCH_TOLD) for level in ("basic", "recommended", "extra")]


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__.strip().splitlines()[-1])
        return 2
    root = Path(sys.argv[1])
    misfits = []
    for rel, name, olds, new in PATCHES:
        f = root / rel
        if not f.is_file():
            misfits.append(f"'{name}': {rel} not found")
            continue
        src = f.read_text(encoding="utf-8")
        if f"{MARK}: {name}" in src:
            continue
        old = next((o for o in olds if o in src), None)
        if old is None:
            misfits.append(f"'{name}': the engine's code in {rel} changed")
            continue
        f.write_text(src.replace(old, new, 1), encoding="utf-8")
        print(f"    busytex patch applied: {name}")
    for m in misfits:
        print(f"    busytex patch not applied, {m}", file=sys.stderr)
    if misfits:
        print("    This in-browser TeX engine isn't the release these patches were written for: update deploy/patch-busytex.py"
              ' for it (DESIGN.md, "Moving to a new TeX Live release")', file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
