"""The application layer on its own (D-075): the commands TreeAudit proposes,
asked for without any web server, and its refusals in words for the user."""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from treeaudit.app import commands
from treeaudit.app.analyses import final_scan, root_display
from treeaudit.app.errors import ConflictError, InvalidRequestError, NotFoundError
from treeaudit.core.config import AppConfig, RootConfig
from treeaudit.db.connection import connect_memory
from treeaudit.duplicates.runner import DupOptions, run_duplicates
from treeaudit.parasites.cached import parasite_findings
from treeaudit.roots.mountinfo import MountTable
from treeaudit.roots.validation import ValidationContext
from treeaudit.scanner.models import ScanStatus
from treeaudit.scanner.runner import ScanRequest, run_scan
from treeaudit.shellcmd import Action

DISPLAY = "/media/My Disk"


def touch(path: Path, content: bytes = b"") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    connection = connect_memory()
    yield connection
    connection.close()


@pytest.fixture
def setup(
    tmp_path: Path, conn: sqlite3.Connection, data_disk_table: Callable[..., MountTable]
) -> tuple[AppConfig, int, int]:
    """An analysis of a small folder (one Node.js project, two identical
    files) and its search for duplicates: the configuration, scan and run ids."""
    root = tmp_path / "root"
    same = os.urandom(4096)
    touch(root / "photos" / "a.jpg", same)
    touch(root / "photos" / "b.jpg", same)
    touch(root / "app" / "package.json", b"{}")
    touch(root / "app" / "node_modules" / "dep" / "index.js", b"x")
    root_config = RootConfig(id="main", path=str(root), label="main", display_path=DISPLAY)
    config = AppConfig(data_dir=str(tmp_path / "data"), roots=(root_config,))
    ctx = ValidationContext(mounts=data_disk_table(str(tmp_path)))
    scan = run_scan(conn, ScanRequest(root=root_config), ctx=ctx, cancel=threading.Event())
    assert scan.status is ScanStatus.COMPLETE
    dupes = run_duplicates(
        conn,
        scan.scan_id,
        root_config,
        ctx=ctx,
        options=DupOptions(),
        cancel=threading.Event(),
    )
    return config, scan.scan_id, dupes.run_id


def entry_id(conn: sqlite3.Connection, scan_id: int, rel_path: bytes) -> int:
    row = conn.execute(
        "SELECT entry_id FROM entry WHERE scan_id = ? AND rel_path = ?", (scan_id, rel_path)
    ).fetchone()
    return int(row["entry_id"])


def test_parasite_command(conn: sqlite3.Connection, setup: tuple[AppConfig, int, int]) -> None:
    config, scan_id, _ = setup
    numbers = [f.number for f in parasite_findings(conn, scan_id, min_confidence=30)]
    assert numbers
    proposal = commands.parasite_command(
        conn, config, scan_id, numbers, Action.TRASH, min_confidence=30
    )
    assert proposal.command.startswith("gio trash -- ")
    assert f"'{DISPLAY}/app/node_modules'" in proposal.command
    assert proposal.count == len(numbers)
    assert proposal.freed is None  # the parasites page shows no figure for it
    with pytest.raises(InvalidRequestError, match=r"^détections inconnues : \[999\]$"):
        commands.parasite_command(conn, config, scan_id, [999], Action.TRASH, min_confidence=30)
    with pytest.raises(NotFoundError, match=r"^scan inconnu$"):
        commands.parasite_command(conn, config, 404, numbers, Action.TRASH, min_confidence=30)


def test_dupes_command(conn: sqlite3.Connection, setup: tuple[AppConfig, int, int]) -> None:
    config, _, run_id = setup
    suggested = commands.dupes_command(conn, config, run_id, [1], {}, Action.TRASH)
    assert suggested.count == 1 and suggested.freed == 4096
    assert suggested.warnings == [] and suggested.skipped == []
    other = commands.dupes_command(conn, config, run_id, [1], {1: 2}, Action.TRASH)
    assert other.command != suggested.command  # the other copy is removed instead
    with pytest.raises(InvalidRequestError, match=r"^groupes inconnus : \[7\]$"):
        commands.dupes_command(conn, config, run_id, [7], {}, Action.TRASH)
    with pytest.raises(InvalidRequestError):
        commands.dupes_command(conn, config, run_id, [1], {1: 9}, Action.TRASH)
    with pytest.raises(NotFoundError, match=r"^analyse inconnue$"):
        commands.dupes_command(conn, config, run_id + 1, [1], {}, Action.TRASH)


def test_images_command_refusals(
    conn: sqlite3.Connection, setup: tuple[AppConfig, int, int]
) -> None:
    config, scan_id, _ = setup
    with pytest.raises(NotFoundError, match=r"^scan inconnu$"):
        commands.images_command(conn, config, 404, [1], {}, Action.TRASH, version="x")
    with pytest.raises(ConflictError, match=r"recharge la page$"):
        commands.images_command(conn, config, scan_id, [1], {}, Action.TRASH, version="old")


def test_basket_command(conn: sqlite3.Connection, setup: tuple[AppConfig, int, int]) -> None:
    config, scan_id, _ = setup
    photos = entry_id(conn, scan_id, b"photos")
    proposal = commands.basket_command(conn, config, scan_id, [photos, 999_999], Action.TRASH)
    assert f"'{DISPLAY}/photos'" in proposal.command
    assert proposal.count == 1
    assert proposal.warnings == [
        "1 élément(s) n'existent pas dans cette analyse : ignorés.",
        "Commande préparée d'après l'analyse : si le disque a changé depuis, relance une analyse.",
    ]
    _, basket = commands.scan_basket(conn, scan_id, [photos])
    assert proposal.freed == basket.total
    with pytest.raises(InvalidRequestError, match=r"^Le panier est vide\.$"):
        commands.basket_command(conn, config, scan_id, [999_999], Action.TRASH)


def test_analyses(conn: sqlite3.Connection, setup: tuple[AppConfig, int, int]) -> None:
    config, scan_id, _ = setup
    scan = final_scan(conn, scan_id)
    assert root_display(config, scan) == DISPLAY
    # A root no longer configured: the recorded path is written instead.
    assert root_display(AppConfig(data_dir=config.data_dir, roots=()), scan) == config.roots[0].path
    conn.execute("UPDATE scan SET status = 'running' WHERE id = ?", (scan_id,))
    with pytest.raises(ConflictError, match=r"^l'analyse n'est pas terminée$"):
        final_scan(conn, scan_id)
