# geniza — design

A one-way archiver that pulls mail from IMAP and/or JMAP servers into a local
store designed to be:

1. friendly to deduplicating backup tools (borg, restic),
2. searchable,
3. made of few, large files rather than many small ones,
4. keeping attachments as real, browsable files.

## Scope

In scope (v1):

- One-way sync: server → local. Nothing is ever written to the server.
- JMAP, with Fastmail as the reference server: it is the only server the
  first release is tested against. Other JMAP servers may work.
- Several stores per configuration, each holding several accounts.
- Full-text search via a rebuildable local index.

Out of scope for now:

- IMAP (with CONDSTORE/QRESYNC when available), including Gmail. It is
  designed below and comes after the first release. The on-disk formats
  already cover it (`rid`/`eid`, `reset` events, the `imap` and `identity`
  fields of `sync.json`), so adding it needs no format version bump.
- Pushing local changes (flags, moves, deletions) back to the server.
- Serving mail to local clients (Maildir view, local JMAP/IMAP server).
  The format must not preclude this, but nothing is designed for it yet.
- Migrating existing local copies (offlineimap Maildirs etc.). A store is
  always filled by syncing from the server.

Target: Python ≥ 3.15.

## Core principle

Split everything into two trees:

- **`store/`** — the archive. Backed up. Almost everything in it is
  append-only, and files are *sealed* (never modified again) once their
  period is over and the store is initialized. Borg therefore only ever
  sees new bytes at the end of a few files, plus new files.
- **`cache/`** — everything derivable from `store/`: the SQLite/FTS index,
  remote-id maps, thread ids, extracted attachment text. Contains a
  `CACHEDIR.TAG` so `borg create --exclude-caches` skips it.
  `geniza reindex` rebuilds it from scratch.

The single exception to "append-only" is `incoming/` (see below), which
holds a bounded, small, deliberately volatile set of recent messages.

## On-disk layout

```
store/                                    # default: $XDG_DATA_HOME/geniza/<store>/
  store.toml                              # store id and format version; written once
  initialized                             # time initialization ended; written once
  .lock                                   # flock() target; single writer
  incoming/
    <account>/<sha256>.eml                # recent INBOX mail, raw, unmodified
  segments/
    2026/2026-10.zst                      # sealed after its month ends or at 256 MiB
    2026/2026-10.1.zst                    # rollover within a month
  attachments/
    README.md                             # "read-only, do not touch"; never replaced
    2026/10/3fa9c1e07b22d4a1_quarterly-report.pdf
  state/
    <account>/journal-2026-10.jsonl       # membership/flag events, append-only
    <account>/sync.json                   # small cursor file, rewritten atomically

cache/                                    # default: $XDG_CACHE_HOME/geniza/<store>/
  CACHEDIR.TAG
  store-id                                # id of the store the cache was built from
  index.sqlite
```

Dates in `segments/` and `attachments/` paths are the **month the data was
written**, not the message date, once the store is **initialized**. This is
what makes them sealable: a month directory or segment never changes once
that month is over.

