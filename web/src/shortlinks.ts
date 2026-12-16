// Short links (server/shortlinks.py): a project link sealed on its server under a 12-character
// code, shared as https://app.texloom.org/#k7Qm2xPw9aRt. The code stays in the fragment, which
// browsers never send; Argon2id (slow and memory-hard on purpose) turns it into the entry's id and
// the key that seals the link, so the server, or a copy of its database, can't open one without
// guessing codes at Argon2id's cost each. Must match texloom/shortlink.py.
import { argon2idAsync } from '@noble/hashes/argon2.js'
import { b64e, seal, unseal, type Keys } from './crypto'
import { hex } from './bytes'
import { t } from './i18n'
import { readJson, writeJson } from './store'

const ALPHABET = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz' // base58: no 0, O, I or l
const CODE_RE = /^[1-9A-HJ-NP-Za-km-z]{12}$/ // 12 of them: about 70 bits
const SALT = 'texloom short link v1' // the same everywhere: a server can move to another address and keep its links
const ARGON = { t: 2, m: 64 * 1024, p: 1, dkLen: 48 } // 64 MiB, two passes: about half a second here, once a link
const MADE = 'texloom.shortLinks' // full link -> its short link, made on this device

/** Whether the part of an address after '#' is a short link's code. */
export const isShortCode = (s: string): boolean => CODE_RE.test(s)

/** A pasted short link's server and code, or null if it isn't one. */
export function shortLinkParts(link: string): { server: string; code: string } | null {
  try {
    const u = new URL(link)
    return (u.protocol === 'https:' || u.protocol === 'http:') && isShortCode(u.hash.slice(1)) ? { server: u.origin, code: u.hash.slice(1) } : null
  } catch { return null }
}

function newCode(): string {
  let code = ''
  while (code.length < 12) {
    for (const b of crypto.getRandomValues(new Uint8Array(16))) if (b < 232 && code.length < 12) code += ALPHABET[b % 58] // (232 = 4 × 58: no bias)
  }
  return code
}

async function derive(code: string): Promise<{ id: string; key: CryptoKey }> {
  const out = await argon2idAsync(code, SALT, { ...ARGON, asyncTick: 20 })
  return { id: hex(out.subarray(0, 16)), key: await crypto.subtle.importKey('raw', out.subarray(16) as BufferSource, 'AES-GCM', false, ['encrypt', 'decrypt']) }
}

/** A link's server and its fragment (what follows /#). */
export const split = (link: string) => { const i = link.indexOf('/#'); return { server: link.slice(0, i), fragment: link.slice(i + 2) } }
const made = (): Record<string, string> => readJson<Record<string, string>>(MADE, {})
/** Why a short link couldn't be made or deleted. `final`: trying again won't help (the server doesn't keep the project,
 *  or makes no short links), so the app offers no Short link button. */
export class ShortLinkError extends Error {
  constructor(message: string, readonly final = false) { super(message) }
}
const failed = (status: number, code?: string) =>
  new ShortLinkError(why(status, code), code === 'needs-code' || (!code && (status === 404 || status === 405)))
const why = (status: number, code?: string) =>
  code === 'unknown-project' ? t('the project isn’t on its server yet: try again once it has synced')
  : code === 'needs-code' ? t('its server keeps only projects made with a creation code, and short links need the project kept there. Send the full link instead: it works just as well')
  : code === 'short-full' ? t('this project has as many short links as it may')
  : code === 'deleted' ? t('the project was deleted')
  : status === 404 || status === 405 ? t('its server doesn’t make short links')
  : t('its server answered {{status}}', { status })

/** The short link made on this device for `link`, if any. */
export const shortLinkFor = (link: string): string | null => made()[link] ?? null

/** A short link for `link` (a link to `keys`' project), signed with `keys`, which must be the owner's. */
export async function makeShortLink(keys: Keys, link: string): Promise<string> {
  const { server, fragment } = split(link)
  const code = newCode()
  const { id, key } = await derive(code)
  const sealed = await seal(key, new TextEncoder().encode(fragment))
  const res = await fetch(`${server}/api/short/${id}`, { method: 'PUT', body: sealed as BufferSource,
    headers: { 'X-Project': keys.project, 'X-Sig': b64e(keys.sign(`short:${id}:`, sealed)) } })
  if (!res.ok) throw failed(res.status, (await res.json().catch(() => null))?.code)
  const short = `${server}/#${code}`
  writeJson(MADE, { ...made(), [link]: short })
  return short
}

/** Delete the short link made here for `link` (a personal link being revoked): it no longer opens. Owner only. */
export async function deleteShortLink(keys: Keys, link: string): Promise<void> {
  const short = shortLinkFor(link)
  if (!short) return
  const { server, fragment: code } = split(short)
  const { id } = await derive(code)
  const res = await fetch(`${server}/api/short/${id}`, { method: 'DELETE', headers: { 'X-Sig': b64e(keys.sign(`shortdel:${id}`, new Uint8Array())) } })
  if (!res.ok) throw failed(res.status)
  forget((l) => l === link)
}

/** Delete every short link to `keys`' project on `server`, whoever of its owners made them: none of them opens any more
 *  (whoever opened one keeps their access: they use the full link). Owner only. */
export async function deleteAllShortLinks(keys: Keys, server: string): Promise<void> {
  const at = String(Math.floor(Date.now() / 1000)) // signed: a request seen once can't be sent again later
  const res = await fetch(`${server}/api/short`, { method: 'DELETE',
    headers: { 'X-Project': keys.project, 'X-At': at, 'X-Sig': b64e(keys.sign(`shortdel:all:${at}`, new Uint8Array())) } })
  if (!res.ok) throw failed(res.status)
  forget((l) => { const { server: s, fragment } = split(l); return s === server && new URLSearchParams(fragment).get('p') === keys.project })
}

/** Drop the short links this device made for the full links `gone` picks. */
function forget(gone: (link: string) => boolean) {
  writeJson(MADE, Object.fromEntries(Object.entries(made()).filter(([link]) => !gone(link))))
}

/** The full link's fragment (its keys) that a short link's code on `server` stands for. */
export async function openShortLink(server: string, code: string): Promise<string> {
  const { id, key } = await derive(code)
  const res = await fetch(`${server}/api/short/${id}`, { cache: 'no-store' })
  if (res.status === 404) throw new Error(t('This short link doesn’t work: it was deleted, or isn’t typed as it was sent.'))
  if (!res.ok) throw new Error(t('Couldn’t open the short link: {{why}}', { why: why(res.status) }))
  const fragment = new TextDecoder().decode(await unseal(key, new Uint8Array(await res.arrayBuffer())))
  if (!new URLSearchParams(fragment).get('p')) throw new Error(t('This short link doesn’t work: it was deleted, or isn’t typed as it was sent.'))
  return fragment
}
