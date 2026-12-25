"""Comparing two analyses (D-079): a folder and its backup, from the index alone."""

from __future__ import annotations

import csv
import io
import os
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from treeaudit.app import compare as compare_app
from treeaudit.compare import diff
from treeaudit.compare.diff import FileDiff, Seen, Status
from treeaudit.core.config import AppConfig, RootConfig
from treeaudit.db import scans as scans_db
from treeaudit.db.connection import connect, database_path
from treeaudit.roots.mountinfo import MountTable
from treeaudit.roots.registry import evaluate_roots
from treeaudit.web.app import create_app

CSRF = {"X-TreeAudit-Request": "1"}
XSS = "<img src=x onerror=alert(1)>"
FORMULA = "=HYPERLINK(1)"
LATIN1 = b"caf\xe9.txt"  # not UTF-8
T = 1_700_000_000  # seconds


def put(path: Path, content: bytes, mtime: float = T) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (mtime, mtime))


@pytest.fixture
def folders(tmp_path: Path) -> tuple[Path, Path]:
    """The original folder (inside a root, analysed as a sub-folder) and its
    backup (a root of its own, analysed whole): every status at least once."""
    orig = tmp_path / "main" / "Documents"
    copy = tmp_path / "copy"
    for base in (orig, copy):
        put(base / "same.txt", b"same")
        put(base / "sub" / "near.txt", b"near")  # 1 s apart: FAT rounding
        put(base / "sub" / "redated.txt", b"redated")
        put(base / "x-y.txt", b"1")  # "-" and "." sort before "/" as bytes
        put(base / "x.y", b"1")
        put(base / "x" / "y.txt", b"1")
    os.utime(copy / "sub" / "near.txt", (T + 1, T + 1))
    os.utime(copy / "sub" / "redated.txt", (T + 3600, T + 3600))
    put(orig / "sub" / "changed.txt", b"abc")
    put(copy / "sub" / "changed.txt", b"abcd")
    put(orig / "sub" / "missing.jpg", b"only in the original")
    put(orig / XSS / f"{FORMULA}.jpg", b"hostile names")
    fd = os.open(os.fsencode(orig) + b"/" + LATIN1, os.O_WRONLY | os.O_CREAT, 0o600)
    os.write(fd, b"latin-1 name")
    os.close(fd)
    put(orig / "clash", b"a file here, a folder there")
    put(orig / f"{FORMULA}.txt", b"a formula for a name")
    put(copy / "clash" / "inner.txt", b"only in the copy")
    put(copy / "sub" / "extra.txt", b"only in the copy")
    put(orig / "old" / "moved.jpg", b"moved to another folder")
    put(copy / "new" / "moved.jpg", b"moved to another folder")
    put(orig / "old" / "late.jpg", b"same name and size, later date")
    put(copy / "new" / "late.jpg", b"same name and size, later date", T + 10)
    return orig, copy


@pytest.fixture
def client(
    tmp_path: Path, folders: tuple[Path, Path], data_disk_table: Callable[..., MountTable]
) -> Iterator[TestClient]:
    config = AppConfig(
        data_dir=str(tmp_path / "data"),
        roots=(
            RootConfig(id="main", path=str(tmp_path / "main"), label="Principal"),
            RootConfig(id="copy", path=str(tmp_path / "copy"), label="Sauvegarde"),
        ),
    )
    mounts = data_disk_table(str(tmp_path))
    statuses = evaluate_roots(config, mounts, home=None)
    assert all(s.accepted for s in statuses)
    app = create_app(config, statuses, mounts=lambda: mounts, home=lambda: None, peer_check=None)
    with TestClient(app, base_url="http://127.0.0.1:8765") as test_client:
        yield test_client
    app.state.session.jobs.cancel()
    app.state.session.jobs.wait()


