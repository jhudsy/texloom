"""A language server for the Review tab's comments (`texloom lsp`), so a synced folder's comments
show in the editor beside the text they're about: Neovim, Emacs, Helix, Zed, Sublime Text, Kate,
and VS Code through its extension (editors/vscode).

Over stdio, as the other language servers are, written without a framework (like texloom/mcp.py).
It keeps a copy of the project of its own, as `texloom mcp` and `texloom comments` do, so new
comments arrive while it runs and it works beside the app. What it offers:

- each open comment or suggestion as a diagnostic on its text (Warning: mentions you; Information:
  a comment; Hint: a suggested change), with the author (✓: a personal link vouches for the name),
  in every file of the project that has some, open in the editor or not (its problems list shows them all);
- hover: the whole thread;
- code actions: Resolve, and Open in the browser's Review tab;
- commands: texloom.resolve [id], texloom.reply [id, text], texloom.addComment [uri, range, text] and
  texloom.delete [id, confirmed]: deleting asks the editor first (window/showMessageRequest) unless the
  editor has asked already (VS Code's extension, in a dialog of its own)
  (an editor that can ask for text, such as the VS Code extension), texloom.openReview [];
- in a folder with a read-only link, a warning the first time a file is edited (the edit isn't shared);
- for the VS Code extension: the requests texloom/comments {uri} (a file's comments with their
  ranges and threads, and whether it can take new ones) and texloom/commentedFiles (since 0.5.12: the
  files with open comments, {uris}), and the notification texloom/changed.

Where a buffer has edits that aren't saved, a comment follows its quoted text in the buffer.
Positions are UTF-16, as LSP says by default.
"""
from __future__ import annotations

import asyncio
import getpass
import json
import logging
import os
import sys
import threading
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

from .comments import Comment, add, author, delete, md, names_of_me, plain_name, read, reply, resolve
from .config import browser_link, config_path, load, load_config, side_replica
from .listsync import name_in, names_in
from .replica import Replica
from .textpos import length_u16

log = logging.getLogger("texloom")

QUIET = 0.1  # seconds after a change before looking, for the rest of a burst of them to arrive
POLL = 30  # seconds between looks when nothing says a change came (a safety net)
SOURCE = "texloom"
COMMANDS = ["texloom.resolve", "texloom.reply", "texloom.addComment", "texloom.delete", "texloom.openReview"]
ERROR, WARNING, INFORMATION, HINT = 1, 2, 3, 4


def folder_of(start: Path) -> Path | None:
    """The synced folder that holds `start`, or that it is in."""
    start = start.resolve()
    for p in (start, *start.parents):
        if config_path(p).exists():
            return p
    return None


def path_of(uri: str) -> Path | None:
    u = urlparse(uri)
    return Path(url2pathname(u.path)) if u.scheme == "file" else None


def position(text: str, i: int) -> dict:
    """A character offset as an LSP position (line, UTF-16 column)."""
    i = max(0, min(i, len(text)))
    line = text.count("\n", 0, i)
    return {"line": line, "character": length_u16(text[text.rfind("\n", 0, i) + 1:i])}


def offset(text: str, pos: dict) -> int:
    """An LSP position as a character offset (clamped to the line)."""
    at = 0
    for _ in range(int(pos.get("line", 0))):
        nl = text.find("\n", at)
        if nl < 0:
            return len(text)
        at = nl + 1
    end = text.find("\n", at)
    end = len(text) if end < 0 else end
    units = 0
    for k in range(at, end):
        if units >= pos.get("character", 0):
            return k
        units += 2 if ord(text[k]) > 0xFFFF else 1
    return end


who = author


def what(c: Comment) -> str:
    """What a comment is, in words."""
    return "suggested change" if c.kind == "suggestion" else "comment"


def by_file(items: list[Comment]) -> dict[str, list[Comment]]:
    """The comments of each file (read once, for all of them)."""
    out: dict[str, list[Comment]] = {}
    for c in items:
        out.setdefault(c.file, []).append(c)
    return out


