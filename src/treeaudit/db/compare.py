"""Files paired as probably moved by a comparison of two analyses (D-079).

While a comparison is counted, its pairs go to a temporary table of the
connection (SQLite's temporary folder, inside the data folder). Once
counted, they are kept in ``compare_move`` together with the summary, in one
short transaction that first checks both analyses are still the ones
compared: one may have been forgotten meanwhile, and its number given to a
new analysis. The pairs are then read file by file, never all at once.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Any

from treeaudit.db import cache


def start_pairs(conn: sqlite3.Connection) -> None:
    """An empty temporary table for the pairs of the comparison being counted."""
    conn.execute("DROP TABLE IF EXISTS temp.compare_pairs")
    conn.execute(
        "CREATE TABLE temp.compare_pairs (a_entry INTEGER PRIMARY KEY, b_entry INTEGER NOT NULL)"
    )


def add_pairs(conn: sqlite3.Connection, pairs: Sequence[tuple[int, int]]) -> None:
    """Note pairs (A's entry, B's entry) of the comparison being counted."""
    conn.executemany("INSERT INTO temp.compare_pairs VALUES (?, ?)", pairs)


def drop_pairs(conn: sqlite3.Connection) -> None:
    """Forget the temporary pairs (kept or not)."""
    conn.execute("DROP TABLE IF EXISTS temp.compare_pairs")


def keep(
    conn: sqlite3.Connection,
    scans: tuple[tuple[int, str], tuple[int, str]],
    key: str,
    summary: dict[str, Any],
) -> bool:
    """Keep the noted pairs and the summary of the comparison of A with B,
    given as (id, started_at) each. False, and nothing kept, if either
    analysis is no longer the one that was compared."""
    (a_scan, a_started), (b_scan, b_started) = scans
    conn.execute("BEGIN IMMEDIATE")
    try:
        found = conn.execute(
            "SELECT count(*) FROM scan WHERE (id = ? AND started_at = ?) "
            "OR (id = ? AND started_at = ?)",
            (a_scan, a_started, b_scan, b_started),
        ).fetchone()[0]
        if found != 2:
            conn.execute("ROLLBACK")
            return False
        conn.execute("DELETE FROM compare_move WHERE a_scan = ? AND b_scan = ?", (a_scan, b_scan))
        conn.execute(
            "INSERT INTO compare_move (a_scan, b_scan, a_entry, b_entry) "
            "SELECT ?, ?, a_entry, b_entry FROM temp.compare_pairs",
            (a_scan, b_scan),
        )
        cache.put(conn, key, summary)
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return True


class StoredMoves:
    """The pairs kept for the comparison of A with B, read one at a time."""

    def __init__(self, conn: sqlite3.Connection, a_scan: int, b_scan: int) -> None:
        self._conn = conn
        self._scans = (a_scan, b_scan)

    def partner(self, a_entry: int) -> int | None:
        """B's file paired with a file of A, if any."""
        row = self._conn.execute(
            "SELECT b_entry FROM compare_move WHERE a_scan = ? AND b_scan = ? AND a_entry = ?",
            (*self._scans, a_entry),
        ).fetchone()
        return None if row is None else int(row[0])

    def is_paired_b(self, b_entry: int) -> bool:
        """Whether a file of B is paired with a file of A."""
        row = self._conn.execute(
            "SELECT 1 FROM compare_move WHERE a_scan = ? AND b_scan = ? AND b_entry = ?",
            (*self._scans, b_entry),
        ).fetchone()
        return row is not None