def scan(client: TestClient, root_id: str, subpath: str = "") -> int:
    response = client.post(
        "/api/scans", json={"root_id": root_id, "subpath": subpath}, headers=CSRF
    )
    assert response.status_code == 202, response.text
    client.app.state.session.jobs.wait()  # type: ignore[attr-defined]
    job = client.get("/api/jobs/current").json()["job"]
    assert job["status"] == "complete", job
    return int(job["scan_id"])


@pytest.fixture
def scans(client: TestClient) -> tuple[int, int]:
    return scan(client, "main", "Documents"), scan(client, "copy")


@pytest.fixture
def conn(tmp_path: Path, scans: tuple[int, int]) -> Iterator[sqlite3.Connection]:
    with closing(connect(str(tmp_path / "data"))) as connection:
        yield connection


class Paired:
    """The files paired as moved, kept in memory (the application keeps them in the index)."""

    def __init__(self) -> None:
        self.pairs: dict[int, int] = {}

    def note(self, pairs: Sequence[tuple[int, int]]) -> None:
        self.pairs.update(pairs)

    def partner(self, a_entry: int) -> int | None:
        return self.pairs.get(a_entry)

    def is_paired_b(self, b_entry: int) -> bool:
        return b_entry in self.pairs.values()


def count(conn: sqlite3.Connection, compared: diff.Pair) -> tuple[diff.Summary, Paired]:
    paired = Paired()
    return diff.summary(conn, compared, paired.note), paired


def pair(conn: sqlite3.Connection, scans: tuple[int, int]) -> diff.Pair:
    return diff.Pair(diff.side_of(conn, scans[0]), diff.side_of(conn, scans[1]))


EXPECTED = {
    b"same.txt": Status.SAME,
    b"sub/near.txt": Status.SAME,
    b"sub/redated.txt": Status.SAME_SIZE,
    b"sub/changed.txt": Status.DIFFERENT,
    b"sub/missing.jpg": Status.ONLY_A,
    f"{XSS}/{FORMULA}.jpg".encode(): Status.ONLY_A,
    LATIN1: Status.ONLY_A,
    b"clash": Status.ONLY_A,
    f"{FORMULA}.txt".encode(): Status.ONLY_A,
    b"clash/inner.txt": Status.ONLY_B,
    b"sub/extra.txt": Status.ONLY_B,
    b"old/moved.jpg": Status.MOVED,
    b"old/late.jpg": Status.ONLY_A,
    b"new/late.jpg": Status.ONLY_B,
    b"x-y.txt": Status.SAME,
    b"x.y": Status.SAME,
    b"x/y.txt": Status.SAME,
}


# --- the comparison itself ---------------------------------------------------------------------


def test_every_file_gets_its_status(conn: sqlite3.Connection, scans: tuple[int, int]) -> None:
    compared = pair(conn, scans)
    found = list(diff.all_files(conn, compared, count(conn, compared)[1]))
    assert {f.rel_path: f.status for f in found} == EXPECTED
    moved = next(f for f in found if f.status is Status.MOVED)
    assert moved.moved_to == b"new/moved.jpg"
    assert moved.a is not None and moved.b is not None and moved.a.size == moved.b.size


def test_the_totals_count_the_size_of_the_side_that_holds_the_files(
    conn: sqlite3.Connection, scans: tuple[int, int]
) -> None:
    counted, _ = count(conn, pair(conn, scans))
    late = len(b"same name and size, later date")
    assert counted.totals[Status.ONLY_B] == diff.Total(3, 2 * len(b"only in the copy") + late)
    assert counted.totals[Status.MOVED] == diff.Total(1, len(b"moved to another folder"))
    assert counted.totals[Status.DIFFERENT] == diff.Total(1, 3)  # A's size
    assert sum(t.files for t in counted.totals.values()) == len(EXPECTED)
    # Each status's folders hold exactly its files.
    for status, total in counted.totals.items():
        assert sum(g.files for g in counted.folders[status]) == total.files


