// Keeping a project in step with a git repository from the browser: on GitHub, GitLab, or Gitea or
// Forgejo (Codeberg), each through its own API (forges.ts). The file is named for GitHub, the
// first. Two levels, as for Zotero (zotero.ts):
// - the account (a token, one per host) is yours alone: kept in this browser, and with a project
//   list it travels with the list, encrypted. It never enters a project.
// - the link ("this project ⇄ host, owner/repo, branch, folder") is the project's, in its shared
//   settings under `github`, with the commit last brought in or sent (`head`): the base of the
//   next three-way merge, for whoever syncs next.
//
// Bringing commits in: each file the repository changed since `head` is merged three ways (base:
// the file at `head`), so collaborators' edits survive. If any file clashes, nothing comes in and
// the commit is noted as `blocked` until the repository moves on, or someone chooses to keep the
// project's version where they clash. Sending out: once the project has been quiet for a while,
// the files that differ from `head` go up as one commit.
//
// Only one copy syncs at a time, or the same commit could be merged in twice at once (two
// identical insertions both kept). The project holds a lease (`githubLease`): whoever holds it
// renews it every RENEW; another copy takes it over only when it has seen no renewal for
// EXPIRE by its own clock (so clocks needn't agree). The desktop app's git bridge
// (texloom/gitsync.py) takes part when its folder is a clone of the linked repository, so a
// folder bridged to the same repository and a browser never both bring the same commit in.
import * as Y from 'yjs'
import type { Replica } from './replica'
import { BUILD } from './foldersync'
import { cleanPath, isText } from './projectfiles'
import { t } from './i18n'
import { accountStore } from './accounts'
import { forge, GitError, hostOf, kindOf, MOVED, type Account, type Change, type Entry, type Forge, type Kind, type Tree } from './forges'
import { shaCache as gitShaCache, type ShaCache } from './gitshacache'
import { digest, hex } from './bytes'
import { concat } from './crypto'
import { approval as approvalOf, applySteps, bytesOf, clashing, hashOf, MAX, projectFiles, putFile, storeBinaries, storedIds, tabId, type Mine, type Step } from './remotesync'
import { errorText } from './dom'

export const RENEW = 30_000, EXPIRE = 100_000 // ms
const PULL_EVERY = 60_000, TICK = 5000 // ms

export type { Account } from './forges'
export { GitError } from './forges'

/** The project's link, in its shared settings under `github` (the name from when GitHub was the only
 *  host): `kind` and `host` say which (none: GitHub). */
export interface Link {
  kind?: Kind; host?: string
  repo: string; branch: string; dir: string // dir: the folder in the repository that holds the project ('' for all of it)
  head: string | null // the commit last brought in or sent
  by: string; at: number // who synced last, and when
  blocked?: string | null // a commit whose changes clash with the project's (not brought in)
  clash?: string[] // the files that clash
  quiet?: number // seconds the project must be quiet before its changes go up as a commit (QUIET_CHOICES; 120 if unset)
}

/** How long the project must be quiet before its changes go up: the longer, the fewer commits. The TeXLoom
 *  app's git bridge waits as long for a folder that is a clone of the linked repository (texloom/gitsync.py). */
export const QUIET_CHOICES = [120, 900, 3600] as const
export const quietOf = (l: Link | null | undefined): number => (QUIET_CHOICES as readonly number[]).includes(l?.quiet as number) ? l!.quiet! : QUIET_CHOICES[0]
export interface Lease { id: string; by: string; n: number }

/** This browser's GitHub account (kept apart from the others, as it was before there were others), and when it was set (so the latest follows the project list). */
export const githubAccount = accountStore<Account>('texloom.github', (a) => typeof a.token === 'string')
/** Its accounts with other hosts (GitLab, Gitea, Forgejo), one per host, likewise. */
export const otherAccounts = accountStore<{ list: Account[] }>('texloom.gitAccounts', (a) => Array.isArray(a.list))

const sameHost = (a: { kind?: Kind; host?: string }, b: { kind?: Kind; host?: string }) =>
  kindOf(a) === kindOf(b) && hostOf(a).toLowerCase() === hostOf(b).toLowerCase()

