"""Local exports as downloads: the content comes from app/exports.py; here,
the address of each one and the download headers."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse

from treeaudit.app import exports
from treeaudit.app.analyses import get_scan
from treeaudit.filters.search import Sort
from treeaudit.filters.spec import FilterError
from treeaudit.web.api import Config, Db, answered
from treeaudit.web.organize_query import adjustments_or_refusal
from treeaudit.web.search_form import SearchForm, spec_from_form

router = APIRouter(prefix="/export")

MinConfidence = Annotated[int, Query(ge=0, le=100)]


def _download(export: exports.Export) -> Response:
    """A download, never shown inline: the user saves it, reads it, uses it.
    The file name is built from integers and fixed words only."""
    headers = {"Content-Disposition": f'attachment; filename="{export.filename}"'}
    if isinstance(export.body, str):
        return Response(export.body, media_type=export.media_type, headers=headers)
    return StreamingResponse(export.body, media_type=export.media_type, headers=headers)


@router.get("/scans/{scan_id}.json")
def scan_json(scan_id: int, conn: Db) -> Response:
    """A scan's summary as JSON (without the root's path on this machine)."""
    with answered():
        return _download(exports.scan_json(conn, scan_id))


@router.get("/scans/{scan_id}/entries.csv")
def entries_csv(scan_id: int, conn: Db, config: Config) -> Response:
    """Every entry of a scan as CSV, streamed (millions of rows never sit in memory)."""
    with answered():
        return _download(exports.entries_csv(conn, config.data_dir, scan_id))


@router.get("/scans/{scan_id}/parasites.csv")
def parasites_csv(scan_id: int, conn: Db, min_confidence: MinConfidence = 30) -> Response:
    """The parasite findings as CSV, numbered as on the page."""
    with answered():
        return _download(exports.parasites_csv(conn, scan_id, min_confidence))


@router.get("/scans/{scan_id}/parasites.json")
def parasites_json(scan_id: int, conn: Db, min_confidence: MinConfidence = 30) -> Response:
    """The parasite findings as JSON, with every clue, found or not."""
    with answered():
        return _download(exports.parasites_json(conn, scan_id, min_confidence))


@router.get("/dupes/{run_id}.csv")
def dupes_csv(run_id: int, conn: Db) -> Response:
    """One line per copy: its group, digest, and whether it is kept or removable."""
    with answered():
        return _download(exports.dupes_csv(conn, run_id))


@router.get("/dupes/{run_id}.json")
def dupes_json(run_id: int, conn: Db) -> Response:
    """The duplicate groups of a run as JSON, with why each copy is kept."""
    with answered():
        return _download(exports.dupes_json(conn, run_id))


@router.get("/compare.csv")
def compare_csv(
    conn: Db, config: Config, a: Annotated[int, Query(ge=1)], b: Annotated[int, Query(ge=1)]
) -> Response:
    """Every compared path of two analyses (D-079), streamed."""
    with answered():
        return _download(exports.compare_csv(conn, config.data_dir, a, b))


@router.get("/scans/{scan_id}/search.csv")
def search_csv(scan_id: int, conn: Db, form: Annotated[SearchForm, Query()]) -> Response:
    """The results of a search as CSV, with notes when partial or cut."""
    with answered():
        get_scan(conn, scan_id)
    try:
        spec = spec_from_form(form)
    except FilterError as exc:
        raise HTTPException(422, str(exc)) from exc
    with answered():
        return _download(exports.search_csv(conn, scan_id, spec, Sort(form.sort)))


@router.get("/scans/{scan_id}/organize.sh")
def organize_script(
    request: Request,
    scan_id: int,
    conn: Db,
    config: Config,
    dir: Annotated[int | None, Query(ge=1)] = None,
) -> Response:
    """Download the tidying script of a folder (D-041); never run by TreeAudit."""
    with answered():
        return _download(
            exports.organize_script(
                conn,
                config,
                scan_id,
                dir,
                adjustments_or_refusal(request.query_params.multi_items()),
            )
        )


@router.get("/scans/{scan_id}/organize-undo.sh")
def organize_undo_script(
    request: Request,
    scan_id: int,
    conn: Db,
    config: Config,
    dir: Annotated[int | None, Query(ge=1)] = None,
) -> Response:
    """Download the script undoing the tidying. It must be asked with the same
    adjustments as the tidying script: the page builds both links together."""
    with answered():
        return _download(
            exports.organize_script(
                conn,
                config,
                scan_id,
                dir,
                adjustments_or_refusal(request.query_params.multi_items()),
                undo=True,
            )
        )
