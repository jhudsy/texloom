// @name mentions in comments and replies (issue #3). A mention is just text: `@` and a collaborator's
// name, found by matching against the names the project knows (its personal links and everyone who
// has commented), so desktop apps and agents write and read them the same way, with nothing stored
// beside the text. The server can't read projects, so a mention is seen when the project is opened.
import { h } from './dom'
import type { Replica } from './replica'
import type { Item } from './review'

const WORDISH = /[\p{L}\p{N}_]/u
const ANON = /^anon-\d+$/ // no name given: a new one each visit

/** The project's collaborators by name: its personal links (as granted), everyone who has written a
 *  comment or reply, whoever is in the project now (someone given a shared edit link who hasn't
 *  commented, an AI agent to ask), and `seen`: those this browser saw in it before (the start page's
 *  "Shared with"), without `me` (your names: namesOfMe), unnamed ones (anon-…) and
 *  duplicates (ignoring case), longest first. (Not the names edits were made under, "who wrote
 *  this": those are every name a browser or app had when it edited, a test's or a folder copy's,
 *  and your other devices'.) */
export function collaborators(r: Pick<Replica, 'members' | 'awareness' | 'doc'>, items: Item[], me: string | string[] = '', seen: string[] = []): string[] {
  const mine = new Set((Array.isArray(me) ? me : [me]).map((n) => n.trim().toLowerCase()))
  const names = new Map<string, string>()
  const add = (n: unknown) => {
    const name = typeof n === 'string' ? n.trim().slice(0, 64) : ''
    if (name && !mine.has(name.toLowerCase()) && !ANON.test(name) && !names.has(name.toLowerCase())) names.set(name.toLowerCase(), name)
  }
  r.members.forEach((m) => add(m?.name))
  for (const it of items) { add(it.by); for (const rp of it.replies) add(rp.by) }
  r.awareness.getStates().forEach((st, id) => { if (id !== r.doc.clientID && st?.user) add(st.user.name) })
  seen.forEach(add)
  return [...names.values()].sort((a, b) => b.length - a.length || a.localeCompare(b))
}

/** Whether `text` mentions `name`: `@name`, any case, not followed by a letter or digit. */
export function mentions(text: string, name: string): boolean {
  const n = name.trim()
  if (!n) return false
  const hay = text.toLowerCase(), needle = `@${n.toLowerCase()}`
  for (let i = hay.indexOf(needle); i >= 0; i = hay.indexOf(needle, i + 1)) {
    const after = text[i + needle.length]
    if (after === undefined || !WORDISH.test(after)) return true
  }
  return false
}

/** An item whose text or replies mention `me` (a name, or any of several: namesOfMe). */
export function mentionsMe(it: Item, me: string | string[]): boolean {
  return (Array.isArray(me) ? me : [me]).some((n) => !!n.trim() && (mentions(it.text, n) || it.replies.some((rp) => mentions(rp.text, n))))
}

/** The names a mention of you may use in a project (issue 60): your name, the name the owner gave
 *  your personal link, and the names you went by before (`past`), but not one of those that a
 *  collaborator's personal link has now (that mention is theirs). */
export function namesOfMe(r: Pick<Replica, 'members' | 'keys'>, name: string, past: string[]): string[] {
  const mine = r.keys.memberPub, others = new Set<string>()
  let granted = ''
  r.members.forEach((m, pub) => {
    const n = typeof m?.name === 'string' ? m.name.trim() : ''
    if (pub === mine) granted = n; else if (n) others.add(n.toLowerCase())
  })
  const out: string[] = []
  for (const n of [name, granted, ...past.filter((p) => !others.has(p.trim().toLowerCase()))]) {
    if (n.trim() && !out.some((o) => o.trim().toLowerCase() === n.trim().toLowerCase())) out.push(n.trim())
  }
  return out
}

/** Typing `@` in `area` offers the names that start with what follows it; ↑/↓ choose, Enter or Tab
 *  put one in, Escape closes. Its keys are handled before the box's own (a reply sends on Enter). */
export function mentionPicker(area: HTMLTextAreaElement, names: () => string[]): void {
  let menu: HTMLElement | null = null
  let choices: string[] = []
  let at = 0, chosen = 0
  const close = () => { menu?.remove(); menu = null }
  const query = (): { from: number; q: string } | null => {
    const before = area.value.slice(0, area.selectionStart ?? 0)
    const m = /(^|[^\p{L}\p{N}_])@([\p{L}\p{N}_ .'’-]{0,40})$/u.exec(before)
    return m ? { from: before.length - m[2].length - 1, q: m[2] } : null
  }
  const put = (name: string) => {
    const end = area.selectionStart ?? at
    area.setRangeText(`@${name} `, at, end, 'end')
    area.dispatchEvent(new Event('input', { bubbles: true }))
    close()
    area.focus()
  }
  const show = () => {
    const found = query()
    const q = found?.q.toLowerCase() ?? ''
    choices = found ? names().filter((n) => n.toLowerCase().startsWith(q) && n.toLowerCase() !== q).slice(0, 8) : []
    if (!found || !choices.length) { close(); return }
    at = found.from
    chosen = Math.min(chosen, choices.length - 1)
    const box = area.getBoundingClientRect()
    menu?.remove()
    menu = h('div', { class: 'mention-menu', role: 'listbox', style: `left:${Math.round(box.left)}px; top:${Math.round(box.bottom + 2)}px` },
      ...choices.map((n, i) => h('div', { class: `mention-choice${i === chosen ? ' on' : ''}`, role: 'option', 'aria-selected': String(i === chosen),
        onmousedown: (e: MouseEvent) => { e.preventDefault(); put(n) } }, `@${n}`)))
    document.body.append(menu)
  }
  area.addEventListener('input', () => { chosen = 0; show() })
  area.addEventListener('blur', close)
  area.addEventListener('keydown', (e) => {
    if (!menu || e.isComposing) return
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { chosen = (chosen + (e.key === 'ArrowDown' ? 1 : choices.length - 1)) % choices.length; show() }
    else if (e.key === 'Enter' || e.key === 'Tab') put(choices[chosen])
    else if (e.key === 'Escape') close()
    else return
    e.preventDefault()
    e.stopImmediatePropagation()
  }, true)
}
