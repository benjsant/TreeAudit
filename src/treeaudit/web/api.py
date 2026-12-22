"""JSON API used by the pages' JavaScript.

Roots are designated by their id, scans and runs by their number, folders by a
path relative to a root: no route accepts an absolute path. State-changing
routes are POST and go through the CSRF guard (web/security.py).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any, Literal
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi import Path as PathParam
from pydantic import BaseModel, Field, model_validator

from treeaudit.app import commands, previews, tasks
from treeaudit.app.analyses import final_scan
from treeaudit.app.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    UnavailableError,
)
from treeaudit.app.jobs import JobManager
from treeaudit.app.session import Session, browse_root
from treeaudit.core.config import ROOT_ID_PATTERN, AppConfig
from treeaudit.db import images as images_db
from treeaudit.db.connection import connect
from treeaudit.organize.adjustments import AdjustmentError
from treeaudit.preview.images import (
    IMAGE_EXTENSIONS,
    MAX_PREVIEW_SIZE,
)
from treeaudit.roots.registry import RootStatus
from treeaudit.scanner.walker import SubpathError
from treeaudit.shellcmd import Action, is_displayable
from treeaudit.web.jobview import job_json
from treeaudit.web.organize_query import adjustments_from_query

RootId = Annotated[str, Field(pattern=f"^{ROOT_ID_PATTERN.pattern}$")]
MAX_SELECTION = 100_000

router = APIRouter(prefix="/api")


def get_session(request: Request) -> Session:
    """What this running TreeAudit knows (dependency)."""
    session: Session = request.app.state.session
    return session


def get_config(request: Request) -> AppConfig:
    """The configuration as found at the last look at the disks (dependency)."""
    return get_session(request).config


def get_jobs(request: Request) -> JobManager:
    """The one manager of background jobs (dependency)."""
    return get_session(request).jobs


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    """A connection to the index for this request only, closed after it (dependency)."""
    # FastAPI may open this in one worker thread and run the route in another:
    # found when a gallery asked for many images at once (D-046). The
    # connection belongs to this request alone, used by one thread at a time.
    conn = connect(get_config(request).data_dir, check_same_thread=False)
    try:
        yield conn
    finally:
        conn.close()


Db = Annotated[sqlite3.Connection, Depends(get_db)]
Config = Annotated[AppConfig, Depends(get_config)]
Jobs = Annotated[JobManager, Depends(get_jobs)]


@contextmanager
def answered() -> Iterator[None]:
    """Application errors as HTTP answers, with the same words for the user."""
    try:
        yield
    except NotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except InvalidRequestError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except UnavailableError as exc:
        raise HTTPException(503, str(exc)) from exc


def accepted_root(request: Request, root_id: str) -> RootStatus:
    """The root, if it is known and accepted right now (Session.accepted_root);
    404 or 409 otherwise."""
    with answered():
        return get_session(request).accepted_root(root_id)


@router.get("/roots/{root_id}/folders")
def folders(
    request: Request,
    root_id: Annotated[str, PathParam(pattern=f"^{ROOT_ID_PATTERN.pattern}$")],
    path: Annotated[str, Query(max_length=4096)] = "",
) -> dict[str, Any]:
    """The sub-folders of a folder of an accepted root, for the folder picker.
    ``path`` is relative to the root and checked like a scan's sub-folder."""
    status = accepted_root(request, root_id)
    try:
        listing = browse_root(get_config(request), status.root, path)
    except SubpathError as exc:
        raise HTTPException(422, "chemin invalide") from exc
    except OSError as exc:
        raise HTTPException(404, f"dossier inaccessible : {exc.strerror or 'erreur'}") from exc
    return {
        "path": listing.path,
        "folders": list(listing.folders),
        "truncated": listing.truncated,
        "hidden": listing.hidden,
    }


class ScanStart(BaseModel):
    """Body of a new scan: an accepted root and, optionally, one of its sub-folders."""

    root_id: RootId
    subpath: str = Field(default="", max_length=4096)


class DupesStart(BaseModel):
    """Body of a new search for duplicates: ``micro`` for small files (D-026)."""

    micro: bool = False


@router.post("/scans", status_code=202)
def start_scan(body: ScanStart, request: Request) -> dict[str, Any]:
    """Start a scan in the background; 409 if another job runs."""
    with answered():
        job = tasks.start_scan(get_session(request), body.root_id, body.subpath)
    return {"job": job_json(job)}