While the store is being initialized, they are instead the month the
message was **received** (never later than the month it is written in), so
the history loaded into a new store is laid out by date: `zstdgrep` over
`segments/2019/` searches 2019's mail. Initialization ends with the first
sync that completes for every account of the store, which then writes
`store/initialized` (once, under the lock, through a temp file; its
content is the UTC time). `debug import-local` never ends it. From then on
the month is the month of writing, so mail that arrives late (a newly
added account's history, an old message moved out of an excluded mailbox)
goes into the current month rather than reopening an old one. Message
dates live in the index.

`store.toml` holds a random store id (UUID), the on-disk format version
and the creation time:

```toml
# geniza store; written once, do not edit.
format = 1
id = "0b5c4f0e-6a43-4c55-9a0e-4c1f3d1e2a77"
created = 2026-10-25T09:30:01Z
```

It is written once, through a temp file, by the first writer that takes
the store lock, and never replaced. A format newer than geniza knows, or
an unknown key, is an error. A store directory that has files other than
`.lock` but no `store.toml` is refused rather than given a new id: it is
either the wrong directory or a store that lost its `store.toml`.

The cache records the id of the store it was built from in
`cache/store-id`. On a mismatch or a missing id (a cache directory reused
for a different or restored store), the files built from a store
(`index.sqlite` and its `-wal`/`-shm`/`-journal` files) are removed and
the index is rebuilt; nothing else in the directory is touched. The cache
directory is created with mode 0700 and tagged with `CACHEDIR.TAG`. A
non-empty directory without a `CACHEDIR.TAG` is refused rather than
tagged, so a mistyped cache path cannot make backups skip it. Temp files
of `CACHEDIR.TAG` and `store-id` (left by a crash while the cache was
created, or by another process creating it) do not count; nothing locks
the cache, so they are left in place rather than removed.

## Configuration

One configuration file, `$XDG_CONFIG_HOME/geniza/config.toml` (overridable
with `--config`), describes any number of **stores**, and each **account**
belongs to exactly one store. The configuration is not part of any store:
nothing in it is needed to read an archive, only to sync into one.

```toml
default_store = "personal"   # optional; otherwise --store is needed with several stores

# Defaults for every store; each key can be overridden per store.
[attachments]
min_size = 1
decoration_min_size = "64KiB"

[incoming]
mailboxes = ["INBOX"]
max_age = "7d"

[stores.personal]
# path  = "$XDG_DATA_HOME/geniza/personal"     (default)
# cache = "$XDG_CACHE_HOME/geniza/personal"    (default)

[stores.work]
path = "/srv/archive/work"

[stores.work.incoming]
max_age = "14d"

[accounts.fastmail]
store = "personal"
type = "jmap"
url = "https://api.fastmail.com/jmap/session"
token = "sshcrypt:U1NIQ1JZUFQyAG3k…"           # see Secrets

[accounts.uni]                # IMAP: after the first release
store = "work"
type = "imap"
host = "imap.example.edu"
user = "me"
password_command = "pass show mail/uni"

[accounts.uni.sync]
exclude = ["junk"]
```

- Store names and account names are unique within the configuration and are
  used as directory names (`<store>`, `state/<account>/`,
  `incoming/<account>/`), so they are restricted to `[a-z0-9_-]`.
- Paths default to `$XDG_DATA_HOME/geniza/<store>` and
  `$XDG_CACHE_HOME/geniza/<store>`, with the XDG fallbacks
  (`~/.local/share`, `~/.cache`) when the variables are unset.
- Store settings (`[attachments]`, `[incoming]`) are merged key by key:
  built-in default ← top-level table ← `[stores.<name>.…]`.
- Paths are absolute or start with `~/`. A store's path and cache must
  not contain each other, nor overlap with another store's.
- Sizes are integers (bytes) or strings with a binary unit: `"64KiB"`,
  `"2MiB"`, `"1GiB"`. Durations are strings of number–unit pairs with
  units `s`, `m`, `h`, `d`, `w`: `"7d"`, `"12h"`, `"1w2d"`.
- Unknown keys are errors, so a misspelt key is not silently ignored.
- A JMAP `url` must be `https`; plain `http` is accepted only for loopback
  hosts (local test servers), so the token never crosses a network in
  clear.
- Secrets never appear in the file in plain text (see Secrets).
- Until IMAP is implemented, an account with `type = "imap"` is rejected
  with an error saying so, rather than ignored.
- Renaming an account would orphan its `state/<account>/` and
  `incoming/<account>/` directories, so a rename is an explicit
  `geniza account rename OLD NEW`, which moves both directories and updates
  the configuration.

## Secrets

Each secret field (`password` for IMAP, `token` for JMAP) is given in one
of two ways, and exactly one must be present:

- **`<field> = "sshcrypt:<base64>"`** — encrypted in the config file, and
  decryptable only while the right SSH key is loaded in `ssh-agent`.
- **`<field>_command = "…"`** — run through the shell; its stdout, minus a
  trailing newline, is the secret. For users of `pass`, keyrings, etc.
  The command keeps the terminal's stdin and stderr (so it can prompt);
  a non-zero exit status, an empty secret or output that is not UTF-8 is
  an error, and the error never includes the output.

A plain-text value (anything without the `sshcrypt:` prefix) is rejected
with an error that points to `geniza secret encrypt`.

### sshcrypt

The key is derived from an SSH signature, so it exists only while the SSH key
is in the agent. geniza talks to the agent socket (`SSH_AUTH_SOCK`)
directly, so there is no code path that reads a private key off disk.

- **Derivation:** ask the agent to sign `MAGIC ‖ salt`, verify the signature
  against the public key (so a rogue agent cannot return bytes it chose),
  then `key = HKDF-SHA256(sig, salt, info)`. The secret is encrypted with
  AES-256-GCM.
- **Deterministic signatures only:** Ed25519 and RSA (`rsa-sha2-512`, PKCS#1
  v1.5). ECDSA randomises every signature and `sk-*` (FIDO) keys embed a
  counter, so the key could never be derived again; they are refused.
- **Binary format** (base64-encoded after the `sshcrypt:` prefix):

  ```
  MAGIC "SSHCRYPT2\0" (10) ‖ sha256(public key blob) (32) ‖ salt (16) ‖ nonce (12) ‖ ciphertext+tag
  ```

  This is the format of the existing standalone `sshcrypt.py` tool, so the
  two remain interchangeable: `sshcrypt.py dec` can decrypt a geniza secret,
  and vice versa.

geniza reimplements the scheme as a library module rather than vendoring the
script. Compared to `sshcrypt.py`, the module:

- checks bounds when parsing agent replies and ciphertexts, raising a
  single error type instead of `struct.error`/`IndexError`, or silently
  short reads;
- on encryption, signs twice and refuses the key if the two signatures
  differ. This catches agents or tokens that randomise Ed25519 or RSA
  signatures before anything is encrypted to them, rather than when the
  secret can no longer be decrypted;
- takes the key to encrypt to as an explicit choice (`--key FINGERPRINT`)
  instead of the agent's first usable key;
- never prints; output belongs to the CLI.

Commands:

```
geniza secret keys                         # keys in the agent, and whether they are usable
geniza secret encrypt [--key FINGERPRINT]  # reads the secret with getpass, prints "sshcrypt:…"
geniza secret check                        # decrypts every secret in the config, prints OK/error per account, never the secret
```

`encrypt` reads the secret from the terminal (or stdin, minus a trailing
newline, when it is not a terminal), never from arguments, which would
leave it in shell history and `ps`. `--key` takes a fingerprint as
`ssh-keygen -l` prints it, with or without `SHA256:`; it may be left out
only when the agent holds exactly one usable key, and with several the
error lists them. `check` obtains every secret of the configuration (of
one store with `--store`), running `*_command`s too, and exits non-zero
if any fails.

### Properties and limits

- Secrets are decrypted only when needed (once per account per run), held in
  memory, and never logged, put in exceptions, or written to the store or
  cache.
- **Anyone who can use the agent can decrypt.** With agent forwarding, that
  includes root on every host the agent is forwarded to, if they also get the
  config file.
- **Unattended syncs** (systemd timers, cron) need `SSH_AUTH_SOCK` in their
  environment, and a key added with `ssh-add -c` (confirm every use) will
  prompt on each run. Either is the user's choice; `geniza secret check`
  shows whether a given environment can decrypt.
- **Losing the SSH key loses the secrets.** That is acceptable, since mail
  passwords and tokens can be reissued. Re-encrypting to a new key is
  `secret encrypt` again.
- The ciphertext is not bound to its account. Copying one account's value to
  another account's field works, and decrypts. Binding it would not add
  protection: anyone who can edit the config can already set a
  `*_command`, which runs arbitrary code.

## Message identity

A message's id is `sha256:<hex>` of its raw RFC 5322 bytes exactly as
downloaded. Consequences:

- A message in several mailboxes (IMAP copies, Gmail labels, JMAP
  `mailboxIds`) or several accounts is stored once.
- Moves are pure state changes; no body is rewritten.
- `geniza verify` can check every message end to end.

## Message storage: segments

A segment is a concatenation of *records*. Each record is two zstd frames:

```
record       := header_frame body_frame
header_frame := u32le 0x184D2A5E      # zstd skippable-frame magic
                u32le N
                N bytes: UTF-8 JSON header
body_frame   := one standard zstd frame, compressed independently
```

Because skippable frames are part of the zstd format, a segment is a valid
zstd stream: `zstdcat 2026-10.zst` ignores the headers and emits the bodies.
The body frame's content is chosen so that this output is a valid **mboxrd**
file:

```
From geniza <asctime of received date>\n
<stripped message, mboxrd-escaped: /^>*From / gets one more '>'>
\n
```

So `zstdcat segments/*/*.zst > all.mbox` and `zstdgrep` work with no
geniza code at all. Line endings inside the message are left as
downloaded (CRLF or LF); only the `From ` line and separator use `\n`.

Each body frame is compressed on its own (no shared dictionary), so appending
never changes earlier bytes, and any record can be read by offset alone.
Body frames carry zstd's content checksum, so damage is caught on read.

The date in the `From ` line is the received date in UTC, in `asctime`
form (`From geniza Fri Oct 23 14:02:11 2026`). mbox has no length field,
so a message that does not end with a newline gains one when read as mbox;
geniza itself reads exactly `stripped_size` bytes and loses nothing.

### Record header

```json
{
  "v": 1,
  "id": "sha256:…",              // hash of the ORIGINAL message
  "size": 48213,                 // original size in bytes
  "stripped_size": 1902,         // size of stripped message before escaping
  "frame_size": 911,             // compressed size of body_frame
  "received": "2026-10-23T14:02:11Z",
  "stored": "2026-10-24T09:00:03Z",
  "parts": [                     // extracted parts, in byte order
    {
      "path": "2",               // MIME part path, informational
      "kind": "attachment",      // "attachment" | "decoration"
      "mode": "stub",            // "stub" | "copy" (see Attachments)
      "offset": 1544,            // stub: byte range of the stub;
      "length": 112,             // copy: byte range of the encoded body
      "blob": "sha256:…",        // hash of DECODED content
      "file": "attachments/2026/10/3fa9c1e07b22d4a1_quarterly-report.pdf",
      "enc": "base64",           // "base64" | "identity"
      "line": 76,                // base64 only: line length
      // "layout": [[72, 217], [60, 1], [12, 1], [72, 33], [28, 1]],
      //                         // base64 only, if lines are irregular
      // "pad_bits": 6,          // base64 only, if not zero
      // "crlf_to_lf": true,     // identity only, if the file has LF
      //                         // where the encoded form has CRLF
      "eol": "crlf",             // line endings of the encoded form
      //                         // (of its last line, if mixed)
      "final_eol": true
    }
  ]
}
```

Offsets are in the stripped message. Entries are in byte order and do not
overlap. The recipe fields (`enc` to `final_eol`) appear only on stubs: a
copy's encoded body is still in the message and needs no re-encoding, so
its entry ends at `file`. Decorations are never copies. Optional fields are
written only when they differ from their default (no `layout`, `pad_bits`
0, `crlf_to_lf` false), and a reader rejects an entry that is not exactly
what a writer would write (unknown keys, an optional field set to its
default, a `file` outside `attachments/` or not named for its blob).

`frame_size` lets a scanner skip bodies without decompressing them, so the
index can be rebuilt from headers alone (bodies are needed only for FTS).

### Segment size

Segments are sealed at the end of their month or when they reach 256 MiB,
whichever comes first, once the store is initialized. The month is the UTC
month of the `stored` time, or of the `received` time while the store is
being initialized (see [the layout](#on-disk-layout)). A
record that would take the open segment past 256 MiB starts the next
rollover segment instead (`2026-10.1.zst`, `2026-10.2.zst`, …), unless the
segment is empty, so a single larger message still fits. The cap is not driven by borg: when the open segment
grows, borg re-reads it (sub-second for 256 MiB on local disk) but only
stores the new chunks at its end. Removing a record during a future
`compact` shifts the bytes after it, and borg's content-defined chunking
resynchronises past the gap, so even rewritten segments mostly deduplicate.
The cap mainly limits the damage of a corrupted file.

In normal operation the cap is rarely reached (at ~5 KB per compressed
stripped message, 50 messages/day is ~7.5 MB/month). The **initial import**
writes each message into its received month, so the cap matters there
only for months with a lot of mail. The initial import downloads messages
**sorted by received date across all mailboxes**, so each month's segments
are written in order and mostly one after the other. This is free: dates
(INTERNALDATE, `receivedAt`) are fetched before bodies anyway.

## Attachments

### Classification

Every leaf MIME part falls into exactly one class, checked in this order:

1. **Body** — the text parts that form the message text: `text/plain` and
   `text/html` parts without a filename or `Content-Disposition:
   attachment`, reached from the top of the message through
   `multipart/mixed` and `multipart/alternative` (all members),
   `multipart/signed` (the signed content), `multipart/report` (its
   human-readable first part) and `multipart/related` (its root part, so
   the HTML of `alternative { plain, related { html, images } }` is body).
   Unknown multipart subtypes count as `multipart/mixed` (RFC 2046).
   Never extracted.
2. **Crypto** — `application/pgp-signature`, `application/pkcs7-signature`,
   `application/x-pkcs7-signature`, `application/pgp-encrypted`,
   `application/pgp-keys`, `application/pkcs7-mime`,
   `application/x-pkcs7-mime`, and every part of a `multipart/encrypted`
   (the PGP/MIME ciphertext part is usually `encrypted.asc`, but it is not
   an attachment). Never extracted.
3. **Decoration** — an `image/*` part that either has a `Content-ID`
   inside `multipart/related` (images referenced from HTML via `cid:`) or
   is inline without a filename. Logos, signature images, pasted
   screenshots. This rule comes before the next one because Outlook gives
   decorations filenames (`image001.png`). Non-image parts with a
   `Content-ID` (a PDF shown inline, `application/octet-stream`, Outlook's
   `.wmz` drawings) go on to the next rules: some of them are
   attachments, and they are rare enough that extracting them all costs
   little.
4. **Attachment** — any other part with a filename (`Content-Disposition`
   `filename` or `Content-Type` `name`) or with `Content-Disposition:
   attachment`. The filename, not the disposition, is the main signal:
   Apple Mail marks real attachments `inline`.
5. **Other** — everything else (`text/calendar` without a filename, delivery
   status reports, …). Never extracted.

Attached messages (`message/rfc822`) are not extracted as `.eml` files.
Classification recurses into them, with rule 1 applied relative to the
attached message, so a forwarded PDF is extracted (and deduplicated against
the original).

Policy:

```toml
[attachments]
min_size = 1                     # attachments: extract even a 300-byte .patch
decoration_min_size = "64KiB"    # decorations: pasted images, not small logos
```

Attachments are what the sender meant to send, so they are extracted
regardless of size: small `.py`, `.patch`, `.md` files are valuable on disk
as-is. Decorations are extracted only when large.

The default was chosen by running `geniza debug parts` on a large
mailbox and comparing the file count and the bytes left inline at
several thresholds (16 KiB to 1 MiB). Lowering the threshold saves much
more inline than it adds in files, because a pasted image is re-sent with
every reply in a thread and is stored once as a file. The saving per
extra file falls as the threshold drops; 64 KiB is the knee: below it the
extra files are mostly signature logos, each saving little, and
decorations would become a large share of `attachments/`. zstd recovers
part of the base64 overhead of inline images, so the real differences are
somewhat smaller.

### Extraction modes

An extracted part is decoded and hashed, and an encoding recipe is
inferred. Then:

- **stub** (preferred): re-encode the decoded bytes with the recipe. If the
  result is byte-identical to the original part body, replace the body
  (headers untouched) with a stub such as
  `[geniza: stored as attachments/2026/10/3fa9…_quarterly-report.pdf]`,
  followed by the part's EOL if the original body ended with one. The file is now needed to reconstruct the message.
- **copy** (fallback, attachments only): if re-encoding does not reproduce
  the original exactly, the file is still written, but the message keeps
  the original encoded part. This costs duplicate bytes but guarantees that
  every true attachment exists as a real file, while the message stays
  self-contained. Decorations that cannot be stubbed simply stay inline.

A part's body ends before the line ending that precedes the next boundary
delimiter: per RFC 2046 that line ending belongs to the delimiter. So
`final_eol` is true only when the encoded body has a line ending of its own
before it (a blank line before the boundary, or the end of a single-part
message).

Recipes:

- `base64`: line length, EOL style, final EOL. The canonical base64 text
  is cut into lines of `line` characters, the last one possibly shorter.
  When the lines are not like that, the record also has a `layout`: every
  line's length as `[length, count]` runs, blank lines being runs of
  length 0; `line` then holds the most common length, for information
  only. The layout may have at most 8 runs plus one per KiB of base64
  text (about 1% of the body); anything more irregular (or any whitespace
  or padding inside the text) falls back to copy. Layouts that clients
  produce: one line split in two (Outlook for Mac), content encoded in
  chunks that each end in a short line, a blank line between chunks
  (Roundcube; Coremail with 8 KiB chunks of 2047-character lines), and
  blank lines before or after the text (several webmail clients). A
  blank line after every line is too irregular and stays copy.
  `pad_bits` holds the bits that padding discards from the last character
  before the `=`: canonical base64 has them zero, but some encoders do not
  (Evolution 2.x, Entourage), and the decoded content cannot tell.
  An empty base64 body has nothing to extract and stays inline.
- `identity` (`7bit`, `8bit`, `binary`): the body is the content. For
  `text/*` parts with consistent CRLF line endings, the file is written
  with LF (`crlf_to_lf: true` records the conversion), so a `.py` or
  `.patch` file is usable directly. `eol` alone cannot record it, since
  unconverted bodies (non-text parts, mixed line endings) can have CRLF
  too; reconstruction never guesses from the file's content. A `text/*`
  part with mixed line endings is
  stubbed without conversion (`eol` is then that of its last line): the
  file is the body as is, which is what copy mode would write too, so
  copy would only keep a second copy of the same bytes in the message.
  Writing such a file with LF would need a record of which lines had
  CRLF, a format change not worth making for parts this rare.
- `quoted-printable`: soft line breaks cannot be reproduced reliably, so QP
  parts are always copy mode. This covers many small text attachments; for
  `text/*` parts whose decoded content uses CRLF consistently, the file is
  written with LF, as for `identity`.
- Any other `Content-Transfer-Encoding` (`x-uuencode`, …) is not decoded,
  and the part stays inline whatever its class.

After stripping, the full message is reconstructed from the stripped bytes
plus blobs and hashed; the record is only committed if the hash equals `id`.
Reconstruction works from the record header as it will be written
(serialised and parsed back), not from in-memory recipes, and from the
attachment files as they are on disk, so a header that lacks something
reconstruction needs fails here. Each copy's range is checked to hold the
encoded body too. Lossless storage is thus checked on every write, not
assumed. If the check fails (a recipe bug), the message is stored with
every attachment as a copy and decorations inline, which needs no
reconstruction, and a warning is logged. An attachment file that is
missing or does not hold its blob is store damage, not a quirk of the
message: ingest stops with an error.

Extraction happens inside `multipart/signed` content too: since
reconstruction is byte-exact, signatures still verify.

### Content addressing

Attachment files are content-addressed: the decoded-content hash is a
blob's identity, and a blob is written only the first time it is seen.
Every later occurrence references the existing file, so a newsletter banner
that passes `decoration_min_size` is stored once no matter how many issues
contain it. The lookup goes through the index; after a `reindex` it is
rebuilt from the hash prefix in each file name.

This only catches byte-identical content. A logo re-encoded by the sender on
each send has different bytes and is stored each time; perceptual matching
is not planned.

### File naming

`attachments/YYYY/MM/<first 16 hex of blob hash>_<name>`

- `YYYY/MM` is the month the blob was first written, or, while the store
  is being initialized, the received month of the first message it was
  written for (see [the layout](#on-disk-layout)).
- `<name>` is the decoded filename (RFC 2231/2047), NFC-normalised, cut to
  what follows its last `\` (Windows clients send full paths such as
  `C:\Users\me\report.doc`), with `/`,
  NUL, control characters, bidirectional controls (U+202E can make
  `…fdp.exe` display as `…exe.pdf`), leading dots and surrounding
  whitespace removed, truncated to 120 bytes of UTF-8 (preserving an
  extension of up to 16 bytes). Fallback: `part-<path>.<ext from MIME
  type>`, with `.bin` when the type has no known extension.
- The first name seen wins; other names are recorded in the index.
- Files are written via temp file + `fsync` + `rename`, then made read-only.
  The temp file is `.<hash prefix>.<random>.tmp` in the month directory;
  ones left by a crash are removed when the writer first uses that
  directory.
- Before writing, the writer also looks in the target month directory for
  a file with the same hash prefix (one orphaned by a crash before its
  message was committed, which the index does not know yet) and reuses it
  after checking its content hash. A file with that prefix but other
  content (a 64-bit prefix collision) is an error, not a match.
- The hash prefix lets `reindex` map files to blobs without re-hashing;
  `verify` re-hashes in full.
- Attachment files are there to be browsed, which invites editing them.
  A message is rebuilt from its files, so a file that is changed, renamed,
  moved or deleted breaks every message that uses it, and geniza keeps no
  other copy. `attachments/README.md` says so to whoever browses the
  directory: it is written (temp file, `fsync`, link, read-only) under
  the store lock by every writer that opens the store and finds it
  missing, so stores created before it get one too, and is never
  replaced. Nothing reads it, and only `YYYY/MM` directories hold
  attachment files, so it is not mistaken for one.
- The index records each blob's `kind`, so tools can hide decorations.

## Incoming: recent INBOX mail

Mail that has just arrived in INBOX is likely to be deleted (notifications,
spam that slipped through) or moved soon. Putting it straight into a segment
would permanently archive things the user threw away within minutes, and
would extract and store their attachments forever.

Instead, such messages are held in `incoming/<account>/` as plain
`<sha256>.eml` files — raw, uncompressed, attachments inline — until their
fate is clear. A file is written to a temp file (`.<sha256>.<random>.tmp`,
removed by the next writer if a crash leaves it), fsynced, made read-only
and renamed into place; its modification time is set to the account's
received date for the message (JMAP `receivedAt`, IMAP `INTERNALDATE`),
from which `max_age` is measured. Each account has its own `incoming/` directory, evaluated
on its own, while segments and attachments stay shared by the store, so a
message that several accounts archive is still stored once.

Configuration:

```toml
[incoming]
mailboxes = ["INBOX"]     # by role for JMAP ("inbox"), by name for IMAP
max_age = "7d"            # measured from server receivedAt / INTERNALDATE
on_delete = "drop"        # "drop" | "keep"
grace = "30d"             # how long a dropped message is still held
max_drop_fraction = 0.5   # mass-drop guard, see below
max_drop_count = 200
```

### Placement at ingest

A newly downloaded message goes to the account's `incoming/<account>/` iff
it is currently in one of the `incoming.mailboxes` **and** its received date
is younger than `max_age`. Everything else goes directly to a segment.
Hence, on a first sync of an old INBOX, only the last week lands in
`incoming/`. An entry of `incoming.mailboxes` (or of `sync.exclude`)
names a mailbox by its role in any case (`"INBOX"` and `"inbox"` both
match a JMAP inbox, and `"junk"` a Junk mailbox), or by its exact name.

If the message's hash already exists in a segment, or in this account's
`incoming/`, nothing is stored; only state events are written. A message
held only in *another* account's `incoming/` gets its own copy: sharing
the file would tie one account's evaluation to the other's. The duplicate
is short-lived, since whichever account promotes the message first writes
the segment record and the others then promote it without writing (see
below).

### Evaluation

Each account's `incoming/` is evaluated after every **complete** sync run
of that account. A failed or partial run skips this step for that account
only; other accounts are evaluated as usual. Everything below concerns the
account being evaluated: its mailboxes, its journal, its runs. A *filed
mailbox* is any of its synced mailboxes that is not in
`incoming.mailboxes` and does not have the Trash or Junk role
(`\Trash`/`\Junk` special-use, JMAP roles `trash`/`junk`).

- **Already archived:** if the message is already in a segment (written by
  another account, or by a promotion that a crash interrupted), it is
  promoted without writing anything: journal `promote` with the location
  of the existing record → unlink the `.eml`. This applies before the rules
  below and to dropped messages too: once the bytes are in a segment, the
  `.eml` is only a duplicate. It is unlinked as one only after the record
  has been read in full and its message rebuilt and hashed; a record that
  fails this (damage that a crash cannot cause) leaves the `.eml` in
  place, with no `promote`, and is reported: it may be the only good copy.
- **Promote** if it is in a filed mailbox (the user filed it), or it is older
  than `max_age` and still in any synced mailbox (including Trash/Junk).
  Promotion = extract attachments → append segment record → `fsync` →
  journal `promote` → unlink the `.eml`.
- **Drop** if it has been in none of the account's synced mailboxes at the
  end of two consecutive complete runs of the account. Journal `drop`. The
  `.eml` stays in `incoming/<account>/` for `grace` (counted from the
  `drop` event), hidden from search by default, and is then unlinked
  (journal `purge`).
- Otherwise, leave it.

Each evaluation records the messages it found in none of the synced
mailboxes (`absent` in `sync.json`, rewritten with the cursors after the
evaluation), and the next one drops those it finds absent again. Losing
`sync.json` only delays drops by one run. The journal batch of an
evaluation holds its `undrop`, `promote`, `drop` and `purge` events, in
that order; the promoted and purged files are unlinked after it. A crash
before the unlink leaves files whose fate is already journaled: the next
evaluation unlinks them without writing events (a promoted one is in a
segment, and is checked as above first; a purged one is unlinked unless
it is back in a synced mailbox, see below). A held file that does not
hash to its name is reported and left alone.

The two-run requirement covers the IMAP race where a message is moved from
INBOX to a folder that was already synced earlier in the same run: it looks
absent everywhere for one run, then reappears in its new folder on the next
(see [Message matching](#message-matching), so not re-downloaded).

Accounts do not consult each other. A message that both hold in
`incoming/` may be dropped by one and promoted by the other; the archive
keeps it. A message moved from one account to another by a client is
dropped by the first and downloaded as a new message by the second
(message matching is per account), so it is archived once.

A dropped message that reappears in a synced mailbox during its grace period
(restored on the server) is un-dropped (journal `undrop`) and evaluated
normally again, in the same evaluation (so a message restored into a filed
mailbox is un-dropped and promoted). After a purge, its body is gone: a
sync that sees it again downloads it again, as for any message it does not
hold, and the evaluation un-drops it.

With `on_delete = "keep"`, nothing is dropped: messages are promoted at
`max_age` whether or not they still exist on the server, and the journal
records that they were deleted. This gives a literal record of everything
received, at the cost of archiving all mail, spam included.

### Why the grace period and the guard

The risk with dropping is not the user deleting mail, but mail being deleted
*for* them: a bad filter rule, a misbehaving client, a compromised account,
a server bug. Older mail is safe in segments, but without a grace period the
last week would vanish from the archive within two runs, and it is precisely
the mail that exists nowhere else. The grace period turns the archive into
an undo buffer for it.

The **mass-drop guard** covers the same failures acting all at once, plus
servers that wrongly return an empty listing. If a run would drop more than
`max_drop_fraction` of an account's `incoming/` or more than
`max_drop_count` of its messages, it drops nothing for that account and
reports why. The fraction is of the messages held and not dropped
(including those the run would drop), and applies only to runs that would
drop more than 10 messages, so an account that holds only a few can still
drop them. Promotions, un-drops and purges go ahead.
`geniza sync --allow-mass-drop` overrides.

### Trash and Junk

All mailboxes are synced by default, Trash and Junk included. Moving a
message to Trash or Junk is therefore not "filing" it: it stays in
`incoming/` and is promoted once it reaches `max_age`, unless the Trash is
emptied (or the server purges it) first, in which case it is dropped.

Spam delivered by the server directly to Junk never passes through INBOX and
goes straight to a segment. Adding `"junk"` to `incoming.mailboxes` delays
it like INBOX mail; excluding Junk from sync (see Sync) skips it entirely.

### Properties

- Each account's `incoming/` is bounded by roughly `max_age + grace` of its
  INBOX mail: hundreds to a few thousand files. That is the only place with
  per-message files and the only place where files are deleted.
- It is backed up like the rest of `store/`. Its churn is small and bounded.
- Messages that have reached a segment are never removed by sync (archive
  semantics). Deleting them later is the job of an explicit, future
  `compact` command.
- Crash recovery: an `incoming/` file whose id already appears in a segment
  is promoted without writing at the account's next evaluation (see
  above). Until then it is a harmless duplicate; readers use the segment
  record.

## State: the journal

Per account, append-only JSONL, one file per month, `fsync`ed after each
sync batch. Each line is one event:

```json
{"seq": 1040, "ts": "2026-10-24T09:00:03Z", "op": "mbox", "mbox": "INBOX", "name": "INBOX", "role": "inbox", "sort": 1, "subscribed": true}
{"seq": 1041, "ts": "…", "op": "mbox",    "mbox": "P2f", "name": "2020", "parent": "P1a", "props": {"x-color": "#3a7"}}
{"seq": 1042, "ts": "…", "op": "add",     "msg": "sha256:…", "mbox": "INBOX", "rid": "1234", "eid": "M6d99ac3275bb4e", "received": "2026-10-24T08:59:40Z", "thread": "T5a0c2"}
{"seq": 1043, "ts": "…", "op": "flags",   "msg": "sha256:…", "mbox": "INBOX", "set": ["\\Seen", "$label1"]}
{"seq": 1044, "ts": "…", "op": "props",   "msg": "sha256:…", "rid": "M6d99ac3275bb4e", "props": {"snoozed": {"until": "2026-11-01T08:00:00Z"}}}
{"seq": 1045, "ts": "…", "op": "remove",  "msg": "sha256:…", "mbox": "INBOX", "rid": "1234"}
{"seq": 1046, "ts": "…", "op": "reset",   "mbox": "INBOX", "uidvalidity": 99}
{"seq": 1047, "ts": "…", "op": "gone",    "mbox": "P2f"}
{"seq": 1048, "ts": "…", "op": "promote", "msg": "sha256:…", "segment": "segments/2026/2026-10.zst", "offset": 81920}
{"seq": 1049, "ts": "…", "op": "drop",    "msg": "sha256:…"}
{"seq": 1050, "ts": "…", "op": "undrop",  "msg": "sha256:…"}
{"seq": 1051, "ts": "…", "op": "purge",   "msg": "sha256:…"}
{"seq": 1052, "ts": "…", "op": "setting", "type": "SieveScript", "id": "S1", "value": {"id": "S1", "name": "main", "blobId": "…", "isActive": true}, "content": "require \"fileinto\";\n…"}
{"seq": 1053, "ts": "…", "op": "setting", "type": "Identity", "id": "I2"}
```

The journal is meant to hold everything the server knows about the
account's mail that the messages themselves do not: with the segments it
is enough to rebuild the account elsewhere (folder tree, flags, received
dates, settings), except for what a server always assigns itself (ids,
threads).

- `mbox` is an account-local mailbox key: the name for IMAP, the mailbox id
  for JMAP (with `mbox` events mapping ids to names and roles).
- `rid` is the remote id: IMAP UID (scoped by the mailbox's current
  UIDVALIDITY) or JMAP email id.
- `eid` is the server's stable, account-wide message id when it has one
  (JMAP `emailId`, IMAP `EMAILID`, Gmail `X-GM-MSGID`); see
  [Message matching](#message-matching). Absent otherwise.
- `mbox` events describe a mailbox in full: `name` (for JMAP, the name
  within its parent; for IMAP, the full name), `role`, `parent` (the key
  of the parent mailbox: JMAP `parentId`, or for IMAP the name up to the
  last hierarchy delimiter; absent at the top level), `sort` (JMAP
  `sortOrder`), `subscribed` (JMAP `isSubscribed`, IMAP `LSUB`), and
  `props`. A field that is absent is unknown or unset, not unchanged.
- `add` also carries what the server says about the message at that
  place: `received` (JMAP `receivedAt`, IMAP `INTERNALDATE`, per account
  and, for IMAP, per mailbox; the record header's `received` is only the
  first account's) and `thread` (JMAP `threadId`, IMAP `THREADID`, Gmail
  `X-GM-THRID`). Server thread ids are hints: threads are computed locally
  (see [Threads](#threads)), and a server assigns its own on import.
- `props` holds the server's other properties of a mailbox (in `mbox`
  events) or of a remote message (`props` events, keyed by `rid`, and by
  `mbox` where remote ids are scoped by mailbox), verbatim as JSON: any
  property geniza does not record in a named field or derive from the
  message (headers, body structure, previews), such as extensions it does
  not know. Properties that change without the object changing (JMAP
  mailbox counters such as `totalEmails`) are left out, or every sync
  would journal them. A `props` event carries the full set, like `flags`;
  an empty set clears it, and it is written only when the set changed.
- `gone` records that a mailbox no longer exists on the server (JMAP
  `Mailbox/changes` lists it as destroyed; for IMAP, `LIST` no longer
  shows it). A sync writes it after the `remove` events of the messages
  that were in it, in the same batch. The journal keeps the mailbox's
  history; the state no longer has it. A later `mbox` event with the same
  key starts a new mailbox (JMAP ids are not reused; an IMAP name can be).
  A mailbox whose parent is gone keeps its `parent` until an `mbox` event
  says otherwise.
- `setting` events hold the account's settings, one object each:
  `type` is its JMAP type name (`Identity`, `SieveScript`,
  `VacationResponse`), `value` the object verbatim, and for a Sieve script
  `content` its text. Without `value`, the object is gone. A `setting`
  event is written when an object is new or differs from the journaled
  one (see [JMAP](#jmap)).
- `flags` always carries the **full** flag/keyword set, never a diff, so
  replay is idempotent. Flags are as the server names them: IMAP flags
  (`\\Seen`), JMAP keywords verbatim (`$seen`).
- Every event assigns a value without looking at what was there before:
  `mbox` sets a mailbox; `add`/`remove` set or clear the message at
  (`mbox`, `rid`); `flags` sets the flags of (`msg`, `mbox`); `props` the
  properties of (`mbox`, `rid`); `setting` sets or clears a setting
  object; `reset` voids every `rid`, flag set and `props` of its mailbox;
  `gone` does the same and removes the mailbox; `promote`/`drop`/`purge` set a message's fate in the
  account's `incoming/` and `undrop` clears it. Replaying events that were
  already applied (twice, or re-derived after a crash) changes nothing.
- Fates are per account, like `incoming/`: a message can be dropped from
  one account's `incoming/` and still held in another's.
- Flags belong to a message in a mailbox, so identical copies in one
  mailbox share one set. They are not cleared when the message leaves the
  mailbox (that would make the result depend on event order); readers
  ignore flags of a message that is not there, and a sync writes a `flags`
  event with every `add`. The same holds for `props` of a remote id that
  is gone. An empty `flags` set is the same as none, as for `props`: a
  crash that keeps an `add` but loses the `flags` after it leaves the
  same state when the message has no flags, and a different one (which
  the next sync corrects) when it has.
- An `eid` keeps pointing to its message after the message is removed.
- `seq` starts at 1 and increases by one per event across all files of
  the account. Events are written in batches; a batch shares one `ts` and
  goes to the file of that UTC month. Lines are compact UTF-8 JSON with
  keys in the order shown. An unknown `op` or field is an error, not
  skipped (the format version is in `store.toml`).
- Current state = replay of all journal files, cached in the index (with
  the last `seq` applied and the size of each file read). When the files
  of an account change, the index replays it again in full: replaying
  millions of lines takes seconds, and it is only needed after a sync.
- Only the end of the last journal file can be torn (lines that do not
  parse up to the end of the file, an unterminated line, zeros). The
  writer truncates it, with a warning, before its first batch, even if it
  then writes to a new month's file; readers skip it with a warning.
  Damage anywhere else is reported and the file is left alone.
- The journal doubles as history: when a message was filed, read, deleted.

`sync.json` holds only cursors (and, for [the evaluation](#evaluation),
the held messages absent at the last one; and the `exclude` list the
cursors were taken with, see [Sync](#sync)) and is rewritten atomically
(temp + fsync + rename) after each complete run, never after a failed or
partial one:

```json
{
  "identity": "objectid",       // "jmap" | "objectid" | "gmail" | "headers"
  "imap": {"INBOX": {"uidvalidity": 99, "uidnext": 1235, "highestmodseq": 77812}},
  "jmap": {"email_state": "…", "mailbox_state": "…"},
  "exclude": ["junk"],          // sync.exclude when the cursors were taken
  "absent": ["sha256:…"]        // held messages in no synced mailbox at the last evaluation
}
```

If it is lost (or damaged: it is then ignored with a warning), the next
sync is a full resync; bodies are not re-downloaded
because of [message matching](#message-matching).

## Write ordering and crash safety

One writer per store, enforced with `flock(store/.lock)`. The lock file
stays empty and is never rewritten; the kernel releases the lock when its
holder exits, so a crash leaves no stale lock. A second writer fails at
once with "store is in use" rather than waiting. Taking the lock creates
the store directory if it is missing, so a new store's `store.toml` is
written under the lock, by exactly one process. Readers (`search`, `show`, `export`, `verify`, and `reindex`) do not lock;
`reindex`, `show` and `search` write the cache only.

1. Attachment files: temp + `fsync` + `rename`.
2. Segment record (or `incoming/` file): append/write + `fsync`.
3. Journal events: append + `fsync`.
4. `sync.json`: temp + `fsync` + `rename`.

A crash at any point leaves at worst orphaned attachments (picked up by
`verify`/`compact`), temp files, a torn record at the end of the last
segment, or a torn tail of the last journal file (see [the
journal](#state-the-journal)). Temp files of `store.toml` and
`initialized` are removed by the next writer when it opens the store,
those of attachment files when a writer first uses their month
directory.
When the writer opens a segment, it removes a torn record at its end;
before its first record it does the same for the store's last segment,
even if it then writes to a new month's (a crash on the last day of a
month leaves the tear in that month's segment). While the store is being
initialized, records go to any month, so it does this for every segment. The records' headers are
walked (without decompressing bodies) and the last record is checked in
full (complete, decompresses, checksum and
`stripped_size` match). A record that runs past the end of the file, a
last record that fails the check, or a zero-filled tail is truncated, with
a warning. Since one record is in flight at a time and each is fsynced,
damage anywhere else cannot come from a crash: it is reported and the file
is left alone.

## Sync

Every mailbox of every account is synced unless excluded. The first sync
that completes for every account of a store ends the store's
initialization (see [the layout](#on-disk-layout)): once every account
of the store has a `sync.json` with cursors, written by a complete run.

```toml
[accounts.work.sync]
exclude = []              # mailbox names (IMAP) or roles, e.g. ["junk"]
connections = 4           # downloads at once, 1 to 16 (JMAP)
```

An excluded mailbox is still journaled (`mbox`, so the folder tree is
complete), but nothing is added to it and no message is downloaded for
it; a message that leaves it is still journaled as removed (that is a
fact about the server, not a sync of the mailbox). Changes since a cursor
do not cover a mailbox that stopped being excluded, so `sync.json`
records the `exclude` list its cursors were taken with, and a different
one makes the next run list everything (downloading only what the
journal does not map).

A run is **complete** when every changed message was journaled. Messages
are stored and their events journaled in batches as the run goes, so an
interrupted first sync keeps what it did. A download that fails, or whose
length is not the size the server gave, is reported and that message
left out; the run goes on but is then partial: the account's `incoming/`
is not evaluated and its `sync.json` is not rewritten, so the next run
starts from the same cursors and tries again. An error that stops the
run (the server unreachable, a bad reply, a secret that does not
resolve) does the same for that account only. Settings are the
exception: no cursor depends on them (they are listed in full every
run), so one that cannot be synced is reported, and makes `geniza sync`
exit non-zero, but leaves the run complete.

### IMAP (per mailbox)

Not in the first release.

1. `EXAMINE` (read-only, so not even `\Recent` is cleared; with `QRESYNC`
   when supported). If UIDVALIDITY changed, journal `reset` and treat every
   message as new (deduplication avoids downloads).
2. **New messages:** `UID FETCH <uidnext>:* (UID RFC822.SIZE INTERNALDATE FLAGS
   BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])`, plus `EMAILID` and `THREADID`
   or `X-GM-MSGID` and `X-GM-THRID` when available (`add` carries
   `INTERNALDATE` as `received` and the thread id as `thread`). Match against stored messages as described in
   [Message matching](#message-matching); download with `BODY.PEEK[]` and
   ingest only what does not match.
3. **Flag changes:** `UID FETCH 1:* (FLAGS) (CHANGEDSINCE <modseq>)` with
   CONDSTORE, otherwise fetch all flags and diff against the index.
4. **Expunges:** `VANISHED` with QRESYNC, otherwise `UID SEARCH ALL` and diff.

Gmail (later): sync only `[Gmail]/All Mail`, map `X-GM-LABELS` to mailbox
membership and use `X-GM-MSGID` as the remote id.

### JMAP

Authentication is a Bearer API token (Fastmail's API tokens). A
read-only token with the Email scope is enough for mail; settings need
the scopes of their capabilities, and are skipped (reported at `-v`) when
the session does not offer them. Limits such as `maxObjectsInGet` come
from the session object, never hard-coded.

1. Fetch the session; `Mailbox/changes` (or `Mailbox/get` initially) →
   `mbox` events (`name`, `parentId`, `role`, `sortOrder`, `isSubscribed`;
   other properties into `props`, without the counters); destroyed
   mailboxes → `gone`, after the `remove` events of step 4.
2. `Email/changes` since `email_state` (fall back to a full `Email/query` on
   `cannotCalculateChanges`).
3. `Email/get` on created and updated ids with
   `[blobId, threadId, mailboxIds, keywords, receivedAt, size]`
   (`size` is checked against the download), plus the properties of
   extensions the session offers that are not derived from the message,
   batched by `maxObjectsInGet`. A `mailboxIds` entry that the journal
   does not know (a mailbox created after step 1) is fetched with
   `Mailbox/get` and journaled before the message's events.
4. Download raw blobs for unseen messages (no `eid` in the journal, or
   one whose message the store no longer holds for the account) and
   ingest; emit
   `add`/`remove`/`flags` events from the `mailboxIds`/`keywords` diff
   (`add` with `receivedAt` and `threadId`), and `props` events when other
   properties changed. Destroyed ids → `remove` from every mailbox.
5. Settings, each when the session has its capability: `Identity/get`
   (`urn:ietf:params:jmap:submission`), `SieveScript/get` and the scripts'
   blobs (`urn:ietf:params:jmap:sieve`), `VacationResponse/get`
   (`urn:ietf:params:jmap:vacationresponse`). Each object that is new or
   differs from the replayed journal → `setting`; each journaled object
   the server no longer has → `setting` without `value`. A script's text
   (`content`, which must be UTF-8, as RFC 5228 requires) is downloaded
   only when its object differs from the journaled one: blobs never
   change, so the same `blobId` is the same text. A type whose capability
   the session lacks is skipped (reported at `-v`), and its journaled
   objects are left as they are, since the server did not say they are
   gone. A type whose `get` fails, or a script that cannot be downloaded
   or is not UTF-8, is a problem of the settings only (see
   [Sync](#sync)); a script left out is tried again next run. A
   read-only Fastmail mail token offers none of the three capabilities,
   so with one no settings are archived; whether a token with more
   scopes offers them has not been checked.

The account synced is the session's primary mail account. The token is
sent only to https URLs (http only to loopback, as for `url`), including
the session's `apiUrl` and `downloadUrl`, and redirects are refused
rather than followed (the error names the target, to put in `url`), so it
never goes anywhere the configuration or the session did not name. The
client sends only methods ending in `/get`, `/changes`, `/query` or
`/queryChanges`; anything else is refused before a request is made.

Connections are kept open and reused (HTTP/1.1 keep-alive), and the
bodies of a batch are downloaded over `connections` connections at once,
then stored and journaled in the order of the batch, so a run writes
what a run with one connection would, in the same order (see
[Write ordering](#write-ordering-and-crash-safety)). Far from the
server, downloading one message after another is limited by latency,
not bandwidth: a new connection costs round trips for TCP and TLS and
starts slow, and each reply waits a round trip more. Against Fastmail,
reusing connections halved the time per message and four connections
gave most of what more could; the default is 4, and more than 16 is
refused (a server may take them for abuse). Downloads run ahead of the
message being stored by at most 64 MiB (by the sizes `Email/get` gave;
always at least one message), which bounds the memory they hold.

A request answered with HTTP 429, 502, 503 or 504 (rate limiting, or a
server or proxy briefly unavailable) is sent again, up to 5 times: after
the `Retry-After` the server gives (seconds or a date), else after 1 s,
doubling with each pause that had no `Retry-After`. A `Retry-After` of
more than 5 minutes is an error (it stops the run, as any error does)
rather than a pause. Since every request only reads, sending one again
is harmless. Network errors are retried the same way, with the same
count and backoff: a connection refused, reset or timed out, a host
that does not resolve, or a reply cut short (a download is then fetched
again from the start). A certificate that does not verify is not
retried. A kept connection that the server closed while it was idle is
replaced by a new one and the request sent on it at once, without a
pause or counting as a retry. Other HTTP errors are not retried, and
neither is a request whose retries are used up: the run stops (a failed
download only leaves the run partial, see [Sync](#sync)), and the next
run starts from the same cursors.

The full listing (first sync, `cannotCalculateChanges`) takes the
`Email` state first (`Email/get` with no ids), then pages through
`Email/query` sorted by `receivedAt`, each page anchored at the last id
of the one before. `receivedAt` never changes, so a message destroyed
meanwhile shifts nothing (with `position` paging it would make the next
page skip one), and one created meanwhile is in `Email/changes` from the
state taken first. If the anchor itself is destroyed (`anchorNotFound`),
the listing starts again.

JMAP state strings are atomic, so the IMAP move race does not arise; the
two-run drop rule is applied uniformly anyway.

### Message matching

When a sync sees a message under a remote id it has not seen before (a new
UID after a move, a UIDVALIDITY reset, a resync after losing `sync.json`),
it must decide whether the body is already stored. A wrong "yes" is
**silent data loss**: the new message is never downloaded and its mailbox
membership and flags are attached to another message. A wrong "no" only
costs a download. Matching is therefore exact wherever the server allows,
and verified where it does not.

In order of preference, decided per account from the server's capabilities:

1. **`jmap`** — JMAP `emailId`, which is immutable across moves.
2. **`objectid`** — IMAP OBJECTID (RFC 8474) `EMAILID`, stable across moves
   and copies (Dovecot, Cyrus, Fastmail, …).
3. **`gmail`** — `X-GM-MSGID`.
4. **`headers`** — no stable id. A stored message is a *candidate* if all of
   these hold:
   - the new message has a Message-ID, and it equals the stored one;
   - its `RFC822.SIZE` and `INTERNALDATE` equal those **the same account**
     previously reported for the stored message (never matched across
     accounts, whose servers count sizes differently);

   and a candidate is accepted only after fetching `BODY.PEEK[HEADER]` and
   comparing it byte for byte with the stored header block (which is never
   altered by attachment stripping). `Received:` lines carry per-hop queue
   ids and timestamps, so distinct messages with identical header blocks do
   not occur in practice. Messages without a Message-ID are never matched
   and are always downloaded. (Distinct messages share Message-IDs
   often enough, and some messages have none, that a Message-ID alone is
   no match key.)

With 1–3 the id is recorded as `eid` in the journal, and an `eid` seen
before maps straight to its stored message with no further fetch.

The chosen method is recorded as `identity` in `sync.json`.

The first release is JMAP only, so it implements only `jmap`; the other
three, and the warning below, come with IMAP.

#### Warning when there is no reliable id

When an account falls back to `headers`, `geniza sync` prints a warning
on that account's first sync, and again whenever the method gets worse
(e.g. a server migration loses OBJECTID):

```
warning: account "work": server provides no stable message id
  (no JMAP, OBJECTID or X-GM-MSGID). Messages moved between folders
  will be matched by Message-ID, size and date, then verified by fetching
  their full headers. Messages without a Message-ID will be downloaded
  again after every move. A full resync fetches the headers of every
  message.
```

Setting `accounts.<name>.no_stable_id_ok = true` silences it. The per-run
summary also counts messages that had to be downloaded again because they
could not be matched.

## Index (cache)

`cache/index.sqlite`, rebuilt by `geniza reindex` from segment headers,
segment bodies (for FTS), `incoming/`, `attachments/` and the journals.

- `messages(id, location, segment, offset, frame_size, size, received, date,
  from_addr, to_addr, cc_addr, subject, message_id, in_reply_to, thread_id,
  state, body_read)` —
  `location` ∈ {segment, incoming} (segment if any record holds it; the
  first record of an id);
  `state` ∈ {live, dropped}, dropped only if it is in no segment and every
  account holding it in `incoming/` has dropped (or purged) it. Header
  values are decoded (RFC 2047, unfolded, undecodable bytes replaced);
  `date` is the first `Date` that parses, in UTC (one without a zone is
  taken as UTC); `message_id` and `in_reply_to` are the first `<id>`,
  without brackets (a bracketless one-word `Message-ID` counts too). For a
  message only in `incoming/`, `received` is the modification time of the
  first file of it indexed (that of the first account, on a rebuild),
  which is the server's received date.
  `thread_id` is a thread number (see [Threads](#threads)). `body_read`
  says whether the body pass has read the message.
- `threads(message_id, thread)` — the thread of every id seen, a
  message's own or one it names (`<id>`, with the message's own id, for a
  message without a Message-ID).
- `incoming(account, msg, state)` — one row per `incoming/<account>/` file;
  `state` ∈ {held, promoted, dropped, purged}, from the account's journal.
- `membership(account, mbox, msg, rid, received, thread)` (`received` and
  `thread` as the server gave them: the server thread ids are hints only),
  `flags(account, mbox, msg, flag)` (current flags only: those of a
  message in a mailbox it is in).
- `mailboxes(account, mbox, name, role, parent, sort, subscribed)`;
  `accounts(account, seq, journal)`, the last journal event applied and
  the journal files read with their sizes (`name:size`, space-separated).
  `props` and
  settings are not indexed.
- `attachments(blob, file, kind, mime_type, size)` (the first record
  naming a blob gives its file and kind; `size` is the file's),
  `attachment_names(blob, msg, name)`. `mime_type` and the names come from
  the part headers in the message bodies, so the body pass fills them:
  `mime_type` is the content type of the part in the first message read
  that names the blob, and the names are each message's (decoded, without
  control characters).
- `message_blobs(blob, msg)` — every blob each record in a segment names,
  from its header (so the headers pass fills it), for `blob:` in search.
- `segments(segment, indexed)` — how far each segment has been read: the
  next record not indexed starts at `indexed`.
- `fts(subject, from_addr, to_addr, cc_addr, body, attachments)` — FTS5,
  one row per message read by the body pass, its `rowid` that of the
  message in `messages`. `body` is the [message text](#message-text) and
  that of each attached message, its first 1 MiB (characters) only;
  `attachments` the names of every part with a file name, attached
  messages' included, extracted or not. The table is contentless
  (`content=''`, with `contentless_delete`): it holds the index, not a copy
  of the text. Tokens are `unicode61` with diacritics removed, so `cafe`
  finds `café`. Optionally attachment text (`attachment_text(blob, text)`,
  extracted with external tools such as `pdftotext`, keyed by blob so it
  is done once).

`reindex` first makes a headers-only pass: record headers, each message's
header block (only the start of each body frame is decompressed, up to the
first blank line or 256 KiB), `incoming/` files, attachment file sizes and
journal replay. The index is rebuilt in one SQLite transaction, so a
reader sees the old index or the new one. Like other readers, `reindex`
does not take the store lock: a record cut short at the end of a segment
may be one being written and is skipped with a warning; other damage is
reported (non-zero exit status) and the records it hides are left out. A
damaged body does not hide the records after it.

The body pass then reads each message not read yet, in the order they
were indexed, for `fts` and the attachments' types and names. A record's
stripped message is enough: body parts are never extracted, and a stub
replaces a part's body but keeps its headers, so no attachment file is
read. A message only in `incoming/` is read from its file (that of the
first account holding it); one promoted since is read again from its
record. The pass commits every 200 messages rather than in one
transaction, so that it does not keep a writer (ingest bringing its
catalog up to date) waiting long, and one that is interrupted goes on
where it stopped; while it runs, a reader can see an index whose search
is not complete. A message whose body cannot be read is reported once and
counts as read: its headers are indexed but it is not searchable.

Commands that use the index first bring it up to date, also in one
transaction. Segments are append-only, so the records after `indexed` are
read (the same pass as `reindex`, a torn record at the end skipped); a
message in `incoming/` that is now in a segment takes the record's values.
The index is rebuilt instead if it has never read a segment, or if a
segment it read is gone or shorter than `indexed` (a store changed by
something other than geniza). Damage in a header is met, and reported, at
every update until a `reindex`; a damaged body only at the update that
reads its record, which is left out. Only commands that search run the
body pass after the update (`show` and ingest do not need it). The first
record of an id or blob is
the first one indexed, which while a store is being initialized can be in
a later segment than another copy: both are valid. Ingest takes the
message ids and blobs the store holds from the updated index.

Journals and `incoming/` are small next to the segments, so an update
reads an account again in full rather than keeping replay state: when its
journal files are not those `accounts.journal` lists (an append changes a
size), its journal is replayed and its mailboxes, membership and flags
replaced; when that or the set of files in its `incoming/` changed, its
`incoming` rows are made again (fates come from its journal) and the
files not indexed yet are read. Damage in a journal is reported when it
is replayed, and what replays before it is used. The sizes are taken before the replay, so
an append during it is read again at the next update. A message that was
only in `incoming/` and is in no account's any more (purged) is removed
from the index, its search terms included, and the other messages of its
thread are threaded again from their headers (see [Threads](#threads)), so
that the index is what a rebuild would make, but for thread numbers and
the `received` of a message held by several accounts.

The schema has a version (`PRAGMA user_version`); an index of another
version is emptied and rebuilt, never migrated.

SQLite with FTS5 is required; it is checked whenever the index is opened,
and a configuration error if missing.

### Message text

The text of a message, for `show` and for search, is that of its body
parts (see [Classification](#classification)), best effort and never an
error:

- Transfer encodings are undone leniently (base64 with stray characters
  dropped and padding mended); an unknown one is read as it is.
- The charset comes from `Content-Type`, or for HTML without one, from a
  `<meta>` tag in its first 4 KiB. Labels are decoded as the superset
  clients mean (as browsers do: ISO-8859-1 as Windows-1252, GB2312 as
  GB18030, EUC-KR as CP949, Shift_JIS as CP932, …). Without a label, or
  with `us-ascii` or an unknown one, it is UTF-8 if it decodes, else
  Windows-1252; otherwise what does not decode is replaced.
- Line endings become LF. `format=flowed` text (RFC 3676, with `delsp`)
  has its soft line breaks joined.
- HTML is converted with the stdlib `html.parser`: element text, with line
  breaks for block elements and `<br>`, list items as `- `, `<pre>` kept,
  and scripts, styles and titles left out.
- In a `multipart/alternative`, the last alternative with plain text is
  used, else the last with any text (an empty plain part does not hide the
  HTML). Other body parts are joined, in order, by a blank line.
- Control characters other than tab and newline are removed, so the text
  is safe to print.

A message attached to another (`message/rfc822`) has its own text, at any
depth; `show` prints it after the message's own.

### Search

`geniza search QUERY…` lists the messages that match every term of a
query, newest first. The words of the query are joined by spaces and split
into terms again, so quotes belong to the query (`geniza search
'subject:"annual report"'`), as in notmuch:

- `word`, `"a phrase"` or `prefix*` matches the subject, the addresses,
  the [message text](#message-text) and the attachment names, through
  FTS5. Each is quoted for FTS5, so FTS5 syntax in a query (`AND`, `NEAR`,
  `^`, `:`) is searched for as words, and a term with no letters or digits
  is ignored.
- `from:`, `to:`, `cc:`, `subject:`, `body:` and `attachment:` before one
  of those limit it to that column. Any other `word:` is part of the word.
- `mailbox:NAME` matches a mailbox, in any account, whose name, path
  (parent names joined by `/`, as in `Archive/2020`) or role (`inbox`,
  `trash`…) is `NAME`, ignoring case; a name no mailbox has is warned
  about.
- `date:` takes `YYYY`, `YYYY-MM`, `YYYY-MM-DD`, or a range of them,
  `A..B`, `A..` or `..B`, with both ends included (`date:2024-03..2024-06`
  is March to June). Days are UTC days. A message's date is its `Date`,
  else when it was received; results are in that order too.
- `thread:ID` matches the messages of the thread of a message, given by
  its id or a prefix of it, as for `show`.
- `blob:HASH` matches the messages whose record names a blob, given by its
  SHA-256 in hex (with or without `sha256:`, ignoring case) or a prefix of
  at least 4 digits, such as the 16 an [attachment file
  name](#file-naming) starts with: `sha256sum` of a file finds the
  messages it came with, under any name. Only extracted parts are
  blobs: a part left inline (a small decoration, an attached message) and
  every part of a message only in `incoming/` are not found this way.
- `-` before a term negates it. On the command line, negated terms go
  after `--` or inside a quoted query (`geniza search -- -subject:re`).

Messages only in `incoming/` are found too; dropped ones, during their grace period, only with `--dropped`
(see [Evaluation](#evaluation)). The output is one line per message: the
first 12 hex digits of its id (enough for `show`), its date, `From` and
`Subject`; `--json` gives the full id, `To`, thread number, location and
state too, and the total number that match. At most 50 are listed by
default (`--limit N`, 0 for all); when some are left out, a warning says
how many matched. There are no snippets: the FTS table holds no text.

`search` brings the index up to date first, the body pass included, so
the first search after much new mail waits for it.

### Threads

Server thread ids are not usable as the primary grouping: JMAP `threadId`
semantics differ between servers and are per account, IMAP `THREAD`
(RFC 5256) is per mailbox and not universally supported, and `X-GM-THRID` is
Gmail-only. The index spans all mailboxes and accounts, so threads are
computed locally, from headers only (as notmuch does):

- Each message links its own Message-ID with every id in its `References`
  and the first in its `In-Reply-To` (after it, clients put addresses in
  angle brackets: `<id> (Ann <ann@example.org>'s message)`). A thread is a
  connected component of that graph, maintained incrementally with
  union-find.
- A reply arriving before its parent still joins the right thread, because
  it already names the parent's id. A message that connects two threads
  merges them.
- Messages without a Message-ID get a synthetic one derived from their
  hash: their id in angle brackets, `<sha256:…>`, which no Message-ID in
  the index equals (those are kept without their outer brackets).
- Different messages sharing a Message-ID (a sent copy and the mailing-list
  copy with a footer) are distinct messages in the same thread.
- No subject-based merging: wrongly joined threads are worse than split ones.

Thread ids live only in the cache, so the algorithm can change later with a
`reindex` and no migration. They are numbers that label a thread, not
names for it: a new thread takes one more than the highest in use, and
when a message merges threads, they take the number of the one with the
most ids (on a tie, the lowest number), so a number can change at a merge
and after a `reindex`. When a message leaves the index (purged from
`incoming/`), its thread is made again from the messages left in it: the
ids only it named go, and the thread can come apart into several, with new
numbers. Relabelling the smaller side keeps the cost of
merges to O(log n) relabellings per id.

## CLI (initial)

```
geniza sync [ACCOUNT…]         # sync (all accounts by default); each then evaluates its incoming/
geniza search QUERY…           # messages matching every term, newest first
geniza show ID [--raw]         # reconstruct the original message byte-exactly
geniza export --mbox …         # full reconstruction to mbox
geniza reindex                 # rebuild cache/ from store/
geniza info                    # summarize what the store holds
geniza verify                  # re-hash messages and attachments
geniza account rename OLD NEW
geniza debug parts PATH        # dry-run part classification on a mailbox
```

Global options: `--config PATH`, and `--store NAME` for commands that act on
one store (`search`, `show`, `export`, `info`, `reindex`, `verify`). It may be
omitted when there is only one store or `default_store` is set. `sync`
without arguments syncs every account of every store; with account names,
only those (and only their stores are locked); with `--store`, only the
accounts of that store. It prints a summary per account (mailbox
changes, messages changed, downloaded, stored and held, journal events,
what the evaluation did, the mass-drop guard, problems); the exit status
is non-zero if any account's run was not complete or had problems.

`show ID` takes a message id (`sha256:…`) or a prefix of its hex digest,
with or without `sha256:`, of at least 4 digits; a prefix that matches
more than one message is an error that lists them. The message is rebuilt
and checked against its id. With `--raw` it is written to stdout byte for
byte; otherwise `show` prints a summary: the record's segment and offset,
its received and stored times and sizes, the message's `From`, `To`,
`Cc`, `Date`, `Subject` and `Message-ID`, and each extracted part with
its kind, mode and file, then the message text and that of each attached
message, with its headers (see [Message text](#message-text); `--json`
gives the same as an object, with the parts as the record header has
them). The id is looked up in the index,
which is brought up to date first. A message only in `incoming/`
(dropped ones included) is read from the file of the first account, by
name, whose file has its hash; its summary names that file (`held:
incoming/ACCOUNT/HEX.eml`, with `(dropped)` if every account holding it
dropped it) and the file's received time and size instead of a record,
and lists no parts. A sync that promotes it between the index update and
the read makes `show` fail; run again, it finds the record.

`export --mbox PATH` writes every message of the store, rebuilt and
checked against its id, to a new mboxrd file (`-` for stdout; an existing
file is not overwritten), in store order and each message once, with the
same `From` line and escaping as segment bodies. A file name ending in
`.gz`, `.bz2`, `.xz`, `.zst` or `.zstd` is compressed with gzip, bzip2, xz
or zstd. A message that cannot be rebuilt is reported and left out, and
the exit status is non-zero.

`info` summarizes a store from its index, brought up to date first (as
for `search`, but without reading message texts), so it does not read
the store in full: `store.toml`'s format and creation time, when
initialization ended (or that it has not), the number of messages and
their size as received, how many are in segments and how many only in
`incoming/` (and of those, dropped), the oldest and newest received
times, the number and size of segments and of attachment files
(attachments and decorations), how many message texts the body pass has
read, and per account (those of the store in the configuration and any
with a journal or `incoming/` directory) the messages in its mailboxes,
the number of mailboxes, its held and dropped files in `incoming/`, its
last journal `seq`, and the time of its last complete sync (when its
`sync.json` was last written). It reports counts only, no addresses or
subjects.

`verify` reads every record in full, re-hashes every attachment file a
record names and checks it against the record, rebuilds every message and
compares its hash with its id, and reads every journal through. Each
problem is reported (and the exit status is non-zero); damage to one
record does not stop the others from being checked, though damage to a
record's header hides the records after it in that segment. Attachment
files that no record names (orphans of a crash before their message was
committed) are listed but are not problems.
It also hashes every file in `incoming/` against its name; files of
messages that are also in a segment (left by a crash, or another
account's promotion, until the next evaluation) and temp files are
listed but are not problems, while anything else there is one. Each
account's journal is replayed and checked against the store: every
message in one of its mailboxes must be in a segment or in its
`incoming/` (unless purged: evaluation ignores excluded mailboxes), and
every `promote` must name a record of its message.

`debug import-local PATH` (development only) ingests a Maildir tree or an
mbox into a store to exercise ingest on real volume before any network
code exists. It writes no journal events, so it is not a migration path.
Local files rarely carry the server's received date (offlineimap leaves a
Maildir file's modification time at the download), so it is taken from the
message: the first `Received:` line with a usable date (the last hop),
else `Delivery-date:`, else an mbox `From ` line's date, else `Date:` (all
that sent mail and drafts have), else the file's modification time. Dates
before 1980 or more than a day in the future are skipped. Maildir messages
go in oldest first. An mbox is read as it is: whether `>From ` in a body is
an escape cannot be told, so it is kept. Running it again stores nothing new, so a second run
reporting every message as already stored, followed by a clean `verify`,
shows that the store holds every source message byte for byte.

`debug parts PATH` (development only) scans an existing Maildir or mbox
without storing anything and reports, per class, the number and size of parts, how
many would be stubbed vs. copied, the file count and inline bytes at
several `decoration_min_size` values, and how often identical decorations
repeat. It is meant to be written early, to set the defaults from real mail.

## Implementation notes (Python ≥ 3.15)

- zstd: stdlib `compression.zstd` (added in 3.14). Skippable frames are
  written by hand (8-byte header + payload).
- Config: stdlib `tomllib`. Hashing: `hashlib.file_digest`.
- MIME: stdlib `email` with `policy.default` for analysis. All byte-range
  work (stub offsets, splicing) is done on the raw bytes, never on a
  re-serialised `email.message` object.
- JMAP: plain HTTP + JSON over stdlib `http.client`, which (unlike
  `urllib`) keeps connections open; downloads are held in memory, bounded
  by the 64 MiB they may run ahead (see [JMAP](#jmap)).
- Secrets: `cryptography` (AES-GCM, HKDF, Ed25519/RSA signature
  verification), none of which the standard library provides. It is the
  only third-party dependency of the first release.
- IMAP (after the first release): `imapclient` (CONDSTORE/QRESYNC response
  parsing), the only other planned dependency.

## Open questions

- Defaults for `max_age` and the mass-drop guard are guesses. `debug
  parts` cannot inform them: a Maildir has no server receive dates or
  deletion history.
- A small share of base64 parts does not round-trip with a fixed line
  length. With `layout` and `pad_bits` (see "Recipes") nearly all of them
  stub; the rest have periodic layouts (a blank line after every line;
  lines alternating 64 and 8 characters), which runs cannot express.
  They stay copy unless the pattern turns out to be common.


## Not planned (for now)

- A pack for small repeated parts (inline logos below the threshold). Their
  duplication is accepted.
- Perceptual deduplication of re-encoded images.
- Pushing changes to the server; serving local clients.
