// Sharing: the owner's link, personal edit links (one per person, revocable), the
// read-only link, and moving a project to new keys after revoking someone.
import * as Y from 'yjs'
import { Keys, canonicalPub } from './crypto'
import { Replica } from './replica'
import { copyButton, dialog, h, sleep } from './dom'
import { projects, whoIn } from './projects'
import { t, locale } from './i18n'
import { privateServerAllows } from './storagenotice'
import { awayServer, serverName } from './servers'
import { quiet } from './quiet'
import { getString, readJson, setString, writeJson } from './store'
import { ShortLinkError, deleteAllShortLinks, deleteShortLink, makeShortLink, shortLinkFor } from './shortlinks'

type Mail = (link: string) => { subject: string; body: string }

/** A link to copy or email. For an owner (`signer`: only owners make short links), its short link
 *  first, made when it's first shown (unless `auto` is false: the owner link's only when asked),
 *  with the full link folded under it (shortlinks.ts). The full link's input is `input.full`. */
function copyRow(text: string, mail?: Mail, signer?: Keys, auto = true): HTMLElement {
  return signer?.owner ? shortFirst(signer, text, mail, auto) : linkRow(text, mail)
}

function linkRow(text: string, mail?: Mail, extra?: HTMLElement | null, cls = 'full'): HTMLElement {
  return h('div', { class: 'row' },
    h('input', { class: cls, value: text, readonly: true, 'aria-label': cls === 'short' ? t('Short link') : null, onfocus: (e: any) => e.target.select() }),
    copyButton(text, t('Copy')),
    mail ? h('a', { class: 'button mail', href: mailto(mail(text)), title: t('Opens your own email app with the link filled in') }, t('Email…')) : null,
    extra ?? null)
}

const message = (e: unknown) => e instanceof Error ? e.message : String(e)
const SHORT_LINKS_GONE = 'texloom-short-links-gone' // the owner deleted them all: each link shows in full again
const SHOWN = 'texloom-link-shown' // its part of the dialog was opened: time to make its short link
const serverOf = (link: string) => link.slice(0, link.indexOf('/#'))
const tried = new Map<string, ShortLinkError | Error>() // links whose short link couldn't be made, this visit: not tried again unasked

/** `link` for the owner: its short link if there is one (Copy, Email…, Delete), the full link folded
 *  under it; else the full link, with a Short link button unless trying again can't help. */
function shortFirst(keys: Keys, link: string, mail: Mail | undefined, auto: boolean): HTMLElement {
  const box = h('div', { class: 'link-row' })
  let busy = false, deleted = false
  const show = () => {
    const short = shortLinkFor(link), err = tried.get(link)
    box.replaceChildren(...(short ? [
      linkRow(short, mail, h('button', { title: t('Every short link to this project stops working. People already in it aren’t affected.'), onclick: () => void remove() }, t('Delete')), 'short'),
      h('details', { class: 'full-link' }, h('summary', { class: 'muted small' }, t('Show full link')), linkRow(link)),
    ] : [
      linkRow(link, mail, busy || (err instanceof ShortLinkError && err.final) ? null
        : h('button', { title: t('A short link that opens this link. It’s kept on the server, sealed: the server can’t read it.'), onclick: () => void make() }, t('Short link'))),
      busy ? h('p', { class: 'muted small' }, t('Making a short link…'))
      : err ? h('p', { class: 'muted small' }, t('Couldn’t make a short link: {{why}}', { why: message(err) })) : null,
    ].filter((x): x is HTMLElement => x !== null)))
  }
  async function make() {
    busy = true
    show()
    try { await makeShortLink(keys, link); tried.delete(link) } catch (e) { tried.set(link, e instanceof Error ? e : new Error(String(e))) }
    busy = false
    show()
  }
  async function remove() {
    if (!confirm(t('Delete every short link to this project?\n\nThis one and all the others stop working, including any another owner made. People already in the project aren’t affected: they use the full link. To shut someone out, revoke their link or move the project to new keys.'))) return
    box.append(h('p', { class: 'muted small' }, t('Deleting the short links…')))
    try { await deleteAllShortLinks(keys, serverOf(link)); dispatchEvent(new Event(SHORT_LINKS_GONE)) } catch (e) {
      box.lastElementChild!.replaceWith(h('p', { class: 'err small' }, t('Couldn’t delete the short links: {{why}}', { why: message(e) })))
    }
  }
  const shown = () => { if (auto && !deleted && !busy && !shortLinkFor(link) && !tried.has(link)) void make() }
  const gone = () => { if (!box.isConnected) return removeEventListener(SHORT_LINKS_GONE, gone); deleted = true; show() }
  addEventListener(SHORT_LINKS_GONE, gone) // the others in the dialog go with this one, and aren't made again unasked
  box.addEventListener(SHOWN, shown)
  queueMicrotask(() => { if (box.closest('details[open]')) shown() }) // added to a part that's open already (a new personal link)
  show()
  return box
}