@router.post("/scans/{scan_id}/dupes", status_code=202)
def start_dupes(scan_id: int, body: DupesStart, request: Request, conn: Db) -> dict[str, Any]:
    """Start a search for duplicates on a recorded scan; 409 if another job runs."""
    with answered():
        job = tasks.start_dupes(get_session(request), conn, scan_id, micro=body.micro)
    return {"job": job_json(job)}


MAX_RANGER_QUERY = 1_000_000
"""Length of the adjustments a Ranger page sends back (its own address)."""


class PhotoDatesStart(BaseModel):
    """Body of a reading of photo dates: the folder Ranger shows, and the
    page's adjustments, to show them again afterwards."""

    dir: int = Field(ge=1)
    query: str = Field(default="", max_length=MAX_RANGER_QUERY)


@router.post("/scans/{scan_id}/photo-dates", status_code=202)
def start_photo_dates(
    scan_id: int, body: PhotoDatesStart, request: Request, conn: Db
) -> dict[str, Any]:
    """Read the dates the photos below a folder were taken (D-071); 409 if
    another job runs or the analysis is not finished."""
    with answered():
        tasks.check_photo_dates(conn, scan_id, body.dir)
    # Only the adjustments Ranger accepts come back, re-encoded by the server:
    # the address it goes back to is always a Ranger page of this analysis.
    pairs = [
        (key, value)
        for key, value in parse_qsl(body.query, keep_blank_values=True)
        if key not in ("dir", "tout", "proposer")
    ]
    try:
        adjustments_from_query(pairs)
    except AdjustmentError as exc:
        raise HTTPException(422, f"Ajustement refusé : {exc}") from exc
    back = urlencode([("dir", str(body.dir)), *pairs])
    with answered():
        job = tasks.start_photo_dates(
            get_session(request),
            conn,
            scan_id,
            body.dir,
            return_to=f"/scans/{scan_id}/organize?{back}",
        )
    return {"job": job_json(job)}


class ArchiveStart(BaseModel):
    """Body of a new archive: a folder of an accepted root."""

    root_id: RootId
    subpath: str = Field(default="", max_length=4096)


@router.post("/archives", status_code=202)
def start_archive(body: ArchiveStart, request: Request) -> dict[str, Any]:
    """Archive a folder chosen in the folder picker (names shown there are valid UTF-8)."""
    with answered():
        job = tasks.start_archive(get_session(request), body.root_id, body.subpath)
    return {"job": job_json(job)}


@router.post("/scans/{scan_id}/entries/{entry_id}/archive", status_code=202)
def start_archive_of_entry(
    scan_id: int, entry_id: int, request: Request, conn: Db
) -> dict[str, Any]:
    """Archive a folder seen in an analysis. Its raw name comes from the index, so
    folders whose name is not valid UTF-8 can be archived too (D-014)."""
    with answered():
        job = tasks.start_archive_of_entry(get_session(request), conn, scan_id, entry_id)
    return {"job": job_json(job)}


@router.get("/jobs/current")
def current_job(jobs: Jobs) -> dict[str, Any]:
    """The running or last job and its progress; None if there was none."""
    job = jobs.current
    return {"job": None if job is None else job_json(job)}


@router.post("/jobs/current/cancel")
def cancel_job(jobs: Jobs) -> dict[str, bool]:
    """Ask the running job to stop; False when nothing runs."""
    return {"cancelled": jobs.cancel()}


# An image is shown, never run: no script, no plugin, no frame, even if opened alone.
IMAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Content-Disposition": "inline",
}


@router.get("/scans/{scan_id}/entries/{entry_id}/image")
def entry_image(request: Request, scan_id: int, entry_id: int, conn: Db) -> Response:
    """The original bytes of an image of the analysis (D-046), read safely."""
    with answered():
        image = previews.entry_image(get_session(request), conn, scan_id, entry_id)
    return Response(image.content, media_type=image.media_type, headers=IMAGE_HEADERS)


# --- similar images (D-069): signatures computed by the page --------------------------------

MAX_SIGNATURES = 500
"""Signatures per request: a page sends them as it goes, never all at once."""


def _final_scan(conn: sqlite3.Connection, scan_id: int) -> sqlite3.Row:
    with answered():
        return final_scan(conn, scan_id)


