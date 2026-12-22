"""Tidying (D-041): plan from the index, then the real scripts on a test tree."""

from __future__ import annotations

import hashlib
import os
import struct
import subprocess
import threading
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest

from treeaudit.core.config import AppConfig, RootConfig
from treeaudit.db.connection import connect
from treeaudit.organize import subfolders
from treeaudit.organize.adjustments import DESTINATION
from treeaudit.organize.plan import Plan, make_plan
from treeaudit.organize.script import tidy_script, undo_script
from treeaudit.photos.runner import execute_photo_dates
from treeaudit.roots.mountinfo import MountTable
from treeaudit.scanner.runner import ScanRequest, execute_scan
from treeaudit.web.organize_query import adjustments_from_query

PHOTO_TIME = 1_563_000_000  # July 2019


def touch(path: Path, content: bytes = b"x", mtime: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


@pytest.fixture
def messy(tmp_path: Path) -> Path:
    root = tmp_path / "Vieux disque"
    # An album: only photos, kept whole with its name.
    for i in range(3):
        touch(root / "Vacances Bretagne" / f"IMG_{i}.jpg", b"p" * (i + 1), PHOTO_TIME)
    touch(root / "Vacances Bretagne" / "Thumbs.db")  # clutter: still an album
    # A mixed folder: split by type.
    touch(root / "Bazar" / "facture.pdf", b"f")
    touch(root / "Bazar" / "chanson.mp3", b"m")
    touch(root / "Bazar" / "film.mkv", b"v", PHOTO_TIME)
    touch(root / "Bazar" / "photo.jpg", b"same name", PHOTO_TIME)
    touch(root / "Bazar" / ".config-appli", b"hidden")  # stays
    touch(root / "Bazar" / "Sous dossier" / "notes.txt", b"n")
    # A project: moved whole, never split.
    touch(root / "mon-site" / "package.json", b"{}")
    touch(root / "mon-site" / "src" / "index.js", b"js")
    touch(root / "mon-site" / "logo.png", b"png")
    # A game library: the whole Steam folder moves, never steamapps alone.
    touch(root / "Jeux" / "Steam" / "steamapps" / "common" / "jeu" / "jeu.bin", b"g")
    touch(root / "Jeux" / "Steam" / "steam.sh", b"#!/bin/sh")
    # Loose files at the top, one with a name already taken in the same folder.
    touch(root / "photo.jpg", b"other photo", PHOTO_TIME)
    touch(root / "$(touch PWNED) -rf.txt", b"hostile name")
    (root / "lien").symlink_to("Bazar")  # stays
    (root / "vide").mkdir()  # stays
    return root


def scan_and_plan(
    tmp_path: Path, root: Path, data_disk_table: Callable[..., MountTable]
) -> tuple[Plan, int]:
    config = AppConfig(
        data_dir=str(tmp_path / "data"), roots=(RootConfig(id="r", path=str(root), label="r"),)
    )
    outcome = execute_scan(
        config,
        ScanRequest(root=config.roots[0]),
        mounts=data_disk_table(str(tmp_path)),
        home=None,
        cancel=threading.Event(),
    )
    conn = connect(config.data_dir)
    try:
        start = conn.execute(
            "SELECT entry_id FROM entry WHERE scan_id = ? AND depth = 0", (outcome.scan_id,)
        ).fetchone()[0]
        return make_plan(conn, outcome.scan_id, start), outcome.scan_id
    finally:
        conn.close()


def snapshot(root: Path) -> dict[str, str]:
    """Every file (relative path -> SHA-256), links as their target."""
    found = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        if path.is_symlink():
            found[rel] = "-> " + os.readlink(path)
        elif path.is_file():
            found[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def run_script(text: str, where: Path) -> subprocess.CompletedProcess[str]:
    script = where / "script.sh"
    script.write_text(text, encoding="utf-8")
    return subprocess.run(  # noqa: S603 - our own generated script, on a test tree
        ["bash", str(script)],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_plan_keeps_albums_and_projects_whole(
    tmp_path: Path, messy: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    plan, _ = scan_and_plan(tmp_path, messy, data_disk_table)
    moves = {move.source: move for move in plan.moves}
    assert moves["Vacances Bretagne"].target == f"{DESTINATION}/Photos/2019/Vacances Bretagne"
    assert moves["Vacances Bretagne"].kind == "dir"
    assert moves["mon-site"].target == f"{DESTINATION}/Projets/mon-site"
    assert not any(source.startswith("mon-site/") for source in moves)  # never split
    assert moves["Jeux/Steam"].target == f"{DESTINATION}/Logiciels/Steam"
    assert not any(source.startswith("Jeux/Steam/") for source in moves)
    assert moves["Bazar/facture.pdf"].target == f"{DESTINATION}/Documents/facture.pdf"
    assert moves["Bazar/chanson.mp3"].target == f"{DESTINATION}/Musique/chanson.mp3"
    assert moves["Bazar/film.mkv"].target == f"{DESTINATION}/Vidéos/2019/film.mkv"
    assert moves["Bazar/Sous dossier"].category == "Documents"  # homogeneous too
    # Two photos named alike: the second one is renamed, and said so.
    photos = sorted((moves["photo.jpg"], moves["Bazar/photo.jpg"]), key=lambda m: m.target)
    assert [m.target for m in photos] == [
        f"{DESTINATION}/Photos/2019/photo (2).jpg",
        f"{DESTINATION}/Photos/2019/photo.jpg",
    ]
    assert [m.renamed for m in photos] == [True, False]
    kept = {k.path: k.reason for k in plan.kept}
    assert "Bazar/.config-appli" in kept and "lien" in kept and "vide" in kept
    assert plan.categories()["Photos"][0] == 3  # the album and two loose photos


def test_a_copied_photo_goes_by_the_date_in_its_name(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    # A backup copy: every file got the date of the copy (2024).
    copy_time = 1_717_000_000
    root = tmp_path / "Sauvegarde"
    touch(root / "Vrac" / "IMG_20170812_101010.jpg", b"a", copy_time)
    touch(root / "Vrac" / "plage.jpg", b"b", copy_time)
    touch(root / "Vrac" / "notes.txt", b"c", copy_time)
    for i in range(3):
        touch(root / "Album" / f"IMG_2015070{i + 1}_120000.jpg", b"p" * (i + 1), copy_time)
    plan, _ = scan_and_plan(tmp_path, root, data_disk_table)
    moves = {move.source: move for move in plan.moves}
    dated = moves["Vrac/IMG_20170812_101010.jpg"]
    assert dated.target == f"{DESTINATION}/Photos/2017/IMG_20170812_101010.jpg"
    assert "année tirée du nom" in dated.reason
    plain = moves["Vrac/plage.jpg"]
    assert plain.target == f"{DESTINATION}/Photos/2024/plage.jpg"
    assert "année tirée du nom" not in plain.reason
    # An album moves whole, under the year most of its names give.
    assert moves["Album"].target == f"{DESTINATION}/Photos/2015/Album"


def box_ftyp() -> bytes:
    return struct.pack(">I4s", 20, b"ftyp") + b"isom\0\0\0\0isom"


def exif_photo(taken: str | None, salt: bytes) -> bytes:
    """A JPEG whose EXIF holds this DateTimeOriginal ("2019:07:14 10:00:00")."""
    tiff = b"II*\0" + struct.pack("<IHI", 8, 0, 0)
    if taken is not None:
        value = taken.encode() + b"\0"
        tiff = (
            b"II*\0"
            + struct.pack("<I", 8)
            + struct.pack("<HHHIII", 1, 0x8769, 4, 1, 26, 0)
            + struct.pack("<HHHIII", 1, 0x9003, 2, len(value), 44, 0)
            + value
        )
    app1 = b"Exif\0\0" + tiff
    return b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9" + salt


def test_the_date_a_photo_was_taken_comes_first_once_read(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    """D-071: a backup copy gave every file the date of the copy (May 2024)."""
    copy_time = 1_717_000_000
    root = tmp_path / "Sauvegarde"
    # Sent later: the name says 17 August, the camera 12 August.
    touch(
        root / "Vrac" / "IMG_20170817_101010.jpg",
        exif_photo("2017:08:12 10:10:10", b"a"),
        copy_time,
    )
    for i in range(5):  # one outing, names that say nothing
        touch(
            root / "Vrac" / f"IMG_{1001 + i}.jpg",
            exif_photo(f"2019:07:14 1{i}:00:00", bytes([i])),
            copy_time,
        )
    touch(root / "Vrac" / "reçue.jpg", exif_photo(None, b"r"), copy_time)  # EXIF, no date
    touch(root / "Vrac" / "notes.txt", b"n", copy_time)  # a mixed folder: sorted file by file
    # A video copied the same day: dated by its recording time (mvhd, UTC).
    recorded = struct.pack(">I", 1_500_000_000 + 2_082_844_800)  # July 2017
    mvhd = struct.pack(">I4sI", 108, b"mvhd", 0) + recorded * 2 + b"\0" * 88
    movie = struct.pack(">I4s", 116, b"moov") + mvhd
    touch(root / "Vrac" / "clip.mp4", box_ftyp() + movie, copy_time)
    touch(root / "Vrac" / "horloge.jpg", exif_photo("2000:01:01 00:00:00", b"h"), copy_time)
    for i in range(3):
        touch(
            root / "Album" / f"P{i}.jpg",
            exif_photo(f"2015:03:0{i + 1} 12:00:00", bytes([i])),
            copy_time,
        )
    config = AppConfig(
        data_dir=str(tmp_path / "data"), roots=(RootConfig(id="r", path=str(root), label="r"),)
    )
    mounts = data_disk_table(str(tmp_path))
    scan_id = execute_scan(
        config,
        ScanRequest(root=config.roots[0]),
        mounts=mounts,
        home=None,
        cancel=threading.Event(),
    ).scan_id
    conn = connect(config.data_dir)
    try:
        start = conn.execute(
            "SELECT entry_id FROM entry WHERE scan_id = ? AND depth = 0", (scan_id,)
        ).fetchone()[0]
        before = {m.source: m for m in make_plan(conn, scan_id, start).moves}
        assert before["Vrac/IMG_1001.jpg"].target == f"{DESTINATION}/Photos/2024/IMG_1001.jpg"
        outcome = execute_photo_dates(
            config, scan_id, start, mounts=mounts, home=None, cancel=threading.Event()
        )
        assert (outcome.read, outcome.dated) == (12, 11)
        moves = {m.source: m for m in make_plan(conn, scan_id, start).moves}
        by_month = make_plan(
            conn, scan_id, start, adjustments_from_query([("par_mois", "1")])
        ).moves
        # Dates read by another version of the reader are not used.
        conn.execute("UPDATE photo_date SET reader = reader + 1")
        other_version = {m.source: m for m in make_plan(conn, scan_id, start).moves}
    finally:
        conn.close()
    clip = moves["Vrac/clip.mp4"]
    assert clip.target == f"{DESTINATION}/Vidéos/2017/clip.mp4"
    assert "date de prise de vue" in clip.reason
    sent = moves["Vrac/IMG_20170817_101010.jpg"]
    assert sent.target == f"{DESTINATION}/Photos/2017/IMG_20170817_101010.jpg"
    assert "date de prise de vue" in sent.reason and "nom" not in sent.reason
    assert sent.taken == date(2017, 8, 12)
    outing = moves["Vrac/IMG_1001.jpg"]
    assert outing.target == f"{DESTINATION}/Photos/2019/IMG_1001.jpg"
    assert other_version["Vrac/IMG_1001.jpg"].target == f"{DESTINATION}/Photos/2024/IMG_1001.jpg"
    # No date read: the date of the copy, as before (the clock never set is not believed).
    assert moves["Vrac/reçue.jpg"].target == f"{DESTINATION}/Photos/2024/reçue.jpg"
    assert moves["Vrac/horloge.jpg"].target == f"{DESTINATION}/Photos/2024/horloge.jpg"
    assert moves["Vrac/horloge.jpg"].taken is None
    # An album moves whole, under the year most of its photos were taken.
    assert moves["Album"].target == f"{DESTINATION}/Photos/2015/Album"
    # By month: files go into their month; an album keeps its year and its name.
    targets = {m.source: m.target for m in by_month}
    assert targets["Vrac/IMG_1001.jpg"] == f"{DESTINATION}/Photos/2019/2019-07/IMG_1001.jpg"
    assert targets["Vrac/IMG_20170817_101010.jpg"] == (
        f"{DESTINATION}/Photos/2017/2017-08/IMG_20170817_101010.jpg"
    )
    assert targets["Vrac/reçue.jpg"] == f"{DESTINATION}/Photos/2024/2024-05/reçue.jpg"
    assert targets["Album"] == f"{DESTINATION}/Photos/2015/Album"
    # The outing makes a day of its own, from the dates read.
    found = subfolders.propose("Photos", [m for m in moves.values() if m.category == "Photos"])
    day = [entry for entry, name in found.by_entry.items() if name == "2019-07-14"]
    assert len(day) == 5
    assert found.reasons[day[0]] == "même journée (14/07/2019, date de prise de vue)"


def test_by_month_comes_from_the_address() -> None:
    assert adjustments_from_query([("par_mois", "1")]).by_month
    assert adjustments_from_query([("par_mois", "1")]).any
    assert not adjustments_from_query([("par_mois", "0")]).by_month
    assert not adjustments_from_query([]).any


def test_icons_and_vector_images_go_to_graphics_without_a_year(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    """D-072: drawn, not taken. A real disk's icon set was about to become an album."""
    root = tmp_path / "Disque"
    for i in range(26):  # an icon set: vector images only
        touch(root / "icones" / f"arrow-{i}.svg", b"<svg/>" * (i + 1), PHOTO_TIME)
    for i in range(6):  # a theme: small PNG and GIF buttons, two SVG
        touch(root / "theme" / f"bouton-{i}.png", b"\x89PNG" + b"b" * (300 * i), PHOTO_TIME)
    touch(root / "theme" / "fond.gif", b"GIF89a" + b"g" * 900, PHOTO_TIME)
    touch(root / "theme" / "logo.svg", b"<svg/>", PHOTO_TIME)
    for i in range(6):  # old phone photos: tiny, but JPEG
        touch(root / "Nokia 2006" / f"Image{i:03d}.jpg", b"j" * (5000 + i), PHOTO_TIME)
    for i in range(3):  # screenshots: large PNG, with one drawing among them
        touch(root / "Captures" / f"capture-{i}.png", b"s" * 200_000 + bytes([i]), PHOTO_TIME)
    touch(root / "Captures" / "schema.svg", b"<svg/>", PHOTO_TIME)
    touch(root / "Bazar" / "logo-asso.svg", b"<svg/>", PHOTO_TIME)
    touch(root / "Bazar" / "favicon.ico", b"ico", PHOTO_TIME)
    touch(root / "Bazar" / "lettre.pdf", b"pdf", PHOTO_TIME)
    plan, _ = scan_and_plan(tmp_path, root, data_disk_table)
    moves = {move.source: move for move in plan.moves}
    assert moves["icones"].target == f"{DESTINATION}/Graphismes/icones"
    assert moves["icones"].reason == "icônes ou graphismes, dossier gardé tel quel"
    assert moves["theme"].target == f"{DESTINATION}/Graphismes/theme"
    assert moves["Nokia 2006"].target == f"{DESTINATION}/Photos/2019/Nokia 2006"
    # Mostly real images with a drawing: still an album, moved whole as before.
    assert moves["Captures"].target == f"{DESTINATION}/Photos/2019/Captures"
    assert moves["Bazar/logo-asso.svg"].target == f"{DESTINATION}/Graphismes/logo-asso.svg"
    assert moves["Bazar/favicon.ico"].target == f"{DESTINATION}/Graphismes/favicon.ico"
    assert plan.categories()["Graphismes"][0] == 4


def test_graphics_are_not_development() -> None:
    """Graphics may be the user's own work: the development shortcut leaves them."""
    from treeaudit.organize.categories import CATEGORIES, DEVELOPMENT, GRAPHICS, category_of

    assert GRAPHICS in CATEGORIES and GRAPHICS not in DEVELOPMENT
    assert category_of("svg") == GRAPHICS and category_of("jpg") == "Photos"
    assert category_of("psd") == "Photos"  # retouching, often of photos


def test_scripts_tidy_then_restore_everything_exactly(
    tmp_path: Path, messy: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    plan, scan_id = scan_and_plan(tmp_path, messy, data_disk_table)
    before = snapshot(messy)
    meta = {"title": "Vieux disque", "scan_id": scan_id, "date": "22 oct. 2026"}
    scripts = tmp_path / "scripts"
    scripts.mkdir()

    tidied = run_script(tidy_script(plan, str(messy), **meta), scripts)
    assert tidied.returncode == 0, tidied.stderr
    assert f"{len(plan.moves)} élément(s) rangé(s), 0 ignoré(s)" in tidied.stdout
    after = snapshot(messy)
    assert f"{DESTINATION}/Photos/2019/Vacances Bretagne/IMG_0.jpg" in after
    assert f"{DESTINATION}/Projets/mon-site/src/index.js" in after
    assert f"{DESTINATION}/Documents/$(touch PWNED) -rf.txt" in after
    assert "Bazar/.config-appli" in after and after["lien"] == "-> Bazar"
    assert sorted(before.values()) == sorted(after.values())  # nothing lost, nothing changed
    assert not (scripts / "PWNED").exists() and not (messy / "PWNED").exists()

    restored = run_script(undo_script(plan, str(messy), **meta), scripts)
    assert restored.returncode == 0, restored.stderr
    assert snapshot(messy) == before
    assert not (messy / DESTINATION).exists()


def test_script_skips_what_changed_and_never_overwrites(
    tmp_path: Path, messy: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    plan, scan_id = scan_and_plan(tmp_path, messy, data_disk_table)
    (messy / "Bazar" / "facture.pdf").write_bytes(b"modified since the analysis")
    occupied = messy / DESTINATION / "Musique" / "chanson.mp3"
    touch(occupied, b"already there")
    meta = {"title": "t", "scan_id": scan_id, "date": "d"}
    result = run_script(tidy_script(plan, str(messy), **meta), tmp_path)
    assert result.returncode == 0
    assert "Bazar/facture.pdf (modifié depuis l'analyse)" in result.stderr
    assert "Bazar/chanson.mp3 (la place est déjà prise" in result.stderr
    assert (messy / "Bazar" / "facture.pdf").read_bytes() == b"modified since the analysis"
    assert occupied.read_bytes() == b"already there"
    assert (messy / "Bazar" / "chanson.mp3").exists()


def test_walking_down_uses_the_parent_index() -> None:
    """Regression: SQLite walked down with the inode index (minutes, not seconds)."""
    from treeaudit.db.connection import connect_memory
    from treeaudit.organize.plan import LOAD_SQL

    conn = connect_memory()
    try:
        plan = [
            row["detail"] for row in conn.execute("EXPLAIN QUERY PLAN " + LOAD_SQL, (1, 1, 1, 1, 1))
        ]
    finally:
        conn.close()
    assert "SEARCH e USING INDEX entry_by_parent (scan_id=? AND parent_id=?)" in plan
    assert not any("entry_by_inode" in step for step in plan), plan
    # The photo dates (D-071) are looked up by key, never scanned.
    assert any(
        step.startswith("SEARCH d USING INDEX sqlite_autoindex_photo_date") for step in plan
    ), plan


# --- adjustments made by the user ----------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["a/b", "..", ".", ".cache", "-rf", "x" * 61, "a\nb", "a\\b", "  ", "nul\x00"],
)
def test_folder_names_are_checked(name: str) -> None:
    from treeaudit.organize.adjustments import AdjustmentError

    with pytest.raises(AdjustmentError):
        adjustments_from_query([("nom_Photos", name)] if name.strip() else [("destination", "/")])


def test_adjustments_from_the_query_string() -> None:
    from treeaudit.organize.adjustments import AdjustmentError

    adjust = adjustments_from_query(
        [
            ("exclure", "12"),
            ("categorie_7", "Archives"),
            ("categorie_8", ""),  # unchanged
            ("nom_Photos", " Images "),
            ("sous_9", "Factures EDF"),
            ("nom_Musique", "Musique"),  # same name: no change
            ("destination", "Classement 2026"),
            ("dir", "3"),  # not an adjustment: ignored
        ]
    )
    assert adjust.excluded == {12} and adjust.categories == {7: "Archives"}
    assert adjust.subfolders == {9: "Factures EDF"}
    assert adjust.names == {"Photos": "Images"} and adjust.destination == "Classement 2026"
    for bad in (
        [("exclure", "../1")],
        [("categorie_7", "Mes trucs")],  # not one of the categories
        [("categorie_x", "Archives")],
        [("nom_Inconnue", "x")],
        [("sous_9", "../../etc")],
        [("sous_x", "Factures")],
    ):
        with pytest.raises(AdjustmentError):
            adjustments_from_query(bad)


def test_adjusted_plan_and_scripts(
    tmp_path: Path, messy: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    from treeaudit.organize.adjustments import Adjustments
    from treeaudit.organize.plan import EXCLUDED

    plan, scan_id = scan_and_plan(tmp_path, messy, data_disk_table)
    ids = {move.source: move.entry_id for move in plan.moves}
    adjust = Adjustments(
        excluded=frozenset({ids["Vacances Bretagne"]}),
        categories={ids["Bazar/facture.pdf"]: "Archives"},
        subfolders={ids["Bazar/chanson.mp3"]: "Bretagne"},
        names={"Photos": "Images", "Archives": "Papiers"},
        destination="Classement",
    )
    conn = connect(str(tmp_path / "data"))
    try:
        start = conn.execute(
            "SELECT entry_id FROM entry WHERE scan_id = ? AND depth = 0", (scan_id,)
        ).fetchone()[0]
        adjusted = make_plan(conn, scan_id, start, adjust)
    finally:
        conn.close()
    moves = {move.source: move for move in adjusted.moves}
    assert "Vacances Bretagne" not in moves
    assert [(k.path, k.reason) for k in adjusted.excluded] == [("Vacances Bretagne", EXCLUDED)]
    assert moves["Bazar/facture.pdf"].target == "Classement/Papiers/facture.pdf"
    assert moves["Bazar/facture.pdf"].reason == "catégorie choisie par toi"
    assert moves["Bazar/film.mkv"].target == "Classement/Vidéos/2019/film.mkv"
    assert moves["Bazar/chanson.mp3"].target == "Classement/Musique/Bretagne/chanson.mp3"
    assert moves["photo.jpg"].target.startswith("Classement/Images/2019/")

    before = snapshot(messy)
    meta = {"title": "t", "scan_id": scan_id, "date": "d"}
    tidied = run_script(tidy_script(adjusted, str(messy), **meta), tmp_path)
    assert tidied.returncode == 0, tidied.stderr
    assert (messy / "Classement" / "Papiers" / "facture.pdf").is_file()
    assert (messy / "Vacances Bretagne" / "IMG_0.jpg").is_file()  # left in place
    assert not (messy / DESTINATION).exists()
    restored = run_script(undo_script(adjusted, str(messy), **meta), tmp_path)
    assert restored.returncode == 0, restored.stderr
    assert snapshot(messy) == before
    assert not (messy / "Classement").exists()


def test_a_folder_without_photos_put_in_photos_gets_no_year(
    tmp_path: Path, messy: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    """A project or a folder of documents put in Photos or Videos by the user
    has no year to go by: it goes into the category itself (it crashed)."""
    from treeaudit.organize.adjustments import Adjustments

    plan, scan_id = scan_and_plan(tmp_path, messy, data_disk_table)
    ids = {move.source: move.entry_id for move in plan.moves}
    adjust = Adjustments(
        categories={ids["Jeux/Steam"]: "Photos", ids["Bazar/Sous dossier"]: "Vidéos"}
    )
    conn = connect(str(tmp_path / "data"))
    try:
        start = conn.execute(
            "SELECT entry_id FROM entry WHERE scan_id = ? AND depth = 0", (scan_id,)
        ).fetchone()[0]
        adjusted = make_plan(conn, scan_id, start, adjust)
    finally:
        conn.close()
    moves = {move.source: move for move in adjusted.moves}
    assert moves["Jeux/Steam"].target == f"{DESTINATION}/Photos/Steam"
    assert moves["Bazar/Sous dossier"].target == f"{DESTINATION}/Vidéos/Sous dossier"
    # A real album keeps its year.
    assert moves["Vacances Bretagne"].target == f"{DESTINATION}/Photos/2019/Vacances Bretagne"


def test_a_name_alone_never_makes_a_program(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    root = tmp_path / "disque"
    touch(root / "notes" / "venv" / "important-notes.txt", b"n")  # only a note
    touch(root / "Images" / "venv" / "IMG_1.jpg", b"p", PHOTO_TIME)  # only photos
    touch(root / "Images" / "venv" / "IMG_2.jpg", b"q", PHOTO_TIME)
    touch(root / "outil" / "venv" / "pyvenv.cfg", b"home = /usr")  # a real one
    touch(root / "outil" / "venv" / "lib" / "site.py", b"x")
    touch(root / "outil" / "venv" / "lib" / "mod.so", b"y")
    plan, _ = scan_and_plan(tmp_path, root, data_disk_table)
    moves = {move.source: move for move in plan.moves}
    assert moves["notes"].category == "Documents"  # moved as a folder of documents
    assert moves["Images"].category == "Photos"
    assert moves["outil/venv"].category == "Logiciels"


def test_sizes_follow_the_explorer(
    tmp_path: Path, messy: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    plan, scan_id = scan_and_plan(tmp_path, messy, data_disk_table)
    conn = connect(str(tmp_path / "data"))
    try:
        from treeaudit.db.nodes import all_children, start_node

        start = start_node(conn, scan_id)
        assert start is not None
        shown = {node.rel_path: node.size for node in all_children(conn, scan_id, start.entry_id)}
    finally:
        conn.close()
    for move in plan.moves:
        if "/" not in move.source:  # top-level elements are listed by the explorer too
            assert move.space == shown[move.source], move.source
    album = next(m for m in plan.moves if m.source == "Vacances Bretagne")
    assert album.space >= album.size  # a folder: the place it uses, not just its bytes


def test_a_sparse_file_counts_the_place_it_uses(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    """1 GiB that takes nothing on the disk is not 1 GiB to tidy (D-047)."""
    root = tmp_path / "disque"
    root.mkdir()
    with open(root / "vm.img", "wb") as image:
        image.truncate(1024**3)
    if os.stat(root / "vm.img").st_blocks * 512 > 1024**2:
        pytest.skip("this filesystem does not keep sparse files")
    plan, _ = scan_and_plan(tmp_path, root, data_disk_table)
    (move,) = plan.moves
    assert move.size == 1024**3  # what the script checks before moving
    assert move.space < 1024**2  # what the page adds up
    assert sum(total[2] for total in plan.categories().values()) == move.space


def test_a_backup_with_a_loose_requirements_txt_is_not_moved_whole(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    """D-049: only its projects move whole; its photos are sorted like the others."""
    root = tmp_path / "disque"
    backup = root / "sauvegarde_cle"
    touch(backup / "requirements.txt", b"requests")
    touch(backup / "photo.jpg", b"p", PHOTO_TIME)
    touch(backup / "agent" / "pyproject.toml", b"[project]")
    touch(root / "script" / "requirements.txt", b"rich")
    touch(root / "script" / "run.py")
    plan, _ = scan_and_plan(tmp_path, root, data_disk_table)
    moves = {move.source: move.target for move in plan.moves}
    assert "sauvegarde_cle" not in moves
    assert moves["sauvegarde_cle/agent"] == f"{DESTINATION}/Projets/agent"
    assert moves["sauvegarde_cle/photo.jpg"].startswith(f"{DESTINATION}/Photos/2019/")
    assert moves["script"] == f"{DESTINATION}/Projets/script"


# --- security review V1 ------------------------------------------------------------


def _tidy_then_undo(
    tmp_path: Path, root: Path, data_disk_table: Callable[..., MountTable], **adjust: str
) -> tuple[Plan, subprocess.CompletedProcess[str], subprocess.CompletedProcess[str]]:

    config = AppConfig(
        data_dir=str(tmp_path / "data"), roots=(RootConfig(id="r", path=str(root), label="r"),)
    )
    outcome = execute_scan(
        config,
        ScanRequest(root=config.roots[0]),
        mounts=data_disk_table(str(tmp_path)),
        home=None,
        cancel=threading.Event(),
    )
    conn = connect(config.data_dir)
    try:
        start = conn.execute(
            "SELECT entry_id FROM entry WHERE scan_id = ? AND depth = 0", (outcome.scan_id,)
        ).fetchone()[0]
        plan = make_plan(conn, outcome.scan_id, start, adjustments_from_query(list(adjust.items())))
    finally:
        conn.close()
    meta = {"title": "t", "scan_id": outcome.scan_id, "date": "d"}
    scripts = tmp_path / "scripts"
    scripts.mkdir(exist_ok=True)
    tidied = run_script(tidy_script(plan, str(root), **meta), scripts)
    restored = run_script(undo_script(plan, str(root), **meta), scripts)
    return plan, tidied, restored


def test_a_link_named_like_the_destination_never_leads_outside(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    root, outside = tmp_path / "root", tmp_path / "outside"
    outside.mkdir()
    touch(root / "facture.pdf", b"f")
    touch(root / "photo.jpg", b"p", PHOTO_TIME)
    (root / DESTINATION).symlink_to(outside)  # planted: "Rangé" leads elsewhere
    plan, tidied, restored = _tidy_then_undo(tmp_path, root, data_disk_table)
    assert plan.destination == f"{DESTINATION} (2)"
    assert tidied.returncode == 0, tidied.stderr
    assert list(outside.iterdir()) == []  # nothing went through the link
    assert restored.returncode == 0 and (root / "facture.pdf").exists()


def test_a_chosen_destination_that_is_not_a_folder_is_refused(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    from treeaudit.organize.adjustments import AdjustmentError

    root = tmp_path / "root"
    touch(root / "facture.pdf", b"f")
    touch(root / "Classement", b"a file")
    with pytest.raises(AdjustmentError, match="n'est pas un dossier"):
        _tidy_then_undo(tmp_path, root, data_disk_table, destination="Classement")


def test_a_link_inside_the_destination_is_never_followed(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    root, outside = tmp_path / "root", tmp_path / "outside"
    outside.mkdir()
    touch(root / "facture.pdf", b"f")
    touch(root / "chanson.mp3", b"m")
    (root / DESTINATION).mkdir()
    (root / DESTINATION / "Documents").symlink_to(outside)  # planted inside
    (root / DESTINATION / "Mes vieux dossiers vides").mkdir()  # the user's own
    _, tidied, restored = _tidy_then_undo(tmp_path, root, data_disk_table)
    assert tidied.returncode == 0
    assert "facture.pdf (un dossier du chemin est un lien" in tidied.stderr
    assert list(outside.iterdir()) == [] and (root / "facture.pdf").exists()
    assert restored.returncode == 0, restored.stderr
    # Undo: everything back, the user's own empty folder kept, the link untouched.
    assert (root / "chanson.mp3").exists()
    assert (root / DESTINATION / "Mes vieux dossiers vides").is_dir()
    assert (root / DESTINATION / "Documents").is_symlink()
    assert not (root / DESTINATION / "Musique").exists()  # created by the tidying: removed


def test_a_tv_recording_named_ts_is_a_video_not_code(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    """Found on a real disk: ".ts" is also TypeScript; the size tells them apart."""
    root = tmp_path / "disque"
    touch(root / "enregistrement.ts", b"G" * (1024 * 1024))
    touch(root / "app.ts", b"export const x = 1;")
    touch(root / "types.d.ts", b"d" * (2 * 1024 * 1024))
    plan, _ = scan_and_plan(tmp_path, root, data_disk_table)
    categories = {move.source: move.category for move in plan.moves}
    assert categories == {
        "enregistrement.ts": "Vidéos",
        "app.ts": "Code",
        "types.d.ts": "Code",
    }


def test_a_folder_renamed_to_avoid_a_clash_keeps_its_dots(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    """Found on a real disk: two copies of a portable program with a dotted name."""
    root = tmp_path / "disque"
    for where in ("Telechargement", "portables"):
        touch(root / where / "KeePassXC-2.7.10-Win64" / "KeePassXC.exe", b"MZ" + where.encode())
        touch(root / where / "KeePassXC-2.7.10-Win64" / "Qt5Gui.dll", b"dll" + where.encode())
        touch(root / where / "notes.txt", b"n" + where.encode())  # not a program folder
    plan, _ = scan_and_plan(tmp_path, root, data_disk_table)
    targets = sorted(m.target for m in plan.moves if m.category == "Logiciels")
    assert targets == [
        f"{DESTINATION}/Logiciels/KeePassXC-2.7.10-Win64",
        f"{DESTINATION}/Logiciels/KeePassXC-2.7.10-Win64 (2)",
    ]


def test_the_categories_to_tidy_come_from_the_query() -> None:
    from treeaudit.organize.adjustments import AdjustmentError
    from treeaudit.organize.categories import CATEGORIES, DEVELOPMENT

    assert adjustments_from_query([]).only is None
    dev = [("choix", "1")] + [("ranger", c) for c in sorted(DEVELOPMENT)]
    assert adjustments_from_query(dev).only == DEVELOPMENT
    assert adjustments_from_query([("choix", "1")]).only == frozenset()  # none ticked: none
    everything = [("choix", "1")] + [("ranger", c) for c in CATEGORIES]
    assert adjustments_from_query(everything).only is None
    assert "Archives" not in DEVELOPMENT  # often photos or backups
    with pytest.raises(AdjustmentError):
        adjustments_from_query([("ranger", "../etc")])


def test_only_development_and_software_are_tidied(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    """The personal files stay where they are, even in a mixed folder; the
    scripts move exactly what the preview shows, and the undo restores it."""
    from treeaudit.organize.categories import DEVELOPMENT

    root = tmp_path / "disque"
    touch(root / "Téléchargements" / "setup.exe", b"MZ installer")
    touch(root / "Téléchargements" / "script.py", b"print(1)")
    touch(root / "Téléchargements" / "facture.pdf", b"pdf")
    touch(root / "Téléchargements" / "plage.jpg", b"jpg", PHOTO_TIME)
    for i in range(3):
        touch(root / "Album" / f"IMG_{i}.jpg", b"p" * (i + 1), PHOTO_TIME)
    touch(root / "site" / "package.json", b"{}")
    touch(root / "site" / "index.js", b"js")
    touch(root / "Photos de vacances" / "IMG_9.jpg", b"q", PHOTO_TIME)
    touch(root / "Photos de vacances" / "outil" / "package.json", b"{}")
    before = snapshot(root)

    config = AppConfig(
        data_dir=str(tmp_path / "data"), roots=(RootConfig(id="r", path=str(root), label="r"),)
    )
    outcome = execute_scan(
        config,
        ScanRequest(root=config.roots[0]),
        mounts=data_disk_table(str(tmp_path)),
        home=None,
        cancel=threading.Event(),
    )
    conn = connect(config.data_dir)
    try:
        start = conn.execute(
            "SELECT entry_id FROM entry WHERE scan_id = ? AND depth = 0", (outcome.scan_id,)
        ).fetchone()[0]
        query = [("choix", "1")] + [("ranger", c) for c in sorted(DEVELOPMENT)]
        plan = make_plan(conn, outcome.scan_id, start, adjustments_from_query(query))
    finally:
        conn.close()
    assert {m.source: m.target for m in plan.moves} == {
        "Téléchargements/setup.exe": f"{DESTINATION}/Installateurs/setup.exe",
        "Téléchargements/script.py": f"{DESTINATION}/Code/script.py",
        "site": f"{DESTINATION}/Projets/site",
        "Photos de vacances/outil": f"{DESTINATION}/Projets/outil",
    }
    assert plan.not_tidied["Photos"][:2] == [3, 5]  # the album whole, then two photos
    assert plan.not_tidied["Documents"][:2] == [1, 1]

    meta = {"title": "t", "scan_id": outcome.scan_id, "date": "d"}
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    assert run_script(tidy_script(plan, str(root), **meta), scripts).returncode == 0
    tidied = snapshot(root)
    for personal in ("Téléchargements/facture.pdf", "Téléchargements/plage.jpg", "Album/IMG_0.jpg"):
        assert tidied[personal] == before[personal]
    assert f"{DESTINATION}/Code/script.py" in tidied
    assert f"{DESTINATION}/Projets/outil/package.json" in tidied
    assert run_script(undo_script(plan, str(root), **meta), scripts).returncode == 0
    assert snapshot(root) == before


def test_a_code_folder_without_a_marker_moves_whole(
    tmp_path: Path, data_disk_table: Callable[..., MountTable]
) -> None:
    """Found on a real disk: an application whose requirements file had another
    name was split into Rangé/Code/pages, Rangé/Code/config..."""
    root = tmp_path / "disque"
    app = root / "Documents" / "interface"
    touch(app / "app.py", b"import streamlit")
    touch(app / "__init__.py", b"")
    touch(app / "requirements_streamlit.txt", b"streamlit")
    for sub in ("pages", "config", "utils"):
        touch(app / sub / "__init__.py", b"")
        touch(app / sub / f"{sub}.py", b"x = 1")
    # A personal folder with a script among photos and documents: sorted as before.
    touch(root / "Téléchargements" / "script.py", b"print(1)")
    touch(root / "Téléchargements" / "lettre.pdf", b"pdf")
    touch(root / "Téléchargements" / "photos" / "IMG_1.jpg", b"p", PHOTO_TIME)
    touch(root / "Téléchargements" / "photos" / "IMG_2.jpg", b"q", PHOTO_TIME)
    plan, _ = scan_and_plan(tmp_path, root, data_disk_table)
    moves = {move.source: move for move in plan.moves}
    assert moves["Documents/interface"].target == f"{DESTINATION}/Projets/interface"
    assert moves["Documents/interface"].reason == "dossier de code, déplacé en entier"
    assert not any(source.startswith("Documents/interface/") for source in moves)
    assert moves["Téléchargements/script.py"].category == "Code"
    assert moves["Téléchargements/photos"].category == "Photos"

    # With a link inside, it is not moved whole (the link would point elsewhere),
    # but hidden settings do not prevent it.
    tool = root / "Documents" / "outil"
    touch(tool / "tool.py", b"x")
    touch(tool / "lib" / "lib.py", b"y")
    touch(tool / ".streamlit" / "config.toml", b"theme")
    (tool / "lib" / "data").symlink_to("../../partage")
    app_hidden = root / "Documents" / "appli"
    touch(app_hidden / "app.py", b"x")
    touch(app_hidden / "pages" / "home.py", b"y")
    touch(app_hidden / ".streamlit" / "config.toml", b"theme")
    plan, _ = scan_and_plan(tmp_path, root, data_disk_table)
    moves = {move.source: move for move in plan.moves}
    assert "Documents/outil" not in moves and "Documents/outil/tool.py" in moves
    assert moves["Documents/appli"].reason == "dossier de code, déplacé en entier"
    (tool / "lib" / "data").unlink()
    for sub in ("outil", "appli"):
        for path in sorted((root / "Documents" / sub).rglob("*"), reverse=True):
            path.unlink() if path.is_file() or path.is_symlink() else path.rmdir()
        (root / "Documents" / sub).rmdir()

    # A project known only by its requirements.txt that holds such a folder
    # still moves whole (found on the same disk).
    agent = root / "Bureau" / "agent_ia"
    touch(agent / "requirements.txt", b"langchain")
    touch(agent / "data" / "rapport.pdf", b"pdf")
    touch(agent / "interface" / "app.py", b"import gradio")
    touch(agent / "interface" / "pages" / "home.py", b"x = 1")
    plan, _ = scan_and_plan(tmp_path, root, data_disk_table)
    moves = {move.source: move for move in plan.moves}
    assert moves["Bureau/agent_ia"].reason == "projet, déplacé en entier"
    assert not any(source.startswith("Bureau/agent_ia/") for source in moves)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"categories": {1: "Bazar"}}, "catégorie inconnue : Bazar"),
        ({"only": frozenset({"Bazar"})}, "catégorie inconnue : Bazar"),
        ({"names": {"Bazar": "Images"}}, "nom de dossier refusé : Images"),
        ({"names": {"Photos": "../Images"}}, "nom de dossier refusé : ../Images"),
        ({"names": {"Photos": " Images "}}, "nom de dossier refusé :  Images "),
        ({"subfolders": {1: ".cache"}}, "nom de sous-dossier refusé : .cache"),
        ({"destination": "a/b"}, "nom de dossier refusé : a/b"),
        ({"destination": "-rf"}, "nom de dossier refusé : -rf"),
        ({"excluded": frozenset(range(100_001))}, "trop d'ajustements"),
    ],
)
def test_adjustments_are_checked_however_they_are_built(
    changes: dict[str, object], message: str
) -> None:
    """A window builds the adjustments itself, without the web's parser:
    they are checked all the same (D-075)."""
    from treeaudit.organize.adjustments import AdjustmentError, Adjustments

    with pytest.raises(AdjustmentError) as refused:
        Adjustments(**changes)  # type: ignore[arg-type]
    assert str(refused.value) == message
    assert Adjustments(names={"Photos": "Images"}, destination="Rangé (2)").any
