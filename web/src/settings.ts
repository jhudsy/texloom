// Per-device settings, the first-open setup dialog and the settings dialog.
import { showShortcuts } from './shortcuts'
import { DOWNLOAD_APP, openInApp, sourceNote } from './openinapp'
import type { Replica, StorageMode, SyncMode } from './replica'
import { engineCached, clearEngineCache, defaultEngine } from './compile'
import { h, dialog } from './dom'
import { myName } from './myname'
import { detectMain, mainFile } from './projectfiles'
import { locale, t, LANGUAGES, langPref, setLangPref, type Lang } from './i18n'
import { keyMode, type KeyMode } from './keymodes'
import { editorMarkup, type Markup } from './review'
import { zoteroSection, zoteroStatus } from './zoteroui'
import { githubSection, gitStatus } from './githubui'
import { linkOf as gitLink } from './github'
import { dropboxSection, dropboxStatus } from './dropboxui'
import { integrationCard, type Status } from './integrationcard'
import { assistantSection, assistantStatus } from './assistant/setup'
import { serverInfo } from './servers'
import { usageBox } from './usage'
import { moveCodeDialog } from './movecode'
import { confirmStopStoring } from './storagenotice'
import { getString, readJson, setString, writeJson } from './store'

/** "Codes come from whoever runs this server", with the server's own page about them once known. */
/** The note under Settings ▸ Editor ▸ Keys: what Vim's or Emacs's keys do in TeXLoom. */
const keysNoteEl = h('p', { class: 'muted small' })
function keysNote(el: HTMLElement): HTMLElement {
  const mode = keyMode.mode()
  el.hidden = mode === 'standard'
  el.textContent = mode === 'vim'
    ? t('Vim: :w compiles; u and Ctrl+R undo and redo only your own typing, as the usual undo does.')
    : mode === 'emacs'
      ? t('Emacs: C-x C-s compiles, C-/ undoes only your own typing and C-y pastes what C-k or C-w cut. Emacs keys come first in the editor, so on Windows and Linux Ctrl+A, Ctrl+B, Ctrl+S, Ctrl+V and Ctrl+W do what they do in Emacs (Shift+Insert pastes).')
      : ''
  return el
}

function codeSourceSlot(): HTMLElement {
  const slot = h('span', {})
  import('./storagenotice').then(async ({ codeSource }) => slot.replaceChildren(codeSource(await serverInfo())))
  return slot
}

export type CompileWhere = 'browser' | 'local' | 'none'
export type Device = { sync: SyncMode; compile: CompileWhere; autoCompile: boolean; setup: boolean; spell: boolean; mathPreview: boolean; checks: boolean }

const DEFAULTS: Device = { sync: 'live', compile: 'browser', autoCompile: false, setup: false, spell: true, mathPreview: true, checks: true }

export const prefs = {
  get name(): string { return myName.get() },
  set name(v: string) { if (v !== myName.get()) myName.set(v) },
  device(project: string): Device {
    return { ...DEFAULTS, ...readJson('texloom.device', {}), ...readJson(`texloom.device.${project}`, {}) }
  },
  saveDevice(project: string, d: Device) {
    writeJson(`texloom.device.${project}`, d)
    // New projects default to the choices made most recently.
    const { sync, compile, autoCompile, spell, mathPreview, checks } = d
    writeJson('texloom.device', { sync, compile, autoCompile, spell, mathPreview, checks })
  },
}

/** The interface language for this browser (all projects). Changing it reloads the page. */
export function languagePicker(): HTMLElement {
  return h('label', { class: 'lang' }, t('Interface language'),
    h('select', { 'aria-label': t('Interface language'), onchange: (e: any) => { setLangPref(e.target.value as Lang | 'auto'); location.reload() } },
      h('option', { value: 'auto', selected: langPref() === 'auto' }, t('Automatic (the browser’s language)')),
      ...LANGUAGES.map((l) => h('option', { value: l.id, selected: langPref() === l.id }, l.name))))
}

