// The keys that move the slides, in the presenter view, the audience window and full screen: a
// clicker's (Page Up/Down, and some send space, Enter or the arrows) and the keyboard's. 'click' is a
// click in the audience window.
export const NEXT = new Set(['ArrowRight', 'ArrowDown', 'PageDown', ' ', 'Enter', 'n', 'N', 'click'])
export const PREV = new Set(['ArrowLeft', 'ArrowUp', 'PageUp', 'Backspace', 'p', 'P'])

/** What a key does to the slides. */
export type SlideAction = 'next' | 'prev' | 'first' | 'last' | 'black' | 'white' | 'overview' | 'pointer' | 'stop'

const OTHERS: Record<string, SlideAction> = {
  Home: 'first', End: 'last', b: 'black', B: 'black', '.': 'black', w: 'white', W: 'white', ',': 'white', o: 'overview', O: 'overview', l: 'pointer', L: 'pointer', Escape: 'stop',
}

export const slideAction = (key: string): SlideAction | null => (NEXT.has(key) ? 'next' : PREV.has(key) ? 'prev' : OTHERS[key] ?? null)

/** The key pressed, with the digit row's keys as their digits: on a French (AZERTY) or Czech keyboard
 *  they type & é " … without Shift, and a frame's number is typed without it there too. */
export const keyOf = (e: KeyboardEvent) => /^Digit[0-9]$/.test(e.code) && !/^[0-9]$/.test(e.key) && !e.shiftKey ? e.code.slice(5) : e.key

/** Whether a key press is for the slides: not with ⌘, Ctrl or Alt (the browser's), nor Tab (moving between buttons). */
export const plainKey = (e: KeyboardEvent) => !(e.metaKey || e.ctrlKey || e.altKey || e.key === 'Tab')
