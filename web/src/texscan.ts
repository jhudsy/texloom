// Small LaTeX scanning helpers shared by editor features (outline, spelling, references,
// package detection), so they agree on what is a comment.

/** What LaTeX writes while compiling, by extension: never source. `more` adds extensions
 *  ("|bbl"), `tail` other alternatives after the extension's "$". */
export const latexOutput = (more = '', tail = '') =>
  new RegExp(String.raw`\.(aux|log|out|toc|lof|lot|fls|fdb_latexmk|synctex\.gz|synctex|blg|bcf|run\.xml|nav|snm|vrb|xdv|dvi${more})$${tail}`, 'i')

/** A comment: '%' to the end of the line, unless the '%' is escaped by an odd number of
 *  backslashes ("\%" is a percent sign; "\\%" is a line break followed by a comment).
 *  The match starts at the '%'. */
export const COMMENT = /(?<=(?:^|[^\\])(?:\\\\)*)%[^\n]*/gm

/** The text without comments (offsets change). */
export const stripComments = (t: string) => t.replace(COMMENT, '')

/** Whether the text loads biblatex: by \usepackage or \RequirePackage, with options or in a list
 *  of packages (biblatex-chicago and the like load it too). Not in a comment. */
export const usesBiblatex = (t: string) =>
  /\\(?:usepackage|RequirePackage)\s*(?:\[[^\]]{0,2000}\])?\s*\{[^}]{0,2000}\bbiblatex\b/.test(stripComments(t))

/** Spans from each match of `open` to the next `close(match)`, in linear time: each closer is
 *  looked up once with indexOf, and when one is missing, later openers of that kind are
 *  skipped instead of rescanning to the end (crafted files full of unclosed "\\[" stay fast). */
export function spans(text: string, open: RegExp, close: (m: RegExpExecArray) => string): [number, number][] {
  const out: [number, number][] = []
  const missing = new Set<string>()
  const re = new RegExp(open.source, open.flags.includes('g') ? open.flags : open.flags + 'g')
  let m: RegExpExecArray | null
  while ((m = re.exec(text))) {
    const end = close(m)
    if (missing.has(end)) continue
    const j = text.indexOf(end, m.index + m[0].length)
    if (j < 0) { missing.add(end); continue }
    out.push([m.index, j + end.length])
    re.lastIndex = j + end.length
  }
  return out
}

