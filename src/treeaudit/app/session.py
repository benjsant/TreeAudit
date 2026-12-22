"""What one running TreeAudit knows, whatever its interface: the configuration,
the roots and their validation, the detected disks, the archive folder and the
background jobs.

Roots are seen live in the native mode (D-038): disks plugged in or removed
while TreeAudit runs. In Docker the container only sees what was mounted at its
start; natively the process sees the machine's mounts as they are now. The
same detection and validation as at startup run again (D-033, D-037): only what
is offered changes, and each root is validated once more right before any scan
or archive.
"""

from __future__ import annotations

import dataclasses
import os
import threading
from collections.abc import Callable, Sequence

from treeaudit.app.errors import ConflictError, NotFoundError
from treeaudit.app.jobs import JobManager
from treeaudit.archive.destination import ArchiveDirStatus, evaluate_archive_dir
from treeaudit.core.config import AppConfig, RootConfig
from treeaudit.core.datadir import own_dirs
from treeaudit.roots.external import ExternalDisk
from treeaudit.roots.mountinfo import MountTable, read_mountinfo
from treeaudit.roots.registry import (
    RootStatus,
    current_home,
    evaluate_roots,
    with_external_disks,
    with_personal_folder,
)
from treeaudit.roots.validation import REASON_MESSAGES
from treeaudit.scanner.browse import Listing, list_folders

# The roots as found now: the configuration with its roots, their validation,
# and every detected disk, refused ones included.
Detection = Callable[[], tuple[AppConfig, tuple[RootStatus, ...], Sequence[ExternalDisk]]]


def browse_root(config: AppConfig, root: RootConfig, path: str) -> Listing:
    """Sub-folders offered in the folder picker: never TreeAudit's own, nor
    private ones. SubpathError for a path that could escape, OSError if unreadable."""
    return list_folders(
        root.path,
        path,
        own_dirs=own_dirs(config.data_dir, config.archive_dir),
        private_paths=root.private_paths,
    )


def live_detection(config: AppConfig) -> Detection:
    """The native mode's look at the machine's mounts: the same detection as
    at startup, from the declared roots of ``config``."""
    declared = dataclasses.replace(config, roots=config.declared_roots)

    def detect() -> tuple[AppConfig, tuple[RootStatus, ...], Sequence[ExternalDisk]]:
        mounts = read_mountinfo()
        found, found_disks = with_external_disks(declared, mounts, os.environ)
        found = with_personal_folder(found, os.environ, current_home())
        return found, evaluate_roots(found, mounts, current_home()), found_disks

    return detect


class Session:
    """The state of one running TreeAudit, shared by every request or window.

    ``detect`` finds the disks plugged in now (native mode); ``None`` keeps
    the roots found at startup (Docker)."""

    def __init__(
        self,
        config: AppConfig,
        statuses: Sequence[RootStatus],
        *,
        mounts: Callable[[], MountTable] = read_mountinfo,
        home: Callable[[], str | None] = current_home,
        external_disks: Sequence[ExternalDisk] = (),
        external_enabled: bool = False,
        detect: Detection | None = None,
    ) -> None:
        self.config = config
        self.statuses = {status.root.id: status for status in statuses}
        # Every detected disk, refused ones included, to explain the choices (D-033).
        self.external_disks = tuple(external_disks)
        self.external_enabled = external_enabled or bool(external_disks)
        self.jobs = JobManager(config, mounts=mounts, home=home)
        self.detect = detect
        self._detect_lock = threading.Lock()
        # Shown to the user; execute_archive validates the directory again before writing.
        self.archive_status: ArchiveDirStatus = (
            evaluate_archive_dir(config, mounts(), home())
            if config.archive_dir is not None
            else evaluate_archive_dir(config, MountTable(entries=()), None)
        )

    @property
    def live_disks(self) -> bool:
        """Disks plugged in while TreeAudit runs are seen (native mode)."""
        return self.detect is not None

    def refresh_roots(self) -> None:
        """Take the disks plugged in, or removed, since the last look."""
        if self.detect is None:
            return
        with self._detect_lock:
            config, statuses, disks = self.detect()
            self.config = config
            self.statuses = {status.root.id: status for status in statuses}
            self.external_disks = tuple(disks)
            self.jobs.config = config

    def accepted_root(self, root_id: str) -> RootStatus:
        """The root, if it is known and accepted right now (disks come and go).
        A root not accepted at the last look is looked for once more: its disk
        may just have been plugged in again (native mode)."""
        status = self.statuses.get(root_id)
        if status is None or not status.accepted:
            self.refresh_roots()
            status = self.statuses.get(root_id)
        if status is None:
            raise NotFoundError("racine inconnue")
        if status.reason is not None:
            raise ConflictError(f"racine refusée : {REASON_MESSAGES[status.reason]}")
        return status
