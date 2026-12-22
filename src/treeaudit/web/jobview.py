"""A background job as the web pages read it: JSON, with the address of its result."""

from __future__ import annotations

import time
from typing import Any

from treeaudit.app.jobs import CompactOutcome, Job, StepProgress
from treeaudit.archive.runner import ArchiveOutcome, ArchiveProgress
from treeaudit.duplicates.reader import GONE_MESSAGE
from treeaudit.duplicates.runner import DupOutcome
from treeaudit.photos.runner import DatesOutcome, DatesProgress
from treeaudit.scanner.runner import ScanProgress


def job_json(job: Job) -> dict[str, Any]:
    """JSON-friendly state of a job for the pages (no host path)."""
    data: dict[str, Any] = {
        "id": job.id,
        "kind": job.kind.value,
        "label": job.label,
        "running": job.running,
        "cancel_requested": job.cancel.is_set(),
        "elapsed": round((job.finished_at or time.time()) - job.started_at, 1),
        "error": job.error,
    }
    progress = job.progress
    if isinstance(progress, ScanProgress):
        data["progress"] = {
            "entries": progress.entries,
            "errors": progress.errors,
            "exclusions": progress.exclusions,
            "current_dir": progress.current_dir,
        }
        data["scan_id"] = progress.scan_id
    elif isinstance(progress, StepProgress):
        data["progress"] = {
            "stage": progress.stage,
            "done": progress.done,
            "total": progress.total,
        }
    elif isinstance(progress, DatesProgress):
        data["progress"] = {
            "stage": progress.stage,
            "total": progress.total,
            "reused": progress.reused,
            "stage_done": progress.stage_done,
            "stage_total": progress.stage_total,
            "dated": progress.dated,
            "errors": progress.errors,
        }
    elif isinstance(progress, ArchiveProgress):
        data["progress"] = {
            "stage": progress.stage.value,
            "entries_total": progress.entries_total,
            "entries_done": progress.entries_done,
            "bytes_total": progress.bytes_total,
            "bytes_read": progress.bytes_read,
            "bytes_verified": progress.bytes_verified,
            "problems": progress.problems,
        }
    else:
        data["progress"] = {
            "stage": progress.stage,
            "candidates": progress.candidates,
            "files_hashed": progress.files_hashed,
            "bytes_read": progress.bytes_read,
            "errors": progress.errors,
            "stage_done": progress.stage_done,
            "stage_total": progress.stage_total,
            "stage_bytes_done": progress.stage_bytes_done,
            "stage_bytes_total": progress.stage_bytes_total,
        }
        data["run_id"] = progress.run_id
    outcome = job.outcome
    if outcome is not None:
        data["status"] = outcome.status.value
    if isinstance(outcome, ArchiveOutcome):
        data["archive"] = _archive_result(outcome)
    if isinstance(outcome, CompactOutcome):
        data["result_url"] = f"/?compacte={job.id}"
    if isinstance(outcome, DatesOutcome):
        # Back to Ranger on the folder, with the adjustments the page had.
        data["result_url"] = job.return_to or (
            f"/scans/{outcome.scan_id}/organize?dir={outcome.start_id}"
        )
    if isinstance(outcome, DupOutcome | DatesOutcome) and outcome.failure:
        # Only the message written for the user; an internal error (its
        # text may hold a path) stays in the log.
        known = outcome.failure == GONE_MESSAGE
        data["failure"] = GONE_MESSAGE if known else "erreur interne, voir le journal"
    return data


def _archive_result(outcome: ArchiveOutcome) -> dict[str, Any]:
    """Archive outcome for the page. The path is the one the user chose (display only)."""
    return {
        "path": outcome.archive_path_shown,
        "verified": outcome.verified,
        "same_disk": outcome.same_disk,
        "entries": outcome.entries,
        "bytes_read": outcome.bytes_read,
        "archive_size": outcome.archive_size,
        "failure": outcome.failure,
        "problem_count": outcome.problem_count,
        "problems": [{"path": p.path, "message": p.message} for p in outcome.problems],
    }