function radios<T extends string>(name: string, value: T, options: [T, string, string?, boolean?][], onChange: (v: T) => void) {
  return h('div', { class: 'radios' }, ...options.map(([v, label, hint, disabled]) =>
    h('label', { class: disabled ? 'radio disabled' : 'radio' },
      h('input', { type: 'radio', name, value: v, 'aria-label': label, checked: v === value, disabled: !!disabled, onchange: () => onChange(v) }),
      h('span', {}, h('b', {}, label), hint ? h('small', { class: 'muted' }, hint) : ''))))
}

function folderHelp(r: Replica, link: string): HTMLElement {
  const name = (r.meta.get('name') || 'project').toLowerCase().replace(/[^a-z0-9]+/g, '-')
  return h('div', { class: 'cmds' },
    h('p', { class: 'muted' }, t('A web page can’t keep a folder in sync while it’s closed. The TeXLoom app can, for all your projects, from the menu bar or tray, and starting at login if you like:')),
    h('div', { class: 'row' },
      h('button', { class: 'primary', onclick: () => openInApp(link) }, t('Open in the TeXLoom app')),
      h('a', { class: 'small', href: DOWNLOAD_APP, target: '_blank', rel: 'noopener' }, t('Download the app'))),
    h('p', { class: 'muted' }, t('Or with the texloom command-line helper:')),
    h('pre', {}, `texloom clone '${link}' ~/papers/${name}\ntexloom start      # ${t('syncs all your folders; `texloom autostart on` runs it at login')}`),
    h('p', { class: 'muted' }, t('Edit the files with anything (Claude Code, vim, VS Code); changes flow both ways. Install: see the README.')))
}

/** Why the server isn't storing more right now, in words. */
const problemText = (p: string) => ({ 'needs-code': t('needs code'), 'quota-full': t('quota full'), 'code-expired': t('code expired'), 'project-full': t('project full'), 'server-full': t('server full') } as Record<string, string>)[p] ?? p.replace('-', ' ')

const engineNote = async () => (await engineCached()) ? t('already downloaded on this browser') : t('one-time download of ≈125 MB, shared by all projects')

/** Shown the first time a link is opened in this browser. `byApp`: the desktop app opened it,
 *  and already keeps the project in a folder, so where the files live isn't a question. */
export async function setupDialog(r: Replica, link: string, byApp = false, appCompiles = false): Promise<Device> {
  const d = prefs.device(r.keys.project)
  if (appCompiles) d.compile = 'local' // the app that opened it compiles this project's folder
  const note = await engineNote()
  const nameIn = h('input', { value: prefs.name, placeholder: t('Shown to collaborators') }) as HTMLInputElement
  const folderBox = h('div', { hidden: true }, folderHelp(r, link))
  return new Promise((resolve) => {
    const dlg = dialog('setup',
      h('h3', {}, t('Open “{{name}}”', { name: r.meta.get('name') || t('project') })),
      h('p', { class: 'muted' }, r.keys.writable ? t('You can edit this project.') : t('This is a read-only link.')),
      h('label', { class: 'field' }, t('Your name'), nameIn),
      byApp ? h('p', { class: 'muted' }, t('The TeXLoom app on this computer keeps this project in sync with a folder. This browser keeps a copy of its own as well.')) : '',
      byApp ? '' : h('h4', {}, t('Where do the files live?')),
      byApp ? '' : radios('where', 'browser', [
        ['browser', t('Only in this browser'), t('Works offline. Nothing to install. Note: clearing this browser’s data deletes this copy; keep the link so it can be reopened from the server’s copy.')],
        ['folder', t('In this browser and in a folder on this computer'), t('For editing with other tools or agents, and compiling with your own TeX. The folder is a separate copy: delete it like any folder. Choose this only for projects whose editors you trust: your own LaTeX tools may run programs the files ask for.')],
      ], (v) => (folderBox.hidden = v !== 'folder')),
      folderBox,
      h('h4', {}, t('Compiling')),
      radios('compile', d.compile, [
        ['browser', t('In this browser'), t('TeX Live 2026 in WebAssembly — {{note}}.', { note })],
        ['local', t('With my own TeX installation'), t('Your computer compiles it: the TeXLoom app, with “Compile with my own TeX” ticked for this project’s folder (or texloom run <folder> --compile). Its PDF appears here.')],
        ['none', t('Don’t compile here'), t('Just view the PDFs collaborators publish.')],
      ], (v) => (d.compile = v)),
      h('h4', {}, t('Syncing')),
      radios('sync', d.sync, [
        ['live', t('Live'), t('See collaborators’ changes as they type.')],
        ['manual', t('Manual'), t('Keep changes on this device until you press Sync.')],
      ], (v) => (d.sync = v)),
      h('div', { class: 'row end' }, h('span', { class: 'muted small spacer' }, t('You can change all of these later, in Settings.')),
        h('button', { class: 'primary', onclick: () => dlg.close() }, t('Start'))),
    )
    // Only Start closes it: Escape used to, which looked like skipping these choices while it kept them all.
    dlg.addEventListener('cancel', (e) => e.preventDefault())
    nameIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); dlg.close() } })
    dlg.addEventListener('close', () => {
      prefs.name = nameIn.value.trim()
      d.setup = true
      prefs.saveDevice(r.keys.project, d)
      resolve(d)
    })
  })
}

