"""Attachment files (DESIGN.md, "Content addressing" and "File naming").

A blob is decoded part content, identified by its sha256. It is stored once,
as ``attachments/YYYY/MM/<first 16 hex of the hash>_<name>``, in the month
it was first written, under the first name it was seen with. Files are
written to a temp file, fsynced, made read-only and renamed into place.

Which blobs already exist is the index's business; ``scan`` lists the files
for ``reindex``. The writer itself only notices files of the current month,
which is enough to reuse a file orphaned by a crash before its message was
committed.

``write_readme`` puts a ``README.md`` at the top of ``attachments/``
telling people browsing the files to leave them alone.
"""

import hashlib
import logging
import os
import re
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from geniza.mime.names import sanitize

log = logging.getLogger(__name__)

PREFIX_LEN = 16
BLOB_PREFIX = "sha256:"

_FILE_NAME = re.compile(r"([0-9a-f]{16})_(.+)", re.DOTALL)
_TEMP_NAME = re.compile(r"\.[0-9a-f]{16}\.[0-9a-f]{16}\.tmp")


README_NAME = "README.md"
_README_TEMP = re.compile(r"\.README\.md\.[0-9a-f]{16}\.tmp")
README_TEXT = """\
# Read-only: do not edit, rename, move or delete these files

This directory is part of a geniza mail archive. The files in it are the
attachments of archived messages, taken out of them so that they can be
browsed and opened as ordinary files.

**Open them, copy them elsewhere, back them up; never change them.**
Do not edit, rename, move or delete any file here, do not add files, and
do not let another program (an editor that saves in place, a photo
manager, a file-sync tool, a deduplicator) do so.

The archived messages do not hold their attachments: each keeps only a
reference to a file here, by name and content hash, and is rebuilt from
it byte for byte. A file that is changed, renamed, moved or deleted
breaks every message that uses it. Those messages can no longer be shown,
exported or verified, and geniza keeps no other copy of the attachment:
unless the file is restored, unchanged, from a backup, the attachment
and the original messages are lost for good.

To work on an attachment, copy it out of this directory first.
`geniza verify` checks every file here against its content hash.
"""


class AttachmentError(Exception):
    """An attachment file that cannot be written or does not hold its blob."""


@dataclass(frozen=True)
class Stored:
    blob: str
    #: Relative to the store root, as stubs and the index refer to it.
    file: str
    #: False if the file was already there.
    new: bool


def blob_id(content: bytes) -> str:
    return BLOB_PREFIX + hashlib.sha256(content).hexdigest()


def _hex(blob: str) -> str:
    if not blob.startswith(BLOB_PREFIX):
        raise ValueError(f"not a blob id: {blob!r}")
    return blob.removeprefix(BLOB_PREFIX)


def file_name(blob: str, name: str) -> str:
    """``<first 16 hex>_<name>``; ``name`` must already be sanitised."""
    if not name or sanitize(name) != name:
        raise ValueError(f"unsanitised attachment name: {name!r}")
    return f"{_hex(blob)[:PREFIX_LEN]}_{name}"


def parse_file_name(filename: str) -> tuple[str, str] | None:
    """``(hash prefix, name)`` of an attachment file name, or None."""
    m = _FILE_NAME.fullmatch(filename)
    return (m[1], m[2]) if m else None


def month_dir(year: int, month: int) -> str:
    return f"attachments/{year:04d}/{month:02d}"


def scan(store: Path) -> Iterator[tuple[str, str]]:
    """Yield ``(hash prefix, file)`` for every attachment file, in path order.

    ``file`` is relative to the store root. Temp files and anything else
    that is not named like an attachment are skipped.
    """
    root = store / "attachments"
    for year in sorted(root.glob("[0-9][0-9][0-9][0-9]")):
        for month in sorted(year.glob("[0-9][0-9]")):
            for p in sorted(month.iterdir()):
                parsed = parse_file_name(p.name)
                if parsed and p.is_file():
                    yield parsed[0], p.relative_to(store).as_posix()