/** Every account this browser has: GitHub's first. */
export function accounts(): Account[] {
  const gh = githubAccount.get()
  return [...(gh ? [{ ...gh, kind: 'github' as const }] : []), ...(otherAccounts.get()?.list ?? []).filter((a) => typeof a?.token === 'string' && kindOf(a) !== 'github')]
}

/** This browser's account for a host (a link's), if it has one. */
export function accountFor(where: { kind?: Kind; host?: string } | null): Account | null {
  return where ? accounts().find((a) => sameHost(a, where)) ?? null : null
}

/** Keep an account (null: forget the one for that host). */
export function setAccount(where: { kind?: Kind; host?: string }, a: Account | null) {
  if (kindOf(where) === 'github') { githubAccount.set(a && { token: a.token, login: a.login }); return }
  const list = (otherAccounts.get()?.list ?? []).filter((x) => !sameHost(x, where))
  otherAccounts.set({ list: a ? [...list, { ...a, kind: kindOf(where), host: hostOf(where) }] : list })
}

/** Check a token and learn whose it is. */
export async function connect(kind: Kind, host: string, token: string): Promise<Account> {
  const tok = token.trim()
  const where = { kind, host: kind === 'github' ? undefined : host }
  if (!/^[A-Za-z0-9_\-.]{8,255}$/.test(tok)) throw new GitError(t('That doesn’t look like a token.'))
  const login = await forge({ token: tok, login: '', ...where }).login()
  return { token: tok, login, ...where }
}

/** The origin of what bringing commits in writes into the project: nobody's edit (see editorsOf). */
export const FROM_REPO = Symbol('from the repository')

/** Who has edited the project's files since the last commit went up (name -> when noted, by their own clock),
 *  for that commit's Co-authored-by lines. Each browser notes its own user, at most every NOTE_EVERY; a map
 *  of its own, so that names noted at once by several browsers are all kept. */
const editorsOf = (r: Replica) => r.doc.getMap<number>('gitEditors')
const NOTE_EVERY = 30_000
const MAX_EDITORS = 20 // named in one commit
/** A name on one line, as a commit message shows it. */
const oneLine = (name: string) => name.replace(/\s+/g, ' ').trim().slice(0, 60)

const trees = new Map<string, Tree>() // commit -> its files (commits don't change)

/** A commit's tree and its files (path -> blob), every folder down. */
async function filesAt(f: Forge, l: Link, commit: string): Promise<Tree> {
  const key = `${hostOf(l)} ${l.repo}@${commit}`
  const known = trees.get(key)
  if (known) return known
  const out = await f.filesAt(l.repo, commit)
  if (trees.size > 20) trees.delete(trees.keys().next().value!)
  trees.set(key, out)
  return out
}

/** The id git gives this content: SHA-1 of "blob <size>\0<content>". */
export async function gitSha(d: Uint8Array): Promise<string> {
  return hex(await digest('SHA-1', concat(new TextEncoder().encode(`blob ${d.length}\0`), d)))
}

// ---- the project's side ----------------------------------------------------------------

export function linkOf(r: Replica): Link | null {
  const v = r.meta.get('github') as Link | undefined
  if (!v || typeof v !== 'object' || typeof v.repo !== 'string' || typeof v.branch !== 'string') return null
  const kind = v.kind === 'gitlab' || v.kind === 'gitea' ? v.kind : undefined
  if (kind && typeof v.host !== 'string') return null
  return { ...v, kind, host: kind ? v.host : undefined, dir: typeof v.dir === 'string' ? v.dir : '' }
}
export function setLink(r: Replica, l: Link | null) { if (l) r.meta.set('github', l); else r.meta.delete('github') }

// A collaborator could point the link at a private repository of yours (bringing it into the
// project) or at any repository the token can write to: so a browser syncs only the repository,
// branch and folder its user approved (remotesync.ts).
type Target = Pick<Link, 'kind' | 'host' | 'repo' | 'branch' | 'dir'>
const approval = approvalOf<any>('github')

/** What this browser's user approved syncing for this project, if anything. */
export function approvedTarget(r: Replica): Target | null {
  const v = approval.get(r)
  return v && typeof v.repo === 'string' && typeof v.branch === 'string' && typeof v.dir === 'string' ? { ...v, kind: v.kind || undefined, host: v.host || undefined } : null
}

