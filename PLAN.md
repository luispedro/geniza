# geniza — implementation plan

How to get from `DESIGN.md` to a working one-way archiver, in milestones
that each end in something that can be run and tested on its own. The
first release is JMAP only, with Fastmail as the reference server: M0–M8
and M10. IMAP (M9) comes after it.

## Status

- **M0–M8 done**, each with its "done when" checked, on real mail where
  it asks for it: MIME parsing and classification, the store, ingest,
  `show`/`export`/`verify`, the index and search, `incoming/`, secrets
  and JMAP sync. The only part left out is M6's optional attachment text
  (`pdftotext`), now an open point.
- **M10 almost done.** The borg measurement holds, across a month
  boundary too, and the README's "Trying it" walks through a real
  setup. Left: the first release itself (see M10).
- **Next, after the release:** a long unattended run followed by
  `verify` (see "Open points"), then restore and M9 (IMAP).

## Tooling

- **Python 3.15 only** (`requires-python = ">=3.15"`). No compatibility shims
  for older versions.
- **pixi** manages the environment, with dependencies from **conda-forge**
  and `pixi.lock` committed, so every environment is fully locked. The pixi
  configuration lives in `pyproject.toml` under `[tool.pixi.*]`, so there is
  one project file.
- The package itself is installed into the pixi environment as an editable
  PyPI dependency (`geniza = { path = ".", editable = true }`), built with
  `hatchling`.
- Platforms: `linux-64` to start; others are added with
  `pixi workspace platform add`, which re-locks.

Environments and dependencies (all available on conda-forge for 3.15):

| Feature | Packages | Purpose |
|---|---|---|
| default | `python 3.15.*`, `cryptography` | runtime (`imapclient` joins with M9) |
| `test` | `pytest`, `hypothesis`, `zstd` (CLI), `openssh` | unit and property tests; `zstdcat` compatibility tests; a real `ssh-agent` for sshcrypt tests |
| `lint` | `ruff`, `mypy` | formatting, linting, type checking |

pixi tasks: `test`, `lint`, `fmt`, `typecheck`, and `geniza` itself
(`pixi run geniza …`).

Runtime dependencies stay minimal: `cryptography` is the only third-party
package of the first release, and `imapclient` the only other one planned
(for M9). zstd (`compression.zstd`), TOML (`tomllib`), SQLite and
MIME handling come from the standard library.

## Package layout

```
pyproject.toml          # project metadata + [tool.pixi.*]
pixi.lock
src/geniza/
  __main__.py           # python -m geniza
  cli.py                # argparse subcommands
  config.py             # tomllib config loading and validation
  sshcrypt.py           # ssh-agent client and sshcrypt: secret format
  mime/
    tree.py             # raw-bytes MIME part tree with byte offsets
    classify.py         # body / crypto / decoration / attachment / other
    recipes.py          # base64 / identity / QP round-trip checks
    names.py            # filename decoding and sanitising
    strip.py            # stub out bodies and splice them back
    text.py             # message text: charsets, flowed, HTML to text
  store/
    segment.py          # record framing, writer, reader, tail recovery
    attachments.py      # content-addressed attachment files
    incoming.py         # incoming/ files and evaluation
    journal.py          # append-only JSONL events and replay
    lock.py             # flock on store/.lock
    ingest.py           # strip → verify → commit
    parts.py            # record header part entries
    reader.py           # rebuild messages from records
  index/
    schema.py           # tables of cache/index.sqlite, schema version
    envelope.py         # header fields the index keeps
    reindex.py          # rebuild the index from the store
    bodies.py           # body pass: FTS and attachment names
    threads.py          # union-find threading
  sync/
    base.py             # geniza sync: stores, sync.json, evaluation
    jmap.py             # read-only JMAP client
    jmap_sync.py        # one JMAP account into the journal and store
    imap.py             # M9, after the first release
    matching.py         # stable ids and header-verified matching (M9)
  stats.py              # debug parts
  info.py               # info
  show.py               # show ID [--raw]
  search.py             # search QUERY…
  export.py             # export --mbox
  verify.py             # verify
  debug.py              # debug import-local (development only)
tests/
  corpus/               # synthetic messages, one per tricky case
  agents.py             # fake ssh-agent
  jmapserver.py         # fake JMAP server
```