/** Project (shared) + device (local) settings. */
/** The tabs of a project's Settings, for opening it at one. */
export type SettingsTab = 'project' | 'compiling' | 'editor' | 'storage' | 'integrations' | 'you'
const TAB_KEY = 'texloom.settingsTab'

/** The folder this browser syncs the project with (projectview.ts): its name, if one is linked. */
export interface FolderSync { name: () => string | null; choose: () => Promise<void>; stop: () => Promise<void> }

/** Project (shared) + device (local) + your own settings, in tabs; `open` picks the tab (else the last one used). */
export async function settingsDialog(r: Replica, link: (write: boolean) => string, onDevice: (d: Device) => void, folderSync: FolderSync | null, onRemove: () => Promise<void>, open?: SettingsTab) {
  const d = prefs.device(r.keys.project)
  const w = r.keys.writable
  const texFiles = [...r.files.keys()].filter((p) => p.endsWith('.tex')).sort()
  // the compiler's rule when no main file is chosen
  const detectedMain = detectMain(texFiles, (p) => r.files.get(p)?.toString() ?? '') ?? texFiles[0] ?? ''
  // and its engine when none is chosen (LuaLaTeX for markdown, XeLaTeX for fontspec, …): shown as it is
  const detectedEngine = defaultEngine(new Map([...r.files.keys()].map((p) => [p, r.files.get(p)?.toString() ?? ''])), mainFile(r) ?? detectedMain)
  const sel = (key: string, options: [string, string][], def: string) =>
    h('select', { disabled: !w, onchange: (e: any) => r.meta.set(key, e.target.value) },
      ...options.map(([v, l]) => h('option', { value: v, ...(String(r.meta.get(key) ?? def) === v ? { selected: true } : {}) }, l)))
  const note = await engineNote()
  // A server that needs a creation code won't store a project it doesn't have yet: then
  // "keep a copy on the server" isn't something you can choose until a code is entered.
  // (A full allowance or disk is different: storing is allowed, just not right now.)
  const info = r.storeInfo
  let noStorage = r.storeProblem === 'needs-code' || (!!info && !info.registered && !info.canCreate)
  const storageBox = h('div', {})
  let codeRow: HTMLElement | null = null
  const own = w && r.keys.owner // only the owner chooses where the project is kept
  const storageRadios = () => radios('storage', r.storage, [
    ['server', t('Keep an encrypted copy on the server'),
      noStorage ? t('Not available yet: this server stores new projects only with a creation code. Until one is entered, your changes are kept here and reach collaborators who are online.')
        : r.storeProblem ? t('Collaborators get your changes even if you’re never online at the same time. Right now the server isn’t taking more ({{reason}}): your changes are kept here and sent later.', { reason: problemText(r.storeProblem) })
          : t('Collaborators get your changes even if you’re never online at the same time. The server can’t read it.'),
      !own || noStorage],
    ['relay', t('Don’t store anything on the server'), t('The server only passes changes between people who are online at the same time. Choosing this deletes the server’s copy.'), !own],
  ], async (v: StorageMode) => {
    if (!own) return // (only the owner can change it: the radios are disabled)
    if (v === 'relay' && !(await confirmStopStoring(r))) {
      storageBox.replaceChildren(storageRadios()) // back to "keep a copy on the server"
      return
    }
    await r.setStorage(v)
  })
  storageBox.append(storageRadios())
  const cacheBtn = h('button', { onclick: async () => { await clearEngineCache(); cacheBtn.textContent = t('Cleared') } }, t('Remove downloaded TeX engine'))
  const saveDevice = () => { prefs.saveDevice(r.keys.project, d); onDevice(d) }
  const check = (label: string, aria: string, on: boolean, set: (v: boolean) => void) =>
    h('label', { class: 'check' }, h('input', { type: 'checkbox', 'aria-label': aria, checked: on, onchange: (e: any) => { set(e.target.checked); saveDevice() } }), label)
  const whose = (text: string) => h('p', { class: 'muted small whose' }, text)
  let dlg: HTMLDialogElement
  /** The folder this browser syncs with, and Stop syncing; or why to choose one, and Choose a folder. */
  const folderBox = (f: FolderSync) => {
    const box = h('div', {})
    const render = () => {
      const name = f.name()
      box.replaceChildren(...(name ? [
        h('p', { class: 'small' }, t('This browser keeps the project in sync with the folder “{{name}}” while this tab is open.', { name })),
        h('div', { class: 'row' },
          h('button', { onclick: async () => { await f.stop(); render() } }, t('Stop syncing')),
          h('button', { onclick: async () => { dlg.close(); await f.choose() } }, t('Choose another folder…'))),
      ] : [
        h('p', { class: 'muted small' }, t('This browser can sync a folder itself while this tab is open: nothing to install. Changes go both ways; files changed on both sides take the folder’s version (it stays in History).')),
        h('p', { class: 'muted small' }, t('Collaborators’ files are written there. TeXLoom won’t write files that LaTeX tools run as programs, and points out lines that ask to run one, but compile the folder with your own tools only if you trust everyone who can edit this project.')),
        h('div', { class: 'row' }, h('button', { class: 'primary', onclick: async () => { dlg.close(); await f.choose() } }, t('Choose a folder…'))),
      ]))
    }
    render()
    return box
  }

  // Each tab: what it is, and whose settings it holds.
  const tabs: Record<SettingsTab, { label: string; body: () => (HTMLElement | null)[] }> = {
    project: { label: t('Project'), body: () => [
      whose(w ? t('Shared with everyone in the project.') : t('Shared with everyone in the project. This link can only read them.')),
      h('div', { class: 'grid' },
        h('span', {}, t('Main file')), sel('main', texFiles.map((p) => [p, p]), detectedMain),
        h('span', {}, t('Engine')), sel('engine', [['pdflatex', 'pdfLaTeX'], ['xelatex', 'XeLaTeX'], ['lualatex', 'LuaLaTeX']], detectedEngine),
        h('span', {}, t('Bibliography')), sel('bib', [['auto', t('Detect automatically')], ['bibtex', 'BibTeX'], ['biber', 'Biber'], ['none', t('None')]], 'auto'),
        h('span', {}, t('Spelling')), sel('lang', [['', t('Browser’s language')], ['en-GB', t('English (UK)')], ['en-US', t('English (US)')], ['de', t('German')], ['fr', t('French')],
          ['es', t('Spanish')], ['it', t('Italian')], ['nl', t('Dutch')], ['pt', t('Portuguese')], ['sv', t('Swedish')], ['pl', t('Polish')]], ''),
      ),
      h('h4', {}, t('Remove')),
      h('p', { class: 'muted small' },
        t('Remove this project from this browser; or, as the owner, from the server too, or delete it for everyone. Folders on your computer keep their files.')),
      h('div', { class: 'row' }, h('button', { class: 'danger', onclick: async () => { dlg.close(); await onRemove() } }, t('Remove…'))),
    ] },
    compiling: { label: t('Compiling'), body: () => [
      whose(t('Only on this device.')),
      radios('compile', d.compile, [
        ['browser', t('Compile in this browser'), `${note[0].toUpperCase()}${note.slice(1)}.`],
        ['local', t('Compile with my own TeX'), t('Your computer compiles it: the TeXLoom app, with “Compile with my own TeX” ticked for this project’s folder (or texloom run <folder> --compile). Its PDF appears here.')],
        ['none', t('Don’t compile here')],
      ], (v) => { d.compile = v; saveDevice() }),
      check(t('Recompile automatically after I stop typing'), t('Recompile automatically'), d.autoCompile, (v) => (d.autoCompile = v)),
      h('h4', {}, t('Downloaded TeX engine')),
      h('p', { class: 'muted small' }, t('This browser keeps the in-browser TeX engine after the first compile (about 125 MB, shared by all projects). Remove it to free the space; it downloads again when needed.')),
      h('div', { class: 'row' }, cacheBtn),
    ] },
    editor: { label: t('Editor'), body: () => [
      whose(t('Only on this device.')),
      check(t('Check spelling (uses the browser’s dictionary; LaTeX commands, maths and labels are skipped)'), t('Check spelling'), d.spell, (v) => (d.spell = v)),
      check(t('Preview the equation under the cursor'), t('Preview equations'), d.mathPreview, (v) => (d.mathPreview = v)),
      check(t('Point out common LaTeX mistakes (unclosed environments, stray braces, \\label before \\caption, quotes, ties, …)'), t('Point out common mistakes'), d.checks, (v) => (d.checks = v)),
      h('label', { class: 'field' }, t('Suggested changes in the editor:'),
        h('select', { 'aria-label': t('Suggested changes in the editor:'), onchange: (e: any) => editorMarkup.set(e.target.value as Markup) },
          ...([['none', t('Not marked (see the Review tab)')], ['simple', t('Underlined')], ['all', t('In full (removed text struck through)')]] as [Markup, string][])
            .map(([v, label]) => h('option', { value: v, selected: editorMarkup.mode() === v }, label)))),
      h('label', { class: 'field' }, t('Keys:'),
        h('select', { 'aria-label': t('Keys:'), onchange: (e: any) => { keyMode.set(e.target.value as KeyMode); keysNote(keysNoteEl) } },
          ...([['standard', t('Standard')], ['vim', 'Vim'], ['emacs', 'Emacs']] as [KeyMode, string][])
            .map(([v, label]) => h('option', { value: v, selected: keyMode.mode() === v }, label)))),
      keysNote(keysNoteEl),
      h('p', {}, h('button', { onclick: () => showShortcuts() }, t('Keyboard shortcuts'))), // (over Settings: Done comes back here)
    ] },
    storage: { label: t('Sync & storage'), body: () => [
      h('h4', {}, t('Syncing'), h('small', { class: 'muted' }, ' — ' + t('only on this device'))),
      radios('sync', d.sync, [
        ['live', t('Live sync')],
        ['manual', t('Manual sync'), t('Changes stay here until you press Sync (e.g. to finish a thought, or save bandwidth).')],
      ], (v) => { d.sync = v; saveDevice() }),
      h('h4', {}, t('Server storage'), h('small', { class: 'muted' }, ' — ' + t('shared with everyone in the project'))),
      own ? null : whose(t('Only the project’s owner can change this.')),
      storageBox,
      usageBox(r),
      own && r.storage === 'server' && !noStorage ? h('div', { class: 'row' }, // (registered may not be known yet: the server says if there's nothing to move)
        h('button', { onclick: () => moveCodeDialog(r) }, t('Move to another code…')),
        h('span', { class: 'muted small' }, r.storeProblem === 'code-expired' || r.storeProblem === 'quota-full'
          ? t('The code this project is stored under has run out: move it to one with room.')
          : t('Its storage counts against the code it was first stored with.'))) : null,
      codeRow = noStorage ? h('div', { class: 'row' },
        h('button', { onclick: async () => {
          const { askCode } = await import('./storagenotice')
          if (!(await askCode())) return
          r.retryStore() // reconnects with the code; the server then stores this project
          noStorage = false
          storageBox.replaceChildren(storageRadios())
          codeRow?.remove()
        } }, t('Enter creation code…')),
        codeSourceSlot()) : h('div', { class: 'row' },
        h('button', { onclick: async () => { const { askCode } = await import('./storagenotice'); if (await askCode()) r.retryStore() } }, t('Creation code…')),
        h('span', { class: 'muted small' }, t('Needed only to store new projects on servers that ask for one.'), ' ', codeSourceSlot())),
      h('h4', {}, t('Keep a copy in a folder on this computer')),
      // a browser can't see above the folder it's given, so it can't tell whether that's part of a clone: say it
      gitLink(r) ? h('p', { class: 'risk small' }, t('This project is kept in step with the git repository {{repo}}. Don’t choose a folder that’s in a clone of it: changes would then come into the clone twice, through the folder and through git. For a clone, use the TeXLoom app with “Keep this folder’s git repository in step”.', { repo: gitLink(r)!.repo })) : null,
      folderSync ? folderBox(folderSync) : null,
      folderSync ? h('p', { class: 'muted small' }, t('Or, to keep it in sync without a browser (and compile with your own TeX):')) : null,
      folderSync ? null : h('p', { class: 'muted small' }, !w
        ? t('This link is read-only, so this browser doesn’t keep a folder in sync.')
        : t('This browser can’t keep a folder in sync itself: only Chrome, Edge and other Chromium browsers on a computer can, not Safari or Firefox (in Brave, turn on “File System Access API” in brave://flags). The TeXLoom app works whichever browser you use:')),
      folderHelp(r, link(w)),
    ] },
    integrations: { label: t('Integrations'), body: () => [
      whose(t('Your accounts are yours alone and stay with you; what a project links to is shared with everyone in it.')),
      ...([ // in alphabetical order
        [t('Assistant'), assistantStatus, () => assistantSection({ writable: w, link })],
        ['Dropbox', () => dropboxStatus(r), () => dropboxSection(r, () => prefs.name, w)],
        [t('Git repositories'), () => gitStatus(r), () => githubSection(r, () => prefs.name, w)],
        ['Zotero', () => zoteroStatus(r), () => zoteroSection(r, () => prefs.name, w)],
      ] as [string, () => Status, () => HTMLElement][]).sort(([a], [b]) => a.localeCompare(b, locale)).map(([name, status, body]) => integrationCard(name, status, body())),
    ] },
    you: { label: t('You'), body: () => [
      whose(t('Yours, in every project in this browser.')),
      h('label', { class: 'field' }, t('Your name'), h('input', { value: prefs.name, onchange: (e: any) => (prefs.name = e.target.value) })),
      h('p', { class: 'muted small' }, t('Shown to collaborators: beside your cursor, on comments and suggestions, and in “Who wrote this”.')),
      languagePicker(),
    ] },
  }

  const ids = Object.keys(tabs) as SettingsTab[]
  let current: SettingsTab = open ?? (() => { const v = getString(TAB_KEY) as SettingsTab; return ids.includes(v) ? v : 'project' })()
  const panel = h('div', { class: 'tabpanel', role: 'tabpanel' })
  const buttons = ids.map((id) => h('button', { class: 'tab', role: 'tab', id: `settings-tab-${id}`, onclick: () => show(id), onkeydown: (e: KeyboardEvent) => {
    const step = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[e.key]
    if (!step) return
    e.preventDefault()
    const next = ids[(ids.indexOf(id) + step + ids.length) % ids.length]
    show(next)
    buttons[ids.indexOf(next)].focus()
  } }, tabs[id].label))
  function show(id: SettingsTab) {
    current = id
    setString(TAB_KEY, id)
    buttons.forEach((b, i) => { const on = ids[i] === id; b.setAttribute('aria-selected', String(on)); b.tabIndex = on ? 0 : -1 })
    panel.setAttribute('aria-labelledby', `settings-tab-${id}`)
    panel.replaceChildren(...tabs[id].body().filter((x): x is HTMLElement => !!x))
    panel.scrollTop = 0
    buttons[ids.indexOf(id)].scrollIntoView({ block: 'nearest', inline: 'nearest' }) // in a row of tabs on a phone
  }
  dlg = dialog('settings tabbed',
    h('h3', {}, t('Settings')),
    h('div', { class: 'tabbox' }, h('div', { class: 'tablist', role: 'tablist', 'aria-orientation': 'vertical' }, ...buttons), panel),
    h('div', { class: 'row end foot' }, sourceNote(), h('span', { class: 'spacer' }),
      h('button', { class: 'primary', onclick: () => dlg.close() }, t('Done'))),
  )
  show(current)

}
