// How the presenter view (in the editor's tab) and the audience window (on the projector) talk: a
// channel inside the browser, named after the project, as for the pop-out PDF window (pdfwindow.ts).
// The presenter is in charge: it sends the PDF once, then which page to show, and how its movies are
// playing; the audience window sends back the keys and clicks it gets (a clicker sends them to
// whichever window has the focus), and asks for the movies' files.
import type { Side } from './deck'
import type { Jump } from './render'

/** What the audience sees in place of the slide: nothing (the slide), or a black or white screen. */
export type Blank = 'black' | 'white' | null

export type Message =
  | { t: 'pdf'; data: Uint8Array; side: Side | null } // presenter: the PDF, and where its notes are (not shown to the audience)
  | { t: 'show'; page: number; blank: Blank; forward: boolean; next: number | null } // presenter: show this (come on forward or not), and the page after it, to draw ahead
  | { t: 'hello' } // presenter: started (an audience window already open asks for the PDF)
  | { t: 'end' } // presenter: the presentation is over (the window closes)
  | { t: 'ask' } // audience: send me the PDF and the page
  | { t: 'key'; key: string } // audience: a key pressed there ('click' for a click)
  | { t: 'gone' } // audience: the window closed
  | { t: 'movie'; n: number; playing: boolean; time: number; on: boolean } // presenter: the page's nth movie is playing (or not), at this time, shown (or stopped)
  | { t: 'toggle'; n: number } // audience: the nth movie clicked
  | { t: 'link'; k: number } // audience: the page's kth link to a movie clicked
  | { t: 'jump'; j: Exclude<Jump, { url: string }> } // audience: a link to another slide clicked (a web page's opens there)
  | { t: 'pointer'; on: boolean; at: [number, number] | null } // presenter: the pointer (L) is on or off, and its dot here on the slide (fractions of it across and down), or not on it
  | { t: 'file?'; file: string } // audience: a movie's file, please
  | { t: 'file'; file: string; data: Blob | null } // presenter: here it is (null: the project hasn't it)

const HASH = '#present='

export const presentChannel = (project: string) => new BroadcastChannel(`texloom-present-${project}`)

/** The address of a project's audience window: its id only, never its keys (the PDF comes over the channel). */
export const audienceAddress = (project: string) => `/${HASH}${project}`

/** The project this page is the audience window of, if that's what it is. */
export function presentWindowProject(): string | null {
  if (!location.hash.startsWith(HASH)) return null
  const project = location.hash.slice(HASH.length)
  return /^[\w-]+$/.test(project) ? project : null
}