def test_one_folder_alone_says_what_the_whole_comparison_says(
    conn: sqlite3.Connection, scans: tuple[int, int]
) -> None:
    compared = pair(conn, scans)
    counted, moves = count(conn, compared)
    for status in Status:
        listed = {
            f.rel_path
            for group in counted.folders[status]
            for f in diff.files_in(conn, compared, status, group.folder_id, moves)
        }
        assert listed == {path for path, s in EXPECTED.items() if s is status}, status


def test_a_folder_of_another_analysis_shows_nothing(
    conn: sqlite3.Connection, scans: tuple[int, int]
) -> None:
    compared = pair(conn, scans)
    _, moves = count(conn, compared)
    assert diff.files_in(conn, compared, Status.ONLY_A, 10**9, moves) == []
    assert diff.folder_path(conn, compared.a, 10**9) is None
    a_file = next(f.a for f in diff.all_files(conn, compared, moves) if f.a is not None)
    assert diff.files_in(conn, compared, Status.SAME, a_file.entry_id, moves) == []


def seen(size: int, mtime_s: float) -> Seen:
    return Seen(1, 1, size, int(mtime_s * 1e9))


@pytest.mark.parametrize(
    ("a", "b", "status"),
    [
        (seen(5, 0), seen(5, 1.999), Status.SAME),
        (seen(5, 0), seen(5, 2), Status.SAME_SIZE),
        (seen(5, 0), seen(6, 0), Status.DIFFERENT),
        (seen(5, 0), None, Status.ONLY_A),
        (None, seen(5, 0), Status.ONLY_B),
    ],
)
def test_status_rules(a: Seen | None, b: Seen | None, status: Status) -> None:
    assert diff.status_of(a, b) is status


def test_merging_two_sorted_lists() -> None:
    one = seen(1, 0)
    merged = list(
        diff.merge([(b"a", one), (b"c", one), (b"d", one)], [(b"b", one), (b"c", one), (b"e", one)])
    )
    assert [(f.rel_path, f.status) for f in merged] == [
        (b"a", Status.ONLY_A),
        (b"b", Status.ONLY_B),
        (b"c", Status.SAME),
        (b"d", Status.ONLY_A),
        (b"e", Status.ONLY_B),
    ]
    assert list(diff.merge([], [])) == []
    assert [f.status for f in diff.merge([], [(b"z", one)])] == [Status.ONLY_B]


def test_an_analysis_that_recorded_nothing_cannot_be_compared() -> None:
    from treeaudit.db.connection import connect_memory

    with closing(connect_memory()) as memory, pytest.raises(diff.CompareError):
        diff.side_of(memory, 1)


def test_comparison_takes_constant_time_per_file(
    conn: sqlite3.Connection, scans: tuple[int, int]
) -> None:
    """A rough guard against a quadratic plan: 2 x 20 000 files in a few seconds
    (measured: 1 000 000 files a side in 4 s on the maintainer's machine)."""
    import time

    rows = []
    for scan_id in (1_000_001, 1_000_002):
        conn.execute(
            "INSERT INTO scan (id, root_id, root_path, subpath, status, started_at, options) "
            "VALUES (?, 'r', '/x', '', 'complete', '2026', '{}')",
            (scan_id,),
        )
        rows.append((scan_id, 1, None, 0, b"", b""))
        for i in range(20_000):
            name = b"f%05d" % i
            rows.append((scan_id, i + 2, 1, 1, name, name))
    conn.executemany(
        "INSERT INTO entry (scan_id, entry_id, parent_id, depth, name, name_display, "
        "name_valid_utf8, rel_path, rel_path_display, kind, size, allocated_size, mtime_ns, "
        "mode, uid, gid, dev, ino, nlink) "
        "VALUES (?1, ?2, ?3, ?4, ?5, '', 1, ?6, '', "
        "CASE WHEN ?4 = 0 THEN 'dir' ELSE 'file' END, 1, 1, 0, 0, 0, 0, 0, ?2, 1)",
        rows,
    )
    started = time.perf_counter()
    counted, _ = count(
        conn, diff.Pair(diff.side_of(conn, 1_000_001), diff.side_of(conn, 1_000_002))
    )
    assert counted.totals[Status.SAME].files == 20_000
    assert time.perf_counter() - started < 10


