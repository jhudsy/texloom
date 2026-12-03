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
  /** What of each page the audience sees. */
  part: Part
  /** The PDF's pages the audience sees, in order (a talk's position is an index into this). */
  seq: number[]
  /** Each one's frame and step. Without frames known (notes beside the slides), every page is a frame of its own. */
  place: Step[]
  /** Whether frames are known (Beamer's page labels), so that the view can speak of frames and steps. */
  framed: boolean
  /** The notes page after a slide (Beamer's `show notes`), as a page of the PDF. */
  notesPage: (i: number) => number | null
  /** A slide's notes from the source, as it is now: those for its step. Null if its frame isn't known. */
  notes: (i: number) => Note[] | null
  /** Whether there was SyncTeX to find frames in the source with. */
  synced: boolean
  /** A slide's frame in the source, if known. */
  frame: (i: number) => FrameRef | null
}

export async function workOut(data: Uint8Array, src: TalkSource): Promise<Talk> {
  const slides = await Slides.open(data)
  const sources = src.texFiles().map((f) => src.text(f) ?? '')
  slides.side = notesSide(sources, slides.size.w, slides.size.h)
  // (with notes beside the slides, pgfpages puts Beamer's page labels and SyncTeX a page out: no frames then)
  const st = slides.side ? null : await src.synctex().catch((e) => { quiet('no SyncTeX: no notes from the source', e); return null })
  const frames: (FrameRef | null)[] = []
  for (let p = 1; p <= slides.pages; p++) frames.push(st ? pageFrame(st.linesOn(p), (f) => src.text(f)) : null)
  const isNotes = showsNotesPages(sources) ? notesPages(slides.labels, frames) : frames.map(() => false)
  const seq = frames.flatMap((_, p) => (isNotes[p] ? [] : [p + 1]))
  const framed = !slides.side && !!slides.labels
  const place = steps(framed ? seq.map((p) => slides.labels![p - 1]) : null, seq.length)
  return {
    slides, part: slides.side ? 'slide' : 'whole', seq, place, framed, synced: !!st,
    notesPage: (i) => (isNotes[seq[i]] ? seq[i] + 1 : null), // (the page after it, 1-based: isNotes is 0-based)
    frame: (i) => frames[seq[i] - 1] ?? null,
    notes: (i) => {
      const ref = frames[seq[i] - 1]
      const notes = ref ? notesOfFrame(ref, (f) => src.text(f)) : null
      return notes && notes.filter((n) => onStep(n.spec, place[i].step))
    },
  }
}
