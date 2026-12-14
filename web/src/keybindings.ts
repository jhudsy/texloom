// TeXLoom's own keyboard commands, in one list: their default keys, the keys chosen instead in the
// shortcuts list (this browser only), and what else a key does (keyboard shortcuts' clashes). The
// editor, the PDF and the page ask here which command a key press is.
//
// A key is written as CodeMirror writes them, 'Mod-Alt-m': Mod is ⌘ on a Mac and Ctrl elsewhere, then
// Ctrl (a Mac's ⌃), Meta (the Windows key), Alt and Shift, in that order, then the key. A letter is
// found by its character (wherever it is on the keyboard), except with Alt or on a keyboard that
// doesn't type Latin letters, where it's the key's place on a US keyboard: on a Mac ⌥E is a dead key,
// and Ctrl with a Russian keyboard's С is still Ctrl+C. Shift is part of a symbol's character (? is ⇧/
// on a US keyboard, but ⇧, on a French one), so it isn't written with one.
import { t } from './i18n'
import { readJson, writeJson } from './store'

export const MAC = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent)

/** Where a command's key works: everywhere on the page, or with the editor or the PDF focused. */
export type Place = 'anywhere' | 'editor' | 'pdf'

export interface Command {
  id: string
  what: () => string // as the shortcuts list says it
  key: string | null // the default
  places: Place[]
  group: 'anywhere' | 'editor' | 'pdf' // where the shortcuts list shows it
}

// In the order they're listed (and tried: when two have the same key, the first runs)
export const COMMANDS: Command[] = [
  { id: 'compile', what: () => t('Compile'), key: 'Mod-s', places: ['anywhere'], group: 'anywhere' },
  { id: 'searchProject', what: () => t('Search the whole project'), key: 'Mod-Shift-f', places: ['anywhere'], group: 'anywhere' },
  { id: 'showInPdf', what: () => t('Show the cursor’s place in the PDF'), key: 'Mod-Alt-ArrowRight', places: ['anywhere'], group: 'anywhere' },
  { id: 'showSource', what: () => t('Go to the source of the PDF (where you last clicked it, or the middle of the view)'), key: 'Mod-Alt-ArrowLeft', places: ['anywhere'], group: 'anywhere' },
  // the editor's ⌘⌥M also works in the PDF (but in a popped-out PDF on a Mac, it minimises the windows)
  { id: 'comment', what: () => t('Comment on the selected text'), key: 'Mod-Alt-m', places: ['editor', 'pdf'], group: 'editor' },
  { id: 'suggestMode', what: () => t('Suggest mode on or off'), key: 'Mod-Alt-e', places: ['editor'], group: 'editor' },
  { id: 'symbols', what: () => t('Insert a symbol'), key: 'Mod-Alt-s', places: ['editor'], group: 'editor' },
  { id: 'bold', what: () => t('Bold (\\textbf around the selection)'), key: 'Mod-b', places: ['editor'], group: 'editor' },
  { id: 'italic', what: () => t('Italic (\\textit around the selection)'), key: 'Mod-i', places: ['editor'], group: 'editor' },
  // as ⌘/ (CodeMirror's, which stays), on every keyboard: on a Mac whose / needs Shift (French ⇧:,
  // German ⇧7) ⌘/ can't be typed, since macOS gives ⌘⇧/ to the Help menu
  { id: 'commentLines', what: () => t('Comment lines out or back in (%)'), key: 'Mod-Alt-c', places: ['editor'], group: 'editor' },
  // nothing is typed in the PDF, so a plain key is free there
  { id: 'pdfComment', what: () => t('Comment on the selected text'), key: 'c', places: ['pdf'], group: 'pdf' },
]

const byId = new Map(COMMANDS.map((c) => [c.id, c]))

// ---------------------------------------------------------------------------------------------------
// Keys: from a key press, and as shown

