"""Duplicate analysis on real temporary trees: scan, then read and compare."""

from __future__ import annotations

import errno
import hashlib
import os
import shlex
import sqlite3
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from treeaudit.core.config import RootConfig
from treeaudit.db import dupes as dupes_db
from treeaudit.db.connection import connect, connect_memory, database_path
from treeaudit.duplicates import hashing, runner
from treeaudit.duplicates import reader as reader_module
from treeaudit.duplicates.groups import GroupReport, load_groups
from treeaudit.duplicates.report import (
    SelectionError,
    override_keep,
    parse_groups,
    render_command,
)
from treeaudit.duplicates.runner import DuplicateAnalysisError, DupOptions, run_duplicates
from treeaudit.roots.mountinfo import MountTable, parse_mountinfo
from treeaudit.roots.validation import ValidationContext
from treeaudit.scanner.models import ScanStatus
from treeaudit.scanner.runner import ScanRequest, run_scan
from treeaudit.shellcmd import Action
from treeaudit.web.explorer import MarkSource

non_root_only = pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses permission checks")

KIB = 1024
SECRET = b"TOP-SECRET-DUPLICATED-CONTENT-" * 100


def touch(path: Path, content: bytes = b"") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def open_fds() -> int:
    return len(os.listdir("/proc/self/fd"))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "root"
    path.mkdir()
    return path


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    connection = connect_memory()
    yield connection
    connection.close()


@pytest.fixture
def ctx(tmp_path: Path, data_disk_table: Callable[..., MountTable]) -> ValidationContext:
    return ValidationContext(mounts=data_disk_table(str(tmp_path)))


class Harness:
    def __init__(self, conn: sqlite3.Connection, root: Path, ctx: ValidationContext) -> None:
        self.conn = conn
        self.root_config = RootConfig(id="r", path=str(root), label="r")
        self.ctx = ctx
        self.scan_id: int | None = None

    def scan(self) -> int:
        outcome = run_scan(
            self.conn, ScanRequest(root=self.root_config), ctx=self.ctx, cancel=threading.Event()
        )
        self.scan_id = outcome.scan_id
        return outcome.scan_id

    def analyse(
        self, options: DupOptions | None = None, cancel: threading.Event | None = None
    ) -> runner.DupOutcome:
        if self.scan_id is None:
            self.scan()
        assert self.scan_id is not None
        return run_duplicates(
            self.conn,
            self.scan_id,
            self.root_config,
            ctx=self.ctx,
            options=options or DupOptions(),
            cancel=cancel or threading.Event(),
        )

    def groups(self, options: DupOptions | None = None) -> tuple[runner.DupOutcome, GroupReport]:
        outcome = self.analyse(options)
        return outcome, load_groups(self.conn, outcome.run_id)


@pytest.fixture
def harness(conn: sqlite3.Connection, root: Path, ctx: ValidationContext) -> Harness:
    return Harness(conn, root, ctx)


def paths(report: GroupReport) -> list[list[str]]:
    return [[c.rel_path_display for c in g.copies] for g in report.groups]


# --- finding duplicates -------------------------------------------------------------------


def test_identical_files_with_different_names(root: Path, harness: Harness) -> None:
    content = os.urandom(300 * KIB)
    touch(root / "videos" / "clip.mp4", content)
    touch(root / "backup" / "old" / "clip.mp4", content)
    touch(root / "Downloads" / "clip (1).mp4", content)
    touch(root / "other.bin", os.urandom(300 * KIB))
    outcome, report = harness.groups()
    assert outcome.status is ScanStatus.COMPLETE
    [group] = report.groups
    assert len(group.copies) == 3
    assert [c.rel_path_display for c in group.keep] == ["videos/clip.mp4"]
    assert group.recoverable == 2 * 300 * KIB
    assert len(group.removable) == 2
    assert group.digest == hashlib.sha256(content).digest()


