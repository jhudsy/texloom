// Checks the keyboard commands (src/keybindings.ts): which command a key press is, on a Mac and
// elsewhere, with keyboards that type other letters (AZERTY, Russian) and Alt's dead keys; keys given
// to commands instead of the usual ones, kept in localStorage; and what's said about clashes.
import { pathToFileURL } from 'node:url'
import path from 'node:path'
import { browser, load, tally, web } from './lib.mjs'

const saved = new Map()
browser({ localStorage: { getItem: (k) => saved.get(k) ?? null, setItem: (k, v) => saved.set(k, String(v)), removeItem: (k) => saved.delete(k) } })
const as = (platform) => Object.defineProperty(globalThis, 'navigator', { value: { platform, userAgent: platform, language: 'en' }, configurable: true })

as('Win32')
await load('src/keybindings.ts')
const file = pathToFileURL(path.join(web, 'node_modules/.cache/check-keybindings/keybindings.mjs')).href
const pc = await import(file + '?pc')
as('MacIntel')
const mac = await import(file + '?mac')

const c = tally()
/** A key press: key and code, and modifiers as 'mcas' (meta, ctrl, alt, shift); AltGr with 'g'. */
const press = (key, code, mods = '') => ({
  key, code, metaKey: mods.includes('m'), ctrlKey: mods.includes('c'), altKey: mods.includes('a'), shiftKey: mods.includes('s'),
  isComposing: false, getModifierState: (m) => m === 'AltGraph' && mods.includes('g'),
})
const is = (k, e, place, want) => c.check(`${k === mac ? 'Mac' : 'PC'}: ${JSON.stringify(e.key)} ${e.code} ${['meta', 'ctrl', 'alt', 'shift'].filter((m) => e[`${m}Key`]).join('+')} in ${place} → ${want}`,
  k.commandFor(e, place) === want, `got ${k.commandFor(e, place)} (${k.pressed(e)})`)

// ---- the usual keys ----
c.check('Mac and PC told apart', mac.MAC && !pc.MAC)
is(pc, press('s', 'KeyS', 'c'), 'anywhere', 'compile')
is(pc, press('s', 'KeyS', 'm'), 'anywhere', null) // the Windows key
is(mac, press('s', 'KeyS', 'm'), 'anywhere', 'compile')
is(mac, press('s', 'KeyS', 'c'), 'anywhere', null) // ⌃S on a Mac isn't ⌘S
is(pc, press('F', 'KeyF', 'cs'), 'anywhere', 'searchProject')
is(pc, press('ArrowRight', 'ArrowRight', 'ca'), 'anywhere', 'showInPdf')
is(mac, press('ArrowLeft', 'ArrowLeft', 'ma'), 'anywhere', 'showSource')
is(pc, press('e', 'KeyE', 'ca'), 'editor', 'suggestMode')
is(pc, press('e', 'KeyE', 'ca'), 'anywhere', null) // an editor command, not the page's
is(mac, press('Dead', 'KeyE', 'ma'), 'editor', 'suggestMode') // ⌥E is a dead key on a Mac
is(mac, press('µ', 'KeyM', 'ma'), 'editor', 'comment') // ⌥M types µ
is(mac, press('µ', 'KeyM', 'ma'), 'pdf', 'comment')
is(pc, press('€', 'KeyE', 'cag'), 'editor', null) // AltGr+E types €
is(pc, press('b', 'KeyB', 'c'), 'editor', 'bold')
is(pc, press('a', 'KeyQ', 'c'), 'editor', null) // AZERTY: Ctrl+A is select all, wherever A is…
is(pc, press('i', 'KeyI', 'c'), 'editor', 'italic')
is(pc, press('и', 'KeyB', 'c'), 'editor', 'bold') // …and a Russian keyboard's И is where B is
is(pc, press('c', 'KeyC', ''), 'pdf', 'pdfComment')
is(pc, press('c', 'KeyC', ''), 'editor', null)
is(pc, press('C', 'KeyC', 's'), 'pdf', null) // ⇧C isn't C
is(pc, press('Control', 'ControlLeft', 'c'), 'anywhere', null) // a modifier on its own
c.check('a symbol is written without its Shift: ⇧/ is ?', pc.pressed(press('?', 'Slash', 's')) === '?' && pc.pressed(press('/', 'Slash', 'c')) === 'Mod-/')
c.check('Alt with a symbol keeps what it types (⌥/ on a Mac is ÷)', mac.pressed(press('÷', 'Slash', 'a')) === 'Alt-÷')
c.check('keys written in any order and case are the same', pc.normalKey('Shift-Ctrl-K') === 'Mod-Shift-k' && mac.normalKey('Shift-Cmd-K') === 'Mod-Shift-k' && mac.normalKey('Ctrl-Space') === 'Ctrl-Space')
c.check('the - key', pc.normalKey('Mod--') === 'Mod--' && pc.keys('Mod--') === 'Ctrl+-')
c.check('keys shown as on the keyboard', mac.keys('Mod-Alt-m') === '⌘⌥M' && pc.keys('Mod-Alt-m') === 'Ctrl+Alt+M' && mac.keys('Mod-Shift-f') === '⌘⇧F')
c.check('tooltips say the key', pc.withKey('Compile', 'compile') === 'Compile (Ctrl+S)' && mac.withKey('Compile', 'compile') === 'Compile (⌘S)')

