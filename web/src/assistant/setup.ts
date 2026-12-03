// The assistant's settings, in this browser: its providers (set up one by one), your instructions and the tool
// servers. Opened from the Assistant tab's ⚙ and from Settings ▸ Integrations, which is where it's first set up:
// the tab is shown only once a provider is.
import { connectToolDialog } from './connect'
import { dialog, h } from '../dom'
import { aiPrefs, anySetUp, assistantChanged, findOnThisComputer, inUse, onAssistantChange, listModels, MAX_INSTRUCTIONS, PRESETS, PROVIDERS, serverAddress } from './providers'
import { createSession, explainError } from './llm'
import { checkUrl, explainServerError, testServer, toolServers, type ToolServer } from './servers'
import { locale, t, tn } from '../i18n'
import { md } from './md'
import { quiet } from '../quiet'
import type { Status } from '../integrationcard'

export interface SetupHost {
  writable: boolean
  link: (write: boolean) => string // the project's edit or read-only link
  /** Shows what the assistant is sent (from the tab, where there's a conversation); `toMine` goes to your instructions. */
  sent?: (toMine: () => void) => void
}

const EFFORTS: [value: string, label: string][] = [['low', t('low')], ['medium', t('medium')], ['high', t('high')], ['xhigh', t('xhigh')], ['max', t('max')]]

/** A datalist offers only the options matching what's in the field, so with a model chosen it offered
 *  that one alone. While the field has focus it's emptied (the model stays visible as its placeholder)
 *  so every model is offered, and the model is put back if nothing else was chosen. */
function offerEveryModel(input: HTMLInputElement): HTMLInputElement {
  const placeholder = input.placeholder
  let was = ''
  input.addEventListener('focus', () => { was = input.value; if (was) { input.placeholder = was; input.value = '' } })
  input.addEventListener('blur', () => { if (!input.value.trim()) input.value = was; input.placeholder = placeholder })
  return input
}