def test_same_size_but_different_content_is_not_a_duplicate(root: Path, harness: Harness) -> None:
    # Fixed first and last bytes, so that "A"/"B" edits always make a difference.
    base = b"\x00" + os.urandom(512 * KIB - 2) + b"\x00"
    touch(root / "head" / "a", b"A" + base[1:])
    touch(root / "head" / "b", b"B" + base[1:])
    touch(root / "tail" / "a", base[:-1] + b"A")
    touch(root / "tail" / "b", base[:-1] + b"B")
    middle = bytearray(base)
    middle[256 * KIB] ^= 0xFF
    touch(root / "middle" / "a", base)
    touch(root / "middle" / "b", bytes(middle))
    outcome, report = harness.groups()
    assert report.groups == []
    # Every file: one 4 KiB head read. Same head: one 4 KiB tail read ("tail" and
    # "middle" pairs). Same head and tail: full read ("middle" pair only).
    assert outcome.files_hashed == 6
    edge = hashing.EDGE_SIZE
    assert outcome.bytes_read == 6 * edge + 4 * edge + 2 * 512 * KIB


def test_small_files_use_one_read(root: Path, harness: Harness) -> None:
    for name in "abc":
        touch(root / name, b"z" * 2 * KIB)
    outcome, report = harness.groups()
    assert outcome.files_hashed == 3  # partial digest covers small files entirely
    assert outcome.bytes_read == 3 * 2 * KIB
    assert len(report.groups) == 1


def test_hard_links_are_not_duplicates(root: Path, harness: Harness) -> None:
    touch(root / "original", os.urandom(10 * KIB))
    os.link(root / "original", root / "alias")
    outcome, report = harness.groups()
    assert report.groups == []
    assert report.hardlinked_inodes == 1
    assert outcome.candidates == 0  # one inode: nothing to compare


def test_hard_link_copies_are_shown_and_freed_once(root: Path, harness: Harness) -> None:
    content = os.urandom(10 * KIB)
    touch(root / "a" / "keep.dat", content)
    touch(root / "copy" / "x.dat", content)
    os.link(root / "copy" / "x.dat", root / "copy" / "y.dat")
    _, report = harness.groups()
    [group] = report.groups
    assert len(group.copies) == 3
    assert group.inodes == 2
    assert group.recoverable == 10 * KIB


# --- micro-cleanup and protections ---------------------------------------------------------


def test_min_size_and_micro_mode(root: Path, harness: Harness) -> None:
    for index in range(5):
        touch(root / f"d{index}" / "note.txt", b"hello\n")
        touch(root / "logs" / f"e{index}.log")
    touch(root / "lonely" / "empty.txt")
    _, main_report = harness.groups()
    assert main_report.groups == []  # below 1 KiB
    _, micro = harness.groups(DupOptions.for_micro())
    notes, empties = sorted(micro.groups, key=lambda g: g.size, reverse=True)
    assert len(notes.removable) == 4
    assert empties.is_empty_files and empties.zone == "logs"
    assert len(empties.removable) == 5  # nothing to keep in empty files
    # A zone with a single empty file is not a group.
    assert all(g.zone != "lonely" for g in micro.groups)


def test_empty_files_are_never_selected_in_bulk(root: Path, harness: Harness) -> None:
    for index in range(3):
        touch(root / f"d{index}" / "note.txt", b"hello\n")
        touch(root / "logs" / f"e{index}.log")
    _, report = harness.groups(DupOptions.for_micro())
    selected = parse_groups("all", report.groups)
    assert selected and not any(g.is_empty_files for g in selected)
    empty_group = next(g for g in report.groups if g.is_empty_files)
    assert parse_groups(f"G{empty_group.number}", report.groups) == [empty_group]


def test_protected_copies(root: Path, harness: Harness) -> None:
    content = b"same small content"
    touch(root / "repo" / ".git" / "HEAD", b"ref")
    touch(root / "repo" / "data.txt", content)
    touch(root / "pkg" / "__init__.py", content)
    touch(root / "Steam" / "steamapps" / "common" / "Game" / "data.txt", content)
    touch(root / "docs" / "data.txt", content)
    touch(root / "docs" / "copy of data.txt", content)
    _, report = harness.groups(DupOptions.for_micro())
    [group] = report.groups
    protected = {c.rel_path_display: c.protection for c in group.copies if c.protection}
    assert set(protected) == {
        "repo/data.txt",
        "pkg/__init__.py",
        "Steam/steamapps/common/Game/data.txt",
    }
    assert "dépôt git" in (protected["repo/data.txt"] or "")
    assert protected["Steam/steamapps/common/Game/data.txt"] == (
        "dans un logiciel (Bibliothèque Steam)"
    )
    # Protected copies are kept, plus one free copy: only the "copy of" goes.
    assert [c.rel_path_display for c in group.removable] == ["docs/copy of data.txt"]