@router.post("/scans/{scan_id}/images/todo")
def images_todo(scan_id: int, conn: Db) -> dict[str, Any]:
    """The images of the analysis still to sign, after reusing the signatures of
    unchanged files. POST: reusing them writes to the index."""
    _final_scan(conn, scan_id)
    state = images_db.pending(conn, scan_id, extensions=IMAGE_EXTENSIONS, max_size=MAX_PREVIEW_SIZE)
    return {
        "algo": images_db.ALGO,
        "total": state.total,
        "done": state.done,
        "failed": state.failed,
        "todo": list(state.todo),
    }


class SignatureItem(BaseModel):
    """One image: its signature, or why the page has none. Hex text only, of
    fixed length: the page is not trusted, the server checks everything."""

    entry: int = Field(ge=0)
    hash: str | None = Field(default=None, pattern=f"^[0-9a-f]{{{2 * images_db.HASH_BYTES}}}$")
    thumb: str | None = Field(default=None, pattern=f"^[0-9a-f]{{{2 * images_db.THUMB_BYTES}}}$")
    width: int | None = Field(default=None, ge=1, le=1_000_000)
    height: int | None = Field(default=None, ge=1, le=1_000_000)
    failure: Literal["undecodable", "unreadable"] | None = None

    @model_validator(mode="after")
    def _one_or_the_other(self) -> SignatureItem:
        signed = (self.hash, self.thumb, self.width, self.height)
        if self.failure is None and None in signed:
            raise ValueError("signature incomplète")
        if self.failure is not None and any(v is not None for v in signed):
            raise ValueError("une image est signée ou en échec, pas les deux")
        return self


class SignatureBody(BaseModel):
    """A batch of results, computed with one version of the signature."""

    algo: int
    items: list[SignatureItem] = Field(min_length=1, max_length=MAX_SIGNATURES)


@router.post("/scans/{scan_id}/images/signatures")
def save_signatures(scan_id: int, body: SignatureBody, conn: Db) -> dict[str, int]:
    """Store the signatures the page computed, all or nothing."""
    _final_scan(conn, scan_id)
    if body.algo != images_db.ALGO:
        raise HTTPException(409, "la page n'est pas à jour : recharge-la")
    signatures = [
        images_db.Signature(
            item.entry,
            bytes.fromhex(item.hash),
            bytes.fromhex(item.thumb),
            item.width,
            item.height,
        )
        for item in body.items
        if item.hash is not None
        and item.thumb is not None
        and item.width is not None
        and item.height is not None
    ]
    failures = [
        images_db.Failure(item.entry, item.failure)
        for item in body.items
        if item.failure is not None
    ]
    refused = images_db.save(
        conn,
        scan_id,
        signatures,
        failures,
        extensions=IMAGE_EXTENSIONS,
        max_size=MAX_PREVIEW_SIZE,
    )
    if refused:
        raise HTTPException(422, f"pas des images de cette analyse : {refused[:10]}")
    return {"saved": len(signatures), "failed": len(failures)}


class ParasiteCommand(BaseModel):
    """Findings chosen by their number, at the same confidence threshold as
    the page that showed them (the numbers depend on it)."""

    numbers: list[int] = Field(min_length=1, max_length=MAX_SELECTION)
    action: Literal["trash", "delete", "archive"] = "trash"
    min_confidence: int = Field(default=30, ge=0, le=100)


def proposal_json(proposal: commands.Proposal) -> dict[str, Any]:
    """A proposed command as the pages read it."""
    return {
        "command": proposal.command,
        "count": proposal.count,
        "freed": proposal.freed,
        "skipped": proposal.skipped,
        "warnings": proposal.warnings,
    }


@router.post("/scans/{scan_id}/parasites/command")
def parasite_command(
    scan_id: int, body: ParasiteCommand, conn: Db, config: Config
) -> dict[str, Any]:
    """The command for the chosen findings, built from the index again: the
    page only sends numbers, never paths. TreeAudit never runs it (D-025)."""
    with answered():
        proposal = commands.parasite_command(
            conn,
            config,
            scan_id,
            body.numbers,
            Action(body.action),
            min_confidence=body.min_confidence,
        )
    return {
        "command": proposal.command,
        "count": proposal.count,
        "skipped": proposal.skipped,
        "warnings": proposal.warnings,
        "outside_green": proposal.outside_green,
    }


