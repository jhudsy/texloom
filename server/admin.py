"""A read-only admin page: storage, creation codes and projects, at /admin.

Protected with HTTP Basic authentication (any user name; the password is the admin
token from --admin-token-file or TEXLOOM_ADMIN_TOKEN). The server only ever sees
ciphertext, so this shows sizes, owners and activity, never names or contents.
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import html
import time
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from aiohttp import web

from .policy import fmt_size

if TYPE_CHECKING:
    from .relay import Relay


def _ago(t: float) -> str:
    if not t:
        return "never"
    d = time.time() - t
    if d < 3600:
        return f"{int(d // 60)} min ago"
    if d < 86400:
        return f"{int(d // 3600)} h ago"
    return f"{int(d // 86400)} days ago"


# The sortable tables' columns: (key in the address, heading, right-aligned, sorted first from the largest or newest)
PROJECT_COLUMNS = [("id", "Project id", False, False), ("code", "Created with", False, False), ("stored", "Stored", True, True),
                   ("snapshot", "Snapshot", True, True), ("state", "State", False, False), ("created", "Created", False, True),
                   ("modified", "Last modified", False, True), ("opened", "Last opened", False, True), ("online", "Online", True, True)]
CODE_COLUMNS = [("label", "Label", False, False), ("code", "Code", False, False), ("until", "Valid until", False, False),
                ("allowance", "Allowance", True, True), ("used", "Used", True, True), ("projects", "Projects", True, True)]
SNAP_REF = 12 * 1024 * 1024  # (a snapshot stored as an upload is bigger than this: its entry is only a reference)


class Sorting:
    """How a table is sorted: by the column its heading's link asked for, `?{name}=column&{name}_order=asc|desc`
    (no script), and otherwise by `default` (None: in the order given). Clicked again, a heading sorts the other way;
    the links keep the other tables' sorting."""

    def __init__(self, name: str, columns: list[tuple[str, str, bool, bool]], query, default: str | None = None):
        self.name, self.columns = name, columns
        first = {c[0]: c[3] for c in columns}
        asked = query.get(name)
        self.asked = asked in first  # (anything else: as by default)
        self.by = asked if self.asked else default
        order = query.get(f"{name}_order")
        self.largest = (order == "desc") if self.asked and order in ("asc", "desc") else first.get(self.by, False)

    def sort(self, rows: list, keys: dict) -> list:
        return rows if self.by is None else sorted(rows, key=keys[self.by], reverse=self.largest)

    def params(self) -> dict[str, str]:
        return {self.name: self.by, f"{self.name}_order": "desc" if self.largest else "asc"} if self.asked else {}

    def head(self, *others: Sorting) -> str:
        """The headings: each a link sorting by its column, an arrow on the one sorted by."""
        kept = {k: v for o in others for k, v in o.params().items()}
        cells = []
        for key, label, right, first in self.columns:
            down = (not self.largest) if key == self.by else first
            href = "?" + urlencode({**kept, self.name: key, f"{self.name}_order": "desc" if down else "asc"}) + f"#{self.name}"
            arrow = (" ▼" if self.largest else " ▲") if key == self.by else ""
            cells.append(f"<th{' class=n' if right else ''}><a href=\"{html.escape(href)}\">{label}{arrow}</a></th>")
        return f"<tr>{''.join(cells)}</tr>"


STYLE = """
body{font:14px system-ui,sans-serif;margin:24px;color:#222;background:#fff}
h1{font-size:20px} h2{font-size:16px;margin-top:28px}
table{border-collapse:collapse;width:100%;max-width:1100px}
td,th{border-bottom:1px solid #ddd;padding:4px 8px;text-align:left;white-space:nowrap}
td.n,th.n{text-align:right} code{font-size:12px}
th a{color:inherit;text-decoration:none} th a:hover{text-decoration:underline}
details summary{cursor:pointer;list-style:none} details[open] summary{display:none}
.muted{color:#777} .grid{display:grid;grid-template-columns:max-content max-content;gap:4px 16px}
@media (prefers-color-scheme:dark){body{background:#1b1b1b;color:#ddd} td,th{border-color:#333}}
"""