def test_a_portable_program_is_protected_wherever_it_is_kept(root: Path, harness: Harness) -> None:
    """Found on a real disk: two copies of a portable Windows program kept in
    ordinary folders. It is recognised by what it holds (.exe and .dll), not
    by a folder name: removing one of its DLLs would break that copy."""
    dll, guide = os.urandom(4 * KIB), os.urandom(4 * KIB)
    programs = ("portables/KeePassXC", "Téléchargements/KeePassXC")
    for where in programs:
        touch(root / where / "KeePassXC.exe", os.urandom(4 * KIB))
        touch(root / where / "Qt5Gui.dll", dll)
        touch(root / where / "share" / "docs" / "guide.html", guide)  # deeper inside
    touch(root / "docs" / "Qt5Gui.dll", dll)
    touch(root / "docs" / "copie" / "Qt5Gui.dll", dll)
    _, report = harness.groups()
    [group] = report.groups  # the guide's group: nothing to remove, dropped
    protected = {c.rel_path_display: c.protection for c in group.copies if c.protection}
    assert protected == {
        f"{where}/Qt5Gui.dll": "dans un logiciel (Programme Windows)" for where in programs
    }
    assert [c.rel_path_display for c in group.removable] == ["docs/copie/Qt5Gui.dll"]
    assert report.protected_copies == 4
    # The explorer marks the program and what it holds the same way.
    assert harness.scan_id is not None
    marks = MarkSource(harness.conn, harness.scan_id)
    assert marks.protection(b"portables/KeePassXC", "dir") == "logiciel (Programme Windows)"
    assert marks.protection(b"portables/KeePassXC/share/docs", "dir") is not None
    assert marks.protection(b"docs/Qt5Gui.dll", "file") is None


def test_a_single_free_copy_is_never_proposed(root: Path, harness: Harness) -> None:
    content = os.urandom(4 * KIB)
    touch(root / "Steam" / "steamapps" / "common" / "A" / "lib.dll", content)
    touch(root / "Steam" / "steamapps" / "common" / "B" / "lib.dll", content)
    touch(root / "my-project" / "bin" / "lib.dll", content)
    _, report = harness.groups()
    assert report.groups == []  # the user's only copy is kept
    assert report.protected_copies == 2


# --- safety: files changed since the scan ----------------------------------------------------


def test_file_modified_after_scan_is_excluded(root: Path, harness: Harness) -> None:
    content = os.urandom(8 * KIB)
    touch(root / "a", content)
    target = touch(root / "b", content)
    touch(root / "c", content)
    harness.scan()
    target.write_bytes(os.urandom(8 * KIB))  # same size, new content and mtime
    outcome, report = harness.groups()
    assert outcome.status is ScanStatus.INCOMPLETE
    [group] = report.groups
    assert sorted(c.rel_path_display for c in group.copies) == ["a", "c"]
    [error] = dupes_db.list_errors(harness.conn, outcome.run_id)
    assert (error["rel_path_display"], error["operation"]) == ("b", "changed")


def test_file_replaced_by_symlink_or_fifo(root: Path, harness: Harness, tmp_path: Path) -> None:
    content = os.urandom(8 * KIB)
    for name in ("a", "link", "fifo", "z"):
        touch(root / name, content)
    touch(tmp_path / "outside", content)
    harness.scan()
    (root / "link").unlink()
    (root / "link").symlink_to(tmp_path / "outside")
    (root / "fifo").unlink()
    os.mkfifo(root / "fifo")  # would block a reader without O_NONBLOCK
    outcome, report = harness.groups()
    errors = {
        e["rel_path_display"]: e["operation"]
        for e in dupes_db.list_errors(harness.conn, outcome.run_id)
    }
    assert errors == {"link": "open", "fifo": "changed"}
    assert paths(report) == [["a", "z"]]


