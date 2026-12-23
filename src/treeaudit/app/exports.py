"""Local exports (JSON, CSV, Ranger scripts) of scans, cleanup findings,
duplicates and searches: their name and their content, whatever the
interface hands them over (a download, a file saved from a window).

CSV cells are protected against formula injection: a file name such as
``=HYPERLINK(...)`` or ``+cmd|...`` would otherwise run as a formula when the
file is opened in a spreadsheet. Such cells are prefixed with an apostrophe.

Scripts are written, never run by TreeAudit (D-025, D-041).
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from treeaudit import __version__
from treeaudit.app.analyses import get_scan, root_display
from treeaudit.app.compare import moves as compare_moves
from treeaudit.app.compare import pair_of
from treeaudit.app.compare import summary as compare_summary
from treeaudit.app.errors import InvalidRequestError, NotFoundError
from treeaudit.compare import diff
from treeaudit.core.config import AppConfig
from treeaudit.db import dupes as dupes_db
from treeaudit.db import nodes as nodes_db
from treeaudit.db import scans as scans_db
from treeaudit.db.connection import connect
from treeaudit.db.scans import display
from treeaudit.duplicates.groups import GroupReport, load_groups
from treeaudit.filters.search import Sort, search
from treeaudit.filters.spec import FilterError, FilterSpec, compile_filter, describe
from treeaudit.organize.adjustments import AdjustmentError, Adjustments
from treeaudit.organize.plan import PlanTooLargeError, make_plan
from treeaudit.organize.script import tidy_script, undo_script
from treeaudit.parasites.cached import parasite_findings
from treeaudit.parasites.detect import Finding
from treeaudit.shellcmd import host_path, safe_root

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
MAX_SEARCH_EXPORT = 100_000
SEARCH_EXPORT_TIME_BUDGET = 60.0
CSV_BATCH = 2000
CSV = "text/csv; charset=utf-8"
JSON = "application/json"
SCRIPT = "text/x-shellscript; charset=utf-8"


@dataclass(frozen=True, slots=True)
class Export:
    """A file to hand over: its name (integers and fixed words only), its
    type, and its text, whole or in pieces as it is written (a CSV of
    millions of rows never sits in memory)."""

    filename: str
    media_type: str
    body: str | Iterator[str]


def csv_cell(value: Any) -> Any:
    """Neutralise values a spreadsheet would interpret as a formula."""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def csv_lines(header: Sequence[str], rows: Iterable[Sequence[Any]]) -> Iterator[str]:
    """CSV text in batches: one chunk per row made streaming 150 000 rows take 25 s."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    pending = 0
    for row in rows:
        writer.writerow([csv_cell(value) for value in row])
        pending += 1
        if pending >= CSV_BATCH:
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()
            pending = 0
    yield buffer.getvalue()


def _csv(filename: str, header: Sequence[str], rows: Iterable[Sequence[Any]]) -> Export:
    return Export(filename, CSV, csv_lines(header, rows))


def _json(filename: str, payload: dict[str, Any]) -> Export:
    payload = {"treeaudit_version": __version__, **payload}
    return Export(filename, JSON, json.dumps(payload, ensure_ascii=False, indent=2))


def scan_json(conn: sqlite3.Connection, scan_id: int) -> Export:
    """A scan's summary: its record (without the root's path on this
    machine), extensions, biggest folders, errors and exclusions."""
    scan = get_scan(conn, scan_id)
    return _json(
        f"treeaudit-scan{scan_id}.json",
        {
            "scan": {k: scan[k] for k in scan.keys() if k != "root_path"},  # noqa: SIM118
            "extensions": [
                {"extension": e.extension, "files": e.files, "logical_size": e.logical_size}
                for e in scans_db.top_extensions(conn, scan_id, limit=100)
            ],
            "largest_dirs": [
                {
                    "path": d.rel_path_display,
                    "files": d.files,
                    "dirs": d.dirs,
                    "allocated_size": d.allocated_size,
                }
                for d in scans_db.largest_dirs(conn, scan_id, limit=100)
            ],
            "errors": [dict(row) for row in scans_db.list_errors(conn, scan_id, limit=10_000)],
            "exclusions": [
                dict(row) for row in scans_db.list_exclusions(conn, scan_id, limit=10_000)
            ],
        },
    )


