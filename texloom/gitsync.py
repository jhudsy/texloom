"""Keep a synced folder's git repository in step with the project (`texloom run --git`).

The folder is both the TeXLoom project (kept in sync by FolderSync) and a git clone:
- TeXLoom -> git: once the project files have been quiet for a while, commit them, and
  push to the branch's upstream (e.g. GitHub);
- git -> TeXLoom: fetch every so often; new upstream commits are merged into the folder,
  and FolderSync shares the changed files with collaborators.

The folder can be the whole repository, or one folder inside it (a paper in a repository that holds
much else): then only that folder is the project. Its files are committed, and nothing else in the
clone (what you have changed or staged elsewhere stays as it is); merging and pushing are of the
whole branch, as `git pull` and `git push` would be. Paths in git's output are the repository's
(`papers/p1/main.tex`); the project's are the folder's (`main.tex`).

Only project files are committed (what the helper syncs: no build output, no .texloom).
A merge that conflicts is aborted, leaving the project as it is: nothing with conflict
markers ever reaches collaborators. Git uses your own credentials and configuration; the
TeXLoom server is not involved, so end-to-end encryption is unaffected.

When the project is also linked to a repository from the web app (its `github` setting: GitHub,
GitLab, Gitea or Forgejo) and this folder is a clone of that repository and branch, the bridge takes turns with
browsers through the project's `githubLease` (web/src/github.ts), so one commit is never
brought in twice: it brings in, commits and pushes only while it holds the lease, renews it
every RENEW seconds, and takes it over only when no renewal has been seen for EXPIRE. It
records the commit it has brought in or pushed as the link's `head`, for whoever syncs next. It also
waits as long as the link says (`quiet`, chosen in the project's Settings) before committing.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

from .folder import FolderSync
from .folderrules import IGNORE_DIRS
from .paths import safe_rel, state_dir
from .scan import SCANNED, added

log = logging.getLogger("texloom.git")

MARKER = re.compile(r"^(<{7}|>{7})( |$)", re.M)  # an unresolved merge conflict

DEFAULTS = {"interval": 60, "quiet": 120, "push": True}
QUIET_CHOICES = (120, 900, 3600)  # seconds a linked project waits before committing, as in web/src/github.ts


def link_quiet(link: object) -> float | None:
    """How long a project's repository link says to wait before committing (chosen in its Settings), if it says."""
    q = link.get("quiet") if isinstance(link, dict) else None
    return float(q) if isinstance(q, (int, float)) and not isinstance(q, bool) and q in QUIET_CHOICES else None
RENEW, EXPIRE = 30.0, 100.0  # seconds, as in web/src/github.ts
REMOTE = re.compile(r"^(?:(?:https?|ssh|git)://(?:[^@/]+@)?(?P<h1>[^/:]+)(?::\d+)?/|(?:[^@/]+@)?(?P<h2>[^/:]+):)(?P<path>[^:]+?)(?:\.git)?/?$", re.IGNORECASE)


def remote_repo(url: str) -> tuple[str, str] | None:
    """(host, path) of a git remote address (https, ssh or user@host:path), lower-cased."""
    m = REMOTE.match(url.strip())
    return ((m["h1"] or m["h2"]).lower(), m["path"].strip("/").lower()) if m else None


def same_repo(url: str, link: dict) -> bool:
    """Whether a remote address is the repository a project's link names (`host` absent: GitHub).
    A GitLab under a path (https://example.org/gitlab) is reached over ssh without that path."""
    have = remote_repo(url)
    host = urlsplit(str(link.get("host") or "https://github.com"))
    repo = str(link.get("repo", "")).strip("/").lower()
    prefix = host.path.strip("/").lower()
    return bool(have and repo and have[0] == (host.hostname or "").lower()
                and have[1] in (repo, f"{prefix}/{repo}" if prefix else repo))


class GitError(Exception):
    pass


def exactly(path: str) -> str:
    """A pathspec naming one repository path as it is: from the top, and not a pattern (a file may be called a[1].tex)."""
    return f":(top,literal){path}"


def repo_top(d: Path) -> Path | None:
    """The top of the git repository the folder is in (itself, or a folder above it), or None."""
    for at in (d, *d.parents):
        if (at / ".git").exists():  # (a directory, or a file in a worktree or submodule)
            return at
    return None