def test_directory_replaced_by_symlink_is_not_followed(
    root: Path, harness: Harness, tmp_path: Path
) -> None:
    content = os.urandom(8 * KIB)
    touch(root / "dir" / "f", content)
    touch(root / "g", content)
    harness.scan()
    (root / "dir").rename(root / "moved")
    touch(tmp_path / "evil" / "f", content)
    (root / "dir").symlink_to(tmp_path / "evil")
    outcome, report = harness.groups()
    [error] = dupes_db.list_errors(harness.conn, outcome.run_id)
    assert (error["rel_path_display"], error["operation"]) == ("dir/f", "open")
    assert report.groups == []


@non_root_only
def test_unreadable_file_makes_the_analysis_incomplete(root: Path, harness: Harness) -> None:
    content = os.urandom(8 * KIB)
    for name in ("a", "b", "locked"):
        touch(root / name, content)
    (root / "locked").chmod(0o000)
    try:
        outcome, report = harness.groups()
    finally:
        (root / "locked").chmod(0o600)
    assert outcome.status is ScanStatus.INCOMPLETE
    assert paths(report) == [["a", "b"]]


def test_root_replaced_since_the_scan(root: Path, harness: Harness, tmp_path: Path) -> None:
    for name in "ab":
        touch(root / name, b"x" * 2 * KIB)
    harness.scan()
    root.rename(tmp_path / "old-root")
    root.mkdir()
    for name in "ab":
        touch(root / name, b"x" * 2 * KIB)
    outcome = harness.analyse()
    assert outcome.status is ScanStatus.FAILED
    assert "not the scanned directory" in (outcome.failure or "")


def test_scan_of_another_root_is_refused(root: Path, harness: Harness, tmp_path: Path) -> None:
    harness.scan()
    other = RootConfig(id="other", path=str(tmp_path), label="o")
    with pytest.raises(DuplicateAnalysisError):
        run_duplicates(
            harness.conn,
            harness.scan_id or 0,
            other,
            ctx=harness.ctx,
            options=DupOptions(),
            cancel=threading.Event(),
        )


# --- statuses, verification, resources ------------------------------------------------------


def test_cancelled_analysis(root: Path, harness: Harness) -> None:
    for name in "abc":
        touch(root / name, b"y" * 4 * KIB)
    cancel = threading.Event()
    cancel.set()
    assert harness.analyse(cancel=cancel).status is ScanStatus.CANCELLED