def read(store: Path, file: str, blob: str | None = None) -> bytes:
    """The content of an attachment file, checked against ``blob`` if given."""
    content = (store / file).read_bytes()
    if blob is not None and blob_id(content) != blob:
        raise AttachmentError(f"{file}: content does not match {blob}")
    return content


def _now() -> datetime:
    return datetime.now(UTC)


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_readme(store: Path) -> None:
    """Create ``attachments/`` and its ``README.md`` if they are missing.

    An existing ``README.md`` is never replaced (nothing outside
    ``incoming/`` is rewritten); one that was deleted is written again.
    The caller holds the store lock. Temp files of an earlier attempt,
    left by a crash, are removed.
    """
    root = store / "attachments"
    if not root.exists():
        root.mkdir()
        _fsync_dir(store)
    for p in root.iterdir():
        if _README_TEMP.fullmatch(p.name):
            log.warning("%s: removing a temp file left by a crash", p)
            p.unlink()
    target = root / README_NAME
    if target.exists() or target.is_symlink():
        return
    tmp = root / f".{README_NAME}.{secrets.token_hex(8)}.tmp"
    try:
        with open(tmp, "x", encoding="utf-8") as f:
            f.write(README_TEXT)
            f.flush()
            os.fsync(f.fileno())
            os.fchmod(f.fileno(), 0o444)
        os.link(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    _fsync_dir(root)


class AttachmentWriter:
    """Writes new blobs into a month directory: that of the current month
    (UTC), unless ``put`` is given another.

    The caller looks a blob up (in the index) before calling ``put``; ``put``
    only checks the target month directory. When a month directory is
    first used, temp files left there by a crash are removed.
    """

    def __init__(self, store: Path, *, clock: Callable[[], datetime] = _now) -> None:
        self.store = store
        self.clock = clock
        #: Per month used so far: hash prefix → file name.
        self._months: dict[tuple[int, int], dict[str, str]] = {}

    def put(
        self,
        content: bytes,
        name: str,
        *,
        blob: str | None = None,
        month: tuple[int, int] | None = None,
    ) -> Stored:
        """Store ``content`` as a file named ``name`` in the directory of
        ``month`` (year, month), by default the current one, unless that
        directory already has it (then the first name wins).

        ``blob`` saves hashing when the caller has already done it; it is
        trusted. A different blob with the same hash prefix raises
        ``AttachmentError``.
        """
        blob = blob or blob_id(content)
        target = file_name(blob, name)
        prefix = target[:PREFIX_LEN]
        year, mon = month or self.clock().astimezone(UTC).timetuple()[:2]
        if (files := self._months.get((year, mon))) is None:
            files = self._months[year, mon] = self._open(year, mon)
        directory = self.store / month_dir(year, mon)
        if (existing := files.get(prefix)) is not None:
            file = f"{month_dir(year, mon)}/{existing}"
            if blob_id((directory / existing).read_bytes()) != blob:
                raise AttachmentError(f"{file}: hash prefix shared with {blob}")
            return Stored(blob, file, new=False)
        tmp = directory / f".{prefix}.{secrets.token_hex(8)}.tmp"
        try:
            with open(tmp, "xb") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
                os.fchmod(f.fileno(), 0o444)
            os.rename(tmp, directory / target)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        _fsync_dir(directory)
        files[prefix] = target
        return Stored(blob, f"{month_dir(year, mon)}/{target}", new=True)

    def _open(self, year: int, month: int) -> dict[str, str]:
        """Create or clean up a month directory; returns its files by prefix."""
        directory = self.store / month_dir(year, month)
        if not directory.exists():
            directory.mkdir(parents=True)
            _fsync_dir(directory.parent)
            _fsync_dir(directory.parent.parent)
        files: dict[str, str] = {}
        for p in sorted(directory.iterdir()):
            if _TEMP_NAME.fullmatch(p.name):
                log.warning("%s: removing a temp file left by a crash", p)
                p.unlink()
            elif parsed := parse_file_name(p.name):
                # Two files with one prefix can only come from outside
                # geniza; keep the first in name order.
                files.setdefault(parsed[0], p.name)
        return files