def repo_name(url: str) -> str:
    """A repository's name from its address (…/group/paper.git → paper), for a folder to clone it into."""
    return re.sub(r"\.git$", "", url.strip().rstrip("/").replace(":", "/").rsplit("/", 1)[-1]) or "repository"


def clone(url: str, dest: Path, folder: str = "") -> Path:
    """Clone a repository into `dest` (new, or an empty folder), with your own git setup and
    credentials, and return the project's folder: `dest` itself, or `dest/folder`. With a folder,
    only it is checked out (and the repository's top-level files, which aren't the project's): a
    sparse checkout, its other files' contents fetched only when needed, so the rest of a large
    repository takes no room here. Raises GitError, saying why, if it can't."""
    import subprocess
    folder = folder.strip().strip("/")
    if folder and any(part in ("", ".", "..") for part in folder.split("/")):
        raise GitError(f"“{folder}” isn’t a folder’s path in the repository")
    if dest.exists() and any(dest.iterdir()):
        raise GitError(f"{dest} already has files in it: choose an empty folder or a new one")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}  # (no password prompt nobody would see)

    def git(*args: str, cwd: Path | None = None) -> None:
        try:
            done = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=1800)
        except FileNotFoundError:
            raise GitError("git isn’t installed") from None
        if done.returncode:
            raise GitError(done.stderr.strip().splitlines()[-1] if done.stderr.strip() else f"git {args[0]} failed")
    if folder:
        git("clone", "-q", "--filter=blob:none", "--sparse", "--", url, str(dest))
        git("sparse-checkout", "set", "--", folder, cwd=dest)
        if not (dest / folder).is_dir():
            raise GitError(f"the repository has no folder “{folder}” (its path from the top, as the repository’s page shows it)")
        return dest / folder
    git("clone", "-q", "--", url, str(dest))
    return dest


