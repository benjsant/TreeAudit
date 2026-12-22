"""The original bytes of an image of an analysis, read safely to be shown
(D-046): never through a link, never another file than the one indexed."""

from __future__ import annotations

import sqlite3

from treeaudit.app.errors import (
    AppError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    UnavailableError,
)
from treeaudit.app.session import Session
from treeaudit.db import scans as scans_db
from treeaudit.db.connection import from_sqlite_int
from treeaudit.duplicates.reader import Expected
from treeaudit.duplicates.runner import expected_root_of
from treeaudit.preview.images import (
    Image,
    PreviewError,
    RootUnavailableError,
    previewable,
    read_image,
)


def entry_image(session: Session, conn: sqlite3.Connection, scan_id: int, entry_id: int) -> Image:
    """An image of the analysis, as it is on the disk now if it did not change.

    The whole folder unavailable (disk unplugged, refused, changed) is
    UnavailableError, one file ConflictError: the similar images screen stops
    on the first, and only records the second (audit of 2026-11-25)."""
    scan = scans_db.get_scan(conn, scan_id)
    if scan is None:
        raise NotFoundError("scan inconnu")
    row = conn.execute(
        "SELECT rel_path, kind, extension, size, mtime_ns, dev, ino FROM entry "
        "WHERE scan_id = ? AND entry_id = ?",
        (scan_id, entry_id),
    ).fetchone()
    if row is None:
        raise NotFoundError("élément inconnu")
    if not previewable(row["kind"], row["extension"], row["size"]):
        raise InvalidRequestError("pas d'aperçu pour cet élément")
    try:
        root = session.accepted_root(scan["root_id"]).root
    except AppError as exc:
        raise UnavailableError(f"dossier indisponible : {exc}") from exc
    if root.path != scan["root_path"]:
        raise UnavailableError("dossier indisponible : la racine a changé depuis l'analyse")
    expected = Expected(
        dev=from_sqlite_int(row["dev"]),
        ino=from_sqlite_int(row["ino"]),
        size=row["size"],
        mtime_ns=row["mtime_ns"],
    )
    try:
        return read_image(
            root.path,
            expected_root_of(conn, scan, root.path),
            bytes(row["rel_path"]),
            expected,
            private_paths=root.private_paths,
        )
    except RootUnavailableError as exc:
        raise UnavailableError(f"dossier indisponible : {exc}") from exc
    except (PreviewError, OSError) as exc:
        raise ConflictError(str(exc) or "aperçu impossible") from exc
