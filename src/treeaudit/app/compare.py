"""Comparing two analyses (D-079): what the screen shows, from the index alone.

A is the reference, B what it is compared with (often: A the folder, B its
backup). The comparison is counted once, then kept: its summary in the cache,
its files probably moved in ``compare_move`` (db/compare.py). Both analyses
are finished and never change; forgetting either erases both
(db.scans.forget_scan, and the foreign keys).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from treeaudit.app import formats
from treeaudit.app.analyses import analysis_title, analysis_where, final_scan
from treeaudit.app.errors import ConflictError, InvalidRequestError, NotFoundError
from treeaudit.compare import diff
from treeaudit.compare.diff import FolderGroup, Pair, Status, Summary, Total
from treeaudit.core.config import AppConfig
from treeaudit.db import cache
from treeaudit.db import compare as compare_db
from treeaudit.db import scans as scans_db
from treeaudit.db.scans import display
from treeaudit.scanner.models import ScanStatus

FOLDERS_PER_PAGE = 50
FILES_PER_PAGE = 100
CACHE_VERSION = "2"
"""Bump when the statuses or their rules change (invalidates cached comparisons)."""

LABELS = {
    Status.ONLY_A: "Seulement dans A",
    Status.ONLY_B: "Seulement dans B",
    Status.MOVED: "Probablement déplacés",
    Status.DIFFERENT: "Taille différente",
    Status.SAME_SIZE: "Même taille, date différente",
    Status.SAME: "Identiques",
}
HINTS = {
    Status.ONLY_A: "absents de B : à copier si B est ta sauvegarde",
    Status.ONLY_B: "absents de A : ajoutés dans B, ou effacés de A depuis",
    Status.MOVED: "même nom, même taille et même date, mais dans un autre dossier de B : "
    "une supposition, le contenu n'a pas été relu",
    Status.DIFFERENT: "le même nom, mais pas le même contenu",
    Status.SAME_SIZE: "probablement identiques : la copie n'a pas gardé les dates, "
    "ou le fichier a changé sans changer de taille",
    Status.SAME: "même taille et même date (le contenu n'a pas été relu)",
}


@dataclass(frozen=True, slots=True)
class Choice:
    """A finished analysis that can be compared."""

    scan_id: int
    where: str
    """Where it was made, its start cut off when long: the end tells two backups apart."""
    started_at: str
    status: str
    files: int


CHOICE_WIDTH = 60


def _tail(text: str) -> str:
    return text if len(text) <= CHOICE_WIDTH else "…" + text[-(CHOICE_WIDTH - 1) :]


def choices(config: AppConfig, conn: sqlite3.Connection) -> list[Choice]:
    """The finished analyses, most recent first."""
    return [
        Choice(
            scan["id"],
            _tail(analysis_where(config, scan)),
            scan["started_at"],
            scan["status"],
            scan["files"],
        )
        for scan in scans_db.list_scans(conn, limit=100)
        if ScanStatus(scan["status"]).is_final
    ]


@dataclass(frozen=True, slots=True)
class Analysis:
    """One of the two analyses, as the user knows it."""

    scan: sqlite3.Row
    title: str
    where: str
    gaps: list[str]
    """Why files may be missing from it (not finished, unreadable, excluded)."""


def _gaps(scan: sqlite3.Row) -> list[str]:
    gaps = []
    if scan["status"] != "complete":
        gaps.append(f"analyse {formats.status(scan['status'])}")
    if scan["errors"]:
        gaps.append(f"{scan['errors']} élément(s) illisible(s)")
    if scan["exclusions"]:
        gaps.append(f"{scan['exclusions']} élément(s) exclu(s)")
    return gaps


def _analysis(config: AppConfig, conn: sqlite3.Connection, scan_id: int) -> Analysis:
    scan = final_scan(conn, scan_id)
    return Analysis(scan, analysis_title(config, scan), analysis_where(config, scan), _gaps(scan))


def pair_of(conn: sqlite3.Connection, a_id: int, b_id: int) -> Pair:
    """Two different finished analyses that recorded something."""
    if a_id == b_id:
        raise InvalidRequestError("choisis deux analyses différentes")
    sides = []
    for scan_id in (a_id, b_id):
        final_scan(conn, scan_id)
        try:
            sides.append(diff.side_of(conn, scan_id))
        except diff.CompareError as exc:
            raise InvalidRequestError(str(exc)) from exc
    return Pair(sides[0], sides[1])


def _cache_key(pair: Pair) -> str:
    return f"compare:{pair.a.scan_id}:{pair.b.scan_id}:{CACHE_VERSION}"


def summary(conn: sqlite3.Connection, pair: Pair) -> Summary:
    """The comparison counted, from the cache when it was already counted."""
    key = _cache_key(pair)
    cached = cache.get(conn, key)
    if cached is not None:
        return Summary(
            totals={Status(s): Total(*t) for s, t in cached["totals"].items()},
            folders={
                Status(s): [FolderGroup(*g) for g in groups]
                for s, groups in cached["folders"].items()
            },
        )
    # Which analyses are counted: one forgotten meanwhile gives its number to
    # the next, and the result must not be kept under it.
    scans = (
        (pair.a.scan_id, str(final_scan(conn, pair.a.scan_id)["started_at"])),
        (pair.b.scan_id, str(final_scan(conn, pair.b.scan_id)["started_at"])),
    )
    compare_db.start_pairs(conn)
    try:
        found = diff.summary(conn, pair, lambda pairs: compare_db.add_pairs(conn, pairs))
        payload = {
            "totals": {s.value: [t.files, t.size] for s, t in found.totals.items()},
            "folders": {
                s.value: [[g.folder_id, g.files, g.size] for g in groups]
                for s, groups in found.folders.items()
            },
        }
        if not compare_db.keep(conn, scans, key, payload):
            raise ConflictError("une des deux analyses a été oubliée pendant la comparaison")
    finally:
        compare_db.drop_pairs(conn)
    return found


def moves(conn: sqlite3.Connection, pair: Pair) -> compare_db.StoredMoves:
    """The files probably moved, as kept with the summary (count it first)."""
    return compare_db.StoredMoves(conn, pair.a.scan_id, pair.b.scan_id)


def _shown_path(path: bytes) -> str:
    return display(path)[0]


@dataclass(frozen=True, slots=True)
class FolderLine:
    """A folder holding files of the status shown."""

    folder_id: int
    path: str
    """Below the starting folder; "" for the starting folder itself."""
    files: int
    size: int


@dataclass(frozen=True, slots=True)
class FileLine:
    """A file of the folder shown, with what each analysis knows of it."""

    name: str
    a: diff.Seen | None
    b: diff.Seen | None
    moved_to: str | None
    """Probably moved: where B has it, below B's starting folder."""


