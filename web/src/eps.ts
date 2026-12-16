// EPS figures. On a computer, pdfLaTeX and LuaLaTeX run epstopdf (Ghostscript) through shell escape for
// \includegraphics{fig.eps} and include fig-eps-converted-to.pdf, and XeLaTeX's xdvipdfmx runs Ghostscript itself. The
// browser's engine can run neither, so the PDF is made here first, by Ghostscript in WebAssembly (gsworker.ts), and
// given to TeX beside the figure: epstopdf-base finds it there, and the engine gives it to xdvipdfmx in the figure's
// place (deploy/patch-busytex.py, "EPS for xdvipdfmx").
// The figure never leaves the browser. Ghostscript (about 11 MB) is downloaded only when a document has EPS figures.
import { usedFiles } from './submission'
import { errorText } from './dom'
import { digest, hex } from './bytes'

const SUFFIX = '-eps-converted-to.pdf' // epstopdf-base's name: <figure>-<extension>-converted-to.pdf
const SECONDS = 60 // per figure: a PostScript program can loop for ever
const made = new Map<string, Uint8Array>() // by the figure's SHA-256, while the page is open
let worker: Worker | null = null
let next = 0

function inWorker(eps: Uint8Array): Promise<Uint8Array> {
  worker ??= new Worker(new URL('./gsworker.ts', import.meta.url), { type: 'module' })
  const w = worker, id = ++next
  return new Promise((resolve, reject) => {
    const end = () => { clearTimeout(timer); w.removeEventListener('message', got); w.removeEventListener('error', failed) }
    const timer = setTimeout(() => { end(); w.terminate(); if (worker === w) worker = null; reject(new Error(`no result after ${SECONDS} s`)) }, SECONDS * 1000)
    const got = ({ data }: MessageEvent<{ id: number; pdf: Uint8Array | null; error: string }>) => {
      if (data.id !== id) return
      end()
      if (data.pdf) resolve(data.pdf); else reject(new Error(data.error))
    }
    const failed = (e: ErrorEvent) => { end(); w.terminate(); if (worker === w) worker = null; reject(new Error(e.message || 'Ghostscript didn’t start')) }
    w.addEventListener('message', got)
    w.addEventListener('error', failed)
    w.postMessage({ id, eps })
  })
}

/** The PDFs for the EPS figures `main` uses (by path, beside each figure) that the project doesn't have already, and
 *  notes for those Ghostscript couldn't convert (TeX then says the PDF is missing, as it does now). */
export async function epsFigures(files: Map<string, string | Uint8Array>, main: string): Promise<{ pdfs: Map<string, Uint8Array>; notes: string[] }> {
  const pdfs = new Map<string, Uint8Array>(), notes: string[] = []
  for (const path of usedFiles(files, main)) {
    const out = path.replace(/\.eps$/, SUFFIX) // (only .eps: the extension epstopdf-base has a rule for)
    const v = files.get(path)
    if (out === path || files.has(out) || v === undefined) continue
    const eps = typeof v === 'string' ? new TextEncoder().encode(v) : v
    const key = hex(await digest('SHA-256', eps))
    try {
      let pdf = made.get(key)
      if (!pdf) { pdf = await inWorker(eps.slice()); made.set(key, pdf) }
      pdfs.set(out, pdf.slice()) // (a copy: the engine may take what it's given)
    } catch (e) {
      notes.push(`texloom: Ghostscript couldn’t turn ${path} into a PDF: ${errorText(e)}`)
    }
  }
  return { pdfs, notes }
}