def entries_csv(conn: sqlite3.Connection, data_dir: str, scan_id: int) -> Export:
    """Every entry of a scan, paths relative to the root, read as it is
    written: on its own connection, the caller's may be closed before the end."""
    get_scan(conn, scan_id)

    def rows() -> Iterator[Sequence[Any]]:
        stream = connect(data_dir)
        try:
            yield from stream.execute(
                "SELECT rel_path_display, kind, extension, size, allocated_size, mtime_ns "
                "FROM entry WHERE scan_id = ? ORDER BY entry_id",
                (scan_id,),
            )
        finally:
            stream.close()

    header = ["path", "kind", "extension", "size", "allocated_size", "mtime_ns"]
    return _csv(f"treeaudit-scan{scan_id}-entries.csv", header, rows())


def compare_csv(conn: sqlite3.Connection, data_dir: str, a_id: int, b_id: int) -> Export:
    """Every compared path of two analyses (D-079), below their starting
    folders, with its status and what each analysis knows of it; for a file
    probably moved, where B has it."""
    pair = pair_of(conn, a_id, b_id)
    compare_summary(conn, pair)  # counted once: the files probably moved are kept with it

    def rows() -> Iterator[Sequence[Any]]:
        stream = connect(data_dir)
        try:
            for found in diff.all_files(stream, pair, compare_moves(stream, pair)):
                a, b = found.a, found.b
                yield (
                    display(found.rel_path)[0],
                    found.status.value,
                    None if a is None else a.size,
                    None if a is None else a.mtime_ns,
                    None if b is None else b.size,
                    None if b is None else b.mtime_ns,
                    None if found.moved_to is None else display(found.moved_to)[0],
                )
        finally:
            stream.close()

    header = ["path", "status", "size_a", "mtime_ns_a", "size_b", "mtime_ns_b", "moved_to"]
    return _csv(f"treeaudit-compare{a_id}-{b_id}.csv", header, rows())


def _findings(conn: sqlite3.Connection, scan_id: int, min_confidence: int) -> list[Finding]:
    get_scan(conn, scan_id)
    return parasite_findings(conn, scan_id, min_confidence=min_confidence)


def parasites_csv(conn: sqlite3.Connection, scan_id: int, min_confidence: int) -> Export:
    """The cleanup findings, numbered as on their screen."""
    rows = (
        (
            f.number,
            f.band.value,
            f.confidence,
            f.rule.id,
            f.rule.label,
            f.rel_path_display,
            f.allocated_size,
            "; ".join(r.evidence.label for r in f.evidence if r.matched),
        )
        for f in _findings(conn, scan_id, min_confidence)
    )
    header = ["number", "band", "confidence", "rule", "label", "path", "size", "evidence"]
    return _csv(f"treeaudit-scan{scan_id}-parasites.csv", header, rows)


def parasites_json(conn: sqlite3.Connection, scan_id: int, min_confidence: int) -> Export:
    """The cleanup findings with every clue, found or not."""
    findings = _findings(conn, scan_id, min_confidence)
    return _json(
        f"treeaudit-scan{scan_id}-parasites.json",
        {
            "scan_id": scan_id,
            "min_confidence": min_confidence,
            "findings": [
                {
                    "number": f.number,
                    "band": f.band.value,
                    "confidence": f.confidence,
                    "rule": f.rule.id,
                    "label": f.rule.label,
                    "path": f.rel_path_display,
                    "size": f.allocated_size,
                    "evidence": [
                        {"label": r.evidence.label, "weight": r.evidence.weight, "found": r.matched}
                        for r in f.evidence
                    ],
                }
                for f in findings
            ],
        },
    )


def _groups(conn: sqlite3.Connection, run_id: int) -> GroupReport:
    if dupes_db.get_run(conn, run_id) is None:
        raise NotFoundError("analyse inconnue")
    return load_groups(conn, run_id)


def dupes_csv(conn: sqlite3.Connection, run_id: int) -> Export:
    """One line per copy: its group, digest, and whether it is kept or removable."""
    report = _groups(conn, run_id)

    def rows() -> Iterator[Sequence[Any]]:
        for group in report.groups:
            kept = {c.entry_id for c in group.keep}
            for copy in group.copies:
                yield (
                    group.number,
                    group.size,
                    group.digest.hex() if group.digest else "",
                    copy.rel_path_display,
                    "keep" if copy.entry_id in kept else "remove",
                    copy.protection or "",
                )

    header = ["group", "size", "sha256", "path", "suggestion", "protection"]
    return _csv(f"treeaudit-dupes{run_id}.csv", header, rows())