@dataclass(frozen=True, slots=True)
class FolderDetail:
    """The files of one status in one folder, one page of them."""

    folder_id: int
    path: str
    files: list[FileLine]
    count: int
    page: int
    pages: int


@dataclass(frozen=True, slots=True)
class Comparison:
    """The comparison screen: the bilan, then the folders of one status or
    the files of one of those folders."""

    a: Analysis
    b: Analysis
    totals: dict[Status, Total]
    status: Status
    folders: list[FolderLine]
    folder_count: int
    page: int
    pages: int
    folder: FolderDetail | None


def _pages(count: int, per_page: int, page: int) -> tuple[int, int]:
    pages = max(1, -(-count // per_page))
    return min(page, pages), pages


def _default_status(totals: dict[Status, Total]) -> Status:
    """The first status worth looking at: what is missing, then what differs."""
    for status in (Status.ONLY_A, Status.ONLY_B, Status.DIFFERENT, Status.SAME_SIZE):
        if totals[status].files:
            return status
    return Status.SAME


def _folder_paths(
    conn: sqlite3.Connection, side: diff.Side, groups: list[FolderGroup]
) -> list[FolderLine]:
    lines = []
    for group in groups:
        path = diff.folder_path(conn, side, group.folder_id)
        shown = "" if path is None else _shown_path(path)
        lines.append(FolderLine(group.folder_id, shown, group.files, group.size))
    return lines


def comparison(
    config: AppConfig,
    conn: sqlite3.Connection,
    a_id: int,
    b_id: int,
    *,
    status: Status | None = None,
    folder_id: int | None = None,
    page: int = 1,
) -> Comparison:
    """The comparison screen of A with B; ``page`` pages the folders, or the
    files of ``folder_id`` when one is asked for."""
    pair = pair_of(conn, a_id, b_id)
    a, b = _analysis(config, conn, a_id), _analysis(config, conn, b_id)
    counted = summary(conn, pair)
    status = status or _default_status(counted.totals)
    groups = counted.folders[status]
    holder = pair.holder(status)
    detail = None
    if folder_id is None:
        page, pages = _pages(len(groups), FOLDERS_PER_PAGE, page)
        shown = groups[(page - 1) * FOLDERS_PER_PAGE : page * FOLDERS_PER_PAGE]
    else:
        if not any(g.folder_id == folder_id for g in groups):
            raise NotFoundError("ce dossier n'a pas de fichier dans cette catégorie")
        files = diff.files_in(conn, pair, status, folder_id, moves(conn, pair))
        file_page, file_pages = _pages(len(files), FILES_PER_PAGE, page)
        path = diff.folder_path(conn, holder, folder_id)
        detail = FolderDetail(
            folder_id=folder_id,
            path="" if path is None else _shown_path(path),
            files=[
                FileLine(
                    _shown_path(f.rel_path.rpartition(b"/")[2]),
                    f.a,
                    f.b,
                    None if f.moved_to is None else _shown_path(f.moved_to),
                )
                for f in files[(file_page - 1) * FILES_PER_PAGE : file_page * FILES_PER_PAGE]
            ],
            count=len(files),
            page=file_page,
            pages=file_pages,
        )
        shown, page, pages = [], 1, 1
    return Comparison(
        a=a,
        b=b,
        totals=counted.totals,
        status=status,
        folders=_folder_paths(conn, holder, shown),
        folder_count=len(groups),
        page=page,
        pages=pages,
        folder=detail,
    )
