"""Two analyses side by side (D-079), from the index alone: nothing is read on a disk.

Files are matched by their path below the folder each analysis started
from, so ``Photos/`` of a backup disk compares with ``~/Photos``. Each file
gets one status:

- ONLY_A: in A, not in B (missing from a backup when B is the backup);
- ONLY_B: in B, not in A;
- MOVED: in A, not at the same path in B, but B has, at another path and
  not matched there, a file of the same name, size and date. A guess, never
  "the same file": nothing was read. B's file is not counted again;
- DIFFERENT: in both, other size;
- SAME_SIZE: same size, dates SAME_TIME_NS or more apart (a copy that did not
  keep the dates, or a file changed without a change of size);
- SAME: same size and date. Never "same content": nothing was read.

Folders, links and special files are not compared; a file in A where B has
a folder of the same name is ONLY_A. Paths and names are compared as bytes
(D-014).

The index has no path index (dropped in v4, 21 % of its size): both lists of
files are read sorted by path and merged, in one pass and constant memory,
instead of a join whose speed would depend on the query planner. The files
found on one side only are noted in a temporary table (in SQLite's temporary
folder, inside the data folder), then read sorted by name, size and date and
paired the same way: linear, even for thousands of files sharing a name, a
size and a date (licence files of a package manager). One folder is compared
alone through the parent links, which are indexed.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from itertools import groupby
from typing import Protocol

SAME_TIME_NS = 2_000_000_000
"""Dates closer than this count as equal: FAT and exFAT keep them to 2 s."""

_BATCH = 5000


class Status(StrEnum):
    """What the comparison says of one path (in the order a screen shows them)."""

    ONLY_A = "only_a"
    ONLY_B = "only_b"
    MOVED = "moved"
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
    """Below the starting folders (A's path for MOVED)."""
    status: Status
    a: Seen | None
    b: Seen | None
    moved_to: bytes | None = None
    """MOVED: the path of B's file, below B's starting folder."""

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


class Moves(Protocol):
    """The files paired as probably moved when the summary was counted."""

    def partner(self, a_entry: int) -> int | None:
        """B's file paired with a file of A, if any."""

    def is_paired_b(self, b_entry: int) -> bool:
        """Whether a file of B is paired with a file of A."""


NotePairs = Callable[[Sequence[tuple[int, int]]], None]
"""Receives the pairs (A's entry, B's entry) as they are found, in batches."""


def side_of(conn: sqlite3.Connection, scan_id: int) -> Side:
    """The starting folder of an analysis; CompareError if it recorded nothing."""
    row = conn.execute(
        "SELECT entry_id, rel_path FROM entry WHERE scan_id = ? AND depth = 0", (scan_id,)
    ).fetchone()
    if row is None:
        raise CompareError("cette analyse n'a rien enregistré")
    return Side(scan_id, row[0], bytes(row[1]))


def status_of(a: Seen | None, b: Seen | None) -> Status:
    """The status of a path from what A and B know of it (one at least).
    Never MOVED: that takes the whole comparison."""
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
    """Two lists of files sorted by path, as one list of compared paths (no MOVED)."""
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


# --- files found on one side only, paired by name, size and date -----------------------------


@dataclass(frozen=True, slots=True)
class Lone:
    """A file found on one side only, as the pairing needs it."""

    name: bytes
    seen: Seen


def pair_lone(a: Iterable[Lone], b: Iterable[Lone]) -> Iterator[tuple[Lone, Lone]]:
    """Files of A and of B, both sorted by name, size and date, paired one to
    one when name and size are equal and dates less than SAME_TIME_NS apart."""

    def key(lone: Lone) -> tuple[bytes, int]:
        return lone.name, lone.seen.size

    a_groups, b_groups = groupby(a, key), groupby(b, key)
    a_next, b_next = next(a_groups, None), next(b_groups, None)
    while a_next is not None and b_next is not None:
        if a_next[0] < b_next[0]:
            a_next = next(a_groups, None)
        elif b_next[0] < a_next[0]:
            b_next = next(b_groups, None)
        else:
            a_list, b_list = list(a_next[1]), list(b_next[1])
            i = j = 0
            while i < len(a_list) and j < len(b_list):
                gap = a_list[i].seen.mtime_ns - b_list[j].seen.mtime_ns
                if abs(gap) < SAME_TIME_NS:
                    yield a_list[i], b_list[j]
                    i, j = i + 1, j + 1
                elif gap < 0:
                    i += 1
                else:
                    j += 1
            a_next, b_next = next(a_groups, None), next(b_groups, None)


# The temporary table of the files found on one side only (named in each
# query below, never built from a variable): one per connection, dropped
# once the comparison is counted.
_INSERT_LONE = "INSERT INTO temp.compare_lone VALUES (?, ?, ?, ?, ?, ?)"


def _noting_lone(conn: sqlite3.Connection, diffs: Iterable[FileDiff]) -> Iterator[FileDiff]:
    """The diffs, unchanged; those found on one side only are noted on the way."""
    pending: list[tuple[str, int, int, bytes, int, int]] = []
    for diff in diffs:
        if diff.status in (Status.ONLY_A, Status.ONLY_B):
            seen = diff.held
            side = "a" if diff.status is Status.ONLY_A else "b"
            name = diff.rel_path.rpartition(b"/")[2]
            pending.append((side, seen.entry_id, seen.folder_id, name, seen.size, seen.mtime_ns))
            if len(pending) >= _BATCH:
                conn.executemany(_INSERT_LONE, pending)
                pending.clear()
        yield diff
    if pending:
        conn.executemany(_INSERT_LONE, pending)


def _lone(conn: sqlite3.Connection, side: str) -> Iterator[Lone]:
    for entry_id, folder_id, name, size, mtime_ns in conn.execute(
        "SELECT entry_id, folder_id, name, size, mtime_ns FROM temp.compare_lone "
        "WHERE side = ? ORDER BY name, size, mtime_ns, entry_id",
        (side,),
    ):
        yield Lone(bytes(name), Seen(entry_id, folder_id, size, mtime_ns))


# --- counting --------------------------------------------------------------------------------


class _Counter:
    def __init__(self) -> None:
        self.totals = {status: [0, 0] for status in Status}
        self.groups: dict[Status, dict[int, list[int]]] = {status: {} for status in Status}

    def add(self, status: Status, seen: Seen, count: int = 1) -> None:
        total = self.totals[status]
        total[0] += count
        total[1] += count * seen.size
        group = self.groups[status].setdefault(seen.folder_id, [0, 0])
        group[0] += count
        group[1] += count * seen.size
        if group[0] == 0:
            del self.groups[status][seen.folder_id]

    def summary(self) -> Summary:
        return Summary(
            totals={status: Total(files, size) for status, (files, size) in self.totals.items()},
            folders={
                status: sorted(
                    (FolderGroup(folder, files, size) for folder, (files, size) in found.items()),
                    key=lambda g: (-g.size, g.folder_id),
                )
                for status, found in self.groups.items()
            },
        )


def summary(conn: sqlite3.Connection, pair: Pair, note_pairs: NotePairs) -> Summary:
    """The comparison of two analyses, counted: two passes over the index,
    the second over the files found on one side only. The files paired as
    probably moved go to ``note_pairs``, never all held in memory."""
    counter = _Counter()
    conn.execute("DROP TABLE IF EXISTS temp.compare_lone")
    conn.execute(
        "CREATE TABLE temp.compare_lone (side TEXT NOT NULL, entry_id INTEGER NOT NULL, "
        "folder_id INTEGER NOT NULL, name BLOB NOT NULL, size INTEGER NOT NULL, "
        "mtime_ns INTEGER NOT NULL)"
    )
    try:
        for diff in _noting_lone(conn, merge(_files(conn, pair.a), _files(conn, pair.b))):
            counter.add(diff.status, diff.held)
        pending: list[tuple[int, int]] = []
        for a, b in pair_lone(_lone(conn, "a"), _lone(conn, "b")):
            pending.append((a.seen.entry_id, b.seen.entry_id))
            if len(pending) >= _BATCH:
                note_pairs(pending)
                pending = []
            counter.add(Status.ONLY_A, a.seen, -1)
            counter.add(Status.ONLY_B, b.seen, -1)
            counter.add(Status.MOVED, a.seen)
        if pending:
            note_pairs(pending)
    finally:
        conn.execute("DROP TABLE IF EXISTS temp.compare_lone")
    return counter.summary()


# --- with the moves known --------------------------------------------------------------------


def _seen_at(conn: sqlite3.Connection, side: Side, entry_id: int) -> tuple[bytes, Seen]:
    row = conn.execute(
        "SELECT rel_path, parent_id, size, mtime_ns FROM entry WHERE scan_id = ? AND entry_id = ?",
        (side.scan_id, entry_id),
    ).fetchone()
    if row is None:
        raise CompareError("une analyse a changé pendant la comparaison")
    return side.relative(bytes(row[0])), Seen(entry_id, row[1], row[2], row[3])


def _with_moves(
    conn: sqlite3.Connection, pair: Pair, diff: FileDiff, moves: Moves
) -> FileDiff | None:
    """A diff as the summary counted it: a lone file of A paired with one of B
    is MOVED; a lone file of B so paired is given with A's (None)."""
    if diff.status is Status.ONLY_A:
        partner = moves.partner(diff.held.entry_id)
        if partner is not None:
            path, seen = _seen_at(conn, pair.b, partner)
            return FileDiff(diff.rel_path, Status.MOVED, diff.a, seen, moved_to=path)
    elif diff.status is Status.ONLY_B and moves.is_paired_b(diff.held.entry_id):
        return None
    return diff


def all_files(conn: sqlite3.Connection, pair: Pair, moves: Moves) -> Iterator[FileDiff]:
    """Every compared path, sorted by path; ``moves`` as kept with the summary."""
    for diff in merge(_files(conn, pair.a), _files(conn, pair.b)):
        found = _with_moves(conn, pair, diff, moves)
        if found is not None:
            yield found


# --- one folder ------------------------------------------------------------------------------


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
    conn: sqlite3.Connection,
    pair: Pair,
    status: Status,
    folder_id: int,
    moves: Moves,
) -> list[FileDiff]:
    """The files of ``status`` in one folder of the analysis that holds them
    (B for ONLY_B, A otherwise), sorted by name; empty if it is not a folder.
    ``moves`` as kept with the summary."""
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
        compared = FileDiff(path + b"/" + name if path else name, status_of(a, b), a, b)
        diff = _with_moves(conn, pair, compared, moves)
        if diff is not None and diff.status is status:
            found.append(diff)
    return found
