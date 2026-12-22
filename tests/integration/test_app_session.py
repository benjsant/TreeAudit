"""The session on its own (D-075): roots found again when a disk comes or
goes, and the refusals in words for the user, without any web server."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from treeaudit.app.errors import ConflictError, NotFoundError
from treeaudit.app.session import Session
from treeaudit.core.config import AppConfig, RootConfig
from treeaudit.roots.external import ExternalDisk
from treeaudit.roots.mountinfo import MountTable
from treeaudit.roots.registry import RootStatus
from treeaudit.roots.validation import REASON_MESSAGES, RejectReason


def no_mounts() -> MountTable:
    return MountTable(entries=())


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        data_dir=str(tmp_path / "data"),
        roots=(RootConfig(id="disk", path=str(tmp_path / "disk"), label="Disque"),),
    )


def test_a_root_refused_then_plugged_in_is_looked_for_again(config: AppConfig) -> None:
    root = config.roots[0]
    unplugged = RootStatus(root, RejectReason.NOT_FOUND)
    found: list[RootStatus] = [unplugged]

    def detect() -> tuple[AppConfig, tuple[RootStatus, ...], Sequence[ExternalDisk]]:
        return config, tuple(found), ()

    session = Session(config, [unplugged], mounts=no_mounts, home=lambda: None, detect=detect)
    assert session.live_disks
    with pytest.raises(ConflictError) as refused:
        session.accepted_root("disk")
    assert str(refused.value) == f"racine refusée : {REASON_MESSAGES[RejectReason.NOT_FOUND]}"
    with pytest.raises(NotFoundError, match=r"^racine inconnue$"):
        session.accepted_root("other")

    found[:] = [RootStatus(root)]  # the disk is plugged in again
    assert session.accepted_root("disk").accepted
    assert session.statuses["disk"].accepted


def test_without_detection_the_roots_of_the_start_stay(config: AppConfig) -> None:
    """Docker: the container only sees what was mounted at its start."""
    session = Session(config, [RootStatus(config.roots[0])], mounts=no_mounts, home=lambda: None)
    assert not session.live_disks
    session.refresh_roots()
    assert session.accepted_root("disk").root is config.roots[0]
    assert session.jobs.config is config


def test_the_jobs_follow_the_roots_found_again(config: AppConfig, tmp_path: Path) -> None:
    other = RootConfig(id="new", path=str(tmp_path / "new"), label="Nouveau")
    later = AppConfig(data_dir=config.data_dir, roots=(*config.roots, other))

    def detect() -> tuple[AppConfig, tuple[RootStatus, ...], Sequence[ExternalDisk]]:
        return later, (RootStatus(config.roots[0]), RootStatus(other)), ()

    session = Session(config, [], mounts=no_mounts, home=lambda: None, detect=detect)
    session.refresh_roots()
    assert session.config is later and session.jobs.config is later
    assert set(session.statuses) == {"disk", "new"}