def assert_escaped(text: str) -> None:
    """A hostile name never reaches the page as markup (the CSP and the
    template rules are checked page by page in test_web.py)."""
    assert XSS not in text
    assert "onerror=alert" not in text.replace("&lt;img src=x onerror=alert(1)&gt;", "")


# --- the pages ---------------------------------------------------------------------------------


def test_home_offers_the_comparison_once_there_are_two_analyses(client: TestClient) -> None:
    assert "/compare" not in client.get("/").text
    scan(client, "copy")
    assert "/compare" not in client.get("/").text
    scan(client, "main", "Documents")
    assert 'href="/compare"' in client.get("/").text


def test_choice_page(client: TestClient, scans: tuple[int, int]) -> None:
    page = client.get("/compare")
    assert page.status_code == 200
    assert page.text.count("<option") == 4  # both analyses, in both lists
    same = client.get(f"/compare?a={scans[0]}&b={scans[0]}")
    assert same.status_code == 422
    assert "deux analyses différentes" in same.text


def test_long_places_keep_their_end_in_the_choice() -> None:
    assert compare_app._tail("/court/Photos") == "/court/Photos"
    long = "/run/media/moi/" + "x" * 80 + "/Sauvegarde/Photos"
    shown = compare_app._tail(long)
    assert len(shown) == compare_app.CHOICE_WIDTH
    assert shown.startswith("…") and shown.endswith("/Sauvegarde/Photos")


def test_choice_page_with_a_single_analysis(client: TestClient) -> None:
    scan(client, "copy")
    page = client.get("/compare")
    assert page.status_code == 200
    assert "au moins deux analyses" in page.text
    assert "<select" not in page.text


def test_comparison_page(client: TestClient, scans: tuple[int, int]) -> None:
    a, b = scans
    page = client.get(f"/compare?a={a}&b={b}")
    assert page.status_code == 200
    assert_escaped(page.text)
    assert "Comparaison partielle" not in page.text
    # What is missing from the backup comes first, by folder.
    assert "Seulement dans A" in page.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in page.text
    for status in Status:
        listed = client.get(f"/compare?a={a}&b={b}&voir={status.value}")
        assert listed.status_code == 200
        assert_escaped(listed.text)


def test_files_of_a_folder(
    client: TestClient, conn: sqlite3.Connection, scans: tuple[int, int]
) -> None:
    a, b = scans
    counted, _ = count(conn, pair(conn, scans))
    for status in Status:
        for group in counted.folders[status]:
            page = client.get(f"/compare?a={a}&b={b}&voir={status.value}&dossier={group.folder_id}")
            assert page.status_code == 200
            assert_escaped(page.text)
    start = next(g for g in counted.folders[Status.ONLY_A] if g.files == 3)  # starting folder
    page = client.get(f"/compare?a={a}&b={b}&voir=only_a&dossier={start.folder_id}").text
    assert "caf\\xe9.txt" in page
    assert "absent" in page
    # A folder with no file of that status is not shown.
    assert (
        client.get(f"/compare?a={a}&b={b}&voir=same&dossier={start.folder_id + 10**6}").status_code
        == 404
    )


