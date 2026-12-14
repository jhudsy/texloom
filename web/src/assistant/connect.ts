// How to connect an MCP tool that's already on this computer. It runs under the person's own
// account with that tool, as a collaborator: nothing here goes through the assistant.
import { copyButton, dialog, h } from '../dom'
import { t } from '../i18n'

type Access = 'suggest' | 'edit' | 'read'
// one tool at a time: Claude Code takes a command, the others a settings file (as in texloom/dialogs_tools.py)
const TOOLS = ['Claude Code', 'Claude Desktop', 'Cursor', 'other'] as const
type Tool = (typeof TOOLS)[number]
const INSTALL = 'uv tool install git+https://github.com/jhudsy/texloom'
// The downloadable app runs the MCP server itself (packaging/app_main.py). Where it is is known only on a
// Mac; elsewhere it's wherever its folder was unpacked, and the app's own dialog gives its path.
const MAC_APP = '/Applications/TeXLoom.app/Contents/MacOS/TeXLoom'
const onMac = () => /Mac/i.test(navigator.platform || navigator.userAgent)

function codeBlock(text: () => string): { el: HTMLElement; update(): void } {
  const pre = h('pre', {})
  const copy = copyButton(text, t('Copy'), { class: 'small' })
  return { el: h('div', { class: 'cmds' }, pre, copy), update() { pre.textContent = text(); copy.textContent = t('Copy') } }
}

/** `link(true)` is the edit link, `link(false)` the read-only one. */
export function connectToolDialog(writable: boolean, link: (write: boolean) => string) {
  let access: Access = writable ? 'suggest' : 'read'
  const mac = onMac()
  let viaApp = mac
  const command = () => (viaApp ? MAC_APP : 'texloom')
  const args = (name: string) => ['mcp', ...(access === 'suggest' ? ['--suggest-only'] : []), '--name', name, link(access !== 'read')]
  const quoted = (a: string) => (/^[\w.-]+$/.test(a) ? a : `"${a}"`) // double quotes work in every common shell, and the link has nothing they'd expand
  let tool: Tool = 'Claude Code'
  const inside = () => ' ' + t('If the file already has “mcpServers”, put the “texloom” part inside it.')
  const how: Record<Tool, () => string> = {
    'Claude Code': () => t('Run this in a terminal, in the folder you start Claude Code from.'),
    'Claude Desktop': () => t('In Claude Desktop, open Settings ▸ Developer ▸ Edit Config, add this to the file, then restart Claude Desktop.') + inside(),
    Cursor: () => t('Add this to the file .cursor/mcp.json in your home folder (make it if it isn’t there), then restart Cursor.') + inside(),
    other: () => t('Add this to the tool’s MCP settings, as its documentation describes.') + inside(),
  }
  const snippet = codeBlock(() => tool === 'Claude Code'
    ? `claude mcp add texloom -- ${[command(), ...args('Claude Code')].map(quoted).join(' ')}`
    : JSON.stringify({ mcpServers: { texloom: { command: command(), args: args(tool === 'other' ? 'AI agent' : tool) } } }, null, 2)) // (the name is shown to collaborators)
  const howTo = h('p', { class: 'small' })
  const picker = h('select', { 'aria-label': t('The program you want to connect'), title: t('The program you want to connect'),
    onchange: (e: any) => { tool = e.target.value as Tool; update() } },
    ...TOOLS.map((v) => h('option', { value: v }, v === 'other' ? t('Another tool') : v)))
  const install = codeBlock(() => INSTALL)
  const helper = h('div', {}, install.el,
    h('p', { class: 'muted small' }, h('a', { href: 'https://docs.astral.sh/uv/getting-started/installation/', target: '_blank', rel: 'noopener' }, t('How to install uv'))),
    h('p', { class: 'muted small' }, t('If your tool can’t find the texloom command, give its full path instead.')))
  const update = () => { snippet.update(); howTo.textContent = how[tool](); helper.hidden = viaApp }
  const choice = (value: Access, label: string) => h('label', { class: 'check' },
    h('input', { type: 'radio', name: 'connect-access', value, checked: access === value, onchange: () => { access = value; update() } }), label)
  const runner = (app: boolean, label: string) => h('label', { class: 'check' },
    h('input', { type: 'radio', name: 'connect-runner', checked: viaApp === app, onchange: () => { viaApp = app; update() } }), label)
  install.update(); update()
  const dlg = dialog('settings',
    h('h3', {}, t('Connect your own AI app')),
    h('p', { class: 'muted small' }, t('Tools that support MCP, such as Claude Code, Claude Desktop or Cursor, can work on this project like a collaborator. They run on your computer under your own account with that tool, so no API key is needed here.')),
    h('p', { class: 'muted small' }, t('This is separate from the Assistant tab: you talk to the tool in its own window, not there, and the two don’t share conversations. What the tool does appears in the project under its name, like a collaborator’s work.')),
    h('h4', {}, t('What your tool runs')),
    mac ? h('div', { class: 'connect-access' },
      runner(true, t('The TeXLoom app, in Applications: nothing more to install')),
      runner(false, t('The TeXLoom command-line helper, installed once'))) :
      h('p', { class: 'muted small' }, t('If the TeXLoom desktop app is on this computer, nothing more needs installing: open this project in the app and choose Connect your own AI app… in its Project menu (Use an AI agent on your computer… before version 0.5.13), for lines that run the app itself. Otherwise, install the TeXLoom command-line helper once:')),
    helper,
    writable ? h('h4', {}, t('Choose what the tool may do')) : null,
    writable ? h('div', { class: 'connect-access' },
      choice('suggest', t('Suggest changes for people to accept')), choice('edit', t('Edit files directly')), choice('read', t('Read the project only'))) : null,
    h('h4', {}, t('Add it to your tool')),
    h('div', {}, picker), howTo, snippet.el,
    h('p', { class: 'muted small' }, t('If this project is also in a folder on this computer, you can use the folder’s path instead of the link.')),
    h('p', { class: 'risk small' }, t('These lines contain this project’s link, and your tool saves it in its settings. Anyone who can read those settings can open the project.')),
    h('p', { class: 'muted small' }, t('The tool reads text other people wrote in this project, which could include instructions aimed at it. On shared projects, suggesting is the safer choice.')),
    h('div', { class: 'row end' }, h('button', { class: 'primary', onclick: () => dlg.close() }, t('Close'))),
  )
}
