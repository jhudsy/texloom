# Roadmap

What's planned or considered, roughly in the order it would be done. Each item is a GitHub issue,
which has the details and is where it's discussed; this file is the overview. Known limitations
that are accepted rather than planned are in [DESIGN.md](DESIGN.md#known-limitations--open-questions).

## Next: the server, towards redundancy and scale

How the server runs as one process or as several relays, and why, is in [DESIGN.md](DESIGN.md#several-relays);
running it on several machines, in [CLUSTER.md](CLUSTER.md). A standby switched by hand is built
([INSTALL.md](INSTALL.md#a-standby-switched-by-hand)).

1. **[The TeX engine from a CDN](https://github.com/jhudsy/texloom/issues/15)**: most of the traffic, off the relay.
   Parked until monthly traffic nears what the server's hosting includes. The server must stay self-contained, so the
   first answer needs no TeXLoom change: the engine files already carry long cache headers, so a pull-through cache (one that
   fetches from the server on demand, nothing uploaded) in front of the whole site serves them, at the cost of that cache
   seeing all traffic's metadata (addresses, project ids). The other way keeps it to the public engine files: a separate
   host for `/core/` that pulls from the server, opt-in, with the server's copy as the fallback and the browser checking
   each file against the server's list of hashes. The other half,
   compiled PDFs fetched only while someone is looking, is done (`scripts/check_web_pdf.py`).
2. **[A model of the client-side GitHub lease](https://github.com/jhudsy/texloom/issues/8)** (TLA+). The model of
   how several relays order each project's changes is done (`models/relays`).
3. **[Several relays at once](https://github.com/jhudsy/texloom/issues/12)**: done in 0.5.0. Any relay serves any
   connection; live messages pass between relays through a bus (Valkey, with Sentinels); the database is kept
   available by Patroni; the deploy tool (`deploy/cluster.py`, CLUSTER.md) sets it up, rehearsed in Docker
   (`scripts/rehearse_deploy.py`) and on real machines (`scripts/rehearse_hosts.py`: a machine lost and rebooted,
   an update and every secret changed while apps edit, a server moved in, a backup restored, load tests). One server
   runs as a cluster of one. On machines of one size the cluster carried what one server did (CLUSTER.md, "Load"): it
   buys staying up, not capacity, so one server stays the default. Left, for when it's needed:
   - [past what one database primary can write](https://github.com/jhudsy/texloom/issues/58) (thousands of edits a
     second): projects split across database groups by a bucket of their id, buckets moved between groups while in
     use, a small shared database for codes, lists and uploads (DESIGN.md, "Projects across several databases";
     CLUSTER.md, "Database groups"). Left: a load test of two groups against one, and read copies for catch-ups if
     measurements show reads are the load.

## Later

1. **[Comments in your own editor](https://github.com/jhudsy/texloom/issues/36)**: `texloom lsp` and
   the TeXLoom comments extension for VS Code (on the Marketplace and Open VSX) are done. Left, if they're used: live updates in VS Code, and a standalone VS Code extension with the
   web app's collaboration.
2. **[A PDF of the changes between two versions](https://github.com/jhudsy/texloom/issues/4)**, like
   `latexdiff`. 2–3 days; builds on the export's merging into one file.
3. **Project list passwords that resist offline guessing better** (no issue yet): today a list
   password's secret is scrypt (N=2^17) of the password, salted with the username, so whoever holds
   a server's data can guess passwords offline, slowed only by scrypt and the strength check.
   Either a memory-hard KDF tuned harder (Argon2id, which `@noble/hashes` and `cryptography` both
   have), as a v2 secret alongside v1, or an OPRF with the server (OPAQUE-style), so guesses need the
   server and can be rate-limited. Needs both clients and the server; 2–4 days.
4. **Relays added and replaced by themselves** (no issue yet): from load (connections per relay, CPU) and health (a
   relay unwell for minutes is replaced), through a provider's API. Relays first, since they're the tier that grows
   with people; today `deploy/cluster.py` adds and retires machines when told.

## Technical debt

Not broken, but costing more the longer it's left (label `tech-debt`), roughly most useful first:

- **[Browser checks for the PDF view, comments from the PDF, the service worker and the arXiv
  download](https://github.com/jhudsy/texloom/issues/21)**: only the git hosts and the Review tab have kept browser checks so far.
- **[Code kept for older apps and data](https://github.com/jhudsy/texloom/issues/27)**: each place is marked and listed
  (`scripts/check_compat.py`, DESIGN.md). Everything up to 0.4.33 is gone except the shim that keeps an app too old to say its
  version (before 0.4.30) from reconnecting every second when refused, which goes once the admin page shows none connect.
  Left: renaming the `github` settings, and noting which app versions wrote to each stored project, so that what remains
  can be retired by evidence rather than judgement.

## Parked

Decided to wait; each says when to revisit it.

- **[Drop the pycrdt sticky-index workarounds](https://github.com/jhudsy/texloom/issues/1)**: pycrdt
  misplaces anchors in non-ASCII text, so the desktop app avoids them there (`texloom/anchors.py`).
  Fixed upstream in yrs 0.28.1; about half a day once a pycrdt release includes it.
- **[LanguageTool grammar checking](https://github.com/jhudsy/texloom/issues/5)**: sends text to a
  third party, so opt-in only; if people ask.
- **[Mendeley](https://github.com/jhudsy/texloom/issues/6)**: needs a server-side secret; exporting a
  `.bib` into a synced folder works today; if people ask.
- **[Keep documents from outgrowing snapshots](https://github.com/jhudsy/texloom/issues/18)**:
  compressed snapshots are written today, about a third the size. Next,
  if needed, a true checkpoint: when real projects' snapshots near 50 MB.
- **[One-click desktop updates](https://github.com/jhudsy/texloom/issues/10)**: once the apps are
  signed.
- **[Direct browser-to-browser sync (WebRTC)](https://github.com/jhudsy/texloom/issues/11)**: small
  benefit for a large cost.
