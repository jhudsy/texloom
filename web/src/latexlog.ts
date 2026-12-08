import { md5 as md5Bytes } from '@noble/hashes/legacy.js'
import { bytesToHex } from '@noble/hashes/utils.js'
// Parse a TeX/LaTeX log into problems (errors, warnings, bad boxes) with project
// file and line, for a clickable Problems list and editor markers.

export interface Problem {
  severity: 'error' | 'warning' | 'box'
  file: string | null // project path, or null if not in the project / unknown
  line: number | null
  message: string
}

/** Map a path from the log to a project path (or null if it's a system file). */
function toProject(path: string | null, files: string[]): string | null {
  if (!path) return null
  const p = path.replace(/\/\.\//g, '/').replace(/^\.\//, '')
  if (files.includes(p)) return p
  return files.find((f) => p.endsWith('/' + f)) ?? files.find((f) => p.endsWith('/' + f.replace(/\.tex$/, '')) || p === f.replace(/\.tex$/, '')) ?? null
}

/** The project file a .bib path from biber means: relative to the main file, which may be
 *  in a folder ("bib/own.bib" is "paper/bib/own.bib"); case-insensitively as a fallback. */
function bibFile(path: string, files: string[]): string | null {
  const p = path.split('/').filter((s) => s && s !== '.' && s !== '..').join('/')
  const ends = (f: string, t: string) => f === t || f.endsWith('/' + t)
  return files.find((f) => ends(f, p)) ?? files.find((f) => ends(f.toLowerCase(), p.toLowerCase())) ?? null
}

/** The in-browser engine's log holds every program a compile ran, each after a "$ command" line. A TeX run
 *  before the last saw the document unfinished (every citation undefined before BibTeX had run, references
 *  not yet known): only the last TeX run is kept, with the other programs' (BibTeX's warnings, say). */
export function lastTexRun(log: string): string {
  const runs = log.split(/^(?=\$ )/m)
  const tex = runs.map((r) => /^\$ \S*latex\s/.test(r))
  const last = tex.lastIndexOf(true)
  return last < 0 ? log : runs.filter((_, i) => !tex[i] || i === last).join('')
}

export function parseLog(log: string, files: string[]): Problem[] {
  const lines = lastTexRun(log).split('\n')
  const out: Problem[] = []
  const seen = new Set<string>()
  const add = (p: Problem) => {
    const key = `${p.severity}|${p.file}|${p.line}|${p.message}`
    if (!seen.has(key)) { seen.add(key); out.push(p) }
  }
  const stack: (string | null)[] = [] // open "(file" groups; null for ordinary parentheses
  let bibSource: string | null = null // the .bib biber is reading ("Found BibTeX data source 'bib/own.bib'")
  const bibSources = new Set<string>() // every .bib biber looked for
  const current = () => { for (let i = stack.length - 1; i >= 0; i--) if (stack[i]) return stack[i]; return null }

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    const fileAtStart = current()

    // -file-line-error style: ./main.tex:12: message
    const fle = /^(\.?\/?[^:\s][^:]*\.(?:tex|sty|cls|bib|ltx|bbl)):(\d+): (.*)$/.exec(line)
    if (/==> Fatal error occurred|^! Emergency stop/.test(line)) { /* summary noise, not a problem */ }
    else if (fle) add({ severity: 'error', file: toProject(fle[1], files), line: +fle[2], message: fle[3].trim() })
    // the engine's own fatal errors: "!pdfTeX error: /bin/busytex (file bbm10): Font bbm10 at 600 not found"
    else if (/^!(?:pdf|Lua|Xe)TeX error:/.test(line)) add({ severity: 'error', file: null, line: null, message: line.slice(1).replace(/: \S+ \(file /, ': (file ').trim() })
    else if (line.startsWith('! ')) {
      let lineNo: number | null = null
      for (let j = i + 1; j < Math.min(lines.length, i + 12); j++) {
        const m = /^l\.(\d+)/.exec(lines[j])
        if (m) { lineNo = +m[1]; break }
      }
      add({ severity: 'error', file: toProject(fileAtStart, files), line: lineNo, message: line.slice(2).trim() })
    }

    const warn = /^(?:LaTeX|Package (\S+)|Class (\S+)) Warning: (.*)$/.exec(line)
    if (warn) {
      let msg = warn[3]
      for (let j = i + 1; j < lines.length && lines[j].trim() && j < i + 6; j++) msg += ' ' + lines[j].replace(/^\(\S+\)\s*/, '').trim()
      const at = /on input line (\d+)/.exec(msg)
      add({ severity: 'warning', file: at ? toProject(fileAtStart, files) : null, line: at ? +at[1] : null,
        message: `${warn[1] ?? warn[2] ? `${warn[1] ?? warn[2]}: ` : ''}${msg.replace(/\s+/g, ' ').trim()}` })
    }

    // biber ("ERROR - Cannot find 'refs.bib'!") and BibTeX ("I couldn't open database file refs.bib")
    const source = /Found BibTeX data source '([^']+)'/.exec(line)
    if (source) bibSource = source[1]
    const looking = /Looking for bibtex file '([^']+)'/.exec(line)
    if (looking) bibSources.add(looking[1])
    const biber = /\b(ERROR|WARN) - (.*)$/.exec(line)
    if (biber) {
      // a syntax error is reported in biber's UTF-8 copy of the .bib ("/tmp/biber_tmp_…utf8,
      // line 130, …"): name the project's file and line instead, so it can be clicked
      const sub = /^BibTeX subsystem: (\S+), line (\d+), (.*)$/.exec(biber[2].trim())
      // biber names its copy after the MD5 of the file's name: that says which .bib it is
      // (warnings can come after it has moved on to the next one)
      const hash = sub ? /([0-9a-f]{32})_\d+\.utf8,?$/.exec(sub[1])?.[1] : undefined
      const named = hash ? [...bibSources].find((p) => md5(p.slice(p.lastIndexOf('/') + 1)) === hash) : undefined
      const src = named ?? bibSource
      const bib = sub && src ? bibFile(src, files) : null
      add(sub && src
        ? { severity: biber[1] === 'ERROR' ? 'error' : 'warning', file: bib, line: +sub[2], message: `Biber: ${src}, line ${sub[2]}: ${sub[3]}` }
        : { severity: biber[1] === 'ERROR' ? 'error' : 'warning', file: null, line: null, message: `Biber: ${biber[2].trim()}` })
    }
    const bibtex = /^I (couldn't open (?:database|style|auxiliary) file .*|found no \\\w+ commands?.*)$/.exec(line)
    if (bibtex) add({ severity: 'error', file: null, line: null, message: `BibTeX: I ${bibtex[1].replace(/---.*$/, '').trim()}` })
    const bibwarn = /^Warning--(.*)$/.exec(line)
    if (bibwarn) add({ severity: 'warning', file: null, line: null, message: `BibTeX: ${bibwarn[1].trim()}` })

    const box = /^((?:Over|Under)full \\[hv]box \([^)]*\)).*?(?:at lines? (\d+)|detected at line (\d+))/.exec(line)
    if (box) add({ severity: 'box', file: toProject(fileAtStart, files), line: +(box[2] ?? box[3]), message: box[1] })

    // track which file the following lines belong to: "(path" opens, ")" closes
    for (let c = 0; c < line.length; c++) {
      const ch = line[c]
      if (ch === '(') {
        const m = /^\(([^\s()[\]{}"]+\.[A-Za-z0-9]+)/.exec(line.slice(c))
        stack.push(m && !/^\d/.test(m[1]) ? m[1] : null)
      } else if (ch === ')') stack.pop()
    }
  }
  // BibTeX's "I found no \bibdata (\citation, \bibstyle) command" means LaTeX didn't get as far as writing it,
  // nearly always because LaTeX itself stopped: its error comes first, as the one to fix
  const knockOn = (p: Problem) => p.severity === 'error' && p.message.startsWith('BibTeX: I found no')
  const rank = (p: Problem) => (knockOn(p) ? 0.5 : { error: 0, warning: 1, box: 2 }[p.severity])
  return out.sort((a, b) => rank(a) - rank(b))
}

/** MD5 of a string's UTF-8 bytes, as hex (biber names its temporary copies with it). */
const md5 = (text: string) => bytesToHex(md5Bytes(new TextEncoder().encode(text)))