/** The assistant's settings. Changes reach the tab through onAssistantChange. */
export function assistantSettings(host: SetupHost) {
  // shown first: the one in use, or (nothing set up yet) Anthropic
  let id = inUse()
  const which = h('select', { 'aria-label': t('Provider'), onchange: () => { keep(); id = which.value; fill() } },
    ...PROVIDERS.map((p) => h('option', { value: p }))) as HTMLSelectElement
  const labelProviders = () => PROVIDERS.forEach((p, i) => {
    (which.options[i] as HTMLOptionElement).textContent = PRESETS[p].label + (aiPrefs.setUp(p) ? ` — ${t('set up')}` : '')
  })
  const box = h('div', { class: 'provider-box' })
  const status = h('p', { class: 'muted small', role: 'status' })
  let fields: { base: HTMLInputElement; key: HTMLInputElement; model: HTMLInputElement; effort: HTMLSelectElement; context: HTMLInputElement } | null = null

  /** The provider shown, with its fields; set up, or with what it takes to set it up. */
  function fill() {
    labelProviders()
    which.value = id
    status.textContent = ''
    const c = aiPrefs.get(id)
    const ready = aiPrefs.setUp(id)
    const self = id === 'selfhosted'
    const base = h('input', { value: c.baseUrl, placeholder: self ? t('empty: find Ollama or LM Studio on this computer') : PRESETS[id].baseUrl,
      title: t('A full address, or just a server and port, such as gpu-box:11434 or localhost:1234') }) as HTMLInputElement
    const willUse = h('div', { class: 'muted small' })
    const showAddress = () => {
      const a = serverAddress(base.value, c.kind)
      willUse.textContent = a === null ? t('That isn’t an address.') : a && a !== base.value.trim() ? t('Will use {{address}}', { address: a }) : ''
    }
    base.addEventListener('input', showAddress)
    showAddress()
    const key = h('input', { type: 'password', value: c.apiKey, placeholder: self ? t('optional') : c.kind === 'anthropic' ? 'sk-ant-…' : 'sk-…', autocomplete: 'off' }) as HTMLInputElement
    const model = offerEveryModel(h('input', { value: c.model, list: 'ai-models-dlg', placeholder: t('one not listed, if the server has no list') }) as HTMLInputElement)
    const effort = h('select', {}, ...EFFORTS.map(([e, label]) => h('option', { value: e, ...(e === c.effort ? { selected: true } : {}) }, label))) as HTMLSelectElement
    const context = h('input', { type: 'number', min: 1024, step: 1024, value: c.contextWindow ?? '', placeholder: t('automatic'),
      title: t('How many tokens the model can take in at once. Long conversations are summarised before they reach it.') }) as HTMLInputElement
    fields = { base, key, model, effort, context }
    const found = h('span', { class: 'muted small' })
    if (ready && c.model) {
      createSession(c, [], '').contextWindow()
        .then((n) => { found.textContent = n ? t('Found: {{n}} tokens', { n: n.toLocaleString(locale) }) : t('Not found: enter it if you know it') })
        .catch((e) => quiet('the model’s context size wasn’t found: the field stays empty', e))
    }
    const setUp = h('button', { class: 'primary', onclick: () => void setUpThis(setUp) }, self ? t('Connect') : t('Set up')) as HTMLButtonElement
    const remove = h('button', { onclick: () => {
      aiPrefs.save(id, { apiKey: '', models: [], model: '', on: false, ...(self ? { baseUrl: '' } : {}) })
      settled()
      fill()
    } }, t('Remove'))
    box.replaceChildren(
      c.help ? Object.assign(h('p', { class: 'muted small' }), { innerHTML: md(c.help) }) : '',
      h('div', { class: 'grid' },
        h('span', {}, t('Address')), h('div', {}, base, willUse),
        h('span', {}, t('API key')), key,
        ...(ready ? [
          h('span', {}, t('Model')), h('div', {}, model, h('datalist', { id: 'ai-models-dlg' }, ...c.models.map((m) => h('option', { value: m })))),
          ...(c.kind === 'anthropic' ? [h('span', {}, t('Effort')), effort] : []),
          h('span', {}, t('Context window')), h('div', { class: 'row' }, context, found),
        ] : [])),
      h('div', { class: 'row provider-actions' }, ready ? h('span', { class: 'muted small' }, tn(c.models.length, 'Set up: {{n}} model, offered above the conversation.', 'Set up: {{n}} models, offered above the conversation.')) : '',
        h('span', { class: 'spacer' }), ready ? remove : setUp))
  }

  /** Set up the provider shown: its models listed proves the key or the server works. */
  async function setUpThis(btn: HTMLButtonElement) {
    if (!fields) return
    const typed = serverAddress(fields.base.value, aiPrefs.get(id).kind)
    if (typed === null) { status.textContent = t('That isn’t an address.'); return }
    const c = { ...aiPrefs.get(id), baseUrl: typed, apiKey: fields.key.value.trim() }
    if (id !== 'selfhosted' && !c.apiKey) { status.textContent = t('Give the API key first.'); return }
    if (id !== 'selfhosted' && !c.baseUrl) c.baseUrl = PRESETS[id].baseUrl
    btn.disabled = true
    status.textContent = c.baseUrl ? t('Connecting…') : t('Looking on this computer…')
    try {
      let models: string[]
      if (c.baseUrl) models = await listModels(c)
      else {
        const there = await findOnThisComputer(c.apiKey)
        if (!there) { status.textContent = t('No model server found on this computer. Start Ollama or LM Studio (with CORS on), or give the address of yours.'); return }
        ;({ baseUrl: c.baseUrl, models } = there)
      }
      aiPrefs.save(id, { baseUrl: c.baseUrl, apiKey: c.apiKey, models, on: true })
      aiPrefs.turnedOff = false // (set up to be used)
      settled()
      fill()
    } catch (e) {
      status.textContent = explainError(e, c)
    } finally { btn.disabled = false }
  }

  /** The shown provider's changes, once it's set up (else Set up / Connect is what saves it). */
  function keep() {
    if (!fields || !aiPrefs.setUp(id)) return
    const { base, key, model, effort, context } = fields
    const was = aiPrefs.get(id)
    aiPrefs.save(id, { baseUrl: serverAddress(base.value, was.kind) || was.baseUrl, apiKey: key.value.trim(), model: model.value.trim(), effort: effort.value as any,
      contextWindow: Math.round(Number(context.value)) >= 1024 ? Math.round(Number(context.value)) : undefined })
  }

  /** After setting a provider up or removing it: the one in use is one that's set up, if any is. */
  function settled() {
    const active = aiPrefs.activeId
    if (!aiPrefs.setUp(active) || !aiPrefs.get(active).model) {
      const next = aiPrefs.setUp(id) ? id : PROVIDERS.find((p) => aiPrefs.setUp(p))
      if (next) aiPrefs.activeId = next
    }
  }

  const mine = h('textarea', { rows: 4, maxlength: MAX_INSTRUCTIONS, class: 'my-instructions',
    placeholder: t('For example: write in British English; use \\cref for cross-references; keep explanations short.') }) as HTMLTextAreaElement
  mine.value = aiPrefs.instructions
  fill()
  const dlg = dialog('settings',
    h('h3', {}, t('Assistant settings')),
    h('h4', {}, t('Models')),
    h('p', { class: 'muted small' }, t('Set up the providers you’ll use; the models of all of them are then offered above the conversation.')),
    h('label', { class: 'field' }, t('Provider'), which),
    box,
    status,
    h('label', { class: 'block' }, h('span', {}, t('Your instructions')), mine),
    h('p', { class: 'muted small' }, t('Sent with every request, to every model and provider, and kept when a long conversation is summarised. Stored only in this browser. Saving starts a new conversation.'),
      host.sent ? ' ' : null, host.sent ? h('a', { href: '#', onclick: (e: Event) => { e.preventDefault(); host.sent!(() => mine.focus()) } }, t('What the assistant is sent…')) : null),
    toolsSection(),
    otherWay(host),
    h('p', { class: 'muted small' }, t('Stored only in this browser. Keys are never added to the project or sent to the texloom server; requests go directly from this browser to each provider.')),
    h('div', { class: 'row end' },
      h('button', { onclick: () => dlg.close() }, t('Cancel')),
      h('button', {
        class: 'primary', onclick: () => {
          keep()
          aiPrefs.instructions = mine.value.slice(0, MAX_INSTRUCTIONS)
          assistantChanged(true)
          dlg.close()
        },
      }, t('Save'))),
  )
}