async def clone_of_link(root: Path, link: object) -> bool:
    """Whether the folder is in a git clone of the repository the project is linked to."""
    if not isinstance(link, dict) or not isinstance(link.get("repo"), str) or repo_top(root.resolve()) is None:
        return False
    try:
        proc = await asyncio.create_subprocess_exec("git", "remote", "-v", cwd=root,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
    except OSError:
        return False
    return any(len(p := line.split()) >= 2 and same_repo(p[1], link) for line in out.decode(errors="replace").splitlines())


class GitBridge:
    def __init__(self, root: Path, fs: FolderSync, opts: dict | None = None):
        self.root = root
        self.top = root  # the top of the repository (check sets it): git runs there
        self.sub = ""  # the folder within it ("papers/p1"), "" for all of it
        self.fs = fs
        self.r = fs.r
        o = {**DEFAULTS, **(opts or {})}
        self.interval, self.quiet, self.push_enabled = float(o["interval"]), float(o["quiet"]), bool(o["push"])
        self._last_status: str | None = None
        self._status_since = time.monotonic()
        self._blocked: str | None = None  # upstream commit that didn't merge cleanly
        self._told: set[str] = set()  # warnings already shown
        self.name = "TeXLoom app"  # shown to others as who keeps the repository in step (set by cli)
        # taking turns with browsers that sync the same repository (see the module's notes)
        idf = state_dir(root) / "git-device"
        try:
            self.lease_id = idf.read_text().strip() or ""
        except OSError:
            self.lease_id = ""
        if not self.lease_id:
            import secrets
            self.lease_id = "app:" + secrets.token_hex(8)
            try:
                idf.write_text(self.lease_id)
            except OSError:
                pass
        self._lease_seen = time.monotonic()
        self._renewed = 0.0
        self._claimed = 0.0
        self.r.meta.observe(lambda ev: self._saw_lease(ev))

    def _saw_lease(self, ev) -> None:
        if "githubLease" in ev.keys:
            self._lease_seen = time.monotonic()

    # --- running git -------------------------------------------------------------
    async def git(self, *args: str, check: bool = True, timeout: float = 120) -> str:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true", "LC_ALL": "C"}
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=self.top, env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            raise GitError(f"git {args[0]} timed out")
        if check and proc.returncode:
            raise GitError(err.decode(errors="replace").strip() or f"git {args[0]} failed")
        return out.decode(errors="replace")

    def tell(self, key: str, msg: str, *a) -> None:
        """Warn once per distinct problem (the loop retries every minute)."""
        if key not in self._told:
            self._told.add(key)
            log.warning(msg, *a)

    async def check(self) -> str | None:
        """None if the folder can be bridged, else why not."""
        try:
            self.top = self.root
            top = Path((await self.git("rev-parse", "--show-toplevel")).strip()).resolve()
            try:
                sub = self.root.resolve().relative_to(top).as_posix()
            except ValueError:
                return "the folder isn't in a git repository (run `git init` in it)"
            self.top, self.sub = top, "" if sub == "." else sub
            await self.git("symbolic-ref", "-q", "HEAD")
        except GitError as e:
            if "not a git repository" in str(e):
                return "the folder isn't in a git repository (run `git init` in it)"
            return f"not usable as a git repository ({e})" if "symbolic-ref" not in str(e) else "HEAD is detached: check out a branch"
        except FileNotFoundError:
            return "git isn't installed"
        return None

    async def upstream(self) -> str | None:
        try:
            return (await self.git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")).strip() or None
        except GitError:
            return None

    # --- the repository's paths and the project's --------------------------------
    def mine(self, path: str) -> str | None:
        """A repository path's path in the project, or None if it's outside the folder."""
        if not self.sub:
            return path
        return path[len(self.sub) + 1:] if path.startswith(self.sub + "/") else None

    def project_file(self, path: str) -> bool:
        """Whether a repository path is one of the project's files (one the helper syncs)."""
        rel = self.mine(path)
        return rel is not None and safe_rel(rel) and not self.fs.ignored(rel)

    def here(self) -> list[str]:
        """The pathspec limiting git to the folder (all of the repository when it's the top)."""
        return [exactly(self.sub) if self.sub else ":/"]

    # --- TeXLoom -> git ---------------------------------------------------------
    async def changed_paths(self) -> list[str]:
        """Project files that differ from HEAD (what the helper syncs; nothing else), as repository paths."""
        out = await self.git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *self.here())
        items, paths = out.split("\0"), []
        i = 0
        while i < len(items):
            entry = items[i]
            i += 1
            if len(entry) < 4:
                continue
            code, path = entry[:2], entry[3:]
            if code[0] in "RC" and i < len(items):  # rename/copy: the old name follows
                old = items[i]
                i += 1
                if self.project_file(old):
                    paths.append(old)
            if self.project_file(path):
                paths.append(path)
        return paths

    async def commit(self, paths: list[str], why: str) -> bool:
        if not paths:
            return False
        # only these paths: anything else staged in the clone (work of your own) stays staged, not committed
        spec = [exactly(p) for p in paths]
        await self.git("add", "-A", "--", *spec)
        names = sorted({p for p in (await self.git("diff", "--cached", "--name-only", "-z", "--", *spec)).split("\0") if p})
        if not names:
            return False
        shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
        await self.git("commit", "-q", "-m", f"TeXLoom: {why} {shown}", "-m",
                       "Committed by `texloom run --git` from the shared project.", "--", *spec)
        log.info("git: committed %s", shown)
        return True

    # --- git -> TeXLoom -----------------------------------------------------------
    async def merge(self, upstream: str) -> bool:
        """Merge new upstream commits into the folder. False if it would conflict."""
        target = (await self.git("rev-parse", upstream)).strip()
        if target == self._blocked:
            return False
        before = (await self.git("rev-parse", "HEAD")).strip()
        unsafe = await self.unsafe_incoming(target)
        if unsafe:
            self._blocked = target
            log.warning("git: %s changes files the sync never writes itself, so it isn't merged and the project is "
                        "unchanged: %s. Merging them could make the next compile run programs (git writes over "
                        "ignored files such as .texloom/config.json). Only a project's own files, with no symlinks "
                        "or submodules, can come in from git: take these out upstream and push.",
                        upstream, ", ".join(unsafe[:5]) + (f" and {len(unsafe) - 5} more" if len(unsafe) > 5 else ""))
            return False
        try:
            await self.git("merge", "--no-edit", "-q", upstream)
        except GitError as e:
            conflicted = (await self.git("diff", "--name-only", "--diff-filter=U", check=False)).split()
            await self.git("merge", "--abort", check=False)
            self._blocked = target
            remote, _, branch = upstream.partition("/")
            log.warning("git: %s has changes that clash with the project's (%s). Not merged, so the project is "
                        "unchanged. To combine them, in a separate worktree of this repository:\n"
                        "  git -C %s worktree add --detach ../texloom-merge\n"
                        "  cd ../texloom-merge && git merge %s     # resolve, then: git commit\n"
                        "  git push %s HEAD:%s\n"
                        "The merged version then comes into the project on the next fetch.",
                        upstream, ", ".join(conflicted[:5]) or str(e)[:200], self.top, upstream, remote, branch)
            return False
        marked = await self.conflict_markers(before)
        if marked:  # someone pushed a "resolution" that still has conflict markers: don't share it
            await self.git("reset", "-q", "--keep", before)
            self._blocked = target
            log.warning("git: %s still has unresolved conflict markers (<<<<<<< / >>>>>>>) in %s. Not merged, "
                        "so the project is unchanged: fix them, push, and they come in on the next fetch.",
                        upstream, ", ".join(marked[:5]))
            return False
        self._blocked = None
        await self.note_program_lines(before)
        log.info("git: merged %s", upstream)
        return True

    async def unsafe_incoming(self, target: str) -> list[str]:
        """The paths merging `target` would change that must not come in: names collaborators'
        apps refuse, anything in the folders the sync leaves alone (.texloom holds the compile
        settings, .git and the like hooks and config), symlinks and submodules."""
        base = (await self.git("merge-base", "HEAD", target, check=False)).strip() or "HEAD"
        items = (await self.git("diff", "--raw", "-z", "--no-renames", base, target)).split("\0")
        out = []
        for info, path in zip(items[0::2], items[1::2]):  # ":old-mode new-mode old-id new-id status", path
            rel = self.mine(path)
            if rel is None:  # outside the folder: not the project's, never shared
                continue
            fields = info.split()
            mode = fields[1] if len(fields) > 1 else ""
            if not safe_rel(rel) or any(d in IGNORE_DIRS for d in rel.split("/")[:-1]) or mode in ("120000", "160000"):
                out.append(path)
        return out

    async def conflict_markers(self, before: str) -> list[str]:
        """Project files changed since `before` that contain conflict markers."""
        out = []
        for p in (await self.git("diff", "--name-only", "-z", before, "HEAD", check=False)).split("\0"):
            if not p or not self.project_file(p):
                continue
            try:
                if MARKER.search((self.top / p).read_text("utf-8", "replace")):
                    out.append(p)
            except OSError:
                continue
        return out

    async def note_program_lines(self, before: str) -> None:
        """Point out lines that ask to run programs, newly brought in from git (as for collaborators)."""
        changed = (await self.git("diff", "--name-only", "-z", before, "HEAD", check=False)).split("\0")
        for p in changed:
            rel = self.mine(p) if p else None
            if not rel or not rel.lower().endswith(SCANNED) or not safe_rel(rel):
                continue
            old = await self.git("show", f"{before}:{p}", check=False)
            try:
                new = (self.top / p).read_text("utf-8", "replace")
            except OSError:
                continue
            for f in added(rel, old or None, new):
                log.warning("⚠ %s (from git) — if you compile with your own LaTeX tools, check it first.", f.describe())

    # --- taking turns with browsers ---------------------------------------------------
    def wait(self, shared: dict | None) -> float:
        """Seconds of quiet before committing: the link's choice when this folder is a clone of the linked
        repository (so the app and browsers make commits alike), else this folder's own setting."""
        return (link_quiet(shared) if shared is not None else None) or self.quiet

    async def shared_link(self, upstream: str | None) -> dict | None:
        """The project's repository link, if this folder is a clone of that repository and branch."""
        link = self.r.meta.get("github")
        if not isinstance(link, dict) or not upstream or (link.get("dir") or "") != self.sub:  # (the same folder of it)
            return None
        remote, _, branch = upstream.partition("/")
        url = (await self.git("config", "--get", f"remote.{remote}.url", check=False)).strip()
        same = same_repo(url, link) and branch == link.get("branch")
        return link if same else None

    def _lease(self) -> dict | None:
        lease = self.r.meta.get("githubLease")
        return lease if isinstance(lease, dict) and isinstance(lease.get("id"), str) else None

    def _set_lease(self, n: int) -> None:
        lease = {"id": self.lease_id, "by": self.name, "n": n}
        self.r.local_change(lambda: self.r.meta.__setitem__("githubLease", lease))
        self._renewed = time.monotonic()

    def renew(self) -> None:
        """Keep the lease while holding it."""
        lease = self._lease()
        if lease and lease["id"] == self.lease_id and time.monotonic() - self._renewed >= RENEW and self.r.keys.writable:
            self._set_lease(int(lease.get("n", 0)) + 1)

    def my_turn(self) -> bool:
        """Whether this bridge may bring in and push now. Takes the lease when it's free."""
        lease = self._lease()
        if lease and lease["id"] == self.lease_id:
            self.renew()
            return time.monotonic() - self._claimed >= 10  # a fresh claim waits to meet any other first
        if not self.r.keys.writable or self.r.ws is None or not getattr(self.r, "_caught_up", False):
            return False  # can't tell who holds it
        if lease and time.monotonic() - self._lease_seen < EXPIRE:
            self.tell("lease:" + lease["id"], "git: %s keeps %s in step for this project now; this folder waits its turn "
                      "(so no commit comes in twice)", lease.get("by") or "someone", self.r.meta.get("github", {}).get("repo"))
            return False
        self._set_lease(0)
        self._claimed = time.monotonic()
        log.info("git: this folder now keeps the project's linked repository in step")
        self._told = {k for k in self._told if not k.startswith("lease:")}
        return False

    async def record_head(self, upstream: str) -> None:
        """Note the upstream commit the folder now matches, as the link's `head`."""
        head = (await self.git("rev-parse", "HEAD")).strip()
        if head != (await self.git("rev-parse", upstream)).strip():
            return
        link = self.r.meta.get("github")
        if isinstance(link, dict) and link.get("head") != head and self.r.keys.writable:
            new = {**link, "head": head, "blocked": None, "clash": [], "by": self.name, "at": int(time.time() * 1000)}
            self.r.local_change(lambda: self.r.meta.__setitem__("github", new))

    # --- one round ------------------------------------------------------------------
    async def cycle(self, force: bool = False) -> None:
        upstream = await self.upstream()
        shared = await self.shared_link(upstream)
        if shared is not None and not self.my_turn():
            return
        if upstream:
            try:
                await self.git("fetch", "-q", timeout=300)
            except GitError as e:
                self.tell("fetch:" + str(e)[:80], "git: can't fetch (%s); will keep trying", e)
                upstream = None
        elif self.push_enabled:
            self.tell("no-upstream", "git: this branch has no upstream, so commits stay local "
                      "(set one with `git push -u origin <branch>`)")
        behind = ahead = 0
        async with self.r.lock:  # no collaborator edits are written while git works on the folder
            paths = await self.changed_paths()
            status = "\0".join(paths)
            if status != self._last_status:
                self._last_status, self._status_since = status, time.monotonic()
            if upstream:
                ahead_s, behind_s = (await self.git("rev-list", "--left-right", "--count", f"HEAD...{upstream}")).split()
                behind = int(behind_s)
            quiet = time.monotonic() - self._status_since >= self.wait(shared)
            if paths and (force or quiet or behind):  # before merging, always: the merge needs a clean base
                await self.commit(paths, "edits from collaborators:" if not behind else "edits before merging:")
                self._last_status = ""
            if behind and await self.merge(upstream):
                await self.fs.ingest_all()  # share what came in from git
        if upstream and self.push_enabled and not self._blocked:  # diverged: pushing would be refused
            ahead = int((await self.git("rev-list", "--count", f"{upstream}..HEAD")).strip() or 0)
            if ahead:
                try:
                    await self.git("push", "-q", timeout=300)
                    log.info("git: pushed %d commit(s) to %s", ahead, upstream)
                    self._told = {k for k in self._told if not k.startswith("push:")}
                except GitError as e:
                    self.tell("push:" + str(e)[:80], "git: push to %s failed (%s); will retry", upstream, e)
        if shared is not None and upstream:
            await self.record_head(upstream)

    async def loop(self) -> None:
        await self.r.synced.wait()  # start from the current project, not a stale copy
        while True:
            try:
                await self.cycle()
            except (GitError, OSError) as e:
                self.tell("cycle:" + str(e)[:80], "git: %s; will retry", e)
            until = time.monotonic() + self.interval
            while (left := until - time.monotonic()) > 0:  # renewing the lease meanwhile, if held
                await asyncio.sleep(min(left, RENEW / 2))
                try:
                    self.renew()
                except PermissionError:
                    pass