## Milestones

### M0 — Project skeleton — done

The pixi project, the `src/` layout, the CLI's output conventions
(summaries on stdout, `--json`, diagnostics through `logging` on stderr,
`-v`/`-q`), a test that the SQLite build has FTS5, and `tests/corpus/`:
synthetic messages for every case the design names (Outlook inline
images, Apple Mail `inline` attachments, PGP/MIME and S/MIME, QP text
attachments, base64 line lengths, LF/CRLF, forwarded messages, missing
and duplicate Message-IDs, hostile filenames). New tricky cases get a
corpus message.

**Done when:** `pixi run test` and `pixi run lint` pass on a fresh clone.

### M1 — MIME part tree with byte offsets — done

`mime/tree.py`: a parser over raw bytes giving each part's header and body
byte ranges (stdlib `email` only decodes header values). Damage (missing
final boundaries, trailing whitespace, LF/CRLF mixtures, headers without
bodies) is tolerated; what cannot be parsed is one opaque body, never
rejected.

**Done when:** every corpus message parses, and the leaf ranges and the
bytes between them concatenate back to the input (hypothesis property).

### M2 — Classification and recipes — done

`classify.py` (the five classes, recursing into `message/rfc822`),
`recipes.py` (base64 and identity recipes, the `text/*` CRLF→LF
conversion; stub, copy or inline per part) and `names.py` (filename
decoding, sanitising, fallbacks): pure functions, tested per corpus
message.

**Done when:** each corpus case is classified as DESIGN.md says, and every
part reported as stub reconstructs byte-exactly.

### M3 — Part statistics (now `debug parts`) — done

A dry run over a local Maildir or mbox reporting, per class, counts,
sizes, stub/copy/inline and the effect of `decoration_min_size`, without
identifying messages unless `--examples` is given. Run on real mail, it
set the defaults and led to the classification changes recorded in
DESIGN.md.

**Done when:** it runs over a large real Maildir, and the defaults it led
to are in DESIGN.md.

### M4 — Storage primitives — done

Segments (zstd frames that are also an mboxrd file, the monthly
rollover, reading by offset, header scans, torn-tail recovery),
content-addressed attachment files, the journal (events, `seq`, monthly
files, replay), the store lock, and `config.py` (stores, accounts, XDG
defaults, merged store settings, `store.toml` and the store id check
against the cache).

**Done when:** `zstdcat` of a segment reads as an mbox with no geniza
code, a segment truncated at every byte of its last record recovers to
the previous one, and journal replay is idempotent.

### M5 — Ingest, show, export, verify — done

`ingest.py` (classify → attachment files → stripped message → rebuild
and hash → record → journal, in the write order of DESIGN.md), `show
--raw`, `export --mbox`, `verify`, and `debug import-local` to exercise
them on real volume before any network code.

Fault injection (`tests/test_faults.py`) runs a first-sync-like scenario
in a forked child that exits at each `fsync`, `rename` and `link` (and
with the unsynced end torn or zero-filled); after recovery, `verify`
passes and a rerun ends like a crash-free run. It found temp files of
`store.toml` and `initialized` that could be left behind; `init_store`
now removes them.

**Done when:** importing a large real Maildir, then `export --mbox`,
reproduces every message byte for byte, and `verify` passes. Passed
(2026-10-25): no fallbacks or read errors, and a second import stored
nothing new.

### M6 — Index and search — done (but for attachment text)

