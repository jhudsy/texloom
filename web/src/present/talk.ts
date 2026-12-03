// A PDF worked out for presenting, once, for the presenter view and full screen alike: which of its
// pages the audience sees (not Beamer's notes pages), each one's frame and step, where its notes are
// (beside it, on a notes page after it, or in the source), and its frame in the source (for its notes
// as the source has them now, so that edits to them show without compiling again).
import { quiet } from '../quiet'
import type { SyncTex } from '../synctex'
import { notesOfFrame, notesPages, notesSide, onStep, pageFrame, showsNotesPages, steps, type FrameRef, type Note, type Step } from './deck'
import { Slides, type Part } from './render'

/** What working out a talk needs from the project. */
export interface TalkSource {
  synctex(): Promise<SyncTex | null>
  /** A project file's text as it is now, or null. */
  text(file: string): string | null
  /** The project's .tex files. */
  texFiles(): string[]
}

export interface Talk {
  slides: Slides
  /** The PDF's pages the audience sees, in order (a talk's position is an index into this). */
  seq: number[]
  /** Each one's frame and step. Without frames known (notes beside the slides), every page is a frame of its own. */
  place: Step[]
  /** Whether frames are known (Beamer's page labels), so that the view can speak of frames and steps. */
  framed: boolean
  /** Where a slide's notes are in the PDF: beside it, or on the page after it (Beamer's `show notes`). Null: they aren't. */
  notesView: (i: number) => { page: number; part: Part } | null
  /** A slide's notes from the source, as it is now: those for its step (the same array while its file
   *  is unchanged). Null if its frame isn't known. */
  notes: (i: number) => Note[] | null
  /** Whether there was SyncTeX to find frames in the source with. */
  synced: boolean
}

export async function workOut(data: Uint8Array, src: TalkSource): Promise<Talk> {
  const sources = src.texFiles().map((f) => src.text(f) ?? '')
  const synctex = src.synctex().catch((e) => { quiet('no SyncTeX: no notes from the source', e); return null })
  const slides = await Slides.open(data, (size) => notesSide(sources, size.w, size.h))
  // (with notes beside the slides, pgfpages puts Beamer's page labels and SyncTeX a page out: no frames then)
  const st = slides.side ? null : await synctex
  const texts = new Map<string, string | null>(), known = new Map<string, number | null>()
  const text = (f: string) => { if (!texts.has(f)) texts.set(f, src.text(f)); return texts.get(f)! }
  const frames: (FrameRef | null)[] = []
  for (let p = 1; p <= slides.pages; p++) frames.push(st ? pageFrame(st.linesOn(p), text, known) : null)
  const isNotes = showsNotesPages(sources) ? notesPages(slides.labels, frames) : frames.map(() => false)
  const seq = frames.flatMap((_, p) => (isNotes[p] ? [] : [p + 1]))
  const framed = !slides.side && !!slides.labels
  const place = steps(framed ? seq.map((p) => slides.labels![p - 1]) : null, seq.length)
  const notes = new Map<number, { src: string | null; notes: Note[] | null }>() // (each slide's, with the file's text they came from)
  return {
    slides, seq, place, framed, synced: !!st,
    notesView: (i) => (slides.side ? { page: seq[i], part: 'notes' } : isNotes[seq[i]] ? { page: seq[i] + 1, part: 'whole' } : null), // (isNotes is 0-based: seq[i] is the page after)
    notes: (i) => {
      const ref = frames[seq[i] - 1]
      if (!ref) return null
      const now = src.text(ref.file), had = notes.get(i)
      if (had && had.src === now) return had.notes
      const all = notesOfFrame(ref, () => now)
      const got = all && all.filter((n) => onStep(n.spec, place[i].step))
      notes.set(i, { src: now, notes: got })
      return got
    },
  }
}
