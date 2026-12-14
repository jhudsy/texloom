// TeXLoom comments in VS Code (issue #36). Starts `texloom lsp` (the language server in
// texloom/lsp.py) for the folder you have open, and shows its comments as native comment threads
// beside the text, with reply and resolve, and/or as Problems-panel entries. New comments can be
// started from the editor: the + in the gutter, or Add Comment with text selected.
// All it knows of a project is what the server answers to `texloom/comments`.
const vscode = require('vscode')
const cp = require('child_process')
const fs = require('fs')
const { LanguageClient } = require('vscode-languageclient/node')

// Every file on disk: a comment can be on any of a project's text files (Markdown, notes, a .bib…), and
// `texloom lsp` decides which files are the project's (a file outside the folder has no comments)
const SELECTOR = [{ scheme: 'file' }]
const MAC_APP = '/Applications/TeXLoom.app/Contents/MacOS/TeXLoom'

/** How to run TeXLoom: the setting, else `texloom` on the PATH, else the Mac app. */
function command() {
  const set = vscode.workspace.getConfiguration('texloom').get('command')
  if (set && set.trim()) return set.trim()
  const probe = cp.spawnSync('texloom', ['--help'], { stdio: 'ignore', shell: process.platform === 'win32' })
  if (!probe.error && probe.status === 0) return 'texloom'
  if (process.platform === 'darwin' && fs.existsSync(MAC_APP)) return MAC_APP
  return null
}

let client, controller
const threads = new Map() // comment id -> CommentThread (per file: key `${uri}#${id}`)
const ids = new WeakMap() // CommentThread -> comment id
let timer, name = ''

function style() { return vscode.workspace.getConfiguration('texloom').get('comments') }

// Marks that look like the ✓ after a verified author's name (collaborators choose their own names),
// and invisible characters that could hide where one is: taken out of names (as texloom/comments.py does)
const CHECKS = /[✓✔✅☑√⍻\u{1f5f8}\u{1f5f9}☐☒✗✘­͏؜ᅟᅠ឴឵᠋-᠏​-‏‪-‮⁠-⁯ㅤ︀-️﻿ﾠ\u{1d173}-\u{1d17a}\u{e0000}-\u{e0fff}]/gu
const who = (n, v) => {
  const name = String(n).replace(CHECKS, '').trim() || '?'
  return v ? `${name} ✓` : name
}
// Collaborators write the comments: shown as plain text, never as Markdown (which could load pictures)
const plain = (text) => new vscode.MarkdownString().appendText(String(text))

function body(c) {
  if (c.kind === 'suggestion') {
    const md = new vscode.MarkdownString()
    if (c.quote) md.appendText('Suggested change: replace').appendCodeblock(String(c.quote)).appendText('with').appendCodeblock(String(c.text))
    else md.appendText('Suggested insertion:').appendCodeblock(String(c.text))
    md.appendMarkdown('\n\n_Accept or reject it in the Review tab, where you can see the change._')
    return { body: md, mode: vscode.CommentMode.Preview, author: { name: who(c.by, c.verified) } }
  }
  return { body: plain(c.text), mode: vscode.CommentMode.Preview, author: { name: who(c.by, c.verified) } }
}

function comments(c) {
  const first = body(c)
  return [first, ...c.replies.map((rp) => ({ body: plain(rp.text), mode: vscode.CommentMode.Preview, author: { name: who(rp.by, rp.verified) } }))]
}

/** A file's comment threads (by its URI), as the project has them now: those whose comments have gone go. */
async function show(uri) {
  if (!client || uri.scheme !== 'file') return
  let res
  try {
    res = await client.sendRequest('texloom/comments', { textDocument: { uri: uri.toString() } })
  } catch { return }
  name = res.name
  const want = style() !== 'problems'
  const prefix = `${uri.toString()}#`
  const keep = new Set()
  for (const c of want ? res.comments : []) {
    const key = prefix + c.id
    keep.add(key)
    const r = c.range
    const range = new vscode.Range(r.start.line, r.start.character, r.end.line, r.end.character)
    let th = threads.get(key)
    if (!th) {
      th = controller.createCommentThread(uri, range, [])
      ids.set(th, c.id)
      threads.set(key, th)
    }
    th.range = range
    th.comments = comments(c)
    th.label = c.mentionsMe ? 'Mentions you' : c.kind === 'suggestion' ? 'Suggested change' : 'Comment'
    // open: reply, resolve, delete; suggestion: delete (accepted or rejected in the Review tab)
    th.contextValue = !res.canWrite ? 'texloom-readonly' : c.kind === 'comment' ? 'texloom-open' : 'texloom-suggestion'
    th.canReply = !!res.canWrite
    th.state = vscode.CommentThreadState.Unresolved
    th.collapsibleState = c.mentionsMe ? vscode.CommentThreadCollapsibleState.Expanded : vscode.CommentThreadCollapsibleState.Collapsed
  }
  for (const [key, th] of threads) {
    if (key.startsWith(prefix) && !keep.has(key)) { th.dispose(); threads.delete(key) }
  }
}

/** Shows the comments of every file that has some (so the Comments panel lists them all, not just
 *  those of the files on screen), and of the files on screen and with threads, whose comments may
 *  have gone. An app before 0.5.12 can't list the files: then it's just those. */
