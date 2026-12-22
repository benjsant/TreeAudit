"""Starting a background job, after the checks every interface needs: the
folder is offered, the analysis exists, nothing else runs (app.jobs)."""

from __future__ import annotations

import os
import sqlite3

from treeaudit.app.analyses import final_scan
from treeaudit.app.errors import ConflictError, InvalidRequestError, NotFoundError
from treeaudit.app.jobs import Job, JobError
from treeaudit.app.session import Session
from treeaudit.db import scans as scans_db
from treeaudit.db.connection import from_sqlite_int
from treeaudit.scanner.walker import SubpathError

BUSY_MESSAGE = "une tâche est en cours : attends sa fin ou annule-la"


def start_scan(session: Session, root_id: str, subpath: str) -> Job:
    """Analyse a root offered now, or one of its sub-folders."""
    session.accepted_root(root_id)
    try:
        return session.jobs.start_scan(root_id, subpath)
    except SubpathError as exc:
        raise InvalidRequestError("sous-dossier invalide") from exc
    except JobError as exc:
        raise ConflictError(str(exc)) from exc


def start_dupes(session: Session, conn: sqlite3.Connection, scan_id: int, *, micro: bool) -> Job:
    """Search for duplicates (or small ones, D-026) in a recorded analysis."""
    if scans_db.get_scan(conn, scan_id) is None:
        raise NotFoundError("scan inconnu")
    try:
        return session.jobs.start_dupes(scan_id, micro=micro)
    except JobError as exc:
        raise ConflictError(str(exc)) from exc


def check_photo_dates(conn: sqlite3.Connection, scan_id: int, folder_id: int) -> None:
    """The dates can be read below this folder: a finished analysis, a folder of it."""
    final_scan(conn, scan_id)
    row = conn.execute(
        "SELECT kind FROM entry WHERE scan_id = ? AND entry_id = ?", (scan_id, folder_id)
    ).fetchone()
    if row is None or row["kind"] != "dir":
        raise NotFoundError("dossier inconnu")


def start_photo_dates(
    session: Session,
    conn: sqlite3.Connection,
    scan_id: int,
    folder_id: int,
    *,
    return_to: str | None = None,
) -> Job:
    """Read the dates the photos below a folder were taken (D-071).
    ``return_to``: see Job."""
    check_photo_dates(conn, scan_id, folder_id)
    try:
        return session.jobs.start_photo_dates(scan_id, folder_id, return_to=return_to)
    except JobError as exc:
        raise ConflictError(str(exc)) from exc


def _archive_enabled(session: Session) -> None:
    status = session.archive_status
    if not status.enabled:
        raise ConflictError(f"archivage indisponible : {status.message}")


def _start_archive(
    session: Session, root_id: str, subpath: str, expected: tuple[int, int] | None = None
) -> Job:
    try:
        return session.jobs.start_archive(root_id, subpath, expected_folder=expected)
    except SubpathError as exc:
        raise InvalidRequestError("sous-dossier invalide") from exc
    except JobError as exc:
        raise ConflictError(str(exc)) from exc


def start_archive(session: Session, root_id: str, subpath: str) -> Job:
    """Archive a folder chosen in the folder picker (its name is valid UTF-8)."""
    _archive_enabled(session)
    session.accepted_root(root_id)
    return _start_archive(session, root_id, subpath)


def start_archive_of_entry(
    session: Session, conn: sqlite3.Connection, scan_id: int, entry_id: int
) -> Job:
    """Archive a folder seen in an analysis. Its raw name comes from the index,
    so folders whose name is not valid UTF-8 can be archived too (D-014); its
    identity too, checked again before reading (D-032)."""
    _archive_enabled(session)
    scan = scans_db.get_scan(conn, scan_id)
    row = conn.execute(
        "SELECT rel_path, kind, dev, ino FROM entry WHERE scan_id = ? AND entry_id = ?",
        (scan_id, entry_id),
    ).fetchone()
    if scan is None or row is None:
        raise NotFoundError("dossier inconnu")
    if row["kind"] != "dir":
        raise InvalidRequestError("seuls les dossiers peuvent être archivés")
    status = session.accepted_root(scan["root_id"])
    if scan["root_path"] != status.root.path:
        raise ConflictError("cette analyse a été faite sur un autre dossier : relance-la")
    subpath = os.fsdecode(bytes(row["rel_path"]))
    expected = (from_sqlite_int(row["dev"]), from_sqlite_int(row["ino"]))
    return _start_archive(session, scan["root_id"], subpath, expected)


def start_compact(session: Session) -> Job:
    """Give the index's free space back to the disk (D-043)."""
    try:
        return session.jobs.start_compact()
    except JobError as exc:
        raise ConflictError(str(exc)) from exc


def forget_scan(session: Session, conn: sqlite3.Connection, scan_id: int) -> None:
    """Erase what TreeAudit recorded for an analysis (D-043): its index, its
    duplicate analyses, its summaries. Never a file of the analysed folder."""
    job = session.jobs.current
    if job is not None and job.running:
        raise ConflictError(BUSY_MESSAGE)
    if not scans_db.forget_scan(conn, scan_id):
        raise NotFoundError("analyse inconnue")