/** Approve syncing this repository, branch and folder from this browser (null: none). */
export function approve(r: Replica, l: Target | null) {
  approval.set(r, l && { kind: kindOf(l), host: hostOf(l), repo: l.repo, branch: l.branch, dir: l.dir ?? '' })
}

/** Whether this browser's user approved the project's link (as it is now). */
export function approved(r: Replica, l: Link | null = linkOf(r)): boolean {
  const ok = approvedTarget(r)
  return !!l && !!ok && kindOf(ok) === kindOf(l) && hostOf(ok) === hostOf(l) && ok.repo === l.repo && ok.branch === l.branch && ok.dir === l.dir
}
const notApproved = () => new GitError(t('This browser hasn’t approved syncing the project’s repository link.'))
const notLinked = () => new GitError(t('This project isn’t linked to a repository.'))

const inDir = (l: Link, path: string) => (l.dir ? (path.startsWith(l.dir + '/') ? path.slice(l.dir.length + 1) : null) : path)
const toRepo = (l: Link, p: string) => (l.dir ? `${l.dir}/${p}` : p)

/** A repository file the project keeps: inside the folder, a name TeXLoom accepts, not build output, not too big
 *  (as far as the host says: GitLab doesn't, so its files are checked once fetched). */
function kept(l: Link, path: string, size: number): string | null {
  const p = inDir(l, path)
  return p && cleanPath(p) === p && !BUILD.test(p) && size <= MAX ? p : null
}

/** The project's files, by repository path. */
const filesOf = (r: Replica, l: Link) => projectFiles(r, (p, size) => cleanPath(p) === p && !BUILD.test(p) && size <= MAX, (p) => toRepo(l, p))

/** Git ids of stored files, by TeXLoom id (gitshacache.ts): only the files the project has now. */
const shaCache = (r: Replica): ShaCache => gitShaCache(r.keys.project, storedIds(r))
const shaOfMine = (r: Replica, m: Mine, cache: ShaCache) => hashOf(r, m, cache, gitSha)

// ---- bringing commits in --------------------------------------------------------------

export interface PullResult { commit: string | null; files: string[]; clash: string[] }

/** Bring the repository's new commits into the project. With `oursWins`, where both changed the same
 *  thing the project's version stays (and goes up with the next send) instead of nothing coming in. */
export async function pull(r: Replica, a: Account, by: string, oursWins = false, still: () => boolean = () => true): Promise<PullResult> {
  const link = linkOf(r)
  if (!link) throw notLinked()
  if (!approved(r, link)) throw notApproved()
  const f = forge(a)
  const c = await f.headOf(link.repo, link.branch)
  if (!c || c === link.head) return { commit: c, files: [], clash: [] }
  if (c === link.blocked && !oursWins) return { commit: c, files: [], clash: link.clash ?? [] }
  const none: Tree = { tree: '', files: new Map<string, Entry>() }
  const theirs = await filesAt(f, link, c)
  const base = link.head ? await filesAt(f, link, link.head).catch((e) => {
    if (e instanceof GitError && e.status === 404) return none // history rewritten: no base
    throw e
  }) : none
  const cache = shaCache(r)
  const mine = filesOf(r, link)

  // 1. decide each file the repository changed since `head`: take its version, merge, or clash
  const steps: Step[] = [], clash: string[] = []
  for (const path of new Set([...base.files.keys(), ...theirs.files.keys()])) {
    const b = base.files.get(path), th = theirs.files.get(path)
    if (b?.sha === th?.sha) continue
    const rel = kept(link, path, th?.size ?? b?.size ?? 0)
    if (!rel) continue
    const m = mine.get(path) ?? null
    const sha = m ? await shaOfMine(r, m, cache) : null
    if (sha === (th?.sha ?? null)) continue // the project already has it
    if (sha === (b?.sha ?? null)) { // unchanged here
      const take = th ? await f.blob(link.repo, th.sha) : null
      if (take && take.length > MAX) continue
      steps.push({ rel, was: m, take }); continue
    }
    if (m && 'text' in m && b && th) {
      const bt = isText(rel, await f.blob(link.repo, b.sha)), tt = isText(rel, await f.blob(link.repo, th.sha))
      if (bt !== null && tt !== null) { steps.push({ rel, was: m, merge: { base: bt, theirs: tt } }); continue }
    }
    clash.push(rel) // changed on both sides (or deleted on one), and not text that merges
  }
  if (!still()) return { commit: c, files: [], clash: [] }
  clash.push(...clashing(steps, oursWins)) // text merges that clash
  if (clash.length && !oursWins) {
    setLink(r, { ...linkOf(r)!, blocked: c, clash: clash.sort(), by, at: Date.now() })
    return { commit: c, files: [], clash }
  }

  // 2. apply, unless the project changed underneath (then next round decides again)
  const ids = await storeBinaries(r, steps.map((st) => [st.rel, st.take] as const))
  let files = null as string[] | null
  r.doc.transact(() => {
    if (linkOf(r)?.head !== link.head) return // someone else brought it in meanwhile
    files = applySteps(r, steps, ids, oursWins)
    if (files) setLink(r, { ...linkOf(r)!, head: c, blocked: null, clash: [], by, at: Date.now() })
  }, FROM_REPO)
  return files ? { commit: c, files, clash: [] } : { commit: null, files: [], clash: [] }
}

