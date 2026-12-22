"""An analysis as the user knows it: where it was made, whether it is finished."""

from __future__ import annotations

import sqlite3

from treeaudit.app.errors import ConflictError, NotFoundError
from treeaudit.core.config import AppConfig
from treeaudit.db import scans as scans_db


def root_display(config: AppConfig, scan: sqlite3.Row) -> str:
    """The root of a scan as the user knows it, to write in commands; the
    recorded path if the root is no longer configured."""
    root = config.get_root(scan["root_id"])
    return root.shown_path if root is not None else str(scan["root_path"])


def get_scan(conn: sqlite3.Connection, scan_id: int) -> sqlite3.Row:
    """A recorded analysis, whatever its state."""
    scan = scans_db.get_scan(conn, scan_id)
    if scan is None:
        raise NotFoundError("scan inconnu")
    return scan


def final_scan(conn: sqlite3.Connection, scan_id: int) -> sqlite3.Row:
    """A recorded analysis that is no longer running: its index is complete
    as far as it goes, and can be worked on."""
    scan = get_scan(conn, scan_id)
    if scan["status"] in ("pending", "running"):
        raise ConflictError("l'analyse n'est pas terminée")
    return scan
