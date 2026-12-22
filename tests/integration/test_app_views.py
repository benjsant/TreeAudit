"""What each screen shows, asked for without any web server (D-075)."""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from treeaudit.app import explorer, exports, organize, previews, tasks, views
from treeaudit.app.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    UnavailableError,
)
from treeaudit.app.session import Session
from treeaudit.core.config import AppConfig, RootConfig
from treeaudit.core.datadir import prepare_data_dir
from treeaudit.db import dupes as dupes_db
from treeaudit.db import nodes as nodes_db
from treeaudit.db.connection import connect
from treeaudit.duplicates.runner import DupOptions, run_duplicates
from treeaudit.filters.search import Sort
from treeaudit.filters.spec import FilterError, FilterSpec
from treeaudit.organize.adjustments import AdjustmentError, Adjustments
from treeaudit.organize.categories import PHOTOS
from treeaudit.projects.detect import PROJECT
from treeaudit.roots.mountinfo import MountTable
from treeaudit.roots.registry import RootStatus
from treeaudit.roots.validation import REASON_MESSAGES, RejectReason, ValidationContext
from treeaudit.scanner.runner import ScanRequest, run_scan

DISPLAY = "/media/My Disk"
SAME = b"same content " * 200


def touch(path: Path, content: bytes = b"") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