// ---- sending changes out ---------------------------------------------------------------

/** The files at the commit last brought in or sent (none for an empty repository). */
const baseOf = (f: Forge, l: Link): Promise<Tree> => l.head ? filesAt(f, l, l.head) : Promise.resolve({ tree: '', files: new Map<string, Entry>() })

/** The project's files that differ from `base` (m: the project's; null, deleted), by repository path. */
async function unsent(r: Replica, link: Link, base: Tree): Promise<{ path: string; m: Mine | null; was: Entry | undefined }[]> {
  const cache = shaCache(r), mine = filesOf(r, link), out: { path: string; m: Mine | null; was: Entry | undefined }[] = []
  for (const [path, m] of mine) {
    const was = base.files.get(path)
    if (was?.sha !== await shaOfMine(r, m, cache)) out.push({ path, m, was })
  }
  for (const [path, e] of base.files) if (!mine.has(path) && kept(link, path, e.size)) out.push({ path, m: null, was: e })
  return out
}

/** How many of the project's files differ from the commit last brought in or sent: what the next send would commit. */
export async function unsentCount(r: Replica, a: Account): Promise<number> {
  const link = linkOf(r)
  return link ? (await unsent(r, link, await baseOf(forge(a), link))).length : 0
}

/** Send the project's changes since `head` as one commit. Null if nothing changed; throws a
 *  GitError with status MOVED if the branch moved meanwhile (bring that in first). `onTop` false:
 *  someone pushed just as it went up, so it landed on top of theirs; `head` stays, and bringing in
 *  next sorts that out. */
export async function push(r: Replica, a: Account, by: string, still: () => boolean = () => true): Promise<{ commit: string; files: string[]; onTop: boolean } | null> {
  const link = linkOf(r)
  if (!link) throw notLinked()
  if (!approved(r, link)) throw notApproved()
  const f = forge(a)
  const base = await baseOf(f, link)
  const changes: Change[] = []
  const names: string[] = []
  for (const { path, m, was } of await unsent(r, link, base)) {
    changes.push({ path, was, data: m ? await bytesOf(r, m) : null })
    names.push(inDir(link, path)!)
  }
  if (!changes.length || !still()) return null
  const shown = names.sort().slice(0, 3).join(', ') + (names.length > 3 ? ` (+${names.length - 3})` : '')
  const who = oneLine(by)
  // everyone else who edited since the last commit, as trailers (no email: TeXLoom doesn't know it)
  const noted = new Map(editorsOf(r))
  const others = [...noted.keys()].map(oneLine).filter((n) => n && n !== who).sort().slice(0, MAX_EDITORS)
  const trailers = [...new Set(others)].map((n) => `Co-authored-by: ${n}`).join('\n')
  const c = await f.commit(link.repo, link.branch, { ...base, sha: link.head }, changes,
    `TeXLoom${who ? ` (${who})` : ''}: ${shown}\n\nSent from the TeXLoom project by ${who || 'someone'}.${trailers ? `\n\n${trailers}` : ''}`)
  // those edits have gone up: forget their names, unless noted again meanwhile
  const eds = editorsOf(r)
  r.doc.transact(() => { for (const [n, at] of noted) if (eds.get(n) === at) eds.delete(n) })
  if (c.onTop && linkOf(r)?.head === link.head) setLink(r, { ...linkOf(r)!, head: c.sha, blocked: null, clash: [], by, at: Date.now() })
  return { commit: c.sha, files: names, onTop: c.onTop }
}