/** A message for the user's own mail app. The link travels in that email, never through
 *  the TeXLoom server, which mustn't see the keys in it. */
const mailto = ({ subject, body }: { subject: string; body: string }) =>
  `mailto:?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`

/** The invitation text for a link. `who`: the person it's for (personal links). */
function invitation(r: Replica, link: string, access: 'edit' | 'read', me: string, who?: string) {
  const name = String(r.meta.get('name') ?? '').trim().slice(0, 80) || t('a LaTeX project')
  return {
    subject: access === 'edit' ? t('Invitation to edit “{{name}}” on TeXLoom', { name }) : t('Read-only link to “{{name}}” on TeXLoom', { name }),
    body: [
      who ? t('Hi {{who}},', { who }) : t('Hi,'),
      '',
      access === 'edit'
        ? (me ? t('{{me}} has invited you to edit “{{name}}” on TeXLoom. Open this link in your browser:', { me, name })
          : t('I have invited you to edit “{{name}}” on TeXLoom. Open this link in your browser:', { name }))
        : t('Here is a read-only link to “{{name}}” on TeXLoom. Open it in your browser:', { name }),
      '',
      link,
      '',
      access === 'edit' && who
        ? t('This link is for you only: please don’t forward it. Anyone who has it can read the project and change it as you.')
        : t('Anyone who has this link can read the project, so please don’t forward it.'),
    ].join('\n'),
  }
}

const when = (at: number) => new Date(at).toLocaleDateString(locale, { dateStyle: 'medium' })

/** Links issued from this browser (pub -> name, time): the shared `members` map can be edited
 *  by any collaborator, so the owner's own record is what can't be hidden from them. */
// Also keeps each personal link itself, so it can be copied or emailed again later. That's
// no new exposure: this browser already holds the owner key, which can do more than any of them.
type Issued = Record<string, { name: string; at: number; link?: string }>
const issuedKey = (project: string) => `texloom.issued.${project}`
const loadIssued = (project: string): Issued => readJson<Issued>(issuedKey(project), {})
const saveIssued = (project: string, v: Issued) => writeJson(issuedKey(project), v)

interface Person { pub: string; name: string; at: number; revoked?: boolean; verified: boolean; link?: string }

/** Everyone holding a personal link, from what can be trusted: entries with a valid grant
 *  (shown with their granted name), this browser's own record, and keys seen signing edits.
 *  Whether one is revoked comes only from the owner-signed list the server relays (keys.revoked):
 *  the shared `members` map can be edited by any collaborator. */