const MODS = ['Mod', 'Ctrl', 'Meta', 'Alt', 'Shift'] as const
const NOT_KEYS = new Set(['Shift', 'Control', 'Alt', 'AltGraph', 'Meta', 'OS', 'CapsLock', 'NumLock', 'Fn', 'Hyper', 'Super', 'Process', 'Unidentified'])

/** A key's parts: 'Mod-Shift--' is Mod, Shift and -. */
const parts = (spec: string) => spec.split(/-(?!$)/)

/** A key written the one way it's compared: the modifiers in order, a letter in lower case, no Shift with a symbol. */
export function normalKey(spec: string): string {
  const ps = parts(spec)
  let key = ps.pop() ?? ''
  const mods = new Set<string>()
  for (const p of ps) {
    const m = { Cmd: MAC ? 'Mod' : 'Meta', Control: MAC ? 'Ctrl' : 'Mod', Option: 'Alt' }[p] ?? p
    mods.add(m === 'Ctrl' && !MAC ? 'Mod' : m)
  }
  if (key.length === 1) key = key.toLowerCase()
  if (key === ' ') key = 'Space'
  if (key.length === 1 && !/[a-z0-9]/.test(key) && !mods.has('Alt')) mods.delete('Shift')
  return [...MODS.filter((m) => mods.has(m)), key].join('-')
}

/** The key a key press is, written as above; null for a modifier on its own, or AltGr typing a character. */
export function pressed(e: KeyboardEvent): string | null {
  if (NOT_KEYS.has(e.key) || e.isComposing) return null
  // AltGr (Ctrl+Alt on Windows) typing €, ©, @…: typing, not a shortcut
  if (!MAC && e.ctrlKey && e.altKey && e.key.length === 1 && !/[a-z0-9]/i.test(e.key) && e.getModifierState?.('AltGraph')) return null
  const mods: string[] = []
  if (MAC ? e.metaKey : e.ctrlKey) mods.push('Mod')
  if (MAC && e.ctrlKey) mods.push('Ctrl')
  if (!MAC && e.metaKey) mods.push('Meta')
  if (e.altKey) mods.push('Alt')
  let key = e.key
  const place = /^Key([A-Z])$/.exec(e.code)?.[1].toLowerCase() ?? /^Digit([0-9])$/.exec(e.code)?.[1]
  if (place && (e.altKey || key === 'Dead' || (key.length === 1 && !/^[\x20-\x7e]$/.test(key)))) key = place
  else if (key === 'Dead') return null
  if (e.shiftKey) mods.push('Shift')
  return normalKey([...mods, key].join('-'))
}

const NAMES: Record<string, [mac: string, other: string]> = {
  Mod: ['⌘', 'Ctrl'], Ctrl: ['⌃', 'Ctrl'], Meta: ['⌘', 'Win'], Alt: ['⌥', 'Alt'], Shift: ['⇧', 'Shift'],
  ArrowLeft: ['←', '←'], ArrowRight: ['→', '→'], ArrowUp: ['↑', '↑'], ArrowDown: ['↓', '↓'],
  Enter: ['↩', 'Enter'], Escape: ['Esc', 'Esc'], Space: ['Space', 'Space'], Tab: ['⇥', 'Tab'],
  Backspace: ['⌫', 'Backspace'], Delete: ['⌦', 'Delete'],
}

/** 'Mod-Alt-m' as ⌘⌥M on a Mac and Ctrl+Alt+M elsewhere. */
export function keys(spec: string): string {
  const shown = parts(spec).map((p) => NAMES[p]?.[MAC ? 0 : 1] ?? (p.length === 1 ? p.toUpperCase() : p))
  return shown.join(MAC ? '' : '+')
}

// ---------------------------------------------------------------------------------------------------
// The keys in use: the defaults, and those chosen instead (this browser only)

const SAVED = 'texloom.shortcuts'
let chosen: Record<string, string | null> = readJson<Record<string, string | null>>(SAVED, {})
const watchers = new Set<() => void>()