def test_internal_failure(root: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in "ab":
        touch(root / name, b"y" * 4 * KIB)

    def broken(fd: int, size: int) -> tuple[bytes, int]:
        raise RuntimeError("simulated bug")

    monkeypatch.setattr(runner, "head_digest", broken)
    outcome = harness.analyse()
    assert outcome.status is ScanStatus.FAILED
    assert "simulated bug" in (outcome.failure or "")


def test_byte_verification(root: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    content = os.urandom(300 * KIB)
    for name in "abc":
        touch(root / name, content)
    outcome, report = harness.groups(DupOptions(verify_bytes=True))
    assert outcome.status is ScanStatus.COMPLETE
    assert len(report.groups[0].copies) == 3
    assert outcome.bytes_read > 3 * 300 * KIB  # digests, then comparison

    monkeypatch.setattr(runner, "same_content", lambda *a, **k: False)
    outcome, report = harness.groups(DupOptions(verify_bytes=True))
    assert outcome.status is ScanStatus.INCOMPLETE
    assert any(
        "collision" in e["message"] for e in dupes_db.list_errors(harness.conn, outcome.run_id)
    )


def test_a_reference_changed_before_the_byte_check_is_the_one_reported(
    root: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found by the audit of 2026-11-25: the reference's failure was blamed on
    every intact copy, which then left the results."""
    content = os.urandom(300 * KIB)
    for name in "abc":
        touch(root / name, content)
    checking = threading.Event()
    real_start = runner.DupProgress.start_stage
    real_open = runner.TreeReader.open_file

    def start(self: runner.DupProgress, name: str, files: int = 0, whole_bytes: int = 0) -> None:
        if name == "comparaison octet par octet":
            checking.set()
        real_start(self, name, files, whole_bytes)

    def open_file(self: object, rel_path: bytes, expected: object) -> int:
        if checking.is_set() and rel_path == b"a":
            raise reader_module.FileChangedError("a changed since it was read")
        return real_open(self, rel_path, expected)  # type: ignore[arg-type]

    monkeypatch.setattr(runner.DupProgress, "start_stage", start)
    monkeypatch.setattr(runner.TreeReader, "open_file", open_file)
    outcome, report = harness.groups(DupOptions(verify_bytes=True))
    assert outcome.status is ScanStatus.INCOMPLETE
    errors = dupes_db.list_errors(harness.conn, outcome.run_id)
    assert [(e["rel_path_display"], e["operation"]) for e in errors] == [("a", "verify")]
    [group] = report.groups
    assert sorted(c.rel_path_display for c in group.copies) == ["b", "c"]


def test_descriptors_are_bounded_and_released(root: Path, harness: Harness) -> None:
    content = os.urandom(4 * KIB)
    for index in range(30):
        touch(root / f"d{index % 3}" / f"s{index}" / "deep" / "f.bin", content)
    before = open_fds()
    outcome, report = harness.groups()
    assert open_fds() == before
    assert len(report.groups[0].copies) == 30
    assert outcome.status is ScanStatus.COMPLETE


def test_no_file_content_in_the_index(tmp_path: Path, root: Path, ctx: ValidationContext) -> None:
    touch(root / "a", SECRET)
    touch(root / "b", SECRET)
    data_dir = tmp_path / "data"
    data_dir.mkdir(mode=0o700)
    connection = connect(str(data_dir))
    try:
        harness = Harness(connection, root, ctx)
        _, report = harness.groups()
        assert len(report.groups) == 1
    finally:
        connection.close()
    assert database_path(str(data_dir)).exists()
    for item in data_dir.iterdir():
        assert SECRET[:40] not in item.read_bytes(), item.name


def test_interrupted_runs_are_marked_failed(conn: sqlite3.Connection, harness: Harness) -> None:
    scan_id = harness.scan()
    run_id = dupes_db.create_run(conn, scan_id, {})
    assert dupes_db.fail_interrupted_runs(conn) == 1
    row = dupes_db.get_run(conn, run_id)
    assert row is not None and row["status"] == "failed"


# --- hashing primitives -------------------------------------------------------------------------


def test_digests(tmp_path: Path) -> None:
    big = os.urandom(3 * hashing.BLOCK_SIZE + 123)
    path = touch(tmp_path / "big", big)
    fd = os.open(path, os.O_RDONLY)
    try:
        edge = hashing.EDGE_SIZE
        assert hashing.head_digest(fd, len(big)) == (hashlib.sha256(big[:edge]).digest(), edge)
        assert hashing.tail_digest(fd, len(big)) == (hashlib.sha256(big[-edge:]).digest(), edge)
        seen: list[int] = []
        full = hashing.full_digest(fd, len(big), cancel=threading.Event(), on_read=seen.append)
        assert full == hashlib.sha256(big).digest()
        assert sum(seen) == len(big)
        with pytest.raises(OSError, match="shorter"):
            hashing.full_digest(fd, len(big) + 10, cancel=threading.Event(), on_read=seen.append)
    finally:
        os.close(fd)
    small = touch(tmp_path / "small", b"s" * 5000)
    fd = os.open(small, os.O_RDONLY)
    try:  # small files are read entirely at the head stage
        assert hashing.head_digest(fd, 5000) == (hashlib.sha256(b"s" * 5000).digest(), 5000)
    finally:
        os.close(fd)


# --- disk order and reuse (D-030) ------------------------------------------------------------


def test_reads_follow_the_physical_order(
    root: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = os.urandom(20 * KIB)
    names = ["a", "b", "c", "d"]
    for name in names:
        touch(root / name, content)
    harness.scan()
    # Pretend the disk stores them in the order d, b, a, c.
    positions = {"d": 100, "b": 200, "a": 300, "c": 400}
    real_open = runner.TreeReader.open_file
    by_fd: dict[int, str] = {}
    reads: list[str] = []

    def tracking_open(self: runner.TreeReader, rel_path: bytes, expected: object) -> int:
        fd = real_open(self, rel_path, expected)  # type: ignore[arg-type]
        by_fd[fd] = rel_path.decode()
        return fd

    def fake_position(fd: int) -> int:
        return positions[by_fd[fd]]

    real_head = runner.head_digest

    def recording_head(fd: int, size: int) -> tuple[bytes, int]:
        reads.append(by_fd[fd])
        return real_head(fd, size)

    monkeypatch.setattr(runner.TreeReader, "open_file", tracking_open)
    monkeypatch.setattr(runner, "physical_offset", fake_position)
    monkeypatch.setattr(runner, "head_digest", recording_head)
    harness.analyse()
    assert reads == ["d", "b", "a", "c"]


def test_each_stage_counts_its_own_files(
    root: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seen on Linux Mint: "101 / 101 fichiers comparés" was shown from the first
    stage on, while the whole files were still to be read."""
    same = os.urandom(200 * KIB)
    touch(root / "a", same)
    touch(root / "b", same)
    touch(root / "c", os.urandom(200 * KIB))  # same size, other start: stops after the head
    ended: list[tuple[str, int, int, int]] = []
    real_start = runner.DupProgress.start_stage

    def record(self: runner.DupProgress, name: str, files: int = 0, whole_bytes: int = 0) -> None:
        if self.stage:
            ended.append((self.stage, self.stage_done, self.stage_total, self.stage_bytes_total))
        real_start(self, name, files, whole_bytes)

    monkeypatch.setattr(runner.DupProgress, "start_stage", record)
    progress = runner.DupProgress()
    scan_id = harness.scan()
    run_duplicates(
        harness.conn,
        scan_id,
        harness.root_config,
        ctx=harness.ctx,
        options=DupOptions(),
        cancel=threading.Event(),
        progress=progress,
    )
    ended.append(
        (progress.stage, progress.stage_done, progress.stage_total, progress.stage_bytes_total)
    )
    assert ended == [
        ("repérage sur le disque", 3, 3, 0),
        ("début des fichiers", 3, 3, 0),
        ("fin des fichiers", 2, 2, 0),
        ("lecture complète", 2, 2, 400 * KIB),
    ]
    assert progress.stage_bytes_done == 400 * KIB
    assert progress.files_hashed == 3  # already all there after the first stage


def test_digests_are_reused_when_nothing_changed(root: Path, harness: Harness) -> None:
    content = os.urandom(200 * KIB)
    for name in "abc":
        touch(root / name, content)
    first = harness.analyse()
    assert (first.reused, first.files_hashed) == (0, 3)
    second = harness.analyse()  # same scan: every digest is known
    assert (second.reused, second.files_hashed, second.bytes_read) == (3, 0, 0)
    _, report = harness.groups()
    assert len(report.groups) == 1 and len(report.groups[0].copies) == 3


def test_reuse_across_scans_and_after_a_change(root: Path, harness: Harness) -> None:
    content = os.urandom(200 * KIB)
    for name in "abc":
        touch(root / name, content)
    harness.analyse()
    (root / "c").write_bytes(os.urandom(200 * KIB))  # new content, new mtime
    harness.scan()  # a new scan of the same folder
    outcome, report = harness.groups()
    assert outcome.reused == 2  # a and b unchanged
    assert outcome.files_hashed == 1  # only c is read again
    assert sorted(c.rel_path_display for c in report.groups[0].copies) == ["a", "b"]


def test_reuse_can_be_disabled(root: Path, harness: Harness) -> None:
    for name in "ab":
        touch(root / name, b"z" * 20 * KIB)
    harness.analyse()
    outcome = harness.analyse(DupOptions(reuse_digests=False))
    assert (outcome.reused, outcome.files_hashed) == (0, 2)


def test_new_copy_of_a_known_file_is_fully_read(root: Path, harness: Harness) -> None:
    content = os.urandom(200 * KIB)
    for name in "ab":
        touch(root / name, content)
    harness.analyse()
    touch(root / "new-copy", content)
    harness.scan()
    outcome, report = harness.groups()
    assert outcome.reused == 2 and outcome.files_hashed == 1
    # The new file: head, tail and full read; the two known files: nothing read.
    edge = hashing.EDGE_SIZE
    assert outcome.bytes_read == 2 * edge + 200 * KIB
    assert len(report.groups[0].copies) == 3


def test_second_analysis_reads_nothing_even_for_distinct_files(
    root: Path, harness: Harness
) -> None:
    for name in "abcd":
        touch(root / name, os.urandom(300 * KIB))  # same size, all different
    first = harness.analyse()
    assert first.files_hashed == 4
    second = harness.analyse()
    assert (second.files_hashed, second.bytes_read, second.reused) == (0, 0, 4)


def test_physical_offset_never_raises(tmp_path: Path) -> None:
    from treeaudit.duplicates.placement import physical_offset, read_order_key

    path = touch(tmp_path / "f", os.urandom(64 * KIB))
    fd = os.open(path, os.O_RDONLY)
    try:
        position = physical_offset(fd)  # None on tmpfs, an offset on ext4/btrfs/xfs
        assert position is None or position > 0
    finally:
        os.close(fd)
    keys = [read_order_key(None, 1, 5), read_order_key(4096, 1, 9), read_order_key(512, 1, 1)]
    assert sorted(keys) == [(0, 1, 512), (0, 1, 4096), (1, 1, 5)]


# --- groups, selection and commands ----------------------------------------------------------


def test_command_removes_only_unkept_copies(root: Path, harness: Harness) -> None:
    content = os.urandom(4 * KIB)
    touch(root / "photos" / "img.jpg", content)
    touch(root / "Downloads" / "img (1).jpg", content)
    touch(root / "$(touch pwned)" / "img.jpg", content)
    _, report = harness.groups()
    selected = parse_groups("all", report.groups)
    text = render_command(selected, Action.TRASH, root_display="/mnt/d", scanned="")
    command = text.split("\n\n", 1)[1]
    argv = shlex.split(command.replace(" \\\n  ", " "))
    assert argv[:3] == ["gio", "trash", "--"]
    assert sorted(argv[3:]) == ["/mnt/d/$(touch pwned)/img.jpg", "/mnt/d/Downloads/img (1).jpg"]


def test_keep_override(root: Path, harness: Harness) -> None:
    content = os.urandom(4 * KIB)
    touch(root / "a" / "f", content)
    touch(root / "b" / "f", content)
    _, report = harness.groups()
    [group] = report.groups
    changed = override_keep(group, 2)
    assert [c.rel_path_display for c in changed.keep] == ["b/f"]
    assert [c.rel_path_display for c in changed.removable] == ["a/f"]
    with pytest.raises(SelectionError):
        override_keep(group, 3)


@pytest.mark.parametrize("text", ["", "G9", "x", "3-1"])
def test_invalid_group_selection(text: str, root: Path, harness: Harness) -> None:
    content = os.urandom(4 * KIB)
    touch(root / "a", content)
    touch(root / "b", content)
    _, report = harness.groups()
    with pytest.raises(SelectionError):
        parse_groups(text, report.groups)


def test_known_digests_lookup_starts_from_the_inode_index() -> None:
    """Regression: SQLite chose to read the whole file_hash table per candidate."""
    memory = connect_memory()
    try:
        plan = [
            row["detail"]
            for row in memory.execute(
                "EXPLAIN QUERY PLAN " + dupes_db.KNOWN_DIGESTS_SQL, (1, 1, 1, 1)
            )
        ]
    finally:
        memory.close()
    assert plan[0].startswith("SEARCH e USING INDEX entry_by_identity")
    assert not any(step.startswith("SCAN h") for step in plan), plan


def test_a_disk_unplugged_stops_the_search(
    root: Path, harness: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The disk goes away while files are read (D-074): the search fails at
    once as "dossier indisponible", without an error for every file left."""
    content = os.urandom(8 * KIB)
    for name in ("a", "b", "c", "d"):
        touch(root / name, content)
    harness.scan()
    real = runner.head_digest
    calls = 0

    def head_digest(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls == 2:  # what an unplugged disk does: the folder is gone, EIO
            root.rename(tmp_path / "débranché")
            raise OSError(errno.EIO, "Input/output error")
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(runner, "head_digest", head_digest)
    outcome = harness.analyse()
    assert outcome.status is ScanStatus.FAILED
    assert outcome.failure == reader_module.GONE_MESSAGE
    assert outcome.errors == 0
    run = dupes_db.get_run(harness.conn, outcome.run_id)
    assert run is not None and (run["status"], run["failure"]) == ("failed", outcome.failure)
    # Plugged in again: the next search is complete.
    (tmp_path / "débranché").rename(root)
    monkeypatch.setattr(runner, "head_digest", real)
    outcome, report = harness.groups()
    assert outcome.status is ScanStatus.COMPLETE
    assert paths(report) == [["a", "b", "c", "d"]]


def test_an_input_output_error_on_a_present_disk_is_the_file_s_own(
    root: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reader_module, "GONE_WAIT", 0)
    content = os.urandom(8 * KIB)
    for name in ("a", "b", "c"):
        touch(root / name, content)
    real = runner.head_digest
    calls = 0

    def head_digest(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError(errno.EIO, "Input/output error")
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(runner, "head_digest", head_digest)
    outcome, report = harness.groups()
    assert outcome.status is ScanStatus.INCOMPLETE
    assert outcome.errors == 1
    assert len(paths(report)) == 1 and len(paths(report)[0]) == 2


def test_root_available_never_follows_a_symlink(root: Path, tmp_path: Path) -> None:
    st = root.stat()
    with reader_module.TreeReader(str(root), (st.st_dev, st.st_ino)) as reader:
        assert reader.root_available()
        root.rename(tmp_path / "moved")
        root.symlink_to(tmp_path / "moved")  # the same folder, through a link
        assert not reader.root_available()
        root.unlink()
        root.mkdir()  # another folder at the same place
        assert not reader.root_available()
        root.rmdir()
        (tmp_path / "moved").rename(root)
        assert reader.root_available()
        # A refused permission is the file's own problem: the root is not looked at.
        reader.check_root_after(PermissionError(errno.EACCES, "Permission denied"))


def test_a_disk_unplugged_but_still_mounted_is_gone(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found by unplugging a disk in a VM: for a moment the root still opens
    and lists from the kernel's cache, but its block device is gone."""
    st = root.stat()
    with reader_module.TreeReader(str(root), (st.st_dev, st.st_ino)) as reader:
        assert reader.root_available()
        monkeypatch.setattr(reader_module, "device_present", lambda dev: False)
        assert not reader.root_available()


def test_a_btrfs_disk_pulled_stays_mounted_without_its_disk(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found with a real btrfs key (2026-12-22): pulled out, it stays mounted
    as "<missing disk>" and its root still lists; only the mount table says it."""

    def table(source: str) -> MountTable:
        return parse_mountinfo(
            b"1 0 259:2 / / rw - ext4 /dev/nvme0n1p2 rw\n"
            + f"724 1 0:92 / {root} rw,relatime shared:1 - btrfs {source} rw\n".encode()
        )

    st = root.stat()
    with reader_module.TreeReader(str(root), (st.st_dev, st.st_ino)) as reader:
        monkeypatch.setattr(reader_module, "read_mountinfo", lambda: table("/dev/sdb1"))
        assert reader.root_available()
        monkeypatch.setattr(reader_module, "read_mountinfo", lambda: table("<missing\\040disk>"))
        assert not reader.root_available()
        with pytest.raises(reader_module.RootGoneError):
            reader.check_root_after(OSError(errno.EIO, "Input/output error"))

        def unreadable() -> MountTable:
            raise PermissionError(errno.EACCES, "Permission denied")

        monkeypatch.setattr(reader_module, "read_mountinfo", unreadable)
        assert reader.root_available()  # unknown: the other looks decide


def test_device_present() -> None:
    assert reader_module.device_present(os.makedev(0, 42))  # no block device to look at
    assert not reader_module.device_present(os.makedev(259, 987654))  # never there


@pytest.mark.parametrize(
    ("error", "looks"),
    [(errno.EIO, 3), (errno.ENODEV, 3), (errno.ENOENT, 1), (errno.EACCES, 0)],
)
def test_after_a_device_error_the_root_is_looked_at_again(
    root: Path, monkeypatch: pytest.MonkeyPatch, error: int, looks: int
) -> None:
    """A disk being removed: the root is still there twice, then gone. Only a
    device error waits for it; a missing file is looked at once."""
    monkeypatch.setattr(reader_module, "GONE_WAIT", 0)
    answers = iter([True, True, False])
    seen = 0

    def root_available(self: object) -> bool:
        nonlocal seen
        seen += 1
        return next(answers)

    monkeypatch.setattr(reader_module.TreeReader, "root_available", root_available)
    st = root.stat()
    with reader_module.TreeReader(str(root), (st.st_dev, st.st_ino)) as reader:
        if looks == 3:
            with pytest.raises(reader_module.RootGoneError):
                reader.check_root_after(OSError(error, os.strerror(error)))
        else:
            reader.check_root_after(OSError(error, os.strerror(error)))
    assert seen == looks
