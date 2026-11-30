# Roadmap

What's planned or considered, roughly in the order it would be done. Each item is a GitHub issue,
which has the details and is where it's discussed; this file is the overview. Known limitations
that are accepted rather than planned are in [DESIGN.md](DESIGN.md#known-limitations--open-questions).

## Next

How the server runs as one process or as several relays, and why, is in [DESIGN.md](DESIGN.md#several-relays);
running it on several machines, in [CLUSTER.md](CLUSTER.md). Several relays at once
([#12](https://github.com/jhudsy/texloom/issues/12)) and database groups
([#58](https://github.com/jhudsy/texloom/issues/58)) are done: how a cluster grows is in
[CLUSTER.md](CLUSTER.md#growing).

1. **[A model of the client-side GitHub lease](https://github.com/jhudsy/texloom/issues/8)** (TLA+).

## Later

1. **[Comments in your own editor](https://github.com/jhudsy/texloom/issues/36)**, further, if `texloom lsp` and
   the VS Code extension are used: live updates in VS Code, and a standalone VS Code extension with the web app's
   collaboration.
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
  download](https://github.com/jhudsy/texloom/issues/21)**: the kept browser checks cover the git hosts, Dropbox,
  the Review tab, comments shaded in the PDF, when PDFs are fetched, the new-version notice and project lists. Still without one: the PDF
  viewer's controls (zoom, pages, links), comments from the PDF, working offline and the arXiv download.
- **[Code kept for older apps and data](https://github.com/jhudsy/texloom/issues/27)**: each place is marked and listed
  (`scripts/check_compat.py`, DESIGN.md). Everything up to 0.4.33 is gone except the shim that keeps an app too old to say its
  version (before 0.4.30) from reconnecting every second when refused, which goes once the admin page shows none connect.
  Left: renaming the `github` settings, and noting which app versions wrote to each stored project, so that what remains
  can be retired by evidence rather than judgement.

## Parked

Decided to wait; each says when to revisit it.

- **[The TeX engine from a CDN](https://github.com/jhudsy/texloom/issues/15)**: most of the traffic, off the relay;
  when monthly traffic nears what the server's hosting includes. The server stays self-contained: first a
  pull-through cache in front of the whole site (no TeXLoom change, but it sees all traffic's metadata), or an
  opt-in host for `/core/` alone, with the server's copy as the fallback and each file checked against its hashes.
- **[Read copies of the database for catch-ups](https://github.com/jhudsy/texloom/issues/59)**: if measurements
  ever show reads are the load (on 1-CPU machines the relays filled first: CLUSTER.md, "Load").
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