function people(r: Replica): Person[] {
  const keys = r.keys, out = new Map<string, Person>()
  const add = (pub: string, p: Omit<Person, 'pub'>) => {
    const c = canonicalPub(pub)
    if (!c) return
    const old = out.get(c)
    out.set(c, { ...old, ...p, name: p.name || old?.name || '', pub: c, verified: p.verified || !!old?.verified, at: Math.min(old?.at ?? Infinity, p.at), link: p.link ?? old?.link })
  }
  for (const [pub, m] of r.members.entries()) {
    const name = String(m?.name ?? '')
    if (keys.grantValid(pub, name, m?.g)) add(pub, { name, at: Number(m?.at) || 0, verified: true })
  }
  for (const [pub, m] of Object.entries(loadIssued(keys.project))) add(pub, { name: m.name, at: m.at, verified: true, link: typeof m.link === 'string' ? m.link : undefined })
  for (const [pub, name] of keys.signers) add(pub, { name, at: out.get(canonicalPub(pub) ?? '')?.at ?? Date.now(), verified: true })
  for (const p of out.values()) p.revoked = keys.revoked.has(p.pub)
  return [...out.values()].sort((a, b) => a.at - b.at)
}

export function shareDialog(r: Replica, server: string, me: string) {
  const keys = r.keys
  // Moving to new keys makes a new project, which this app makes only on its own server: a project
  // from another server is moved from that server's web app, where its creation code is.
  const away = awayServer(server)
  const list = h('ul', { class: 'members' })
  const nameIn = h('input', { placeholder: t('Name, e.g. Alice'), 'aria-label': t('Name for the personal link'), maxlength: 60 })
  const newLink = h('div', {})

  const render = () => {
    const rows = people(r)
    list.replaceChildren(...(rows.length ? rows.map((p) => h('li', { class: p.revoked ? 'revoked' : '' },
      h('span', { class: 'mname' }, p.name.slice(0, 60)),
      h('code', { class: 'muted small', title: t('Start of this link’s key: tells apart people with the same name') }, ` ${p.pub.slice(0, 6)}`),
      h('span', { class: 'muted small' }, p.revoked ? ' ' + t('revoked') : p.at ? ' ' + t('since {{date}}', { date: when(p.at) }) : ''),
      h('span', { class: 'spacer' }),
      keys.owner && !p.revoked && p.link ? copyButton(p.link!, t('Copy link'), { title: t('Copy {{name}}’s edit link', { name: p.name }) }) : null,
      keys.owner && !p.revoked && p.link && shortLinkFor(p.link) ? copyButton(shortLinkFor(p.link)!, t('Copy short link'), { title: t('Copy {{name}}’s short edit link', { name: p.name }) }) : null,
      keys.owner && !p.revoked && p.link ? h('a', { class: 'button mail', href: mailto(invitation(r, shortLinkFor(p.link) ?? p.link, 'edit', me, p.name)), title: t('Opens your own email app with the link filled in') }, t('Email…')) : null,
      keys.owner && !p.revoked ? h('button', { onclick: () => revoke(p.pub, p.name) }, t('Revoke')) : null))
      : [h('li', { class: 'muted small' }, t('No personal links yet.'))]))
  }

  function create() {
    const name = nameIn.value.trim()
    if (!name) return nameIn.focus()
    const { pub, grant, name: granted, keys: personal } = keys.personal(name)
    const at = Date.now()
    r.members.set(pub, { name: granted, at, by: me, g: grant }) // g: the owner's grant, so the entry can be checked
    const link = personal.link(server, true)
    saveIssued(keys.project, { ...loadIssued(keys.project), [pub]: { name: granted, at, link } })
    newLink.replaceChildren(h('label', {}, t('Edit link for {{name}} — send it to them only (also kept in the list below, on this device)', { name })), copyRow(link, (l) => invitation(r, l, 'edit', me, granted), keys))
    nameIn.value = ''
  }

  function revoke(pub: string, name: string) {
    if (!confirm(t('Revoke {{name}}’s edit link?\n\nThe server will refuse their changes from now on, and so will everyone’s browsers. Edits they already made stay.', { name }))) return
    // Shown as revoked once the server relays the owner-signed revocation back (keys.revoked)
    if (!r.revoke(pub)) return alert(t('You’re offline: connect first so the server can be told.'))
    const issued = loadIssued(keys.project)[pub]?.link
    if (issued && shortLinkFor(issued)) deleteShortLink(keys, issued).catch((e) => quiet('the revoked link’s short link stays, leading to a revoked link', e))
    if (away) alert(t('{{name}} can no longer edit, but their link still lets them read new changes. To stop that, open the project on {{server}} and move it to new keys there.', { name, server: serverName(away) }))
    else if (confirm(t('{{name}} can no longer edit, but their link still lets them read new changes.\n\nMove the project to new keys so they can’t? Everyone else then needs a new link from you.', { name }))) {
      dlg.close()
      rotateKeys(r, server)
    }
  }

  // Each kind of link is folded, one open at a time, under who it's for: the first link ready to
  // copy was the one sent round (the owner's once, giving everyone full access; then the read-only
  // link, in place of a personal one), so the kind is chosen before there's a link to copy.
  const kind = (cls: string, title: string, about: string, ...body: (HTMLElement | null)[]) =>
    h('details', { class: `link-kind ${cls}`, name: 'share-link',
      ontoggle: (e: Event) => { const d = e.target as HTMLDetailsElement; if (d.open) d.querySelectorAll('.link-row').forEach((x) => x.dispatchEvent(new Event(SHOWN))) } },
      h('summary', {}, h('b', {}, title), h('span', { class: 'muted small' }, ` — ${about}`)), ...body)
  const ownerPart = keys.owner ? [
    kind('personal-links', t('Personal edit links'), t('one for each collaborator; each can be revoked'),
      h('p', { class: 'muted small' }, t('Give each collaborator their own edit link, so you can later revoke one person without affecting the others. Their edits are signed with their own key. For a group, one link named after the group works too (revoking it cuts off the whole group). Links you create are kept on this device, to copy or email again.')),
      h('div', { class: 'row' }, nameIn, h('button', { class: 'primary', onclick: create }, t('Create link'))),
      newLink,
      list,
      h('p', { class: 'muted small' }, t('To shut someone out completely, revoke their link and move the project to new keys.'))),
  ] : keys.member ? [
    kind('own-link', t('Your personal edit link'), t('don’t share it'),
      h('label', {}, t('Your personal edit link (as {{name}}) — don’t share it; ask the owner for links for others', { name: keys.member.name })),
      copyRow(keys.link(server, true), undefined, keys)),
  ] : []
  const ownerLink = keys.owner ? kind('owner-link', t('Owner link'), t('full control: keep it to yourself'),
    h('label', {}, t('Your owner link — full access, including creating and revoking personal links. Keep it to yourself.')),
    copyRow(keys.link(server, true), undefined, keys, false)) : null // (made only when asked: for a handover)
  nameIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') create() })

  // who owns it and who else is in it (as the project list says it)
  const known = projects.list().find((x) => x.project === keys.project)
  const { owner, shared } = whoIn(String(r.meta.get('createdBy') ?? '') || known?.createdBy, known?.people, me)
  const who = [keys.owner ? t('You own this project.') : owner ? t('Owner: {{name}}', { name: owner }) : '',
    (keys.owner && owner ? [owner, ...shared] : shared).length ? t('Shared with: {{names}}', { names: (keys.owner && owner ? [owner, ...shared] : shared).join(', ') }) : ''].filter(Boolean)
  const dlg = dialog('share',
    h('h3', {}, t('Share this project')),
    who.length ? h('p', { class: 'who' }, who.join(' · ')) : null,
    ...ownerPart,
    kind('read-only-link', t('Read-only link'), t('anyone with it can read the project'),
      copyRow(keys.link(server, false), (l) => invitation(r, l, 'read', me), keys)),
    kind('template-link', t('Template link'), t('whoever opens it gets a new project of their own'),
      h('p', { class: 'muted small' }, t('Whoever opens it gets a new project of their own, starting from this project’s current files: for handing out a template or a starting point. Like the read-only link, it lets them read this project.')),
      copyRow(`${keys.link(server, false)}&c=1`, undefined, keys)),
    ownerLink,
    keys.owner && !away ? h('details', {}, h('summary', {}, t('Move to new keys…')),
      h('p', { class: 'muted small' }, t('Copies everything (with history) into a new project with new keys and deletes the server’s copy of this one. Every existing link stops receiving changes; you hand out new ones.')),
      h('button', { class: 'danger', onclick: () => { dlg.close(); rotateKeys(r, server) } }, t('Move to new keys'))) : null,
    h('div', { class: 'row end' }, h('button', { onclick: () => dlg.close() }, t('Close'))))
  r.members.observe(render)
  const timer = setInterval(render, 5000) // revocations and signers arrive from the network too
  dlg.addEventListener('close', () => { r.members.unobserve(render); clearInterval(timer) })
  render()
}

