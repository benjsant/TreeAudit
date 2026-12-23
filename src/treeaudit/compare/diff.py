"""Two analyses side by side (D-079), from the index alone: nothing is read on a disk.

Files are matched by their path below the folder each analysis started
from, so ``Photos/`` of a backup disk compares with ``~/Photos``. Each file
gets one status:

- ONLY_A: in A, not in B (missing from a backup when B is the backup);
- ONLY_B: in B, not in A;
- DIFFERENT: in both, other size;
- SAME_SIZE: same size, dates SAME_TIME_NS or more apart (a copy that did not
  keep the dates, or a file changed without a change of size);
- SAME: same size and date. Never "same content": nothing was read.

Folders, links and special files are not compared; a file in A where B has
a folder of the same name is ONLY_A. Paths are compared as bytes (D-014).

The index has no path index (dropped in v4, 21 % of its size): both lists of
files are read sorted by path and merged, in one pass and constant memory,
instead of a join whose speed would depend on the query planner. One folder
is compared alone through the parent links, which are indexed.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from enum import StrEnum

SAME_TIME_NS = 2_000_000_000
"""Dates closer than this count as equal: FAT and exFAT keep them to 2 s."""


class Status(StrEnum):
    """What the comparison says of one path."""

    ONLY_A = "only_a"
    ONLY_B = "only_b"
    DIFFERENT = "different"
    SAME_SIZE = "same_size"
    SAME = "same"


class CompareError(Exception):
    """The two analyses cannot be compared; the message says why, in French."""


@dataclass(frozen=True, slots=True)
class Side:
    """One analysis and the folder it started from."""

    scan_id: int
    start_id: int
    start: bytes
    """Path of the starting folder below the root (b"" for the whole root)."""

    def relative(self, rel_path: bytes) -> bytes:
        """A path of this analysis below its starting folder (b"" for the folder itself)."""
        if not self.start:
            return rel_path
        return rel_path[len(self.start) + 1 :]


@dataclass(frozen=True, slots=True)
class Pair:
    """Two analyses to compare: A, the reference, and B."""

    a: Side
    b: Side

    def holder(self, status: Status) -> Side:
        """The analysis whose folders hold the files of ``status``: B for ONLY_B, A otherwise."""
        return self.b if status is Status.ONLY_B else self.a


@dataclass(frozen=True, slots=True)
class Seen:
    """A file as one analysis recorded it."""

    entry_id: int
    folder_id: int
    size: int
    mtime_ns: int


@dataclass(frozen=True, slots=True)
class FileDiff:
    """One compared path, with what each analysis knows of it."""

    rel_path: bytes
    """Below the starting folders."""
    status: Status
    a: Seen | None
    b: Seen | None

    @property
    def held(self) -> Seen:
        """The file in the analysis that holds it (B for ONLY_B, A otherwise)."""
        seen = self.b if self.status is Status.ONLY_B else self.a
        if seen is None:
            raise ValueError(f"no file on the side holding a {self.status} path")
        return seen


@dataclass(frozen=True, slots=True)
class Total:
    """How many files have one status, and their size (B's for ONLY_B, else A's)."""

    files: int
    size: int


@dataclass(frozen=True, slots=True)
class FolderGroup:
    """The files of one status in one folder of the analysis that holds them."""

    folder_id: int
    files: int
    size: int


@dataclass(frozen=True, slots=True)
class Summary:
    """Every status, its total and its folders, biggest first."""

    totals: dict[Status, Total]
    folders: dict[Status, list[FolderGroup]]


def side_of(conn: sqlite3.Connection, scan_id: int) -> Side:
    """The starting folder of an analysis; CompareError if it recorded nothing."""
    row = conn.execute(
        "SELECT entry_id, rel_path FROM entry WHERE scan_id = ? AND depth = 0", (scan_id,)
    ).fetchone()
    if row is None:
        raise CompareError("cette analyse n'a rien enregistré")
    return Side(scan_id, row[0], bytes(row[1]))


def status_of(a: Seen | None, b: Seen | None) -> Status:
    """The status of a path from what A and B know of it (one at least)."""
    if b is None:
        return Status.ONLY_A
    if a is None:
        return Status.ONLY_B
    if a.size != b.size:
        return Status.DIFFERENT
    if abs(a.mtime_ns - b.mtime_ns) >= SAME_TIME_NS:
        return Status.SAME_SIZE
    return Status.SAME


Listed = tuple[bytes, Seen]


def _files(conn: sqlite3.Connection, side: Side) -> Iterator[Listed]:
    """Every file of an analysis, sorted by its path as bytes."""
    previous: bytes | None = None
    for rel_path, entry_id, folder_id, size, mtime_ns in conn.execute(
        "SELECT rel_path, entry_id, parent_id, size, mtime_ns FROM entry "
        "WHERE scan_id = ? AND kind = 'file' AND depth > 0 ORDER BY rel_path",
        (side.scan_id,),
    ):
        path = side.relative(bytes(rel_path))
        # The merge is only right on paths sorted as Python sorts bytes (memcmp,
        # as SQLite sorts blobs); a difference must fail, not mismatch files.
        if previous is not None and path <= previous:
            raise RuntimeError("files of an analysis not sorted by path")
        previous = path
        yield path, Seen(entry_id, folder_id, size, mtime_ns)


def merge(a: Iterable[Listed], b: Iterable[Listed]) -> Iterator[FileDiff]:
    """Two lists of files sorted by path, as one list of compared paths."""
    a_files, b_files = iter(a), iter(b)
    a_next, b_next = next(a_files, None), next(b_files, None)
    while a_next is not None or b_next is not None:
        if a_next is not None and (b_next is None or a_next[0] < b_next[0]):
            yield FileDiff(a_next[0], Status.ONLY_A, a_next[1], None)
            a_next = next(a_files, None)
        elif b_next is not None and (a_next is None or b_next[0] < a_next[0]):
            yield FileDiff(b_next[0], Status.ONLY_B, None, b_next[1])
            b_next = next(b_files, None)
        elif a_next is not None and b_next is not None:  # the same path in both
            yield FileDiff(a_next[0], status_of(a_next[1], b_next[1]), a_next[1], b_next[1])
            a_next, b_next = next(a_files, None), next(b_files, None)


def all_files(conn: sqlite3.Connection, pair: Pair) -> Iterator[FileDiff]:
    """Every compared path, sorted by path."""
    return merge(_files(conn, pair.a), _files(conn, pair.b))


def summarize(diffs: Iterable[FileDiff]) -> Summary:
    """Totals and folders of each status, in one pass."""
    totals = {status: [0, 0] for status in Status}
    groups: dict[Status, dict[int, list[int]]] = {status: {} for status in Status}
    for diff in diffs:
        seen = diff.held
        total = totals[diff.status]
        total[0] += 1
        total[1] += seen.size
        group = groups[diff.status].setdefault(seen.folder_id, [0, 0])
        group[0] += 1
        group[1] += seen.size
    return Summary(
        totals={status: Total(files, size) for status, (files, size) in totals.items()},
        folders={
            status: sorted(
                (FolderGroup(folder, files, size) for folder, (files, size) in found.items()),
                key=lambda g: (-g.size, g.folder_id),
            )
            for status, found in groups.items()
        },
    )


def summary(conn: sqlite3.Connection, pair: Pair) -> Summary:
    """The comparison of two analyses, counted."""
    return summarize(all_files(conn, pair))


def folder_path(conn: sqlite3.Connection, side: Side, folder_id: int) -> bytes | None:
    """Path of a folder of an analysis below its starting folder; None if it is not one."""
    row = conn.execute(
        "SELECT rel_path FROM entry WHERE scan_id = ? AND entry_id = ? AND kind = 'dir'",
        (side.scan_id, folder_id),
    ).fetchone()
    return None if row is None else side.relative(bytes(row[0]))


def _find_folder(conn: sqlite3.Connection, side: Side, path: bytes) -> int | None:
    """The folder of an analysis at a path below its starting folder, name by name."""
    folder = side.start_id
    for name in path.split(b"/") if path else ():
        row = conn.execute(
            "SELECT entry_id FROM entry "
            "WHERE scan_id = ? AND parent_id = ? AND name = ? AND kind = 'dir'",
            (side.scan_id, folder, name),
        ).fetchone()
        if row is None:
            return None
        folder = row[0]
    return folder


def _folder_files(conn: sqlite3.Connection, scan_id: int, folder_id: int) -> dict[bytes, Seen]:
    return {
        bytes(name): Seen(entry_id, folder_id, size, mtime_ns)
        for name, entry_id, size, mtime_ns in conn.execute(
            "SELECT name, entry_id, size, mtime_ns FROM entry "
            "WHERE scan_id = ? AND parent_id = ? AND kind = 'file'",
            (scan_id, folder_id),
        )
    }


def files_in(
    conn: sqlite3.Connection, pair: Pair, status: Status, folder_id: int
) -> list[FileDiff]:
    """The files of ``status`` in one folder of the analysis that holds them
    (B for ONLY_B, A otherwise), sorted by name; empty if it is not a folder."""
    holder = pair.holder(status)
    other = pair.a if holder is pair.b else pair.b
    path = folder_path(conn, holder, folder_id)
    if path is None:
        return []
    held = _folder_files(conn, holder.scan_id, folder_id)
    other_id = _find_folder(conn, other, path)
    others = {} if other_id is None else _folder_files(conn, other.scan_id, other_id)
    found = []
    for name in sorted(held):
        a, b = (
            (held[name], others.get(name)) if holder is pair.a else (others.get(name), held[name])
        )
        if status_of(a, b) is status:
            found.append(FileDiff(path + b"/" + name if path else name, status, a, b))
    return found