@pytest.fixture
def setup(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> Iterator[tuple[Session, sqlite3.Connection]]:
    """A session on an analysed folder (its duplicates searched), with one
    declared folder refused, and the index."""
    root = tmp_path / "root"
    touch(root / "photos" / "a.jpg", SAME)
    touch(root / "photos" / "b.jpg", SAME)
    touch(root / "photos" / "c.jpg", os.urandom(600))
    touch(root / "app" / "package.json", b"{}")
    touch(root / "app" / "node_modules" / "dep" / "index.js", b"x")
    touch(root / "docs" / "rapport.pdf", os.urandom(900))
    main = RootConfig(id="main", path=str(root), label="Disque", display_path=DISPLAY)
    gone = RootConfig(id="gone", path=str(tmp_path / "missing"), label="Absente")
    config = AppConfig(data_dir=str(tmp_path / "data"), roots=(main, gone))
    mounts = data_disk_table(str(tmp_path))
    session = Session(
        config,
        [RootStatus(main), RootStatus(gone, RejectReason.NOT_FOUND)],
        mounts=lambda: mounts,
        home=lambda: None,
    )
    prepare_data_dir(config.data_dir)
    conn = connect(config.data_dir)
    ctx = ValidationContext(mounts=mounts)
    scan = run_scan(conn, ScanRequest(root=main), ctx=ctx, cancel=threading.Event())
    run_duplicates(
        conn, scan.scan_id, main, ctx=ctx, options=DupOptions(), cancel=threading.Event()
    )
    yield session, conn
    conn.close()


def test_home(setup: tuple[Session, sqlite3.Connection]) -> None:
    session, conn = setup
    home = views.home(session, conn)
    [line] = home.analyses
    assert (line.title, line.where, line.available) == ("My Disk", DISPLAY, True)
    assert [(r.label, r.message) for r in home.refused] == [
        ("Absente", REASON_MESSAGES[RejectReason.NOT_FOUND])
    ]
    assert home.can_analyse and home.can_compact and home.index_size > 0


def test_root_choices(setup: tuple[Session, sqlite3.Connection]) -> None:
    session, _ = setup
    choices = views.root_choices(session)
    assert [s.root.id for s in choices.roots] == ["main"]
    assert choices.home == choices.internal == choices.disks == []
    assert choices.refused_disks == []  # a declared folder is not a disk
    card = views.disk_card(session.config.roots[0])
    assert card.total is not None and card.used is not None and card.used <= card.total


def test_overview(setup: tuple[Session, sqlite3.Connection]) -> None:
    _, conn = setup
    view = views.overview(conn, 1)
    assert view.start is not None and view.start.raw_path == b""
    assert {n.name for n in view.biggest} == {"photos", "app", "docs"}
    assert view.safe_count == 1  # node_modules
    assert view.dupes is not None and view.dupes.groups == 1 and view.dupes.removable == 1
    assert view.micro is None
    assert view.errors == [] and view.exclusions == []


def test_folder_view_pages_and_gallery(setup: tuple[Session, sqlite3.Connection]) -> None:
    _, conn = setup
    photos = nodes_db.get_node(conn, 1, _entry(conn, b"photos"))
    assert photos is not None
    listing = explorer.folder_view(conn, 1, photos, explorer.Sort.NAME, page=99)
    assert [n.name for n in listing.children] == ["a.jpg", "b.jpg", "c.jpg"]
    assert (listing.page, listing.pages, listing.total_children) == (1, 1, 3)
    assert listing.marks[_entry(conn, b"photos/a.jpg")].copies == 2
    assert not listing.gallery
    root = nodes_db.start_node(conn, 1)
    assert root is not None
    # No image directly in the analysed folder: no gallery, even if asked for.
    assert not explorer.folder_view(conn, 1, root, explorer.Sort.SIZE, gallery=True).gallery


def test_projects_cleanup_and_dupes(setup: tuple[Session, sqlite3.Connection]) -> None:
    _, conn = setup
    projects = views.projects_view(conn, 1, DISPLAY, group=PROJECT)
    assert [f.rel_path for f in projects.found] == [b"app"]
    assert projects.counts[PROJECT] == 1 and projects.recreatable_size > 0
    cleanup = views.cleanup_view(conn, 1, DISPLAY, min_confidence=30)
    assert [r.finding.rel_path_display for r in cleanup.safe] == ["app/node_modules"]
    run = dupes_db.latest_run(conn, 1, micro=False)
    assert run is not None
    dupes = views.dupes_view(conn, run)
    assert (dupes.removable, dupes.recoverable, dupes.gone) == (1, len(SAME), None)


def test_search(setup: tuple[Session, sqlite3.Connection]) -> None:
    _, conn = setup
    found = views.run_search(conn, 1, FilterSpec(extensions=("jpg",)), limit=10, sort=Sort.SIZE)
    assert found.result.files == 3 and "jpg" in found.description
    with pytest.raises(FilterError):
        views.run_search(conn, 1, FilterSpec(name_regex="["), limit=10, sort=Sort.SIZE)


def test_organize_view(setup: tuple[Session, sqlite3.Connection]) -> None:
    session, conn = setup
    scan = conn.execute("SELECT * FROM scan WHERE id = 1").fetchone()
    root = nodes_db.start_node(conn, 1)
    assert root is not None
    view = organize.organize_view(conn, session.config, scan, root, Adjustments(), propose=PHOTOS)
    assert view.error is None and view.plan is not None
    assert view.folder == DISPLAY and view.scripts_possible
    assert PHOTOS in view.by_category and PHOTOS in view.unfolded
    refused = organize.organize_view(
        conn, session.config, scan, root, AdjustmentError("élément inconnu")
    )
    assert refused.plan is None and refused.error is not None
    assert refused.error == "Ajustement refusé : élément inconnu"


def _entry(conn: sqlite3.Connection, rel_path: bytes) -> int:
    row = conn.execute(
        "SELECT entry_id FROM entry WHERE scan_id = 1 AND rel_path = ?", (rel_path,)
    ).fetchone()
    return int(row["entry_id"])


def test_tasks_refuse_in_words(setup: tuple[Session, sqlite3.Connection]) -> None:
    session, conn = setup
    with pytest.raises(NotFoundError, match=r"^racine inconnue$"):
        tasks.start_scan(session, "nope", "")
    with pytest.raises(ConflictError, match=r"^racine refusée : "):
        tasks.start_scan(session, "gone", "")
    with pytest.raises(InvalidRequestError, match=r"^sous-dossier invalide$"):
        tasks.start_scan(session, "main", "../x")
    with pytest.raises(NotFoundError, match=r"^scan inconnu$"):
        tasks.start_dupes(session, conn, 99, micro=False)
    with pytest.raises(NotFoundError, match=r"^dossier inconnu$"):
        tasks.check_photo_dates(conn, 1, 99_999)
    with pytest.raises(ConflictError, match=r"^archivage indisponible : "):
        tasks.start_archive_of_entry(session, conn, 1, _entry(conn, b"photos"))
    with pytest.raises(NotFoundError, match=r"^analyse inconnue$"):
        tasks.forget_scan(session, conn, 99)


def test_one_job_at_a_time(setup: tuple[Session, sqlite3.Connection]) -> None:
    session, conn = setup
    job = tasks.start_compact(session)
    try:
        if job.running:  # a compaction may already be over
            with pytest.raises(ConflictError):
                tasks.forget_scan(session, conn, 1)
    finally:
        session.jobs.wait()
    assert job.error is None
    tasks.forget_scan(session, conn, 1)
    assert views.home(session, conn).analyses == []


def test_previews(setup: tuple[Session, sqlite3.Connection]) -> None:
    session, conn = setup
    with pytest.raises(InvalidRequestError, match=r"^pas d'aperçu pour cet élément$"):
        previews.entry_image(session, conn, 1, _entry(conn, b"photos"))
    with pytest.raises(NotFoundError, match=r"^élément inconnu$"):
        previews.entry_image(session, conn, 1, 99_999)
    image = _entry(conn, b"photos/a.jpg")
    # Not a real JPEG: the content decides, the file alone is refused.
    with pytest.raises(ConflictError):
        previews.entry_image(session, conn, 1, image)
    # The folder no longer offered (its disk unplugged): the whole folder is unavailable.
    session.statuses.clear()
    with pytest.raises(UnavailableError, match=r"^dossier indisponible : racine inconnue$"):
        previews.entry_image(session, conn, 1, image)


def test_exports(setup: tuple[Session, sqlite3.Connection]) -> None:
    session, conn = setup
    found = exports.search_csv(conn, 1, FilterSpec(extensions=("jpg",)), Sort.PATH)
    assert found.filename == "treeaudit-scan1-search.csv"
    lines = "".join(found.body).splitlines()
    assert lines[0] == "path,kind,size,mtime_ns"
    assert [line.split(",")[0] for line in lines[1:4]] == [
        "photos/a.jpg",
        "photos/b.jpg",
        "photos/c.jpg",
    ]
    assert lines[-1] == "# filtre,extension .jpg,,"
    with pytest.raises(InvalidRequestError):
        exports.search_csv(conn, 1, FilterSpec(name_regex="["), Sort.PATH)
    tidy = exports.organize_script(conn, session.config, 1, None, Adjustments())
    undo = exports.organize_script(conn, session.config, 1, None, Adjustments(), undo=True)
    assert tidy.filename.startswith("treeaudit-ranger-1-") and isinstance(tidy.body, str)
    assert undo.filename.startswith("treeaudit-annuler-rangement-1-")
    with pytest.raises(InvalidRequestError, match=r"^ajustement refusé : élément inconnu$"):
        exports.organize_script(conn, session.config, 1, None, AdjustmentError("élément inconnu"))
    with pytest.raises(NotFoundError, match=r"^analyse inconnue$"):
        exports.dupes_json(conn, 99)