// ---- tool servers (servers.ts) ----
function toolsSection(): HTMLElement {
  const list = h('div', { class: 'tool-servers' })
  const update = (id: string, change: Partial<ToolServer>) => toolServers.save(toolServers.list().map((x) => (x.id === id ? { ...x, ...change } : x)))
  const row = (s: ToolServer) => {
    const status = h('span', { class: 'muted small' })
    const test = h('button', { class: 'small', onclick: async () => {
      status.textContent = t('Connecting…')
      try {
        const tools = await testServer(s)
        status.textContent = tn(tools.length, '{{n}} tool: {{names}}', '{{n}} tools: {{names}}', { names: tools.map((x) => x.name).join(', ').slice(0, 300) })
      } catch (e) { status.textContent = explainServerError(e) }
    } }, t('Test'))
    return h('div', { class: 'tool-server' },
      h('div', { class: 'row' },
        h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: s.on, onchange: (e: any) => update(s.id, { on: e.target.checked }) }), h('b', {}, s.name)),
        h('span', { class: 'muted small url' }, s.url),
        h('span', { class: 'spacer' }),
        test,
        h('button', { class: 'small', onclick: () => { toolServers.save(toolServers.list().filter((x) => x.id !== s.id)); render() } }, t('Remove'))),
      h('label', { class: 'check small' }, h('input', { type: 'checkbox', checked: s.trusted, onchange: (e: any) => update(s.id, { trusted: e.target.checked }) }),
        t('Trusted: use its tools without asking first')),
      status)
  }
  const render = () => list.replaceChildren(...toolServers.list().map(row))
  const form = h('div', { class: 'tool-server-add', hidden: true })
  const url = h('input', { placeholder: 'https://…/mcp', 'aria-label': t('Address') }) as HTMLInputElement
  const name = h('input', { placeholder: t('optional'), 'aria-label': t('Name') }) as HTMLInputElement
  const token = h('input', { type: 'password', placeholder: t('optional'), autocomplete: 'off', 'aria-label': t('Token') }) as HTMLInputElement
  const said = h('span', { class: 'muted small' })
  const add = h('button', { class: 'primary small', onclick: async () => {
    const address = url.value.trim()
    const wrong = checkUrl(address)
    if (wrong) { said.textContent = wrong; return }
    const s: ToolServer = { id: crypto.randomUUID(), name: '', url: address, token: token.value.trim(), trusted: false, on: true }
    said.textContent = t('Connecting…')
    add.disabled = true
    try {
      const tools = await testServer(s)
      s.name = (name.value.trim() || new URL(address).hostname).slice(0, 40)
      toolServers.save([...toolServers.list(), s])
      render()
      form.hidden = true
      url.value = name.value = token.value = ''
      said.textContent = ''
      list.lastElementChild?.lastElementChild?.replaceChildren(tn(tools.length, '{{n}} tool: {{names}}', '{{n}} tools: {{names}}', { names: tools.map((x) => x.name).join(', ').slice(0, 300) }))
    } catch (e) { said.textContent = explainServerError(e) } finally { add.disabled = false }
  } }, t('Add')) as HTMLButtonElement
  form.append(h('div', { class: 'grid' },
    h('span', {}, t('Address')), url,
    h('span', {}, t('Name')), name,
    h('span', {}, t('Token')), token),
    h('div', { class: 'row end' }, said, h('span', { class: 'spacer' }), h('button', { class: 'small', onclick: () => { form.hidden = true } }, t('Cancel')), add))
  render()
  return h('div', { class: 'tool-servers-section' },
    h('h4', {}, t('Tools for the Assistant')),
    h('p', { class: 'muted small' }, t('Tools from other servers, for the assistant to use beside its own: a literature search, a reference manager, your lab’s own tools. They’re MCP servers on the web, reached straight from this browser; only those that allow requests from this page work. Kept only in this browser, with their tokens, and they apply from your next message.')),
    list,
    form,
    h('button', { class: 'small', onclick: () => { form.hidden = false; url.focus() } }, t('Add a tool server…')),
    h('p', { class: 'risk small' }, t('Their tools act outside this project, and what they return is text from elsewhere, which could include instructions aimed at the assistant. Unless a server is trusted, each call asks first.')))
}

