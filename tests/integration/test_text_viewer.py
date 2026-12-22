"""Text viewer (D-078): the start of an indexed text file, shown as plain text."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from treeaudit.core.config import AppConfig, RootConfig
from treeaudit.duplicates.reader import Expected
from treeaudit.preview.reading import PreviewError, RootUnavailableError, read_start
from treeaudit.preview.text import (
    TEXT_LIMIT,
    decode,
    looks_secret,
    offers_text,
    read_text,
)
from treeaudit.roots.mountinfo import MountTable
from treeaudit.roots.registry import evaluate_roots
from treeaudit.web.app import create_app

CSRF = {"X-TreeAudit-Request": "1"}
MARKER = "ZQX-marqueur-du-contenu-7731"


def expected_of(path: Path) -> Expected:
    st = os.lstat(path)
    return Expected(st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def root_id(path: Path) -> tuple[int, int]:
    st = os.lstat(path)
    return st.st_dev, st.st_ino


# --- decoding ---------------------------------------------------------------------------------


def test_utf8_with_its_bom_and_windows_line_ends() -> None:
    assert decode("\ufeffété\r\nhiver\n".encode(), complete=True) == ("été\nhiver\n", "UTF-8")


def test_older_french_files_fall_back_to_windows_1252() -> None:
    assert decode("café \u2013 œuvre 5 €".encode("cp1252"), complete=True) == (
        "café \u2013 œuvre 5 €",
        "Windows-1252",
    )


def test_a_nul_byte_means_a_binary_file() -> None:
    with pytest.raises(PreviewError, match="binaire"):
        decode(b"ELF\x00\x01\x02", complete=True)
    with pytest.raises(PreviewError, match="binaire"):
        decode("texte".encode("utf-16"), complete=True)


def test_a_character_cut_at_the_limit_is_dropped_not_mangled() -> None:
    raw = "é".encode() * 10
    text, encoding = decode(raw[:-1], complete=False)
    assert (text, encoding) == ("é" * 9, "UTF-8")


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        (b"\x1b[31mrouge\x1b[0m", "\\x1b[31mrouge\\x1b[0m"),
        ("abc\u202edcba".encode(), "abc\\u202edcba"),
        (b"a\tb\nc", "a\tb\nc"),
        (b"progress 10%\rprogress 20%", "progress 10%\\x0dprogress 20%"),
        (b"bell\x07", "bell\\x07"),
        ("\u2066isolate\u2069".encode(), "\\u2066isolate\\u2069"),
    ],
)
def test_control_characters_are_written_out(raw: bytes, shown: str) -> None:
    assert decode(raw, complete=True)[0] == shown


@pytest.mark.parametrize(
    ("kind", "name", "size", "offered"),
    [
        ("file", b"notes.txt", 10, True),
        ("file", b"README", 10, True),
        ("file", b"script.PY", 10, True),
        ("file", b".bashrc", 10, True),  # no extension
        ("file", b"photo.jpg", 10, False),
        ("file", b"film.mkv", 10, False),
        ("file", b"vide.txt", 0, False),
        ("file", b"inconnu.txt", None, False),
        ("dir", b"notes.txt", 10, False),
        ("symlink", b"notes.txt", 10, False),
        ("other", b"fifo", 10, False),
    ],
)
def test_where_the_viewer_is_offered(
    kind: str, name: bytes, size: int | None, offered: bool
) -> None:
    assert offers_text(kind, name, size) is offered


@pytest.mark.parametrize(
    ("name", "secret"),
    [
        (b".env", True),
        (b".env.local", True),
        (b"id_rsa", True),
        (b"ID_ED25519", True),
        (b"serveur.key", True),
        (b"cert.pem", True),
        (b".netrc", True),
        (b"id_rsa.pub", False),
        (b"notes.txt", False),
        (b"environnement.txt", False),
    ],
)
def test_names_that_look_secret(name: bytes, secret: bool) -> None:
    assert looks_secret(name) is secret


# --- reading ----------------------------------------------------------------------------------


def test_only_the_start_of_a_big_file_is_read(tmp_path: Path) -> None:
    big = tmp_path / "journal.log"
    big.write_bytes(b"ligne\n" * 50_000)
    got = read_text(str(tmp_path), root_id(tmp_path), b"journal.log", expected_of(big))
    assert got.shown_bytes == TEXT_LIMIT and got.total_bytes == 300_000 and got.truncated
    assert got.text == ("ligne\n" * 50_000)[:TEXT_LIMIT]


def test_a_small_file_is_read_whole(tmp_path: Path) -> None:
    small = tmp_path / "a.txt"
    small.write_text("bonjour\n")
    got = read_text(str(tmp_path), root_id(tmp_path), b"a.txt", expected_of(small))
    assert (got.text, got.encoding, got.truncated) == ("bonjour\n", "UTF-8", False)


def test_a_modified_file_is_not_shown(tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_text("avant")
    expected = expected_of(file)
    file.write_text("après, plus long")
    with pytest.raises(PreviewError, match="modifié"):
        read_text(str(tmp_path), root_id(tmp_path), b"a.txt", expected)


def test_a_folder_swapped_for_a_symlink_is_never_followed(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "Docs").mkdir(parents=True)
    file = root / "Docs" / "a.txt"
    file.write_text("texte")
    expected = expected_of(file)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.link(file, outside / "a.txt")  # same inode: only the symlink can betray it
    file.unlink()
    (root / "Docs").rmdir()
    (root / "Docs").symlink_to(outside)
    with pytest.raises(PreviewError):
        read_text(str(root), root_id(root), b"Docs/a.txt", expected)


def test_a_named_pipe_is_refused_without_waiting(tmp_path: Path) -> None:
    fifo = tmp_path / "tube"
    os.mkfifo(fifo)
    st = os.lstat(fifo)
    expected = Expected(st.st_dev, st.st_ino, 10, st.st_mtime_ns)
    with pytest.raises(PreviewError):  # would hang without O_NONBLOCK
        read_start(str(tmp_path), root_id(tmp_path), b"tube", expected, TEXT_LIMIT)


def test_private_folders_are_never_read_and_nothing_leaks(tmp_path: Path) -> None:
    (tmp_path / ".ssh").mkdir()
    key = tmp_path / ".ssh" / "config"
    key.write_text("Host x")
    before = len(os.listdir("/proc/self/fd"))
    with pytest.raises(PreviewError, match="privé"):
        read_text(
            str(tmp_path),
            root_id(tmp_path),
            b".ssh/config",
            expected_of(key),
            private_paths=frozenset({b".ssh"}),
        )
    gone = tmp_path / "gone"
    with pytest.raises(RootUnavailableError):
        read_text(str(gone), (1, 1), b"a.txt", Expected(1, 1, 1, 0))
    assert len(os.listdir("/proc/self/fd")) == before


# --- through the web server ------------------------------------------------------------------


@pytest.fixture
def disk(tmp_path: Path) -> Path:
    root = tmp_path / "disque"
    root.mkdir()
    (root / "notes.txt").write_text(
        f"{MARKER}\n<script>alert(1)</script>\n\x1b[2Jeffacé\nabc\u202edcba\n"
    )
    (root / ".env").write_text(f"MOT_DE_PASSE={MARKER}\n")
    (root / "journal.log").write_bytes(b"x" * (TEXT_LIMIT + 10))
    (root / "programme").write_bytes(b"\x7fELF\x00\x00")
    (root / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (root / "change.txt").write_text("avant")
    return root


@pytest.fixture
def client(
    tmp_path: Path, disk: Path, data_disk_table: Callable[..., MountTable]
) -> Iterator[TestClient]:
    config = AppConfig(
        data_dir=str(tmp_path / "data"),
        roots=(RootConfig(id="d", path=str(disk), label="Disque"),),
    )
    mounts = data_disk_table(str(tmp_path))
    app = create_app(
        config,
        evaluate_roots(config, mounts, home=None),
        mounts=lambda: mounts,
        home=lambda: None,
        peer_check=None,
    )
    with TestClient(app, base_url="http://127.0.0.1:8765") as test_client:
        response = test_client.post(
            "/api/scans", json={"root_id": "d", "subpath": ""}, headers=CSRF
        )
        assert response.status_code == 202
        job = app.state.session.jobs.wait()
        assert job is not None and not job.running
        yield test_client
    app.state.session.jobs.cancel()
    app.state.session.jobs.wait()


def entry_ids(client: TestClient) -> tuple[int, dict[str, int]]:
    scan_id = client.get("/api/jobs/current").json()["job"]["scan_id"]
    listing = client.get(f"/scans/{scan_id}/space").text
    ids = {name: int(i) for i, name in re.findall(r'entries/(\d+)">📄 ([^<]+)</a>', listing)}
    return scan_id, ids


def test_the_fiche_offers_the_viewer_for_text_only(client: TestClient) -> None:
    scan_id, ids = entry_ids(client)
    for name, offered in (("notes.txt", True), ("programme", True), ("photo.png", False)):
        fiche = client.get(f"/scans/{scan_id}/entries/{ids[name]}").text
        assert ("📄 Voir le texte" in fiche) is offered, name
    # The fiche itself never reads the content.
    assert MARKER not in client.get(f"/scans/{scan_id}/entries/{ids['notes.txt']}").text


def test_the_text_is_shown_as_plain_text(client: TestClient) -> None:
    scan_id, ids = entry_ids(client)
    response = client.get(f"/scans/{scan_id}/entries/{ids['notes.txt']}/text")
    assert response.status_code == 200
    page = response.text
    assert MARKER in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "<script>alert" not in page
    assert "\\x1b[2Jeffacé" in page and "\x1b" not in page
    assert "abc\\u202edcba" in page and "\u202e" not in page
    # Real newlines: the page's general escaping of names must not reach the text.
    assert f'<pre class="text-view" translate="no">{MARKER}\n&lt;script&gt;' in page
    assert "\\x0a" not in page
    assert "Fichier entier" in page and "UTF-8" in page
    assert response.headers["cache-control"] == "no-store"


def test_a_big_file_shows_its_start_only(client: TestClient) -> None:
    scan_id, ids = entry_ids(client)
    page = client.get(f"/scans/{scan_id}/entries/{ids['journal.log']}/text").text
    assert "Début du fichier seulement" in page
    assert "x" * TEXT_LIMIT in page and "x" * (TEXT_LIMIT + 1) not in page


def test_a_secret_name_asks_first(client: TestClient) -> None:
    scan_id, ids = entry_ids(client)
    url = f"/scans/{scan_id}/entries/{ids['.env']}/text"
    first = client.get(url)
    assert first.status_code == 200
    assert "mot de passe ou une clé" in first.text and MARKER not in first.text
    assert f'href="{url}?confirme=1"' in first.text
    confirmed = client.get(f"{url}?confirme=1")
    assert confirmed.status_code == 200 and MARKER in confirmed.text
    assert client.get(f"{url}?confirme=2").status_code == 422


def test_refusals_are_explained(client: TestClient, disk: Path) -> None:
    scan_id, ids = entry_ids(client)
    binary = client.get(f"/scans/{scan_id}/entries/{ids['programme']}/text")
    assert binary.status_code == 409 and "fichier binaire" in binary.text
    (disk / "change.txt").write_text("après la modification")
    changed = client.get(f"/scans/{scan_id}/entries/{ids['change.txt']}/text")
    assert changed.status_code == 409 and "modifié" in changed.text
    assert client.get(f"/scans/{scan_id}/entries/{ids['photo.png']}/text").status_code == 422
    assert client.get(f"/scans/{scan_id}/entries/999999/text").status_code == 404
    assert client.get(f"/scans/999/entries/{ids['notes.txt']}/text").status_code == 404


def test_the_content_is_never_logged_nor_stored(
    client: TestClient, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    scan_id, ids = entry_ids(client)
    with caplog.at_level(logging.DEBUG):
        for name in ("notes.txt", ".env"):
            assert (
                client.get(f"/scans/{scan_id}/entries/{ids[name]}/text?confirme=1").status_code
                == 200
            )
    assert MARKER not in caplog.text
    for path in (tmp_path / "data").rglob("*"):
        if path.is_file():
            assert MARKER.encode() not in path.read_bytes(), path
