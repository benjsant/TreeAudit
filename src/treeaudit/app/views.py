"""What each screen shows, read from the index and the session (D-075).

Plain objects, whatever the interface: the web pages render them as HTML, a
window will show them in its own widgets. Paging through a list, the address
of a page and its messages for a missing analysis stay with the interface.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass

from treeaudit.app.analyses import analysis_title, analysis_where
from treeaudit.app.session import Session
from treeaudit.app.summaries import dupes_summary, parasites_summary
from treeaudit.core.config import RootConfig
from treeaudit.core.datadir import index_size
from treeaudit.db import dupes as dupes_db
from treeaudit.db import nodes as nodes_db
from treeaudit.db import scans as scans_db
from treeaudit.db.nodes import Node
from treeaudit.db.scans import ExtensionStat
from treeaudit.duplicates.groups import GroupReport, load_groups
from treeaudit.duplicates.reader import GONE_MESSAGE
from treeaudit.filters.search import SearchResult, Sort, search
from treeaudit.filters.spec import FilterSpec, compile_filter, describe
from treeaudit.parasites.cached import parasite_findings
from treeaudit.parasites.commands import recreate_command
from treeaudit.parasites.detect import Band, Finding
from treeaudit.projects.detect import PROJECT, SOFTWARE, Found, find_projects
from treeaudit.roots.registry import RootStatus
from treeaudit.roots.validation import REASON_MESSAGES, RejectReason
from treeaudit.similar import trees as similar_trees

# --- home --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AnalysisLine:
    """One recorded analysis on the home screen."""

    scan: sqlite3.Row
    title: str
    where: str
    available: bool
    """Its folder is offered right now (its disk is plugged in, accepted)."""


@dataclass(frozen=True, slots=True)
class RefusedRoot:
    """A declared folder that cannot be analysed, and why."""

    label: str
    message: str


@dataclass(frozen=True, slots=True)
class Home:
    """The home screen: the analyses, the folders refused, the index."""

    analyses: list[AnalysisLine]
    refused: list[RefusedRoot]
    can_analyse: bool
    index_size: int
    can_compact: bool
    """Nothing to compact on a fresh install; after forgetting the last
    analysis, its free pages are what compacting gives back."""


def _free_pages(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA freelist_count").fetchone()
    return int(row[0]) if row is not None else 0


def home(session: Session, conn: sqlite3.Connection) -> Home:
    """The home screen. The roots are checked again first: a disk may have
    been plugged in."""
    session.refresh_roots()
    config, statuses = session.config, session.statuses
    analyses = [
        AnalysisLine(
            scan=scan,
            title=analysis_title(config, scan),
            where=analysis_where(config, scan),
            available=statuses.get(scan["root_id"]) is not None
            and statuses[scan["root_id"]].accepted,
        )
        for scan in scans_db.list_scans(conn, limit=100)
    ]
    return Home(
        analyses=analyses,
        refused=[
            RefusedRoot(s.root.label, REASON_MESSAGES[s.reason])
            for s in statuses.values()
            # Not mounted in the container = not configured: nothing to report.
            if s.reason is not None
            and s.reason is not RejectReason.NOT_MOUNTED
            and not s.root.external
        ],
        can_analyse=any(s.accepted for s in statuses.values()) or session.external_enabled,
        index_size=index_size(config.data_dir),
        can_compact=bool(analyses) or _free_pages(conn) > 0,
    )


# --- what to analyse ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DiskCard:
    """An accepted disk or folder, with its disk's usage when known."""

    root: RootConfig
    total: int | None
    used: int | None


@dataclass(frozen=True, slots=True)
class RefusedDisk:
    """A disk not offered, and why."""

    name: str
    message: str


@dataclass(frozen=True, slots=True)
class RootChoices:
    """What can be analysed now, by kind, and the disks refused."""

    roots: list[RootStatus]
    """The declared folders (not the detected ones)."""
    home: list[DiskCard]
    internal: list[DiskCard]
    disks: list[DiskCard]
    refused_disks: list[RefusedDisk]


def disk_card(root: RootConfig) -> DiskCard:
    """An accepted disk or folder with its disk's usage (statvfs, metadata only)."""
    try:
        st = os.statvfs(root.path)
    except OSError:
        return DiskCard(root, None, None)
    total = st.f_blocks * st.f_frsize
    return DiskCard(root, total, total - st.f_bfree * st.f_frsize)


def root_choices(session: Session) -> RootChoices:
    """The roots accepted at the last look, and the disks refused: on the
    host, or again in the container."""
    statuses = session.statuses.values()
    accepted = [s for s in statuses if s.accepted]
    refused = [
        RefusedDisk(disk.name, disk.message or "")
        for disk in session.external_disks
        if not disk.accepted
    ]
    refused += [
        RefusedDisk(s.root.label, REASON_MESSAGES[s.reason])
        for s in statuses
        if s.root.external and s.reason is not None
    ]
    return RootChoices(
        roots=[s for s in accepted if not s.root.detected],
        home=[disk_card(s.root) for s in accepted if s.root.personal],
        internal=[disk_card(s.root) for s in accepted if s.root.internal],
        disks=[disk_card(s.root) for s in accepted if s.root.external and not s.root.internal],
        refused_disks=refused,
    )


# --- the summary of an analysis -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DupesLine:
    """A search for duplicates, whatever its state, and what it found."""

    run: sqlite3.Row
    groups: int
    removable: int
    recoverable: int


@dataclass(frozen=True, slots=True)
class Overview:
    """The summary: what to clean, duplicates, where the space goes."""

    start: Node | None
    biggest: list[Node]
    safe_count: int
    safe_size: int
    check_count: int
    check_size: int
    dupes: DupesLine | None
    micro: DupesLine | None
    extensions: list[ExtensionStat]
    errors: list[sqlite3.Row]
    exclusions: list[sqlite3.Row]