def dupes_json(conn: sqlite3.Connection, run_id: int) -> Export:
    """The duplicate groups of a run, with why each copy is kept."""
    report = _groups(conn, run_id)
    return _json(
        f"treeaudit-dupes{run_id}.json",
        {
            "run_id": run_id,
            "micro": report.micro,
            "protected_copies": report.protected_copies,
            "hardlinked_inodes": report.hardlinked_inodes,
            "groups": [
                {
                    "number": g.number,
                    "size": g.size,
                    "sha256": g.digest.hex() if g.digest else None,
                    "empty_files_zone": g.zone,
                    "recoverable": g.recoverable,
                    "keep_reasons": list(g.keep_reasons),
                    "copies": [
                        {
                            "path": c.rel_path_display,
                            "keep": c in g.keep,
                            "protection": c.protection,
                        }
                        for c in g.copies
                    ],
                }
                for g in report.groups
            ],
        },
    )


def search_csv(conn: sqlite3.Connection, scan_id: int, spec: FilterSpec, sort: Sort) -> Export:
    """The results of a search, up to MAX_SEARCH_EXPORT, with notes when the
    result is partial or cut."""
    get_scan(conn, scan_id)
    try:
        compiled = compile_filter(spec)
    except FilterError as exc:
        raise InvalidRequestError(str(exc)) from exc
    result = search(
        conn,
        scan_id,
        compiled,
        limit=MAX_SEARCH_EXPORT,
        sort=sort,
        time_budget=SEARCH_EXPORT_TIME_BUDGET,
    )
    rows: list[Sequence[Any]] = [
        (m.rel_path_display, m.kind, m.size, m.mtime_ns) for m in result.examples
    ]
    notes = [("# filtre", describe(spec))]
    if result.partial_reason:
        notes.append(("# résultat partiel", result.partial_reason))
    if result.total > len(result.examples):
        notes.append(("# tronqué", f"{len(result.examples)} sur {result.total}"))
    return _csv(
        f"treeaudit-scan{scan_id}-search.csv",
        ["path", "kind", "size", "mtime_ns"],
        [*rows, *[(a, b, "", "") for a, b in notes]],
    )


def organize_script(
    conn: sqlite3.Connection,
    config: AppConfig,
    scan_id: int,
    folder_id: int | None,
    adjustments: Adjustments | AdjustmentError,
    *,
    undo: bool = False,
) -> Export:
    """The tidying script of a folder (D-041), or the one undoing it. Both
    must be asked with the same adjustments: built from the same plan, undoing
    then matches tidying. ``adjustments``: the user's, or why they were refused."""
    scan = get_scan(conn, scan_id)
    node = (
        nodes_db.start_node(conn, scan_id)
        if folder_id is None
        else nodes_db.get_node(conn, scan_id, folder_id)
    )
    if node is None or node.kind != "dir":
        raise NotFoundError("dossier inconnu")
    folder = host_path(root_display(config, scan), node.rel_path)
    if not safe_root(folder):
        raise InvalidRequestError("chemin du dossier impossible à écrire sans ambiguïté")
    try:
        if isinstance(adjustments, AdjustmentError):
            raise adjustments
        plan = make_plan(conn, scan_id, node.entry_id, adjustments)
    except AdjustmentError as exc:
        raise InvalidRequestError(f"ajustement refusé : {exc}") from exc
    except PlanTooLargeError as exc:
        raise InvalidRequestError("dossier trop grand : choisir un sous-dossier") from exc
    meta: dict[str, Any] = {
        "title": f"rangement de {folder}",
        "scan_id": scan_id,
        "date": str(scan["started_at"])[:10],
    }
    entry = node.entry_id
    if undo:
        return Export(
            f"treeaudit-annuler-rangement-{scan_id}-{entry}.sh",
            SCRIPT,
            undo_script(plan, folder, **meta),
        )
    return Export(
        f"treeaudit-ranger-{scan_id}-{entry}.sh", SCRIPT, tidy_script(plan, folder, **meta)
    )