/** Display and inline maths delimiters (not "\\\\[2pt]", a line break with spacing). */
export const MATH_OPEN = /\$\$|(?<!\\)\\\[|(?<!\\)\\\(/g
export const mathClose = (m: RegExpExecArray) => (m[0] === '$$' ? '$$' : m[0] === '\\[' ? '\\]' : '\\)')
/** Inline $…$ (bounded, so unclosed dollars can't make it quadratic). */
export const INLINE_MATH = /(?<!\\)\$(?:\\.|[^$\\]){0,5000}\$/g
/** \begin{env} for the given environment names; close with envClose. */
export const envOpen = (names: string) => new RegExp(String.raw`\\begin\{(${names})(\*?)\}`, 'g')
export const envClose = (m: RegExpExecArray) => `\\end{${m[1]}${m[2]}}`

// ---- lines that ask to run programs (keep in sync with texloom/scan.py) ----------------
/** TeX can't run programs unless shell escape is on (browser compiles never do; texloom's
 *  helper doesn't by default). These lines matter when someone compiles a synced folder
 *  with their own tools: with shell escape ("shell"), or with tools that follow arara
 *  directives or editor magic comments ("tools"). Plainly written forms only: macros can
 *  hide a command from any scanner. */
export interface ProgramLine { path: string; line: number; kind: 'shell' | 'tools'; what: string; text: string }

const SHELL: [RegExp, string][] = [
  [/\\write\s*18\b/, 'runs a shell command (\\write18)'],
  [/\\(?:Delayed)?ShellEscape\b/, 'runs a shell command (\\ShellEscape)'],
  [/\\input\s*\{?\s*\|/, 'reads the output of a command (\\input|)'],
  [/\b(?:os\.execute|io\.popen|os\.spawn|os\.exec)\b/, 'runs a program from Lua'],
  [/\\(?:usepackage|RequirePackage)\s*(?:\[[^\]]{0,300}\])?\s*\{[^}]{0,300}\b(?:minted|pythontex|sagetex|gnuplottex|svg|auto-pst-pdf|shellesc|bashful|pyluatex)\b/, 'loads a package that runs programs'],
  [/\\tikzexternalize\b|\\usetikzlibrary\s*\{[^}]{0,300}\bexternal\b/, 'TikZ externalisation runs LaTeX as a command'],
]
const TOOLS: [RegExp, string][] = [
  [/^\s*%\s*arara\s*:/, 'tells arara which programs to run'],
  [/^\s*%\s*!\s*(?:TeX|TEX|tex|BIB|bib)\s+(?:TS-|TXS-)?program\b/, 'sets the program your LaTeX editor runs'],
]
// Files whose comments may hold instructions for other tools (TOOLS). Lines that run programs
// (SHELL) are looked for in every text file: TeX reads a file of any name. As in texloom/scan.py.
const SCANNED = /\.(tex|sty|cls|ltx|dtx|def|cfg|lua|tikz)$/i

/** The line up to its comment: a '%' after an even number of backslashes. */
function codePart(line: string): string {
  let run = 0
  for (let i = 0; i < line.length; i++) {
    const c = line[i]
    if (c === '\\') { run++; continue }
    if (c === '%' && run % 2 === 0) return line.slice(0, i)
    run = 0
  }
  return line
}

export function programRequests(path: string, text: string): ProgramLine[] {
  const lua = /\.lua$/i.test(path), tools = SCANNED.test(path) && !lua, out: ProgramLine[] = []
  text.split('\n').forEach((line, i) => {
    const shown = line.trim().slice(0, 160), code = lua ? line : codePart(line)
    const s = SHELL.find(([rx]) => rx.test(code))
    if (s) { out.push({ path, line: i + 1, kind: 'shell', what: s[1], text: shown }); return }
    const t = tools ? TOOLS.find(([rx]) => rx.test(line)) : undefined
    if (t) out.push({ path, line: i + 1, kind: 'tools', what: t[1], text: shown })
  })
  return out
}

/** Program lines in `next` that weren't in `prev` (what a change brought in). */
export function addedProgramLines(path: string, prev: string | null, next: string): ProgramLine[] {
  const before = new Set(programRequests(path, prev ?? '').map((f) => f.text))
  return programRequests(path, next).filter((f) => !before.has(f.text))
}

// ---- the project's macros (the maths preview's, as KaTeX takes them, and pdfanchor.ts's) -------------------------------------------------------------

/** The `{…}` group starting at `i` (after spaces), or a single token. */
function group(t: string, i: number): [string, number] | null {
  while (t[i] === ' ' || t[i] === '\n' || t[i] === '\t') i++
  if (t[i] === '\\') { const m = /^\\(?:[A-Za-z@]+|.)/.exec(t.slice(i, i + 100)); return m ? [m[0], i + m[0].length] : null }
  if (t[i] !== '{') return null
  let depth = 0
  for (let j = i; j < t.length && j < i + 4000; j++) {
    if (t[j] === '\\') { j++; continue }
    if (t[j] === '{') depth++
    else if (t[j] === '}' && --depth === 0) return [t.slice(i + 1, j), j + 1]
  }
  return null
}

/** Macros defined in the project, as KaTeX's `macros` option. Commands with an optional
 *  argument are left out (KaTeX macros can't take one). */
export function projectMacros(texts: Iterable<string>): Record<string, string> {
  const macros: Record<string, string> = {}
  let n = 0
  for (const raw of texts) {
    const t = raw.replace(COMMENT, '')
    for (const m of t.matchAll(/\\(?:(?:re|provide)?newcommand|DeclareMathOperator|DeclareRobustCommand|def)(\*?)/g)) {
      if (n >= 2000) return macros
      const kind = m[0].slice(1).replace('*', ''), star = m[1] === '*'
      let i = m.index! + m[0].length
      let name: string | undefined, body: string | undefined
      if (kind === 'def') {
        const nm = /^\s*(\\[A-Za-z@]+)((?:#\d)*)\s*/.exec(t.slice(i, i + 120))
        if (!nm) continue
        const g = group(t, i + nm[0].length)
        if (!g || !t.slice(i + nm[0].length).trimStart().startsWith('{')) continue
        name = nm[1]; body = g[0]
      } else {
        const g = group(t, i)
        if (!g || !/^\\[A-Za-z@]+$/.test(g[0].trim())) continue
        name = g[0].trim(); i = g[1]
        if (kind === 'DeclareMathOperator') {
          const b = group(t, i)
          if (!b) continue
          body = `\\operatorname${star ? '*' : ''}{${b[0]}}`
        } else {
          const rest = t.slice(i, i + 40)
          const args = /^\s*\[(\d)\]/.exec(rest)
          if (args) { i += args[0].length; if (/^\s*\[/.test(t.slice(i, i + 20))) continue } // optional argument
          const b = group(t, i)
          if (!b || !t.slice(i).trimStart().startsWith('{')) continue
          body = b[0]
        }
      }
      if (body.length > 2000 || name === '\\newcommand') continue
      macros[name] = body
      n++
    }
  }
  return macros
}