class Lsp:
    def __init__(self, folder: Path | None = None):
        self.folder = folder
        self.named = folder  # the folder as the editor names it (not resolved: /var, not /private/var), for files it hasn't open
        self.replica: Replica | None = None
        self.name = ""
        self.my_names: list[str] = []
        self.docs: dict[str, str] = {}  # open buffers by uri
        self.published: set[str] = set()  # the files given diagnostics, to take them away when their comments go
        self.seen: object = None
        self.changed = asyncio.Event()  # the project changed: look again at its comments
        self.tasks: list[asyncio.Task] = []
        self.queue: asyncio.Queue = asyncio.Queue()
        self.next_id = 1
        self.waiting: dict[int, asyncio.Future] = {}
        self.stop = asyncio.Event()
        self.told_read_only = False

    # --- wire
    def send(self, msg: dict) -> None:
        body = json.dumps({"jsonrpc": "2.0", **msg}, ensure_ascii=False).encode()
        out = sys.stdout.buffer
        out.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        out.flush()

    def notify(self, method: str, params: dict) -> None:
        self.send({"method": method, "params": params})

    async def ask(self, method: str, params: dict, timeout: float = 30) -> object:
        """A request to the editor, and its answer."""
        n, self.next_id = self.next_id, self.next_id + 1
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.waiting[n] = fut
        self.send({"id": n, "method": method, "params": params})
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self.waiting.pop(n, None)

    def message(self, text: str, kind: int = 3) -> None:
        self.notify("window/showMessage", {"type": kind, "message": text})

    # --- the project
    def start(self) -> None:
        if self.replica or not self.folder:
            return
        keys, server = load(self.folder)
        self.name = name_in(self.folder) or getpass.getuser()
        self.my_names = [self.name, *names_in(self.folder)]  # (and the past ones: a mention of any is of you)
        self.replica = side_replica("lsp", keys, server, load_config(self.folder)["create_code"] or None)
        self.replica.on_remote = self.remote
        self.tasks += [asyncio.create_task(self.replica.run()), asyncio.create_task(self.watch())]

    async def remote(self) -> None:
        self.changed.set()

    async def watch(self) -> None:
        """Tell the editor when the project's comments change: as soon as a change arrives (not on a
        timer, which re-read every comment and checked its signature even when nothing had changed)."""
        assert self.replica
        await self.replica.synced.wait()
        while True:
            self.changed.clear()
            try:
                items = read(self.replica)
                key = [(c.id, c.resolved, len(c.replies), c.span, c.text) for c in items]
                if key != self.seen:
                    self.seen = key
                    self.publish_all(items)
                    self.notify("texloom/changed", {})
            except Exception:  # noqa: BLE001 - a bad item mustn't stop the rest
                log.exception("comments not read")
            try:
                await asyncio.wait_for(self.changed.wait(), POLL)
                await asyncio.sleep(QUIET)
            except TimeoutError:
                pass

    def rel(self, uri: str) -> str | None:
        """A file's path in the project."""
        p = path_of(uri)
        if p is None or not self.folder:
            return None
        try:
            return p.resolve().relative_to(self.folder.resolve()).as_posix()
        except ValueError:
            return None


    def buffer(self, uri: str, rel: str) -> str | None:
        """What the editor shows, else what the project has."""
        if uri in self.docs:
            return self.docs[uri]
        if self.replica and rel in self.replica.files:
            return str(self.replica.files[rel])
        return None

    def place(self, c: Comment, text: str | None) -> tuple[int, int]:
        """Where a comment is in `text`: the project's range, or its quote if the buffer has other text."""
        if text is None:
            return c.span or (0, 0)
        proj = str(self.replica.files[c.file]) if self.replica and c.file in self.replica.files else None
        if c.span and text == proj:
            return c.span
        if c.quote and c.quote in text:  # unsaved edits: the quote nearest where it was
            at = c.span[0] if c.span else 0
            best, i = None, text.find(c.quote)
            while i >= 0:
                if best is None or abs(i - at) < abs(best - at):
                    best = i
                i = text.find(c.quote, i + 1)
            assert best is not None
            return best, best + len(c.quote)
        a, b = c.span or (0, 0)
        return min(a, len(text)), min(b, len(text))

    def comments_in(self, rel: str) -> list[Comment]:
        return [c for c in read(self.replica) if c.file == rel] if self.replica else []

    def mentioned(self) -> list[str]:
        """The names a mention of you may use (names_of_me): yours, your link's, those before."""
        return names_of_me(self.replica, self.my_names) if self.replica else self.my_names

    def range_of(self, c: Comment, text: str | None) -> dict:
        a, b = self.place(c, text)
        t = text or ""
        return {"start": position(t, a), "end": position(t, b)}

    def diagnostic(self, c: Comment, text: str | None, names: list[str]) -> dict:
        """`names`: those a mention of you may use (mentioned)."""
        mine = c.mentions(names)
        first = (c.text.strip().splitlines() or [""])[0][:160]
        if c.kind == "suggestion":
            msg = f"{who(c.by, c.verified)} suggests: " + (f"“{c.quote[:60]}” → “{first[:60]}”" if c.quote else f"insert “{first[:60]}”")
        else:
            msg = f"{who(c.by, c.verified)}: {first}"
        if c.replies:
            msg += f" (+{len(c.replies)} {'reply' if len(c.replies) == 1 else 'replies'})"
        if mine:
            msg = f"Mentions you · {msg}"
        if not c.span:
            msg += " (the text it was on has changed)"
        sev = WARNING if mine else HINT if c.kind == "suggestion" else INFORMATION
        return {"range": self.range_of(c, text), "severity": sev, "source": SOURCE, "code": c.id, "message": msg, "data": {"id": c.id}}

    def publish(self, uri: str, comments: dict[str, list[Comment]] | None = None, names: list[str] | None = None) -> None:
        """A file's diagnostics. `comments` (by_file) and `names` (mentioned), if already known."""
        rel = self.rel(uri)
        if rel is None:
            return
        text = self.buffer(uri, rel)
        items = self.comments_in(rel) if comments is None else comments.get(rel, [])
        names = self.mentioned() if names is None else names
        self.notify("textDocument/publishDiagnostics", {"uri": uri, "diagnostics": [self.diagnostic(c, text, names) for c in items]})

    def commented(self, files_with: Iterable[str] | None = None) -> list[str]:
        """The project's files with open comments (that are in the project still). `files_with`: the
        files that have comments, if already read."""
        if not self.replica:
            return []
        if files_with is None:
            files_with = {c.file for c in read(self.replica)}
        files = self.replica.files
        return sorted({f for f in files_with if f in files})

    def uri_of(self, rel: str) -> str:
        """A project file's URI: as the editor wrote it if the file is open there."""
        for uri in self.docs:
            if self.rel(uri) == rel:
                return uri
        assert self.named
        return (self.named / rel).as_uri()

    def publish_all(self, items: list[Comment] | None = None) -> None:
        """Diagnostics for the open files and every file with comments; none, now, for those whose comments went.
        `items`: the project's comments, if just read (they're read once for every file)."""
        if items is None:
            items = read(self.replica) if self.replica else []
        comments, names = by_file(items), self.mentioned()
        uris = list(self.docs)
        if self.folder:
            uris += [u for u in map(self.uri_of, self.commented(comments)) if u not in uris]
        for uri in self.published - set(uris):
            self.notify("textDocument/publishDiagnostics", {"uri": uri, "diagnostics": []})
        for uri in uris:
            self.publish(uri, comments, names)
        self.published = set(uris)

    def thread(self, c: Comment) -> str:
        # (the comments are written by collaborators: shown as plain text, never as Markdown)
        head = f"**{md(who(c.by, c.verified))}** · {what(c)}"
        if c.kind == "suggestion":
            body = (f"Replace “{md(c.quote)}” with “{md(c.text)}”" if c.quote else f"Insert “{md(c.text)}”")
        else:
            body = md(c.text)
        replies = "".join(f"\n\n---\n**{md(who(rp.by, rp.verified))}**: {md(rp.text)}" for rp in c.replies)
        return f"{head}\n\n{body}{replies}"

    def describe(self, c: Comment, text: str | None, names: list[str]) -> dict:
        """`names`: those a mention of you may use (mentioned)."""
        return {"id": c.id, "kind": c.kind, "by": plain_name(c.by), "verified": c.verified, "at": c.at, "text": c.text, "quote": c.quote,
                "mentionsMe": c.mentions(names), "range": self.range_of(c, text), "placed": c.span is not None,
                "replies": [{"by": plain_name(rp.by), "verified": rp.verified, "at": rp.at, "text": rp.text} for rp in c.replies]}

    # --- requests
    async def settle(self) -> None:
        """Wait until the server has what we changed."""
        assert self.replica
        for _ in range(100):
            if not self.replica.outbox:
                return
            await asyncio.sleep(0.1)

    async def command(self, name: str, args: list) -> object:
        r = self.replica
        if name == "texloom.openReview":
            if not self.folder:
                return None
            await self.ask("window/showDocument", {"uri": browser_link(self.folder, "tab=review"), "external": True})
            return None
        if not r:
            raise ValueError("this folder isn't a TeXLoom folder")
        await asyncio.wait_for(r.synced.wait(), 30)
        if not r.can_write:
            raise ValueError("this folder has a read-only link: it can't comment, reply, resolve or delete")
        result = None
        try:
            if name == "texloom.resolve":
                resolve(r, str(args[0]))
            elif name == "texloom.reply":
                reply(r, str(args[0]), str(args[1]), self.name)
            elif name == "texloom.addComment":
                result = {"id": self.new_comment(str(args[0]), args[1], str(args[2]))}
            elif name == "texloom.delete":
                iid = str(args[0])
                if not (len(args) > 1 and args[1] is True) and not await self.confirm_delete(iid):
                    return {"deleted": False}
                delete(r, iid)
                result = {"deleted": True}
            else:
                raise ValueError(f"unknown command {name}")
        except KeyError as e:
            raise ValueError(f"no comment with id {e.args[0]}") from None
        self.seen = None
        self.changed.set()
        await self.settle()
        return result

    async def confirm_delete(self, iid: str) -> bool:
        """Whether the person at the editor agrees to delete a comment for everyone."""
        assert self.replica
        c = next((c for c in read(self.replica, include_resolved=True) if c.id == iid), None)
        if c is None:
            raise KeyError(iid)
        try:
            answer = await self.ask("window/showMessageRequest", {
                "type": WARNING, "message": f"TeXLoom: delete {plain_name(c.by)}’s {what(c)}, with its replies, for everyone? "
                                            "Resolving it instead keeps the discussion in the Review tab.",
                "actions": [{"title": "Delete for everyone"}, {"title": "Cancel"}]}, timeout=600)
        except TimeoutError:
            return False
        return isinstance(answer, dict) and answer.get("title") == "Delete for everyone"

    def new_comment(self, uri: str, rng: dict, text: str) -> str:
        """A new comment on what `rng` covers in the editor's buffer (on its line, if it covers no text).
        The buffer may have edits that aren't saved or synced yet: the comment goes on the same text
        in the project, nearest where it is in the buffer."""
        assert self.replica
        text = text.strip()
        if not text:
            raise ValueError("the comment is empty")
        rel = self.rel(uri)
        if rel is None or rel not in self.replica.files:
            raise ValueError("this file isn't part of the synced project")
        buf = self.buffer(uri, rel) or ""
        lo, hi = sorted((offset(buf, rng["start"]), offset(buf, rng["end"])))
        if not buf[lo:hi].strip():  # nothing selected: the line it's on
            lo, hi = buf.rfind("\n", 0, lo) + 1, (buf.find("\n", lo) + 1 or len(buf) + 1) - 1
        while lo < hi and buf[lo].isspace():
            lo += 1
        while hi > lo and buf[hi - 1].isspace():
            hi -= 1
        quote = buf[lo:hi]
        if not quote:
            raise ValueError("select some text, or comment on a line that has text")
        proj = str(self.replica.files[rel])
        if proj == buf:
            at = lo
        else:  # unsaved or unsynced edits: the same text in the project, nearest where it is here
            at, i = -1, proj.find(quote)
            while i >= 0:
                if at < 0 or abs(i - lo) < abs(at - lo):
                    at = i
                i = proj.find(quote, i + 1)
            if at < 0:
                raise ValueError("that text isn't in the synced file yet: save it, let it sync, then comment")
        return add(self.replica, "comment", rel, at, at + len(quote), text, self.name)

    def actions(self, uri: str, rng: dict) -> list[dict]:
        rel = self.rel(uri)
        if rel is None or not self.replica:
            return []
        text = self.buffer(uri, rel) or ""
        lo, hi = offset(text, rng["start"]), offset(text, rng["end"])
        out: list[dict] = []
        names = self.mentioned()
        for c in self.comments_in(rel):
            a, b = self.place(c, text)
            if not (a <= hi and lo <= max(b, a)):
                continue
            diag = self.diagnostic(c, text, names)
            if c.kind == "comment" and self.replica.can_write:
                out.append({"title": f"TeXLoom: resolve {plain_name(c.by)}’s comment", "kind": "quickfix", "diagnostics": [diag],
                            "command": {"title": "Resolve", "command": "texloom.resolve", "arguments": [c.id]}})
            if self.replica.can_write:
                out.append({"title": f"TeXLoom: delete {plain_name(c.by)}’s {what(c)} for everyone…", "kind": "quickfix", "diagnostics": [diag],
                            "command": {"title": "Delete", "command": "texloom.delete", "arguments": [c.id]}})
            out.append({"title": "TeXLoom: open the Review tab in the browser", "kind": "quickfix", "diagnostics": [diag],
                        "command": {"title": "Open", "command": "texloom.openReview", "arguments": []}})
        return out

    def hover(self, uri: str, pos: dict) -> dict | None:
        rel = self.rel(uri)
        if rel is None or not self.replica:
            return None
        text = self.buffer(uri, rel) or ""
        at = offset(text, pos)
        found = [c for c in self.comments_in(rel) if (p := self.place(c, text))[0] <= at <= max(p[1], p[0])]
        if not found:
            return None
        return {"contents": {"kind": "markdown", "value": "\n\n===\n\n".join(self.thread(c) for c in found)}}

    async def request(self, method: str, p: dict) -> object:
        if method == "initialize":
            if not self.folder:
                root = (p.get("workspaceFolders") or [{}])[0].get("uri") or p.get("rootUri")
                if root and (rp := path_of(root)):
                    self.folder = folder_of(rp)
                    self.named = next((q for q in (rp, *rp.parents) if q.resolve() == self.folder), self.folder)
            self.start()
            return {"capabilities": {"textDocumentSync": {"openClose": True, "change": 1},
                                     "hoverProvider": True, "codeActionProvider": {"codeActionKinds": ["quickfix"]},
                                     "executeCommandProvider": {"commands": COMMANDS}},
                    "serverInfo": {"name": "texloom"}}
        if method == "shutdown":
            return None
        if method == "textDocument/hover":
            return self.hover(p["textDocument"]["uri"], p["position"])
        if method == "textDocument/codeAction":
            return self.actions(p["textDocument"]["uri"], p["range"])
        if method == "workspace/executeCommand":
            return await self.command(p["command"], p.get("arguments") or [])
        if method == "texloom/comments":
            uri = p["textDocument"]["uri"] if "textDocument" in p else p["uri"]
            rel = self.rel(uri)
            if rel is None:
                return {"comments": [], "name": self.name, "canWrite": False, "canComment": False}
            text = self.buffer(uri, rel)
            writable = bool(self.replica and self.replica.can_write and self.replica.deleted_at is None)
            names = self.mentioned()
            return {"comments": [self.describe(c, text, names) for c in self.comments_in(rel)], "name": self.name,
                    "canWrite": writable, "canComment": writable and rel in self.replica.files}
        if method == "texloom/commentedFiles":  # (the VS Code extension: every file's comments in its Comments panel)
            return {"uris": [self.uri_of(rel) for rel in self.commented()] if self.folder else []}
        raise LookupError(method)

    def read_only_edit(self, uri: str) -> None:
        """Said once, when a file of a folder with a read-only link is first edited: the edit stays here."""
        r = self.replica
        if self.told_read_only or not r or r.can_write or (rel := self.rel(uri)) is None or rel not in r.files:
            return
        self.told_read_only = True
        self.message("TeXLoom: this folder has a read-only link, so edits here aren't shared. When the project changes "
                     "a file you saved, its version replaces yours, and yours is kept beside it as a “conflicted copy”.", WARNING)

    async def notification(self, method: str, p: dict) -> None:
        if method == "textDocument/didOpen":
            d = p["textDocument"]
            self.docs[d["uri"]] = d["text"]
            self.publish(d["uri"])
        elif method == "textDocument/didChange":
            uri = p["textDocument"]["uri"]
            if p.get("contentChanges"):
                self.docs[uri] = p["contentChanges"][-1]["text"]  # (whole text: sync kind 1)
                self.publish(uri)
                self.read_only_edit(uri)
        elif method == "textDocument/didClose":
            uri = p["textDocument"]["uri"]
            self.docs.pop(uri, None)
            self.published.discard(uri)
            self.notify("textDocument/publishDiagnostics", {"uri": uri, "diagnostics": []})
            self.publish_all()  # (its comments again, from the project's text, if it has some)
        elif method == "exit":
            self.stop.set()

    async def handle(self, m: dict) -> None:
        method, mid = m.get("method"), m.get("id")
        if method is None:  # an answer to one of ours
            fut = self.waiting.pop(mid, None) if isinstance(mid, int) else None
            if fut and not fut.done():
                fut.set_result(m.get("result")) if "error" not in m else fut.set_exception(RuntimeError(str(m["error"])))
            return
        params = m.get("params") or {}
        if mid is None:
            try:
                await self.notification(method, params)
            except Exception:  # noqa: BLE001
                log.exception("%s", method)
            return
        try:
            self.send({"id": mid, "result": await self.request(method, params)})
        except LookupError:
            self.send({"id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}})
        except ValueError as e:  # (something to tell the person)
            self.message(str(e), 1)
            self.send({"id": mid, "error": {"code": -32803, "message": str(e)}})
        except Exception as e:  # noqa: BLE001
            log.exception("%s", method)
            self.send({"id": mid, "error": {"code": -32603, "message": str(e)}})

    async def serve(self) -> None:
        loop = asyncio.get_running_loop()

        def read_stdin() -> None:  # a thread, as a pipe can't be watched on Windows
            inp = sys.stdin.buffer
            try:
                while True:
                    length = 0
                    while line := inp.readline():
                        line = line.strip()
                        if not line:
                            break
                        if line.lower().startswith(b"content-length:"):
                            length = int(line.split(b":", 1)[1])
                    else:
                        return
                    if length:
                        loop.call_soon_threadsafe(self.queue.put_nowait, json.loads(inp.read(length)))
            except (ValueError, OSError):
                pass
            finally:
                loop.call_soon_threadsafe(self.stop.set)
        threading.Thread(target=read_stdin, name="lsp-stdin", daemon=True).start()
        pending: set[asyncio.Task] = set()
        try:
            while not self.stop.is_set():
                got = asyncio.ensure_future(self.queue.get())
                done, _ = await asyncio.wait({got, asyncio.ensure_future(self.stop.wait())}, return_when=asyncio.FIRST_COMPLETED)
                if got not in done:
                    got.cancel()
                    break
                t = asyncio.create_task(self.handle(got.result()))  # (a command may wait for the server: the rest goes on)
                pending.add(t)
                t.add_done_callback(pending.discard)
        finally:
            if self.replica:
                await self.settle()
                self.replica.save()
            for t in self.tasks:
                t.cancel()


async def serve(folder: Path | None) -> None:
    await Lsp(folder_of(folder) if folder else None).serve()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)  # (the thread reading stdin is blocked in it: leaving the usual way aborts)
