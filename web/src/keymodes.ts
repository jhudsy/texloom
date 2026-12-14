// Vim and Emacs key bindings in the editor (@replit/codemirror-vim and -emacs), for whoever chooses one in
// Settings: this browser only, every project. Loaded only once chosen, so nobody else downloads them.
// Each keeps TeXLoom's ways where they differ from CodeMirror's: undo is the editor's own (only what was
// typed here, never collaborators' changes), and Vim's :w and Emacs's C-x C-s compile, as ⌘S does.
import type { Extension } from '@codemirror/state'
import type { EditorView } from '@codemirror/view'
import { getString, setString } from './store'
import { modeKeys } from './keybindings'

export type KeyMode = 'standard' | 'vim' | 'emacs'

export const keyMode = (() => {
  const KEY = 'texloom.keys'
  const saved = getString(KEY)
  let mode: KeyMode = saved === 'vim' || saved === 'emacs' ? saved : 'standard'
  const watchers = new Set<() => void>()
  return {
    mode: () => mode,
    set(m: KeyMode) {
      if (m === mode) return
      mode = m
      setString(KEY, m === 'standard' ? null : m)
      watchers.forEach((f) => f())
    },
    watch(f: () => void) { watchers.add(f); return () => { watchers.delete(f) } },
  }
})()

/** What the modes do TeXLoom's way, for the editor showing now (there is one per page). */
export interface KeyModeHooks {
  undo: (v: EditorView) => boolean
  redo: (v: EditorView) => boolean
  compile: () => void
}

let hooks: KeyModeHooks | null = null
const loaded: Partial<Record<KeyMode, Promise<Extension>>> = {}

/** The extension for `mode` (nothing for the standard keys), loading its package the first time. */
export function keyModeExtension(mode: KeyMode, h: KeyModeHooks): Promise<Extension> {
  hooks = h
  if (mode === 'standard') return Promise.resolve([])
  return (loaded[mode] ??= mode === 'vim' ? loadVim() : loadEmacs())
}

async function loadVim(): Promise<Extension> {
  const { vim, Vim, CodeMirror } = await import('@replit/codemirror-vim')
  // u, Ctrl-R and :undo/:redo go through CodeMirror.commands (its undo history otherwise)
  const commands = (CodeMirror as unknown as { commands: Record<string, (cm: { cm6: EditorView }) => void> }).commands
  commands.undo = (cm) => { hooks?.undo(cm.cm6) }
  commands.redo = (cm) => { hooks?.redo(cm.cm6) }
  Vim.defineEx('write', 'w', () => hooks?.compile())
  return vim({ status: true }) // (status: the mode, and what's typed after : or /, below the editor)
}

async function loadEmacs(): Promise<Extension> {
  const { emacs, EmacsHandler } = await import('@replit/codemirror-emacs')
  // its own bindings for undo and redo, given the editor's undo instead of CodeMirror's history
  EmacsHandler.bindKey('C-/|C-x u|S-C--|C-z', (v: EditorView) => { hooks?.undo(v) })
  EmacsHandler.bindKey('S-C-/|S-C-x u|C--|S-C-z', (v: EditorView) => { hooks?.redo(v) })
  EmacsHandler.bindKey('C-x C-s', () => { hooks?.compile() })
  return emacs()
}

/** The keys the chosen Vim or Emacs mode takes in the editor (keybindings.ts's clashes), or null. */
export async function modeKeyList(): Promise<{ name: string; keys: string[] } | null> {
  const mode = keyMode.mode()
  if (mode === 'vim') return { name: 'Vim', keys: modeKeys('vim') }
  if (mode === 'emacs') {
    const { emacsKeys } = await import('@replit/codemirror-emacs')
    return { name: 'Emacs', keys: modeKeys('emacs', Object.keys(emacsKeys)) }
  }
  return null
}