function refresh(delay = 300) {
  clearTimeout(timer)
  timer = setTimeout(async () => {
    const uris = new Map()
    const add = (uri) => { const u = typeof uri === 'string' ? vscode.Uri.parse(uri) : uri; uris.set(u.toString(), u) }
    vscode.window.visibleTextEditors.forEach((e) => add(e.document.uri))
    for (const key of threads.keys()) add(key.slice(0, key.lastIndexOf('#'))) // (a # in a file's name is %23 in its URI)
    if (client && style() !== 'problems') {
      try {
        (await client.sendRequest('texloom/commentedFiles', {})).uris.forEach(add)
      } catch { /* an older app */ }
    }
    uris.forEach(show)
  }, delay)
}

async function run(cmd, args) {
  let result = null
  try {
    result = await client.sendRequest('workspace/executeCommand', { command: cmd, arguments: args })
  } catch (e) {
    vscode.window.showErrorMessage(`TeXLoom: ${e.message}`)
  }
  refresh(0)
  return result
}

/** Where comments can be started: anywhere in a file of a project this folder can comment on. */
async function commentable(doc) {
  if (!client || doc.uri.scheme !== 'file') return []
  try {
    const res = await client.sendRequest('texloom/comments', { textDocument: { uri: doc.uri.toString() } })
    return res.canComment ? [new vscode.Range(0, 0, Math.max(0, doc.lineCount - 1), 0)] : []
  } catch { return [] }
}

function activate(context) {
  const api = { threads, commentable, ask: null } // (for the extension's own test; ask: answers the delete dialog)
  const cmd = command()
  if (!cmd) {
    vscode.window.showWarningMessage('TeXLoom comments needs the TeXLoom app or the texloom command-line helper (texloom.org/download). Install it, or set “texloom.command”.')
    return api
  }
  controller = vscode.comments.createCommentController('texloom', 'TeXLoom comments')
  controller.options = { placeHolder: 'Write a comment…', prompt: 'Reply…' }
  controller.commentingRangeProvider = { provideCommentingRanges: commentable }
  api.controller = controller
  context.subscriptions.push(controller)

  client = new LanguageClient('texloom', 'TeXLoom', { command: cmd, args: ['lsp'] }, {
    documentSelector: SELECTOR,
    middleware: {
      // Problems-panel entries only when asked for: threads are the default view
      handleDiagnostics: (uri, diagnostics, next) => next(uri, style() === 'threads' ? [] : diagnostics),
    },
  })
  context.subscriptions.push({ dispose: () => client && client.stop() })
  client.start().then(() => {
    client.onNotification('texloom/changed', () => refresh(0))
    refresh(0)
  }).catch((e) => vscode.window.showErrorMessage(`TeXLoom: ${e.message}`))

  context.subscriptions.push(
    vscode.commands.registerCommand('texloom.replyThread', (reply) => {
      const id = ids.get(reply.thread)
      const text = (reply.text || '').trim()
      if (id && text) run('texloom.reply', [id, text])
    }),
    vscode.commands.registerCommand('texloom.createThread', async (reply) => {
      const th = reply.thread
      const text = (reply.text || '').trim()
      if (!text || !th.range) return
      const r = th.range
      const res = await run('texloom.addComment', [th.uri.toString(), { start: { line: r.start.line, character: r.start.character }, end: { line: r.end.line, character: r.end.character } }, text])
      if (res && res.id) { // the new thread becomes the comment's: the refresh fills it in where it landed
        const key = `${th.uri.toString()}#${res.id}`
        ids.set(th, res.id)
        threads.set(key, th)
        refresh(0)
      } else th.dispose()
    }),
    vscode.commands.registerCommand('texloom.resolveThread', (thread) => {
      const id = ids.get(thread)
      if (id) run('texloom.resolve', [id])
    }),
    vscode.commands.registerCommand('texloom.deleteThread', async (thread) => {
      const id = ids.get(thread)
      if (!id) return
      const c = thread.comments[0], what = thread.contextValue === 'texloom-suggestion' ? 'suggested change' : 'comment'
      const yes = await (api.ask || vscode.window.showWarningMessage)(`Delete ${c ? c.author.name : 'this'}’s ${what}, with its replies, for everyone?`,
        { modal: true, detail: 'Resolving it instead keeps the discussion in the Review tab.' }, 'Delete for everyone')
      if (yes) run('texloom.delete', [id, true]) // (asked here: the language server doesn't ask again)
    }),
    vscode.commands.registerCommand('texloom.showReview', () => run('texloom.openReview', [])), // (the server's own command is texloom.openReview)
    vscode.commands.registerCommand('texloom.refresh', () => refresh(0)),
    vscode.window.onDidChangeVisibleTextEditors(() => refresh()),
    vscode.workspace.onDidChangeTextDocument((e) => { if (e.document.uri.scheme === 'file') refresh(500) }),
    vscode.workspace.onDidChangeConfiguration((e) => { if (e.affectsConfiguration('texloom.comments')) refresh(0) }),
  )
  return api
}

function deactivate() { return client && client.stop() }

module.exports = { activate, deactivate }