`cache/index.sqlite`: messages, `incoming/`, attachment files, mailboxes,
membership, flags and threads (union-find over `References` and
`In-Reply-To`), brought up to date before use from what was appended to
segments, journals and `incoming/` since, or rebuilt by `reindex`.
Message text (`mime/text.py`: transfer encodings, charsets with
browser-style supersets and a guess when unlabelled, `format=flowed`,
HTML to text) feeds `show` and a contentless FTS5 body pass that resumes
after interruption. `search` turns a notmuch-like query into one quoted
FTS5 `MATCH` plus conditions for `mailbox:`, `date:`, `thread:` and
`blob:` (an attachment's content hash, added later), with negation.

Property tests compare an index updated through random sequences of
sync and evaluation steps with a rebuild, threads with the connected
components of their links, and check that any query is FTS5-safe.

The journal was extended here to keep what servers hold outside the
messages (mailbox hierarchy, order and subscription, received dates,
thread ids, `props`, settings), so the store is enough to rebuild an
account. Format 1 was amended rather than bumped: no store had journal
events yet.

**Done when:** deleting `cache/` and running `reindex` gives the same
search results as the incrementally kept index. Holds (tested through
the CLI).

### M7 — Incoming — done

Placement at ingest, evaluation (pure, from the replayed journal and the
files) and its application: promotion, the two-run drop, grace,
`undrop`, `purge`, `on_delete = "keep"`, and the mass-drop guard (its
fraction rule only above 10 drops). A held copy is unlinked only after
its segment record has been rebuilt and hashed. `verify` checks
`incoming/` and replays each journal against the store; `show` reads
messages only in `incoming/`.

**Done when:** every evaluation scenario in DESIGN.md has a test against
a fake source, including the IMAP move race, an empty listing tripping
the guard, a message held by two accounts, and a promotion interrupted
after the segment write. Holds, with a property test over random server
changes checking that nothing downloaded is lost.

### M8 — JMAP sync — done

- Secrets: `sshcrypt.py` (the agent protocol with bounds-checked
  parsing, signatures verified, sign-twice determinism check, the wire
  format of the original tool), `config.resolve_secret` (`sshcrypt:` or
  `*_command`), `geniza secret keys|encrypt|check`. Tested with a fake
  agent (`tests/agents.py`), fixtures from the original `sshcrypt.py`
  and a private real `ssh-agent`.
- `sync/jmap.py`: a read-only client (allow-listed methods, no
  redirects, https only, limits from the session, batched `*/get`,
  merged `*/changes`, anchored `Email/query` listing), with retries on
  429/502/503/504 and network errors (a shared backoff; honours
  `Retry-After`; gives up past five minutes), and downloads over kept
  connections, `connections` at once, at most 64 MiB ahead, yielded in
  order.
- `sync/jmap_sync.py` and `sync/base.py`: mailboxes, emails and
  settings (identities, Sieve scripts, vacation response) into the
  journal, downloads only for `eid`s the store does not hold for the
  account, partial runs (no evaluation, `sync.json` kept), evaluation,
  `sync.json`, and the end of initialization.
- Tests against an in-process fake server (`tests/jmapserver.py`, with
  knobs for limits, forgotten changes, busy replies, cut connections,
  failing downloads), a property test over random server changes (the
  journal equals the server, no body downloaded twice, `verify`
  passes), and a fault-injection scenario through four syncs up to
  `sync.json`. That found a cache temp file that made the cache be
  refused after a crash, and a torn journal tail leaving an empty
  `flags` set; both fixed.

The first real runs were slow because of round trips (a new TLS
connection per message, one message at a time), not ingest or
bandwidth; kept connections and parallel downloads fixed it (DESIGN.md,
"JMAP"). A probe of Fastmail with a read-only token found `size` equal
to the downloaded length, `cannotCalculateChanges` for a garbage state,
non-standard mailbox roles, and no extension properties (`Email/get`
rejects unknown ones), so `props` holds only the standard non-derived
properties. A read-only token offers no settings capability, so no
settings are archived with one.

**Done when:** the first sync of a real Fastmail account completes, a
second sync with no changes downloads nothing, and moves and flag
changes show up as journal events only. Holds: the first sync completed
over several interrupted runs (one through a suspend), later syncs
downloaded only new mail, moves and keyword changes were journaled
under the same ids, and `verify` stayed clean.

### M9 — IMAP sync (after the first release)

- `imapclient` (the one planned new dependency); capability detection;
  CONDSTORE/QRESYNC, with plain fallbacks; UIDVALIDITY resets.
- Message matching in DESIGN.md order (OBJECTID, X-GM-MSGID, verified
  headers), with the warning when there is no stable id, and the
  `identity` field in `sync.json`.
- Gmail via `[Gmail]/All Mail` and `X-GM-LABELS`.
- Integration tests against a real Dovecot in a container (podman/docker),
  run only when one is available; they are skipped otherwise. Dovecot can be
  configured with and without OBJECTID, which covers both matching paths.

**Done when:** an IMAP account and a JMAP account sync into the same store,
and a message moved between folders is matched without re-downloading.

### M10 — Hardening and the borg check

- **The borg measurement — done.** A local script (kept out of the
  repository) snapshots the store with `borg create` (compression off),
  holding the store lock, and compares what is new since the previous
  snapshot (new files, bytes appended, files rewritten) with the
  archive's deduplicated size. The allowance is borg re-chunking the
  old tail of each grown file: up to one chunk (2 MiB on average, 8 MiB
  at most, never more than the old file) per grown segment or journal.
  Any file rewritten or removed outside `incoming/` and `sync.json` is a
  breach. Within a month (store initialized), each snapshot took seconds,
  only the month's segment and journal grew, and borg added what was new
  to within the allowance, sometimes less (it also deduplicates
  identical base64 attachments across `incoming/` messages). Across the
  first month boundary after initialization, the new month started a
  new segment, journal and attachment directory, and the ended month's
  were never written again. A snapshot with nothing synced added
  nothing. No breach.
- **README "Trying it" — done:** a token, `secret encrypt`, a
  configuration, `sync`, and the everyday commands.
- `compact` stays out of scope; `verify` reports orphaned attachments.
- If a first sync is still too slow: measure first. Downloads were the
  bottleneck, far ahead of ingest; only if ingest becomes it, split
  `Ingester.add` into a pure planning step (parse, classify, strip,
  check) in worker processes and a commit step in the main one.
- **First release** (JMAP only; does not wait for M9): a version bump
  from `0.0.1`, a tag, and the README's status note updated.

## Open points

Not scheduled in any milestone; roughly in the order worth taking up.

- **Trust.** Running unattended (a timer; `token_command`, or an agent
  in the timer's environment, for `sshcrypt:`) for weeks, then
  `verify`, is the test that the store can be trusted as the only copy
  (README status).
- **Restore** is the weak half: `export --mbox` is whole-store only.
  Filters (account, mailbox, date) and a Maildir export with folders and
  flags from the journal would help; both need DESIGN.md first.
- sqlite's "database is locked" (5 s timeout) propagates: a long index
  catch-up could make `show`/`search` fail.
- `show` of a held message fails if a sync promotes it between the index
  update and the read (DESIGN.md: run again). A retry would be simple.
- A held file kept because its segment record does not rebuild stays
  held for good and is reported at every evaluation. A crash cannot cause
  this; a changed or deleted attachment file, a reader bug or disk damage
  can, and then the held file is the only good copy. Fix: write a second
  record from the held file, not reusing the damaged attachment files
  (inline, or fresh files), and have the catalog (`Ingester.catalog`,
  first record wins today) and `reindex` prefer the record that rebuilds.
  Needs DESIGN.md ("Message matching", the index) first.
- Search lacks OR/grouping, `account:` and flag terms (`is:unread`), and
  `show` does not print the thread.
- Attachment text for search (M6's optional part): `pdftotext` if on
  `PATH`, cached by blob (DESIGN.md, "Index").
- The fault-injection tests take most of the suite's ~2 minutes; they
  could be marked slow.
