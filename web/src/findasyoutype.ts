// Find as you type: while the find bar is open, each change to what is searched for (a letter typed or
// deleted, "match case", "regexp", "by word") selects the first match at or after the start of the
// selection, wrapping round to the top, as most editors do. CodeMirror's own bar only highlights the
// matches until Enter is pressed. Opening the bar moves nothing; Enter still goes on to the next match.

import { EditorState, type Extension, type Transaction } from '@codemirror/state'
import { getSearchQuery, searchPanelOpen, setSearchQuery, type SearchQuery } from '@codemirror/search'

/** The first non-empty match of `query` from `from` on, else the first from the top (or null). */
export function firstMatch(state: EditorState, query: SearchQuery, from: number): { from: number, to: number } | null {
  if (!query.valid) return null
  for (const start of [from, 0]) {
    const cur = query.getCursor(state, start)
    for (let m = cur.next(); !m.done; m = cur.next()) if (m.value.to > m.value.from) return m.value
  }
  return null
}

function jump(tr: Transaction): Transaction | readonly [Transaction, { selection: { anchor: number, head: number }, scrollIntoView: true }] {
  if (!tr.effects.some((e) => e.is(setSearchQuery))) return tr
  // only once the bar is open: opening it (with the last search, or the selected text) moves nothing
  if (!searchPanelOpen(tr.startState) || !searchPanelOpen(tr.state)) return tr
  const query = getSearchQuery(tr.state)
  if (query.eq(getSearchQuery(tr.startState))) return tr
  const m = firstMatch(tr.state, query, tr.startState.selection.main.from)
  return m ? [tr, { selection: { anchor: m.from, head: m.to }, scrollIntoView: true }] : tr
}

export const findAsYouType: Extension = EditorState.transactionFilter.of(jump)