/** A command's key now: the one chosen, or its default; null for none. */
export function keyOf(id: string): string | null {
  const c = byId.get(id)
  if (!c) return null
  return id in chosen ? chosen[id] : c.key && normalKey(c.key)
}

export const isChanged = (id: string) => id in chosen

/** Give a command another key (null: none), or its default again (undefined). */
export function setKey(id: string, key: string | null | undefined) {
  chosen = { ...chosen }
  if (key === undefined || (key !== null && byId.get(id)?.key && normalKey(byId.get(id)!.key!) === normalKey(key))) delete chosen[id]
  else chosen[id] = key === null ? null : normalKey(key)
  writeJson(SAVED, Object.keys(chosen).length ? chosen : null)
  watchers.forEach((f) => f())
}

export function resetKeys() {
  chosen = {}
  writeJson(SAVED, null)
  watchers.forEach((f) => f())
}

export function watchKeys(f: () => void): () => void {
  watchers.add(f)
  return () => { watchers.delete(f) }
}

/** The command a key press is for, of those that work in `place`: the first in the list with that key. */
export function commandFor(e: KeyboardEvent, place: Place): string | null {
  const key = pressed(e)
  if (!key) return null
  return COMMANDS.find((c) => c.places.includes(place) && keyOf(c.id) === key)?.id ?? null
}

/** How a command's key is shown in a tooltip: '⌘S' (or nothing, with no key). */
export function shownKey(id: string): string {
  const k = keyOf(id)
  return k ? keys(k) : ''
}

// ---------------------------------------------------------------------------------------------------
// Clashes: what else a key does

export interface Clash {
  says: string // what to tell the user
  refused: boolean // a key that can't be used for this
}

/** What the browser keeps, and what people expect of a key. */
const BROWSER_KEEPS = ['Mod-w', 'Mod-t', 'Mod-n', 'Mod-Shift-n', 'Mod-Shift-t', 'Mod-Shift-w', 'Ctrl-Tab', 'Ctrl-Shift-Tab', 'Mod-Tab',
  ...(MAC ? ['Mod-q', 'Mod-h', 'Mod-m', 'Mod-`', 'Mod-Space', 'Mod-Alt-Escape'] : ['Alt-F4', 'Mod-Shift-q'])].map(normalKey)
const EVERYDAY = (): [string, string][] => [
  ['Mod-c', t('Copy')], ['Mod-v', t('Paste')], ['Mod-x', t('Cut')], ['Mod-a', t('Select all')],
  ['Mod-z', t('Undo')], [MAC ? 'Mod-Shift-z' : 'Mod-y', t('Redo')], ['Mod-f', t('Find')], ['Mod-p', t('Print')], ['Mod-r', t('Reload')],
  ['Mod-=', t('Zoom')], ['Mod--', t('Zoom')], ['Mod-0', t('Zoom')], ['Mod-l', t('The address bar')],
]
/** TeXLoom's own keys that can't be changed, and where they work. */
const FIXED = (): [string, Place, string][] => [
  ['?', 'anywhere', t('This list')],
  ...(['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'] as const).map((k): [string, Place, string] => [k, 'pdf', t('Turning the PDF’s pages')]),
]

/** The editor's own keys (CodeMirror's, as basicSetup has them), passed in so this file stays light. */
export type EditorKeys = { key?: string; mac?: string; win?: string; linux?: string }[]

/** Vim's keys with Ctrl (its others are typing in insert mode), and Emacs's (just their first key). */
const VIM_CTRL = 'a b c d e f i n o p q r t u v w x y [ Space'.split(' ')
function emacsFirstKeys(emacsKeys: string[]): string[] {
  const out: string[] = []
  for (const spec of emacsKeys.flatMap((k) => k.split('|'))) {
    const first = spec.split(' ')[0]
    const ps = first.split(/-(?!$)/)
    const key = ps.pop()!
    if (!ps.length) continue // a key on its own: typing, or Return, Backspace…
    const mods = ps.map((p) => ({ C: 'Ctrl', M: 'Alt', S: 'Shift' })[p] ?? p)
    const name = { Left: 'ArrowLeft', Right: 'ArrowRight', Up: 'ArrowUp', Down: 'ArrowDown', Return: 'Enter', Esc: 'Escape' }[key] ?? key
    out.push(normalKey([...mods, name].join('-')))
  }
  return out
}