def test_the_view_pages_folders_and_files(
    client: TestClient,
    conn: sqlite3.Connection,
    scans: tuple[int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(compare_app, "FOLDERS_PER_PAGE", 1)
    monkeypatch.setattr(compare_app, "FILES_PER_PAGE", 1)
    a, b = scans
    first = client.get(f"/compare?a={a}&b={b}&voir=only_a").text
    assert "Page 1 sur 4" in first  # sub, old, the hostile folder, the starting folder
    last = client.get(f"/compare?a={a}&b={b}&voir=only_a&page=99").text
    assert "Page 4 sur 4" in last


def test_comparison_refusals(client: TestClient, scans: tuple[int, int]) -> None:
    a, b = scans
    assert client.get(f"/compare?a={a}&b=999").status_code == 404
    assert client.get(f"/compare?a={a}&b={b}&voir=nope").status_code == 422
    assert client.get(f"/compare?a={a}&b={b}&page=0").status_code == 422
    assert client.get(f"/export/compare.csv?a={a}&b={a}").status_code == 422


def test_a_running_analysis_is_not_compared(
    client: TestClient, tmp_path: Path, scans: tuple[int, int]
) -> None:
    with closing(sqlite3.connect(database_path(str(tmp_path / "data")))) as raw:
        raw.execute("UPDATE scan SET status = 'running' WHERE id = ?", (scans[1],))
        raw.commit()
    assert client.get(f"/compare?a={scans[0]}&b={scans[1]}").status_code == 409
    assert str(scans[1]) not in [
        line.split('"')[1] for line in client.get("/compare").text.split("<option value=")[1:]
    ]


def test_an_incomplete_analysis_gives_a_partial_comparison(
    client: TestClient, tmp_path: Path, scans: tuple[int, int]
) -> None:
    with closing(sqlite3.connect(database_path(str(tmp_path / "data")))) as raw:
        raw.execute("UPDATE scan SET status = 'incomplete', errors = 3 WHERE id = ?", (scans[1],))
        raw.commit()
    page = client.get(f"/compare?a={scans[0]}&b={scans[1]}").text
    assert "Comparaison partielle : l'analyse B" in page
    assert "3 élément(s) illisible(s)" in page


def test_the_comparison_is_counted_once_then_forgotten_with_either_analysis(
    client: TestClient, conn: sqlite3.Connection, scans: tuple[int, int]
) -> None:
    a, b = scans

    def cached() -> list[str]:
        return [
            row[0]
            for row in conn.execute("SELECT key FROM summary_cache WHERE key LIKE 'compare:%'")
        ]

    client.get(f"/compare?a={a}&b={b}")
    client.get(f"/compare?a={b}&b={a}")
    version = compare_app.CACHE_VERSION
    assert sorted(cached()) == sorted([f"compare:{a}:{b}:{version}", f"compare:{b}:{a}:{version}"])
    moved = "SELECT count(*) FROM compare_move"
    assert conn.execute(moved).fetchone()[0] == 2  # one file moved, in each direction
    assert client.post(f"/api/scans/{b}/forget", json={}, headers=CSRF).status_code == 200
    assert cached() == []
    assert conn.execute(moved).fetchone()[0] == 0  # gone with the analysis (foreign keys)


def test_an_analysis_forgotten_while_compared_is_not_kept_under_its_number(
    client: TestClient,
    tmp_path: Path,
    scans: tuple[int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its number goes to the next analysis: a result kept under it would be wrong."""
    a, b = scans
    counted = diff.summary

    def forgetting(*args: object, **kwargs: object) -> diff.Summary:
        found = counted(*args, **kwargs)  # type: ignore[arg-type]
        with closing(connect(str(tmp_path / "data"))) as other:
            assert scans_db.forget_scan(other, b)
        return found

    monkeypatch.setattr(diff, "summary", forgetting)
    response = client.get(f"/compare?a={a}&b={b}")
    assert response.status_code == 409
    assert "oubliée pendant la comparaison" in response.text
    with closing(connect(str(tmp_path / "data"))) as check:
        assert check.execute("SELECT count(*) FROM compare_move").fetchone()[0] == 0
        assert (
            check.execute(
                "SELECT count(*) FROM summary_cache WHERE key LIKE 'compare:%'"
            ).fetchone()[0]
            == 0
        )


def test_csv_export(client: TestClient, scans: tuple[int, int]) -> None:
    a, b = scans
    response = client.get(f"/export/compare.csv?a={a}&b={b}")
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows[0] == [
        "path",
        "status",
        "size_a",
        "mtime_ns_a",
        "size_b",
        "mtime_ns_b",
        "moved_to",
    ]
    by_path = {row[0]: row for row in rows[1:]}
    assert len(by_path) == len(EXPECTED)
    assert by_path["sub/extra.txt"][1:4] == ["only_b", "", ""]
    assert by_path["caf\\xe9.txt"][1] == "only_a"
    assert by_path["old/moved.jpg"][1] == "moved"
    assert by_path["old/moved.jpg"][6] == "new/moved.jpg"
    assert "new/moved.jpg" not in by_path  # given with A's file, not on its own
    # A name read as a formula by a spreadsheet is neutralised.
    assert by_path[f"'{FORMULA}.txt"][1] == "only_a"
    assert all(not row[0].startswith(("=", "+", "-", "@")) for row in rows[1:])


def test_seen_of_a_diff_is_the_side_that_holds_it() -> None:
    one = seen(1, 0)
    assert FileDiff(b"x", Status.ONLY_B, None, one).held is one
    assert FileDiff(b"x", Status.ONLY_A, one, None).held is one


# --- files probably moved --------------------------------------------------------------------


def lone(name: bytes, entry_id: int, size: int, mtime_s: float) -> diff.Lone:
    return diff.Lone(name, Seen(entry_id, 1, size, int(mtime_s * 1e9)))


def test_lone_files_are_paired_one_to_one_by_name_size_and_date() -> None:
    a = [
        lone(b"a.txt", 1, 5, 0),
        lone(b"dup.txt", 2, 5, 0),
        lone(b"dup.txt", 3, 5, 0),
        lone(b"late.txt", 4, 5, 0),
        lone(b"other.txt", 5, 5, 0),
    ]
    b = [
        lone(b"dup.txt", 12, 5, 1.5),
        lone(b"late.txt", 14, 5, 2),
        lone(b"other.txt", 15, 6, 0),
        lone(b"z.txt", 16, 5, 0),
    ]
    pairs = [(x.seen.entry_id, y.seen.entry_id) for x, y in diff.pair_lone(a, b)]
    assert pairs == [(2, 12)]  # one copy each; 2 s apart is not the same date; other size


def test_pairing_is_linear_for_thousands_of_files_sharing_a_name() -> None:
    """npm gives every file the same date: thousands of identical licence
    files must not be compared each with each."""
    import time

    a = [lone(b"LICENSE", i, 1077, 0) for i in range(20_000)]
    b = [lone(b"LICENSE", 100_000 + i, 1077, 0) for i in range(20_000)]
    started = time.perf_counter()
    assert sum(1 for _ in diff.pair_lone(a, b)) == 20_000
    assert time.perf_counter() - started < 5


def test_the_bilan_offers_to_compare(client: TestClient, scans: tuple[int, int]) -> None:
    assert f'href="/compare?a={scans[0]}"' in client.get(f"/scans/{scans[0]}").text
    page = client.get(f"/compare?a={scans[0]}").text
    assert f'<option value="{scans[0]}" selected>' in page


def test_a_moved_file_shows_where_b_has_it(
    client: TestClient, conn: sqlite3.Connection, scans: tuple[int, int]
) -> None:
    a, b = scans
    counted, _ = count(conn, pair(conn, scans))
    assert counted.totals[Status.MOVED].files == 1
    folder = counted.folders[Status.MOVED][0].folder_id
    page = client.get(f"/compare?a={a}&b={b}&voir=moved&dossier={folder}").text
    assert "moved.jpg" in page
    assert "dans B : " in page and "copy/new/moved.jpg" in page
