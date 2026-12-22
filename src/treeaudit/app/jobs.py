"""Background jobs: one scan, duplicate analysis, reading of photo dates,
archive or compaction at a time, whatever the interface.

Jobs reuse the engine entry points (execute_scan, execute_duplicates,
execute_photo_dates, execute_archive), which take the data-directory locks: a job started while the
CLI is running the same kind of work fails cleanly instead of running
concurrently.
"""

from __future__ import annotations

import itertools
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from treeaudit.app import summaries
from treeaudit.archive.destination import ARCHIVE_DIR_MESSAGES, ArchiveDirRejectedError
from treeaudit.archive.runner import (
    ArchiveOutcome,
    ArchiveProgress,
    ArchiveRequest,
    InsufficientSpaceError,
    execute_archive,
)
from treeaudit.core.config import AppConfig
from treeaudit.core.datadir import ArchiveLockedError, ScanLock, ScanLockedError, index_size
from treeaudit.core.errors import TreeAuditError
from treeaudit.core.sizes import human_size
from treeaudit.db import scans as scans_db
from treeaudit.db.connection import connect
from treeaudit.duplicates.runner import DupOptions, DupOutcome, DupProgress, execute_duplicates
from treeaudit.photos.runner import DatesOutcome, DatesProgress, execute_photo_dates
from treeaudit.roots.mountinfo import MountTable
from treeaudit.roots.validation import REASON_MESSAGES, RootRejectedError
from treeaudit.scanner.models import ScanStatus
from treeaudit.scanner.runner import ScanOutcome, ScanProgress, ScanRequest, execute_scan
from treeaudit.scanner.walker import parse_subpath

logger = logging.getLogger(__name__)


class JobKind(StrEnum):
    """The kinds of background job: one runs at a time."""

    SCAN = "scan"
    DUPES = "dupes"
    PHOTO_DATES = "photo_dates"
    ARCHIVE = "archive"
    COMPACT = "compact"


@dataclass(frozen=True, slots=True)
class CompactOutcome:
    """The index gave its free space back to the disk (D-043)."""

    status: ScanStatus
    before: int
    after: int


@dataclass(slots=True)
class StepProgress:
    """Progress of a job counted in steps. Written by the job's thread only."""

    stage: str
    done: int = 0
    total: int = 0


class JobError(TreeAuditError):
    """The job cannot be started; the message is shown to the user."""


Outcome = ScanOutcome | DupOutcome | DatesOutcome | ArchiveOutcome | CompactOutcome


@dataclass(slots=True)
class Job:
    """One background job: its progress while it runs, then its outcome, or
    ``error`` when it could not even start (refused root, lock taken...)."""

    id: int
    kind: JobKind
    label: str
    cancel: threading.Event = field(default_factory=threading.Event)
    progress: ScanProgress | DupProgress | DatesProgress | ArchiveProgress | StepProgress = field(
        default_factory=ScanProgress
    )
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    outcome: Outcome | None = None
    error: str | None = None
    thread: threading.Thread | None = None
    return_to: str | None = None
    """Where the interface goes once the job is done, chosen by the interface
    itself; never read here."""

    @property
    def running(self) -> bool:
        """Not finished yet, whatever the cancellation asked."""
        return self.finished_at is None


def _error_message(exc: TreeAuditError) -> str:
    """Plain-French message for an error raised before a job could do anything."""
    if isinstance(exc, ArchiveDirRejectedError):
        return f"archivage impossible : {ARCHIVE_DIR_MESSAGES[exc.reason]}"
    if isinstance(exc, InsufficientSpaceError):
        return (
            f"espace insuffisant dans le dossier d'archives : {human_size(exc.needed)} "
            f"nécessaires au pire, {human_size(exc.available)} disponibles. Rien n'a été écrit."
        )
    if isinstance(exc, ArchiveLockedError):
        return "un archivage est déjà en cours (peut-être en ligne de commande)"
    if isinstance(exc, ScanLockedError):
        return "une analyse est déjà en cours (peut-être en ligne de commande)"
    return str(exc)