// ---- other keys ----
let told = 0
const unwatch = pc.watchKeys(() => told++)
pc.setKey('compile', pc.pressed(press('k', 'KeyK', 'ca')))
is(pc, press('k', 'KeyK', 'ca'), 'anywhere', 'compile')
is(pc, press('s', 'KeyS', 'c'), 'anywhere', null)
c.check('a changed key is kept in localStorage', JSON.parse(saved.get('texloom.shortcuts')).compile === 'Mod-Alt-k')
c.check('watchers told of a change', told === 1)
c.check('a changed key is marked, its tooltip follows', pc.isChanged('compile') && pc.withKey('Compile', 'compile') === 'Compile (Ctrl+Alt+K)')
pc.setKey('compile', 'Mod-s')
c.check('the usual key again is no change', !pc.isChanged('compile') && !saved.has('texloom.shortcuts'))
pc.setKey('bold', null)
is(pc, press('b', 'KeyB', 'c'), 'editor', null)
c.check('no key: none shown', pc.withKey('Bold', 'bold') === 'Bold' && pc.isChanged('bold'))
pc.setKey('italic', 'Mod-b')
is(pc, press('b', 'KeyB', 'c'), 'editor', 'italic')
pc.resetKeys()
is(pc, press('b', 'KeyB', 'c'), 'editor', 'bold')
c.check('back to the usual keys for all', !saved.has('texloom.shortcuts') && told === 5)
unwatch()

// ---- clashes ----
const says = (k, id, key, others) => k.clashesOf(id, key, others)
const refused = (k, id, key, others) => says(k, id, key, others).some((x) => x.refused)
c.check('keys the browser keeps are refused', refused(pc, 'compile', 'Mod-w') && refused(pc, 'compile', 'Mod-Shift-t') && refused(mac, 'compile', 'Mod-q') && !refused(pc, 'compile', 'Mod-q'))
c.check('a key that would type is refused in the editor and anywhere, not in the PDF', refused(pc, 'compile', 'k') && refused(pc, 'bold', 'Shift-k') && !refused(pc, 'pdfComment', 'k'))
c.check('F keys may be used alone', !refused(pc, 'compile', 'F5'))
c.check('Escape and Tab are refused', refused(pc, 'pdfComment', 'Escape') && refused(pc, 'compile', 'Tab'))
const same = says(pc, 'compile', 'Mod-b')
c.check('another command\'s key, where both work, is a clash (not refused)', same.length === 1 && !same[0].refused && same[0].says.includes('Bold'))
c.check('…but not where they don\'t both work', says(pc, 'pdfComment', 'Mod-b').length === 0)
c.check('an everyday key is said', says(pc, 'compile', 'Mod-c').some((x) => x.says.includes('Copy')))
c.check('the PDF\'s page keys are said', says(pc, 'pdfComment', 'ArrowLeft').some((x) => x.says.includes('PDF')))
c.check('the editor\'s own keys are said', says(pc, 'bold', 'Mod-d', { editor: [{ key: 'Mod-d' }] }).length === 1 && says(pc, 'bold', 'Mod-d', { editor: [{ key: 'Mod-d', win: 'Mod-e' }] }).length === 0)
const emacs = { name: 'Emacs', keys: pc.modeKeys('emacs', ['C-s', 'C-x C-s', 'M-x', 'Up|C-p']) }
c.check('Emacs\'s first keys', ['Mod-s', 'Mod-x', 'Alt-x', 'Mod-p'].every((k) => emacs.keys.includes(k)) && !emacs.keys.includes('ArrowUp'))
c.check('Emacs taking a key first is said', says(pc, 'compile', 'Mod-s', { mode: emacs }).some((x) => x.says.includes('Emacs')))
c.check('on a Mac Emacs takes ⌃S, not ⌘S', mac.modeKeys('emacs', ['C-s']).includes('Ctrl-s') && says(mac, 'compile', 'Mod-s', { mode: { name: 'Emacs', keys: mac.modeKeys('emacs', ['C-s']) } }).length === 0)
c.check('Vim\'s Ctrl keys', pc.modeKeys('vim').includes('Mod-r') && mac.modeKeys('vim').includes('Ctrl-r'))
c.report()
