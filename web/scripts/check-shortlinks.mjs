// Checks web/src/shortlinks.ts against scripts/shortlink-vectors.json, the data that
// scripts/check_shortlinks.py checks the desktop app's texloom/shortlink.py against: the same code
// gives the same entry id and key (Argon2id), and opens a link the desktop app sealed.
import fs from 'node:fs'
import path from 'node:path'
import { browser, load, report, web } from './lib.mjs'

browser()
const [{ isShortCode, openShortLink, shortLinkParts }] = await load('src/shortlinks.ts')
const v = JSON.parse(fs.readFileSync(path.join(web, '../scripts/shortlink-vectors.json'), 'utf8'))
const bad = []
const check = (what, got, want) => { if (got !== want) bad.push(`${what}: got ${got}, want ${want}`) }

for (const l of v.links) {
  let asked = null
  globalThis.fetch = async (url) => { asked = url; return new Response(Buffer.from(l.sealed, 'base64url')) }
  check(`${l.code}: opens to the link`, await openShortLink('https://example.org', l.code), l.fragment)
  check(`${l.code}: asks for its id`, asked, `https://example.org/api/short/${l.id}`)
  check(`${l.code}: is a code`, isShortCode(l.code), true)
}
globalThis.fetch = async () => new Response('', { status: 404 })
const gone = await openShortLink('https://example.org', v.links[0].code).then(() => 'opened', (e) => e.message)
check('a deleted one says so', gone.includes('doesn’t work'), true)
check('a pasted short link', JSON.stringify(shortLinkParts('https://app.texloom.org/#k7Qm2xPw9aRt')), JSON.stringify({ server: 'https://app.texloom.org', code: 'k7Qm2xPw9aRt' }))
check('a full link isn’t one', shortLinkParts('https://app.texloom.org/#p=abc&k=def'), null)
check('0 isn’t base58', isShortCode('k7Qm2xPw9aR0'), false)
check('nor l', isShortCode('k7Qm2xPw9aRl'), false)

report('short links', bad, `short links: ${v.links.length} codes open as the desktop app sealed them`)