/** Copy the project into new keys (re-encrypting files), retire the old one, open the new one. */
export async function rotateKeys(old: Replica, server: string) {
  if (!old.keys.owner || !(await privateServerAllows())) return // the new keys are a new project
  if (!confirm(t('Move this project to new keys?\n\nAll current links (yours included) will point to a retired copy. You get a new owner link and create new links for collaborators.'))) return
  let retiring = false
  const note = dialog('settings', h('h3', {}, t('Moving to new keys…')), h('p', { class: 'muted' }, t('Re-encrypting files. Keep this tab open.')))
  try {
    const keys = Keys.generate()
    const fresh = new Replica(keys, server, 'live')
    await fresh.open()
    // Files (re-encrypted: blob ids depend on the key) first, so the copy never refers to missing blobs.
    const ids = new Map<string, string>()
    for (const [, b] of old.bin) {
      if (!b?.h || ids.has(b.h)) continue
      ids.set(b.h, await fresh.putBlob(await old.getBlob(b.h)))
    }
    Y.applyUpdate(fresh.doc, Y.encodeStateAsUpdate(old.doc))
    fresh.doc.transact(() => {
      for (const [p, b] of [...fresh.bin.entries()]) if (b?.h && ids.has(b.h)) fresh.bin.set(p, { ...b, h: ids.get(b.h)! })
      fresh.members.clear() // old personal links don't apply to the new keys
      fresh.out.delete('latest') // refers to old blobs; the next compile republishes
      for (const k of ['movedAt', 'storage']) fresh.meta.delete(k)
    })
    // let it reach the server (or stay in this browser if offline: it syncs when opened)
    for (let i = 0; i < 60 && (fresh.status !== 'online' || fresh.pending); i++) await sleep(250)
    await fresh.close()
    // Retire the old project: tell its readers (signed, so no editor can fake it), then remove the server's copy.
    retiring = true
    const at = Date.now()
    old.meta.set('movedAt', { at, s: old.keys.ownerSign(`moved:${at}`) })
    await sleep(800)
    await old.setStorage('relay')
    await sleep(500)
    projects.update(keys.project, { fragment: keys.fragment(), writable: true, name: String(old.meta.get('name') ?? ''), at: Date.now() })
    setString(`texloom.device.${keys.project}`, getString(`texloom.device.${old.keys.project}`) ?? '{}')
    await old.close()
    await projects.forget(old.keys.project).catch((e) => quiet('the old project is forgotten at the next clean-up', e))
    note.close()
    alert(t('Done. This is the project at its new keys: use Share to send collaborators new links.'))
    location.hash = keys.fragment()
  } catch (e) {
    note.close()
    alert(retiring
      ? t('Moving failed part-way: {{error}}. The new copy may exist already; reopen this project to check, and try again.', { error: e })
      : t('Moving failed: {{error}}. Nothing was retired; the project is unchanged.', { error: e }))
  }
}