/** What else `key` does where command `id` works: the keys the browser keeps are refused, as is typing. */
export function clashesOf(id: string, key: string, others: { editor?: EditorKeys; mode?: { name: string; keys: string[] } } = {}): Clash[] {
  const c = byId.get(id)
  if (!c) return []
  key = normalKey(key)
  const out: Clash[] = []
  const ps = parts(key), last = ps[ps.length - 1], mods = ps.slice(0, -1)
  const typing = !mods.some((m) => m !== 'Shift') && !/^F\d+$/.test(last)
  if (BROWSER_KEEPS.includes(key)) out.push({ says: t('The browser keeps {{keys}} for itself.', { keys: keys(key) }), refused: true })
  if (typing && (c.places.includes('editor') || c.places.includes('anywhere'))) out.push({ says: t('Without ⌘, Ctrl or Alt it would type in the editor and in text fields.'), refused: true })
  if (key === 'Escape' || key === 'Tab' || key === 'Shift-Tab') out.push({ says: t('{{keys}} leaves the editor and moves between buttons.', { keys: keys(key) }), refused: true })
  const overlaps = (places: Place[]) => places.some((p) => p === 'anywhere' || c.places.includes('anywhere') || c.places.includes(p))
  for (const other of COMMANDS) {
    if (other.id !== id && keyOf(other.id) === key && overlaps(other.places)) out.push({ says: t('Same key as “{{what}}”.', { what: other.what() }), refused: false })
  }
  for (const [k, place, what] of FIXED()) if (normalKey(k) === key && overlaps([place])) out.push({ says: t('Same key as “{{what}}”.', { what }), refused: false })
  for (const [k, what] of EVERYDAY()) if (normalKey(k) === key) out.push({ says: t('Instead of the usual “{{what}}”.', { what }), refused: false })
  // (not for a command's usual key: TeXLoom's ⌘I has always come before CodeMirror's, say)
  if (others.editor && (c.places.includes('editor') || c.places.includes('anywhere')) && !(c.key && normalKey(c.key) === key)) {
    const editorKeys = others.editor.flatMap((b) => { const k = (MAC ? b.mac : b.win ?? b.linux) ?? b.key; return k ? [normalKey(k)] : [] })
    if (editorKeys.includes(key)) out.push({ says: t('Instead of one of the editor’s own keys.'), refused: false })
  }
  if (others.mode && (c.places.includes('editor') || c.places.includes('anywhere')) && others.mode.keys.includes(key)) {
    out.push({ says: t('{{name}} keys use it first in the editor.', { name: others.mode.name }), refused: false })
  }
  return out
}

/** The first keys of the chosen Vim or Emacs mode, for clashesOf. */
export function modeKeys(mode: 'vim' | 'emacs', emacsKeys: string[] = []): string[] {
  return mode === 'vim' ? VIM_CTRL.map((k) => normalKey(`Ctrl-${k}`)) : emacsFirstKeys(emacsKeys)
}

/** A command's key as said after something, ' (⌘S)', or nothing with no key. */
export function keySuffix(id: string): string {
  const k = shownKey(id)
  return k ? t(' ({{keys}})', { keys: k }) : ''
}

/** A tooltip's text with the command's key after it, 'Compile (⌘S)'. */
export const withKey = (text: string, id: string): string => text + keySuffix(id)

/** Gives `el` a tooltip (with a key in it: withKey), kept up to date when keys are changed. */
export function keyedTitle<E extends HTMLElement>(el: E, title: () => string): E {
  const set = () => { el.title = title() }
  set()
  watchKeys(set)
  return el
}