def _dupes_line(conn: sqlite3.Connection, scan_id: int, *, micro: bool) -> DupesLine | None:
    # Whatever its state: the summary tells a running or failed search too.
    run = dupes_db.latest_run(conn, scan_id, micro=micro, finished_only=False)
    if run is None:
        return None
    return DupesLine(run=run, **dupes_summary(conn, run["id"]))


def overview(conn: sqlite3.Connection, scan_id: int) -> Overview:
    """The summary of a recorded analysis."""
    start = nodes_db.start_node(conn, scan_id)
    biggest = nodes_db.children(conn, scan_id, start.entry_id, limit=5)[0] if start else []
    parasites = parasites_summary(conn, scan_id)
    return Overview(
        start=start,
        biggest=biggest,
        safe_count=parasites["safe_count"],
        safe_size=parasites["safe_size"],
        check_count=parasites["check_count"],
        check_size=parasites["check_size"],
        dupes=_dupes_line(conn, scan_id, micro=False),
        micro=_dupes_line(conn, scan_id, micro=True),
        extensions=scans_db.top_extensions(conn, scan_id, limit=15),
        errors=scans_db.list_errors(conn, scan_id, limit=50),
        exclusions=scans_db.list_exclusions(conn, scan_id, limit=50),
    )


# --- projects and software ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ProjectsView:
    """Projects and software (D-044): inventory, old projects, recreatable space."""

    found: list[Found]
    counts: dict[str, int]
    """PROJECT and SOFTWARE -> how many, whatever is shown."""
    recreatable_size: int
    recreate: dict[int, str | None]
    """Finding number -> the command building it back, when known."""


def projects_view(
    conn: sqlite3.Connection,
    scan_id: int,
    display: str,
    *,
    group: str | None = None,
    oldest_first: bool = False,
) -> ProjectsView:
    """The projects and software of an analysis, only one ``group`` (PROJECT
    or SOFTWARE) if given; biggest first, or the oldest first (unknown dates
    last). ``display``: the root as the user knows it, for the commands."""
    found = find_projects(conn, scan_id)
    shown = [f for f in found if group is None or f.group == group]
    if oldest_first:
        shown.sort(key=lambda f: (f.last_change_ns is None, f.last_change_ns or 0))
    return ProjectsView(
        found=shown,
        counts={g: sum(f.group == g for f in found) for g in (PROJECT, SOFTWARE)},
        recreatable_size=sum(f.recreatable_size for f in found),
        recreate={
            finding.number: recreate_command(finding, display)
            for f in found
            for finding in f.recreatable
        },
    )


# --- what to clean ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CleanupRow:
    """A cleanup finding and, when known, how to build it back."""

    finding: Finding
    recreate: str | None


@dataclass(frozen=True, slots=True)
class CleanupView:
    """« À nettoyer »: the findings by band of confidence."""

    safe: list[CleanupRow]
    check: list[CleanupRow]
    doubt: list[CleanupRow]


def cleanup_view(
    conn: sqlite3.Connection, scan_id: int, display: str, *, min_confidence: int
) -> CleanupView:
    """The cleanup findings above a confidence threshold."""
    rows = [
        CleanupRow(f, recreate_command(f, display))
        for f in parasite_findings(conn, scan_id, min_confidence=min_confidence)
    ]
    return CleanupView(
        safe=[r for r in rows if r.finding.band is Band.GREEN],
        check=[r for r in rows if r.finding.band is Band.ORANGE],
        doubt=[r for r in rows if r.finding.band is Band.RED],
    )


@dataclass(frozen=True, slots=True)
class SimilarNote:
    """What the similar folders screens say before any comparison: the
    searches for duplicates done, or to do."""

    run: sqlite3.Row | None
    micro: similar_trees.Run | None


def similar_note(conn: sqlite3.Connection, scan_id: int) -> SimilarNote:
    """The searches the similar folders are found from."""
    return SimilarNote(
        run=dupes_db.latest_run(conn, scan_id, micro=False),
        micro=similar_trees.latest_run(conn, scan_id, micro=True),
    )


# --- duplicates ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DupesView:
    """The groups of a search for duplicates, and what it could not read."""

    report: GroupReport
    removable: int
    recoverable: int
    errors: list[sqlite3.Row]
    gone: str | None
    """A search stopped by a disk unplugged (D-074); never an internal message."""


def dupes_view(conn: sqlite3.Connection, run: sqlite3.Row) -> DupesView:
    """The groups of a recorded search, with the copy suggested for keeping."""
    report = load_groups(conn, run["id"])
    return DupesView(
        report=report,
        removable=sum(len(g.removable) for g in report.groups),
        recoverable=sum(g.recoverable for g in report.groups),
        errors=dupes_db.list_errors(conn, run["id"], limit=50),
        gone=GONE_MESSAGE if run["failure"] == GONE_MESSAGE else None,
    )


# --- search -------------------------------------------------------------------------------------

SEARCH_TIME_BUDGET = 30.0
"""Seconds a search may take before it stops and says so."""


@dataclass(frozen=True, slots=True)
class SearchView:
    """A search: what was asked, in words, and what was found."""

    description: str
    result: SearchResult


def run_search(
    conn: sqlite3.Connection, scan_id: int, spec: FilterSpec, *, limit: int, sort: Sort
) -> SearchView:
    """Search the index of an analysis. A bad criterion (a regex that does
    not compile...) raises FilterError, its message written for the user."""
    compiled = compile_filter(spec)
    description = describe(spec)
    return SearchView(
        description=description,
        result=search(
            conn, scan_id, compiled, limit=limit, sort=sort, time_budget=SEARCH_TIME_BUDGET
        ),
    )