class JobManager:
    """Starts the background jobs, one at a time, each in its own
    thread. The mount table and the personal folder are read again when a
    job starts: disks may have come or gone since the server started."""

    def __init__(
        self,
        config: AppConfig,
        *,
        mounts: Callable[[], MountTable],
        home: Callable[[], str | None],
    ) -> None:
        self.config = config
        self._mounts = mounts
        self._home = home
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self.current: Job | None = None

    def _start(
        self,
        job: Job,
        work: Callable[[Job], Outcome],
    ) -> Job:
        """Run ``work`` in a thread, unless a job is already running (JobError).
        Whatever happens, the job ends with an outcome or a message for the
        user; an unexpected exception is logged, never shown in full."""
        with self._lock:
            if self.current is not None and self.current.running:
                raise JobError("une tâche est déjà en cours ; attends sa fin ou annule-la")
            self.current = job

        def run() -> None:
            try:
                job.outcome = work(job)
            except RootRejectedError as exc:
                job.error = f"racine refusée : {REASON_MESSAGES[exc.reason]}"
            except TreeAuditError as exc:
                job.error = _error_message(exc)
            except Exception as exc:  # reported to the user, logged with traceback
                logger.exception("job %d failed", job.id)
                job.error = f"erreur interne : {type(exc).__name__}"
            finally:
                job.finished_at = time.time()

        job.thread = threading.Thread(target=run, name=f"treeaudit-job-{job.id}", daemon=True)
        job.thread.start()
        return job

    def start_scan(self, root_id: str, subpath: str) -> Job:
        """Scan a root (or one of its sub-folders), then compute the summaries
        of its pages in the same job, so the pages open at once."""
        config = self.config  # kept by the job, even if the roots are refreshed meanwhile
        root = config.get_root(root_id)
        if root is None:
            raise JobError("racine inconnue")
        normalized = "/".join(parse_subpath(subpath))  # SubpathError if unsafe
        shown = root.shown_path.rstrip("/") + (f"/{normalized}" if normalized else "")
        label = f"Analyse de « {os.path.basename(shown) or root.label} »"
        progress = ScanProgress()
        job = Job(id=next(self._ids), kind=JobKind.SCAN, label=label, progress=progress)
        request = ScanRequest(root=root, subpath=normalized)

        def work(j: Job) -> ScanOutcome:
            outcome = execute_scan(
                config,
                request,
                mounts=self._mounts(),
                home=self._home(),
                cancel=j.cancel,
                progress=progress,
            )
            self._warm_summary(config, outcome.scan_id)
            return outcome

        return self._start(job, work)

    @staticmethod
    def _warm_summary(config: AppConfig, scan_id: int) -> None:
        """Compute the summary page data now, so the summary opens instantly."""
        conn = connect(config.data_dir)
        try:
            summaries.parasites_summary(conn, scan_id)
        finally:
            conn.close()

    def start_dupes(self, scan_id: int, *, micro: bool) -> Job:
        """Search for duplicates (or for small ones) on a recorded scan, then
        compute the summary of its page."""
        options = DupOptions.for_micro() if micro else DupOptions()
        label = "Recherche des petits fichiers en double" if micro else "Recherche des doublons"
        progress = DupProgress()
        job = Job(id=next(self._ids), kind=JobKind.DUPES, label=label, progress=progress)
        config = self.config

        def work(j: Job) -> DupOutcome:
            outcome = execute_duplicates(
                config,
                scan_id,
                options,
                mounts=self._mounts(),
                home=self._home(),
                cancel=j.cancel,
                progress=progress,
            )
            conn = connect(config.data_dir)
            try:
                summaries.dupes_summary(conn, outcome.run_id)
            finally:
                conn.close()
            return outcome

        return self._start(job, work)

    def start_photo_dates(
        self, scan_id: int, start_id: int, *, return_to: str | None = None
    ) -> Job:
        """Read the dates the photos below a folder of a recorded scan were
        taken (D-071). ``return_to``: see ``Job``; the interface goes back to
        Ranger on that folder, with the user's adjustments."""
        progress = DatesProgress()
        job = Job(
            id=next(self._ids),
            kind=JobKind.PHOTO_DATES,
            label="Lecture des dates de prise de vue",
            progress=progress,
            return_to=return_to,
        )
        config = self.config

        def work(j: Job) -> DatesOutcome:
            return execute_photo_dates(
                config,
                scan_id,
                start_id,
                mounts=self._mounts(),
                home=self._home(),
                cancel=j.cancel,
                progress=progress,
            )

        return self._start(job, work)

    def start_compact(self) -> Job:
        """VACUUM the index: only TreeAudit's own data, after analyses were forgotten."""
        progress = StepProgress(stage="compactage")
        job = Job(
            id=next(self._ids),
            kind=JobKind.COMPACT,
            label="Compactage de l'index",
            progress=progress,
        )

        data_dir = self.config.data_dir

        def work(j: Job) -> CompactOutcome:
            before = index_size(data_dir)
            conn = connect(data_dir)
            try:
                with ScanLock(data_dir):  # never during a scan, even from the CLI
                    scans_db.compact(conn)
            finally:
                conn.close()
            return CompactOutcome(ScanStatus.COMPLETE, before, index_size(data_dir))

        return self._start(job, work)

    def start_archive(
        self, root_id: str, subpath: str, *, expected_folder: tuple[int, int] | None = None
    ) -> Job:
        """Archive a folder of a root; ``subpath`` may hold undecodable bytes
        (surrogate escapes) when it comes from the index, together with the
        folder identity recorded there (``expected_folder``)."""
        config = self.config
        root = config.get_root(root_id)
        if root is None:
            raise JobError("racine inconnue")
        parts = parse_subpath(subpath)  # SubpathError if unsafe
        name = parts[-1] if parts else os.path.basename(root.shown_path.rstrip("/"))
        shown = os.fsencode(name).decode("utf-8", errors="replace") or root.label
        label = f"Archive de « {shown} »"
        progress = ArchiveProgress()
        job = Job(id=next(self._ids), kind=JobKind.ARCHIVE, label=label, progress=progress)
        request = ArchiveRequest(
            root=root, subpath="/".join(parts), expected_folder=expected_folder
        )

        def work(j: Job) -> ArchiveOutcome:
            return execute_archive(
                config,
                request,
                mounts=self._mounts(),
                home=self._home(),
                cancel=j.cancel,
                progress=progress,
            )

        return self._start(job, work)

    def cancel(self) -> bool:
        """Ask the running job to stop at its next check; False if none runs."""
        job = self.current
        if job is None or not job.running:
            return False
        job.cancel.set()
        return True

    def wait(self, timeout: float = 30.0) -> Job | None:
        """Wait for the current job (tests and shutdown)."""
        job = self.current
        if job is not None and job.thread is not None:
            job.thread.join(timeout)
        return job