/** Link the project to a repository. If the branch has commits, the two are combined now:
 *  files only on one side end up on both, and where both have a file but it differs, `prefer`
 *  says whose stays ('project': it goes up with the first send). A branch that doesn't exist yet
 *  starts from the repository's main branch. Returns how many files came in. */
export async function linkRepo(r: Replica, a: Account, by: string, repo: string, branch: string, dir: string, prefer: 'repo' | 'project'): Promise<number> {
  const where = kindOf(a) === 'github' ? {} : { kind: kindOf(a), host: hostOf(a) }
  const l: Link = { ...where, repo, branch, dir, head: null, by, at: Date.now(), blocked: null, clash: [] }
  approve(r, l) // linking it is approving it
  const f = forge(a)
  let c = await f.headOf(repo, branch)
  if (!c) {
    const info = await f.repoInfo(repo)
    const from = info.empty ? null : await f.headOf(repo, info.defaultBranch)
    if (from) { await f.branchFrom(repo, branch, from); c = from }
  }
  if (!c) { setLink(r, l); return 0 } // an empty repository: the project goes up on the first send
  const theirs = await filesAt(f, l, c)
  const cache = shaCache(r), mine = filesOf(r, l)
  const take: [string, Uint8Array][] = []
  for (const [path, e] of theirs.files) {
    const rel = kept(l, path, e.size)
    if (!rel) continue
    const m = mine.get(path)
    if (m && (prefer === 'project' || (await shaOfMine(r, m, cache)) === e.sha)) continue
    const data = await f.blob(repo, e.sha)
    if (data.length <= MAX) take.push([rel, data])
  }
  const ids = await storeBinaries(r, take)
  r.doc.transact(() => {
    for (const [rel, d] of take) putFile(r, rel, d, ids)
    setLink(r, { ...l, head: c })
  }, FROM_REPO)
  return take.length
}

// ---- who syncs: the lease ---------------------------------------------------------------

export interface SyncState {
  role: 'off' | 'syncing' | 'standby' | 'waiting'; holder: string | null; error: string | null; busy: boolean; lastPull: number; lastPush: number
  unsent: number | null // files that differ from the last commit, while this browser syncs (null: not known)
}

/** Run the link while the project is open: hold the lease when nobody else does, bring commits
 *  in every minute, send changes once the project has been quiet for the link's wait (quietOf). `onChange` hears about every state change. */
