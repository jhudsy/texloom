// The PDF with the project's open comments in it as the PDF's own comments: a highlight over the
// text, with the comment and its replies as its note, which Acrobat, Preview, Zotero, browsers' PDF
// viewers and the like show (a comment on the preamble whose words aren't in the PDF: a sticky note in the
// first page's top-left margin). For sending to someone who doesn't use TeXLoom. Where each comment is
// comes from the PDF view (pdfnotes.ts), so it is what the shading shows. pdf-lib is loaded only
// when this is asked for (output.ts imports this module then).
import { PDFDocument, PDFHexString, PDFString } from 'pdf-lib'
import { t } from './i18n'
import type { Placed } from './pdfnotes'

const COLOURS = { comment: [1, 0.88, 0.35], suggestion: [0.62, 0.82, 1] } // printed under the text (multiplied), as a highlighter would
const num = (x: number) => Number(x.toFixed(2))

/** What the note says: the comment (or the change suggested), then the replies. */
function noteText(p: Placed): string {
  const n = p.note
  const head = n.kind === 'comment' ? n.text : t('Replace “{{old}}” with “{{new}}”', { old: n.quote, new: n.text })
  return [head, ...n.replies.map((r) => `${r.by}: ${r.text}`)].join('\n\n')
}

export async function pdfWithComments(pdf: Uint8Array, placed: Placed[]): Promise<Uint8Array> {
  const doc = await PDFDocument.load(pdf, { updateMetadata: false })
  const pages = doc.getPages(), ctx = doc.context
  for (const p of placed) {
    const about = { T: PDFHexString.fromText(p.note.by), Contents: PDFHexString.fromText(noteText(p)), M: PDFString.fromDate(new Date(p.note.at)) }
    if (p.pin) { // on the preamble, its words not in the PDF: a note in the first page's top-left margin, as the view shows it
      const page = pages[0], b = p.boxes[0]
      if (!page || !b) continue
      const crop = page.getCropBox(), x = num(crop.x + b.x), top = num(crop.y + crop.height - b.y)
      page.node.addAnnot(ctx.register(ctx.obj({
        Type: 'Annot', Subtype: 'Text', Name: 'Comment', Open: false, F: 4, Rect: [x, num(top - b.h), num(x + b.w), top], C: COLOURS[p.note.kind],
        ...about, NM: PDFHexString.fromText(`texloom-${p.note.id}`),
      })))
      continue
    }
    // one highlight on each page the comment's text is on (a paragraph can run over a page break)
    for (const n of [...new Set(p.boxes.map((b) => b.page))]) {
      const page = pages[n - 1]
      if (!page) continue
      const crop = page.getCropBox() // (what PDF.js shows, so what the boxes measure: from its top-left)
      const boxes = p.boxes.filter((b) => b.page === n).map((b) => {
        // (on the page: SyncTeX's box for a displayed equation's line can run past its edge)
        const x0 = num(crop.x + Math.max(0, b.x - 1)), x1 = num(crop.x + Math.min(crop.width, b.x + b.w + 1))
        const top = num(crop.y + crop.height - Math.max(0, b.y - 1)), bottom = num(crop.y + Math.max(0, crop.height - b.y - b.h - 1))
        return { x0, x1, top, bottom }
      })
      const rect = [Math.min(...boxes.map((b) => b.x0)), Math.min(...boxes.map((b) => b.bottom)), Math.max(...boxes.map((b) => b.x1)), Math.max(...boxes.map((b) => b.top))]
      const colour = COLOURS[p.note.kind]
      // how it looks, for readers that don't draw a highlight themselves
      const look = ctx.register(ctx.stream(
        `/GS0 gs ${colour.join(' ')} rg ${boxes.map((b) => `${b.x0} ${b.bottom} ${num(b.x1 - b.x0)} ${num(b.top - b.bottom)} re`).join(' ')} f`,
        { Type: 'XObject', Subtype: 'Form', BBox: rect, Resources: { ExtGState: { GS0: { Type: 'ExtGState', BM: 'Multiply' } } } }))
      page.node.addAnnot(ctx.register(ctx.obj({
        Type: 'Annot', Subtype: 'Highlight', F: 4, Rect: rect, C: colour,
        QuadPoints: boxes.flatMap((b) => [b.x0, b.top, b.x1, b.top, b.x0, b.bottom, b.x1, b.bottom]),
        ...about, NM: PDFHexString.fromText(`texloom-${p.note.id}-${n}`),
        AP: { N: look },
      })))
    }
  }
  return doc.save()
}