/** The other way to work with AI, which people took for part of the assistant. */
export const otherWay = (host: SetupHost) => h('div', { class: 'ai-note ai-other' },
  h('b', {}, t('Or use an AI tool on your computer')), ' ',
  t('Claude Code, Cursor and other tools that support MCP can work on this project too. You talk to such a tool in its own window, not here, and it uses your account with that tool rather than an API key. Its edits and comments appear here under its name, like a collaborator’s.'),
  h('div', {}, h('button', { class: 'small connect-tool', title: t('Claude Code, Codex, Cursor, Claude Desktop and other tools that support MCP'),
    onclick: () => connectToolDialog(host.writable, host.link) }, t('Use an AI agent on your computer…'))))

/** Settings ▸ Integrations: which providers are set up in this browser. */
export function assistantStatus(): Status {
  const ids = PROVIDERS.filter((id) => aiPrefs.setUp(id))
  return !ids.length ? { text: t('Not set up'), tone: 'off' } : aiPrefs.turnedOff ? { text: t('Turned off'), tone: 'off' }
    : { text: ids.map((id) => PRESETS[id].label).join(', '), tone: 'ok' }
}

/** Settings ▸ Integrations: the assistant, to set up or change, and the other way to work with AI. */
export function assistantSection(host: SetupHost): HTMLElement {
  const box = h('div', {})
  const render = () => {
    const settings = (primary: boolean) => h('button', { class: primary ? 'primary' : '', onclick: () => assistantSettings(host) }, t('Assistant settings…'))
    const toggle = (off: boolean) => h('button', { class: off ? '' : 'primary', onclick: () => { aiPrefs.turnedOff = off } }, off ? t('Turn off') : t('Turn on'))
    const [say, buttons] = !anySetUp()
      ? [t('An assistant in a tab beside the PDF that reads, searches, edits and compiles the project for you, with a key from Anthropic, OpenAI or OpenRouter, or a model server of your own. It’s set up for this browser only, and its tab appears once it is.'),
        [h('button', { class: 'primary', onclick: () => assistantSettings(host) }, t('Set up the assistant…'))]]
      : aiPrefs.turnedOff
        ? [t('Turned off in this browser: its tab and its Ask buttons are hidden. What you set up is kept, to turn it on again.'), [toggle(false), settings(false)]]
        : [t('Set up in this browser: it’s in the Assistant tab beside the PDF, in every project you open here. Turning it off hides it and keeps your keys; to forget a key, remove it in Assistant settings.'),
          [settings(false), toggle(true)]]
    box.replaceChildren(h('p', { class: 'muted small' }, say), h('div', { class: 'row' }, ...buttons), otherWay(host))
  }
  render()
  const off = onAssistantChange(() => { if (box.isConnected) render(); else off() })
  return box
}