export function startGitHub(r: Replica, me: () => string, onChange: () => void) {
  const id = tabId()
  const state: SyncState = { role: 'off', holder: null, error: null, busy: false, lastPull: 0, lastPush: 0, unsent: null }
  let seen = Date.now() // when the lease last changed, by this tab's clock
  // a send is due at the start, when the link changes, and after edits (a send that finds nothing makes no commit)
  let renewed = 0, claimed = 0, changedAt = 0, dirty = true, nextPull = 0, moved = 0
  const lease = () => { const l = r.meta.get('githubLease') as Lease | undefined; return l && typeof l.id === 'string' ? l : null }
  r.meta.observe((ev) => {
    if (ev.keysChanged.has('githubLease')) seen = Date.now()
    if (ev.keysChanged.has('github')) { dirty = true; count() }
  })
  const touched = (_e: unknown, tx: Y.Transaction) => { if (!tx.origin || r.isLocal(tx.origin) || r.isRemote(tx.origin)) { changedAt = Date.now(); dirty = true; count() } }
  r.files.observeDeep(touched as any); r.bin.observe(touched as any)
  // this person's own edits (typing, the assistant, uploads), for the next commit's Co-authored-by lines
  const noteMe = (_e: unknown, tx: Y.Transaction) => {
    if (!tx.local || tx.origin === FROM_REPO || !r.isLocal(tx.origin) || !linkOf(r) || !r.keys.writable) return
    const name = oneLine(me()), eds = editorsOf(r), was = eds.get(name)
    if (name && (typeof was !== 'number' || Date.now() - was >= NOTE_EVERY)) setTimeout(() => eds.set(name, Date.now())) // (not inside the edit's own transaction)
  }
  r.files.observeDeep(noteMe as any); r.bin.observe(noteMe as any)
  const set = (patch: Partial<SyncState>) => {
    if (Object.entries(patch).every(([k, v]) => (state as any)[k] === v)) return // only real changes
    Object.assign(state, patch); onChange()
  }
  const mine = () => lease()?.id === id
  // what a send would commit now, for Commit now: worked out a moment after edits and after each round
  let counting: ReturnType<typeof setTimeout> | undefined
  function count() {
    clearTimeout(counting)
    counting = setTimeout(async () => {
      const link = linkOf(r), a = accountFor(link)
      if (!a || !link || !mine() || !approved(r, link)) { set({ unsent: null }); return }
      try { set({ unsent: await unsentCount(r, a) }) } catch { set({ unsent: null }) } // (the next round says what's wrong)
    }, 1000)
  }

  async function round(force = false) {
    const link = linkOf(r), a = accountFor(link)
    // a link this browser's user didn't make or approve isn't synced from here (see approved())
    if (!a || !link || !approved(r, link) || !r.keys.writable || r.deletedAt) { if (mine()) r.meta.delete('githubLease'); set({ role: 'off', holder: null }); return }
    const l = lease()
    if (!mine()) {
      if (l && Date.now() - seen < EXPIRE) { set({ role: 'standby', holder: l.by }); return } // never taken from a live holder, even on Sync now
      if (r.apart) { set({ role: 'waiting', holder: l?.by ?? null }); return } // don't take it while unable to tell
      r.meta.set('githubLease', { id, by: me(), n: 0 }); claimed = renewed = Date.now()
      set({ role: 'waiting', holder: me() })
      return // act once the claim has had time to meet any other
    }
    if (Date.now() - claimed < 2 * TICK && !force) return
    if (Date.now() - renewed >= RENEW) { r.meta.set('githubLease', { id, by: me(), n: (l?.n ?? 0) + 1 }); renewed = Date.now() }
    if (r.apart) { set({ role: 'waiting', holder: me() }); return }
    set({ role: 'syncing', holder: me() })
    if (state.busy) return
    if (!force && Date.now() < nextPull && !dirty) return // nothing to do this time (and the screen needn't redraw)
    set({ busy: true }) // (through set, so the screen hears it: and hears it end)
    try {
      if (force || Date.now() >= nextPull || dirty) {
        const p = await pull(r, a, me(), false, mine)
        nextPull = Date.now() + PULL_EVERY
        state.lastPull = Date.now()
        if (p.files.length) dirty = true
        if (p.clash.length) dirty = false // a clash waits for someone: look again when something changes, not every few seconds
      }
      const cur = linkOf(r)
      if (cur && !cur.blocked && (force || (dirty && Date.now() - changedAt >= quietOf(cur) * 1000))) {
        dirty = false
        try {
          const sent = await push(r, a, me(), mine)
          if (sent) state.lastPush = Date.now()
          if (sent && !sent.onTop) { dirty = true; nextPull = 0 } // landed on top of someone's push: bring theirs in
          moved = 0
        } catch (e) {
          // the branch moved: bring that in first (unless that keeps happening: then say so)
          if (!(e instanceof GitError) || e.status !== MOVED || ++moved > 3) { moved = 0; throw e }
          dirty = true; nextPull = 0
        }
      }
      set({ error: null })
    } catch (e) {
      set({ error: errorText(e) })
    } finally { set({ busy: false }); count() }
  }
  const timer = setInterval(() => { round().catch((e) => console.error('git sync:', e)) }, TICK)
  const release = () => { if (mine()) r.meta.delete('githubLease') }
  window.addEventListener('pagehide', release)
  round().catch((e) => console.error('git sync:', e))
  return {
    state,
    /** Bring in and send now (Sync now), taking the lease if it's free. */
    now: () => round(true),
    stop() { clearInterval(timer); clearTimeout(counting); window.removeEventListener('pagehide', release); release() },
  }
}