class Admin:
    def __init__(self, relay: Relay, token: str, evict_days: float, purge_days: float | None = None):
        self.relay = relay
        self.token = token.encode()
        self.evict_days = evict_days
        self.purge_days = purge_days

    def _authorized(self, request: web.Request) -> bool:
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Basic "):
            return False
        try:
            _, _, pw = base64.b64decode(auth[6:]).decode().partition(":")
        except ValueError:
            return False
        return hmac.compare_digest(pw.encode(), self.token)

    async def page(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            await asyncio.sleep(1)  # slow down guessing
            return web.Response(status=401, text="admin token required",
                                headers={"WWW-Authenticate": 'Basic realm="TeXLoom admin"'})
        r, st = self.relay.policy, self.relay.store
        r.codes.load()
        e = html.escape
        modes, rows, apps, snaps, changed = await st.admin_rows()
        online = {p: len(ws) for p, ws in self.relay.rooms.items() if ws}
        label = {c: lab for c, (_, lab) in r.codes.codes.items()}
        label["default"] = "default (no code)"

        def code_name(c: str) -> str:
            name = label.get(c, f"{c[:4]}… (code removed)")
            return f"{name} (expired)" if r.codes.expired(c) else name

        def expiry_cell(c: str) -> str:
            u = r.codes.until.get(c)
            if u is None:
                return "<td class=muted>—</td>"
            days = r.codes.lapsed_since(c)
            return f"<td>{u.isoformat()}</td>" if days is None else f"<td><b>expired</b> {days} day{'s' * (days != 1)} ago</td>"

        def snapshot_cell(n: int | None) -> str:
            """A project's whole history, compressed: snapshots stop at 50 MB (issue #18)."""
            if n is None:
                return "<span class=muted>—</span>"
            return "<b>over 12 MB</b>" if n < 200 else fmt_size(n)  # (a reference to an upload: a real snapshot is bigger)

        def state(p: str, ev: float) -> str:
            return "relay-only" if modes.get(p) else ("evicted" if ev and not st.usage.get(p) else "stored")

        def snap_size(p: str) -> int:
            n = snaps.get(p)
            return -1 if n is None else SNAP_REF + n if n < 200 else n

        # sorted by the column asked for, then by what they store
        psort = Sorting("projects", PROJECT_COLUMNS, request.query, "stored")
        projects = psort.sort(sorted(rows, key=lambda x: -st.usage.get(x[0], 0)), {
            "id": lambda x: x[0], "code": lambda x: code_name(x[2]).lower(), "stored": lambda x: st.usage.get(x[0], 0),
            "snapshot": lambda x: snap_size(x[0]), "state": lambda x: state(x[0], x[4]), "created": lambda x: x[1],
            "modified": lambda x: changed.get(x[0], 0), "opened": lambda x: st.seen.get(x[0], x[3]), "online": lambda x: online.get(x[0], 0)})
        prow = "".join(
            f"<tr><td><code>{e(p[:10])}…</code></td><td>{e(code_name(o))}</td>"
            f"<td class=n>{fmt_size(st.usage.get(p, 0))}</td><td class=n>{snapshot_cell(snaps.get(p))}</td>"
            f"<td>{state(p, ev)}</td><td>{_ago(created)}</td>"
            f"<td>{_ago(changed[p]) if p in changed else '<span class=muted>—</span>'}</td>"
            f"<td>{_ago(st.seen.get(p, seen))}</td><td class=n>{online.get(p, 0) or ''}</td></tr>"
            for p, created, o, seen, ev in projects[:500])

        owners: dict[str, list[str]] = {}
        for p, _c, o, _s, _e in rows:
            owners.setdefault(o, []).append(p)
        def code_cell(c: str) -> str:
            """The code itself, for handing out: the start shown, the rest on click (no script needed)."""
            if c not in r.codes.codes:
                return "<td class=muted>—</td>"
            full = r.codes.display(c)
            return f"<td><details><summary><code>{e(full[:4])}-…</code></summary><code>{e(full)}</code></details></td>"

        # in the codes file's order (the default first), or by the column asked for; those that don't expire last
        csort = Sorting("codes", CODE_COLUMNS, request.query)
        codes = csort.sort(["default", *r.codes.codes.keys()], {
            "label": lambda c: code_name(c).lower(), "code": lambda c: r.codes.display(c) if c in r.codes.codes else "",
            "until": lambda c: u.toordinal() if (u := r.codes.until.get(c)) else (-1 if csort.largest else 10**9),
            "allowance": r.codes.allowance, "used": st.owner_usage, "projects": lambda c: len(owners.get(c, []))})
        crow = "".join(
            f"<tr><td>{e(code_name(c))}</td>{code_cell(c)}{expiry_cell(c)}<td class=n>{fmt_size(r.codes.allowance(c))}</td>"
            f"<td class=n>{fmt_size(st.owner_usage(c))}</td><td class=n>{len(owners.get(c, []))}</td></tr>"
            for c in codes)
        mv = ".".join(map(str, r.min_version)) if r.min_version else ""
        arow = "".join(
            f"<tr><td>{e(a)}</td><td>{e(v)}</td><td class=n>{n}</td><td>{_ago(seen)}</td>"
            f"<td>{'refused (below the minimum)' if mv and r.too_old(v) else ''}</td></tr>"
            for a, v, n, seen in apps)
        lim = r.limits
        groups = ", ".join(f"{e(g)}: {sum(1 for b in st.map if b == g)} buckets" for g in sorted(st.groups))
        body = f"""<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width">
<title>TeXLoom admin</title><style>{STYLE}</style></head><body>
<h1>TeXLoom admin</h1>
<div class=grid>
<span>Stored</span><b>{fmt_size(st.total)}</b>
<span>Disk free</span><span>{fmt_size(st.free_disk())} (keeps {fmt_size(lim.min_free)} free)</span>
<span>Total cap</span><span>{fmt_size(lim.max_bytes)}</span>
<span>Per project</span><span>{fmt_size(lim.project_max)} (unlimited codes exempt)</span>
<span>Projects</span><span>{len(rows)} registered, {sum(1 for p in rows if st.usage.get(p[0]))} with stored data</span>
<span>Deleted for everyone</span><span>{await st.deleted_count()} (only the owner's signed deletion is kept, so that a copy can't bring one back)</span>
<span>Connected now</span><span>{sum(online.values())} connection(s) in {len(online)} project(s)</span>
<span>Idle eviction</span><span>{f"after {self.evict_days:g} days unopened" if self.evict_days else "off"}</span>
<span>New projects</span><span>{"anyone" if r.codes.open_creation else "creation code needed"}</span>
{f"<span>Database groups</span><span>{groups}</span>" if st.split else ""}
</div>
<h2 id=codes>Creation codes</h2>
<table>{csort.head(psort)}{crow}</table>
<p class=muted>Click a column's heading to sort by it, and again for the other way. Click a code to show it all. A code lets people store new projects here up to its allowance; it doesn't
open anyone's project. To withdraw one, remove it or let it expire: its projects then fall back to
the default allowance. Purging expired codes' stored copies: {f"after {self.purge_days:g} days" if self.purge_days is not None else "off"}.</p>
<p class=muted>On any server, with its settings: add a code, <code>texloom-server --config … --add-code LABEL --allowance 1G --months 12</code>;
renew one, <code>--renew-code CODE --months 12</code>; remove one, <code>--remove-code CODE</code>.</p>
<h2>Apps connecting</h2>
<table><tr><th>App</th><th>Version</th><th class=n>Connections</th><th>Last seen</th><th></th></tr>{arow or '<tr><td colspan=5 class=muted>none yet</td></tr>'}</table>
<p class=muted>{f"Minimum version: <b>{e(mv)}</b>. Older apps (and those too old to say, shown as unknown) are asked to update." if mv else
"No minimum version: every app may connect."} Set one with <code>--min-version X.Y.Z</code> (or <code>TEXLOOM_MIN_VERSION</code>)
once the versions you'd turn away no longer connect.</p>
<h2 id=projects>Projects{f" (the first 500 of {len(rows)})" if len(rows) > 500 else ""}</h2>
<p class=muted>Click a column's heading to sort by it, and again for the other way. Snapshot: the project's whole editing history,
compressed. Over 12 MB it's stored as an upload; at 50 MB snapshots stop and the log grows instead (issue #18). Last modified: the
last change made to it (to within a minute), stored or passed on; — if none since this server began keeping it.</p>
<table>{psort.head(csort)}{prow}</table>
<p class=muted>Contents and names are end-to-end encrypted: the server can’t see them.</p>
</body></html>"""
        return web.Response(text=body, content_type="text/html",
                            headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})
