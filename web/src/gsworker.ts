// Ghostscript (WebAssembly) in a worker of its own: turns EPS figures into the PDFs pdfLaTeX and LuaLaTeX include in
// their place, as epstopdf does on a computer (eps.ts). Nothing leaves the browser. One fresh instance per figure (an
// exited Ghostscript can't be run again), all from one compiled module.
import load from '@okathira/ghostpdl-wasm'
import wasmUrl from '@okathira/ghostpdl-wasm/gs.wasm?url'

let compiled: Promise<WebAssembly.Module> | null = null

/** epstopdf's own Ghostscript options (TeX Live's epstopdf.pl), with -dSAFER (no file access but these). */
const ARGS = ['-q', '-dSAFER', '-dNOPAUSE', '-dBATCH', '-dCompatibilityLevel=1.5', '-sDEVICE=pdfwrite', '-dAutoRotatePages=/None', '-dEPSCrop']

async function convert(eps: Uint8Array): Promise<{ pdf: Uint8Array | null; error: string }> {
  compiled ??= fetch(wasmUrl).then((r) => { if (!r.ok) throw new Error(`Ghostscript: ${r.status}`); return r.arrayBuffer() }).then((b) => WebAssembly.compile(b)).catch((e) => { compiled = null; throw e })
  const mod = await compiled
  const said: string[] = []
  const gs = await load({
    instantiateWasm: (imports: WebAssembly.Imports, done: (i: WebAssembly.Instance, m: WebAssembly.Module) => void) => {
      WebAssembly.instantiate(mod, imports).then((i) => done(i, mod))
      return {}
    },
    print: (s: string) => said.push(s),
    printErr: (s: string) => said.push(s),
  } as Parameters<typeof load>[0])
  gs.FS.writeFile('/in.eps', eps)
  let status: number
  try { status = gs.callMain([...ARGS, '-sOutputFile=/out.pdf', '/in.eps']) } catch (e) { status = 1; said.push(String(e)) }
  const pdf = gs.FS.readdir('/').includes('out.pdf') ? gs.FS.readFile('/out.pdf') : null // (this build has no FS.analyzePath)
  if (status === 0 && pdf?.length) return { pdf, error: '' }
  // (its first "Error:" line says what went wrong, "Error: /undefined in foo"; the stacks after it don't help)
  const error = said.find((l) => /^Error:/.test(l)) ?? said.filter((l) => l.trim()).at(-1) ?? `Ghostscript stopped (${status})`
  return { pdf: null, error: error.trim().slice(0, 300) }
}

self.onmessage = async ({ data }: MessageEvent<{ id: number; eps: Uint8Array }>) => {
  try {
    const { pdf, error } = await convert(data.eps)
    ;(self as unknown as Worker).postMessage({ id: data.id, pdf, error }, pdf ? [pdf.buffer] : [])
  } catch (e) {
    ;(self as unknown as Worker).postMessage({ id: data.id, pdf: null, error: e instanceof Error ? e.message : String(e) })
  }
}