class DupesCommand(BaseModel):
    """Groups chosen by their number, and the copy to keep where the user
    picked another one."""

    groups: list[int] = Field(min_length=1, max_length=MAX_SELECTION)
    keep: dict[int, int] = Field(default_factory=dict)
    """Group number -> 1-based index of the copy to keep instead of the suggestion."""
    action: Literal["trash", "delete"] = "trash"


@router.post("/dupes/{run_id}/command")
def dupes_command(run_id: int, body: DupesCommand, conn: Db, config: Config) -> dict[str, Any]:
    """The command removing every copy not kept in the chosen groups, built
    from the index again. Protected copies are always kept."""
    with answered():
        proposal = commands.dupes_command(
            conn, config, run_id, body.groups, body.keep, Action(body.action)
        )
    return proposal_json(proposal)


class ImagesCommand(BaseModel):
    """Groups of similar images chosen by their number, the image to keep where
    the user picked another one, and the version of the signatures the page saw."""

    groups: list[int] = Field(min_length=1, max_length=MAX_SELECTION)
    keep: dict[int, int] = Field(default_factory=dict)
    """Group number -> 1-based position of the image to keep instead of the suggestion."""
    action: Literal["trash", "delete"] = "trash"
    version: str = Field(max_length=64)


@router.post("/scans/{scan_id}/images/command")
def images_command(scan_id: int, body: ImagesCommand, conn: Db, config: Config) -> dict[str, Any]:
    """The command removing the images proposed in the chosen groups, built
    from the index again: only images directly like the kept one, never a
    protected one (D-069)."""
    with answered():
        proposal = commands.images_command(
            conn,
            config,
            scan_id,
            body.groups,
            body.keep,
            Action(body.action),
            version=body.version,
        )
    return proposal_json(proposal)


class BasketBody(BaseModel):
    """Entries of the basket, by id in one analysis (D-036)."""

    entries: list[int] = Field(min_length=1, max_length=MAX_SELECTION)


class BasketCommand(BasketBody):
    """The basket and what to do with it."""

    action: Literal["trash", "delete", "archive"] = "trash"


@router.post("/scans/{scan_id}/basket")
def basket_content(scan_id: int, body: BasketBody, conn: Db) -> dict[str, Any]:
    """What the basket holds, read back from the index (D-036)."""
    with answered():
        _, basket = commands.scan_basket(conn, scan_id, body.entries)
    return {
        "items": [
            {
                "entry": item.entry_id,
                "path": item.rel_path_display,
                "kind": item.kind,
                "size": item.allocated,
                "protection": item.protection,
                "readable": is_displayable(item.rel_path),
            }
            for item in basket.items
        ],
        "total": basket.total,
        "unknown_size": basket.unknown_size,
        "unknown": list(basket.unknown),
        "covered": list(basket.covered),
        "root_refused": basket.root_refused,
    }


@router.post("/scans/{scan_id}/basket/command")
def basket_command(scan_id: int, body: BasketCommand, conn: Db, config: Config) -> dict[str, Any]:
    """Command for the basket. Paths come from the index, never from the page."""
    with answered():
        proposal = commands.basket_command(conn, config, scan_id, body.entries, Action(body.action))
    return proposal_json(proposal)


@router.post("/quit")
def quit_server(request: Request, jobs: Jobs) -> dict[str, bool]:
    """Stop TreeAudit (native mode only). A running job is cancelled first:
    an archive in progress is then removed, never left half written."""
    stop = request.app.state.quit
    if stop is None:
        raise HTTPException(404, "TreeAudit s'arrête depuis le terminal qui l'a lancé")
    jobs.cancel()
    stop()
    return {"stopping": True}


@router.post("/scans/{scan_id}/forget")
def forget_scan(scan_id: int, request: Request, conn: Db) -> dict[str, bool]:
    """Erase what TreeAudit recorded for an analysis (D-043): its index, its
    duplicate analyses, its summaries. Never a file of the analysed folder."""
    with answered():
        tasks.forget_scan(get_session(request), conn, scan_id)
    return {"forgotten": True}


@router.post("/index/compact", status_code=202)
def compact_index(request: Request) -> dict[str, Any]:
    """Give the index's free space back to the disk, as a job."""
    with answered():
        job = tasks.start_compact(get_session(request))
    return {"job": job_json(job)}
