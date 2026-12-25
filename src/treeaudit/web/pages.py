"""HTML pages (server-rendered, French UI, plain words).

The interface is a guided path: choose a folder, analyse it, read a short
summary, then clean up. Technical vocabulary (rules, digests, exclusions,
errors) stays in folded "details" sections.

File names come from audited disks and are untrusted: templates are rendered
with autoescaping on and StrictUndefined, never with ``|safe``; the JavaScript
only uses ``textContent`` (see static/app.js) and the CSP forbids inline code.
"""

from __future__ import annotations

import dataclasses
import os
import sqlite3
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

import jinja2
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates

from treeaudit import __version__
from treeaudit.app import compare, explorer, formats, organize, previews, views
from treeaudit.app.analyses import analysis_title, path_prefix, root_display
from treeaudit.app.session import browse_root
from treeaudit.archive.listing import list_archives
from treeaudit.compare.diff import Status
from treeaudit.core.config import ROOT_ID_PATTERN
from treeaudit.core.sizes import is_sparse
from treeaudit.db import dupes as dupes_db
from treeaudit.db import nodes as nodes_db
from treeaudit.db import scans as scans_db
from treeaudit.filters.search import Sort
from treeaudit.filters.spec import FilterError
from treeaudit.organize import subfolders
from treeaudit.organize.categories import CATEGORIES, DEVELOPMENT
from treeaudit.organize.subfolders import NO_SUBFOLDERS
from treeaudit.parasites.detect import DEFAULT_MIN_CONFIDENCE
from treeaudit.preview.images import looks_like_image
from treeaudit.preview.text import TEXT_LIMIT, TextStart, looks_secret, offers_text
from treeaudit.projects.detect import PROJECT, SOFTWARE
from treeaudit.scanner.walker import SubpathError, parse_subpath
from treeaudit.shellcmd import is_displayable, visible
from treeaudit.similar import images as similar_images
from treeaudit.similar import trees as similar_trees
from treeaudit.web.api import Config, Db, Jobs, accepted_root, answered, get_session
from treeaudit.web.jobview import job_json
from treeaudit.web.organize_query import adjustments_or_refusal
from treeaudit.web.search_form import SearchForm, spec_from_form

TEMPLATES_DIR = Path(__file__).parent / "templates"


def _shown(value: object) -> object:
    """Every text a template prints shows its invisible characters (a newline
    in a file name is not a space). HTML built by the templates is left as is."""
    if isinstance(value, str) and not hasattr(value, "__html__"):  # not Markup
        return visible(value)
    return value


def _environment() -> jinja2.Environment:
    """The template engine: every value escaped, every name required (a typo
    in a template is an error, not an empty string), French filters."""
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(TEMPLATES_DIR),
        autoescape=True,  # every template, whatever its extension
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        finalize=_shown,
    )
    env.filters["size"] = formats.human_size
    env.filters["decimal"] = formats.decimal
    env.filters["reason"] = formats.error_reason
    env.filters["date"] = formats.date
    env.filters["datetime"] = formats.date_time
    env.filters["number"] = formats.number
    env.filters["age"] = formats.age
    env.filters["status"] = formats.status
    env.globals["version"] = __version__
    return env


templates = Jinja2Templates(env=_environment())
router = APIRouter(default_response_class=HTMLResponse)


def render(request: Request, name: str, status_code: int = 200, **context: Any) -> Response:
    """Render a page with what every page shows: the running job, whether
    disks and archives are available, whether TreeAudit can be quit."""
    session = get_session(request)
    job = session.jobs.current
    context.setdefault("running_job", job_json(job) if job is not None and job.running else None)
    context.setdefault("external_enabled", session.external_enabled)
    context.setdefault("can_quit", request.app.state.quit is not None)
    context.setdefault("live_disks", session.live_disks)
    archive = session.archive_status
    context.setdefault(
        "archive",
        {"enabled": archive.enabled, "where": archive.shown_path, "message": archive.message},
    )
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def error_page(request: Request, status_code: int, message: str) -> Response:
    """The error page; ``message`` is written for the user, in French."""
    return render(request, "error.html", status_code, code=status_code, message=message)


def _scan_or_404(conn: sqlite3.Connection, scan_id: int) -> sqlite3.Row:
    scan = scans_db.get_scan(conn, scan_id)
    if scan is None:
        raise HTTPException(404, "Cette analyse n'existe pas.")
    return scan


def fields_of(view: Any) -> dict[str, Any]:
    """The fields of a view, one by one, for a template (never deep-copied)."""
    return {field.name: getattr(view, field.name) for field in dataclasses.fields(view)}


@router.get("/")
def index(request: Request, conn: Db) -> Response:
    """Home page: the analyses, the roots refused and why, the index size."""
    session = get_session(request)
    view = views.home(session, conn)
    return render(
        request,
        "index.html",
        **fields_of(view),
        compacted=request.query_params.get("compacte") is not None,
        container_mode=session.config.container_mode,
    )


@router.get("/scan/new")
def new_scan(
    request: Request,
    root: Annotated[str | None, Query(pattern=f"^{ROOT_ID_PATTERN.pattern}$")] = None,
    path: Annotated[str, Query(max_length=4096)] = "",
) -> Response:
    """Choose what to analyse: a root (skipped when there is only one), then
    a folder in it with the folder picker."""
    session = get_session(request)
    if root is None:
        session.refresh_roots()  # the disks plugged in now (native mode)
    accepted = [s for s in session.statuses.values() if s.accepted]
    external_enabled = session.external_enabled
    if root is None:
        if len(accepted) == 1 and not external_enabled:
            root = accepted[0].root.id
        else:
            return render(
                request,
                "scan_new.html",
                **fields_of(views.root_choices(session)),
                external_enabled=external_enabled,
                root=None,
            )
    try:
        status = accepted_root(request, root)
    except HTTPException as exc:
        raise HTTPException(404, "Ce dossier n'est pas autorisé.") from exc
    if not is_displayable(path.encode()):
        # The picker never offers such a folder; and the path, shown with its
        # invisible characters escaped, would not be the one sent back.
        raise HTTPException(422, "Chemin invalide.")
    try:
        parts = parse_subpath(path)
        listing = browse_root(session.config, status.root, path)
    except SubpathError as exc:
        raise HTTPException(422, "Chemin invalide.") from exc
    except OSError as exc:
        raise HTTPException(404, f"Dossier inaccessible : {exc.strerror or 'erreur'}.") from exc
    crumbs = [("/".join(parts[: i + 1]), part) for i, part in enumerate(parts)]
    root_name = os.path.basename(status.root.shown_path.rstrip("/")) or status.root.label
    return render(
        request,
        "scan_new.html",
        roots=accepted,
        root=status.root,
        root_name=root_name,
        listing=listing,
        crumbs=crumbs,
        current_name=parts[-1] if parts else root_name,
        parent="/".join(parts[:-1]) if parts else None,
    )


@router.get("/archives")
def archives_page(request: Request, config: Config) -> Response:
    """« Mes archives »: what the archive folder holds, read without
    following any link (D-034)."""
    status = get_session(request).archive_status
    listing = None
    if status.enabled and config.archive_dir is not None:
        try:
            listing = list_archives(config.archive_dir)
        except OSError as exc:
            raise HTTPException(503, f"Dossier d'archives illisible : {exc.strerror}.") from exc
    return render(request, "archives.html", listing=listing)


@router.get("/jobs/current")
def job_page(request: Request, jobs: Jobs) -> Response:
    """The running or last job; its progress is then polled by the page's script."""
    job = jobs.current
    return render(request, "job.html", job=None if job is None else job_json(job))


@router.get("/compare")
def compare_page(
    request: Request,
    conn: Db,
    config: Config,
    a: Annotated[int | None, Query(ge=1)] = None,
    b: Annotated[int | None, Query(ge=1)] = None,
    voir: Status | None = None,
    dossier: Annotated[int | None, Query(ge=1)] = None,
    page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
) -> Response:
    """Two analyses side by side (D-079): first the choice of both, then what
    one has that the other has not, folder by folder."""
    if a is None or b is None or a == b:
        choices = compare.choices(config, conn)
        ids = [c.scan_id for c in choices]
        chosen_a = a if a in ids else (ids[0] if ids else None)
        chosen_b = (
            b if b in ids and b != chosen_a else next((i for i in ids if i != chosen_a), None)
        )
        same = a is not None and a == b
        return render(
            request,
            "compare_choose.html",
            422 if same else 200,
            choices=choices,
            a=chosen_a,
            b=chosen_b,
            error="Choisis deux analyses différentes." if same else None,
        )
    with answered():
        view = compare.comparison(config, conn, a, b, status=voir, folder_id=dossier, page=page)
    return render(
        request,
        "compare.html",
        **fields_of(view),
        statuses=list(Status),
        labels=compare.LABELS,
        hints=compare.HINTS,
    )


@router.get("/scans/{scan_id}")
def summary_page(request: Request, scan_id: int, conn: Db, config: Config) -> Response:
    """The summary: what to clean, duplicates, where the space goes."""
    scan = _scan_or_404(conn, scan_id)
    return render(
        request,
        "scan.html",
        scan=scan,
        title=analysis_title(config, scan),
        **fields_of(views.overview(conn, scan_id)),
    )


def _folder_or_404(conn: sqlite3.Connection, scan_id: int, dir: int | None) -> nodes_db.Node:
    node = (
        nodes_db.start_node(conn, scan_id) if dir is None else nodes_db.get_node(conn, scan_id, dir)
    )
    if node is None or node.kind != "dir":
        raise HTTPException(404, "Ce dossier n'existe pas dans cette analyse.")
    return node


@router.get("/scans/{scan_id}/space")
def space_page(
    request: Request,
    scan_id: int,
    conn: Db,
    config: Config,
    dir: Annotated[int | None, Query(ge=1)] = None,
    sort: explorer.Sort = explorer.Sort.SIZE,
    page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
    vue: Annotated[str, Query(pattern="^(liste|galerie)$")] = "liste",
) -> Response:
    """The explorer (D-036): browse the analysed folder like a file manager;
    its images as a gallery (D-046)."""
    scan = _scan_or_404(conn, scan_id)
    node = _folder_or_404(conn, scan_id, dir)
    view = explorer.folder_view(conn, scan_id, node, sort, page=page, gallery=vue == "galerie")
    return render(
        request,
        "space.html",
        scan=scan,
        title=analysis_title(config, scan),
        node=node,
        crumbs=nodes_db.breadcrumb(conn, scan_id, node),
        **fields_of(view),
        sort=sort,
        sorts=explorer.SORT_LABELS,
        vue="galerie" if view.gallery else "liste",
    )


@router.get("/scans/{scan_id}/entries/{entry_id}")
def entry_page(request: Request, scan_id: int, entry_id: int, conn: Db, config: Config) -> Response:
    """Everything TreeAudit knows about one file or folder."""
    scan = _scan_or_404(conn, scan_id)
    details = explorer.entry_details(conn, scan_id, entry_id)
    if details is None:
        raise HTTPException(404, "Cet élément n'existe pas dans cette analyse.")
    parent = (
        None if details.parent_id is None else nodes_db.get_node(conn, scan_id, details.parent_id)
    )
    return render(
        request,
        "entry.html",
        scan=scan,
        title=analysis_title(config, scan),
        entry=details,
        prefix=path_prefix(config, scan),
        parent=parent,
        crumbs=nodes_db.breadcrumb(conn, scan_id, parent) if parent is not None else [],
        dupes_run=dupes_db.latest_run(conn, scan_id, micro=False),
        image=looks_like_image(details.kind, details.rel_path, details.size),
        text=offers_text(details.kind, details.rel_path.rpartition(b"/")[2], details.size),
        sparse=details.kind == "file" and is_sparse(details.size, details.allocated_size),
    )


@router.get("/scans/{scan_id}/entries/{entry_id}/text")
def text_page(
    request: Request,
    scan_id: int,
    entry_id: int,
    conn: Db,
    config: Config,
    confirme: Annotated[int, Query(ge=0, le=1)] = 0,
) -> Response:
    """The start of a text file (D-078), read now, shown as plain text. A name
    often given to a password or key file is shown only once confirmed."""
    scan = _scan_or_404(conn, scan_id)
    details = explorer.entry_details(conn, scan_id, entry_id)
    if details is None:
        raise HTTPException(404, "Cet élément n'existe pas dans cette analyse.")
    name = details.rel_path.rpartition(b"/")[2]
    if not offers_text(details.kind, name, details.size):
        raise HTTPException(422, "Pas de texte à montrer pour cet élément.")
    secret = looks_secret(name)
    content: TextStart | None = None
    refusal: str | None = None
    status = 200
    if not secret or confirme:
        try:
            with answered():
                content = previews.entry_text(get_session(request), conn, scan_id, entry_id)
        except HTTPException as exc:
            if exc.status_code not in (409, 503):
                raise
            refusal, status = str(exc.detail), exc.status_code
    return render(
        request,
        "text.html",
        status,
        scan=scan,
        title=analysis_title(config, scan),
        entry=details,
        prefix=path_prefix(config, scan),
        secret=secret,
        content=content,
        refusal=refusal,
        limit=TEXT_LIMIT,
    )


PROJECT_GROUPS = {"tout": None, "projet": PROJECT, "logiciel": SOFTWARE}


@router.get("/scans/{scan_id}/projects")
def projects_page(
    request: Request,
    scan_id: int,
    conn: Db,
    config: Config,
    tri: Annotated[str, Query(pattern="^(taille|date)$")] = "taille",
    voir: Annotated[str, Query(pattern="^(tout|projet|logiciel)$")] = "tout",
) -> Response:
    """Projects and software (D-044): inventory, old projects, recreatable space."""
    scan = _scan_or_404(conn, scan_id)
    view = views.projects_view(
        conn,
        scan_id,
        root_display(config, scan),
        group=PROJECT_GROUPS[voir],
        oldest_first=tri == "date",
    )
    return render(
        request,
        "projects.html",
        scan=scan,
        title=analysis_title(config, scan),
        **fields_of(view),
        tri=tri,
        voir=voir,
        min_confidence=DEFAULT_MIN_CONFIDENCE,
    )


@router.get("/scans/{scan_id}/organize")
def organize_page(
    request: Request,
    scan_id: int,
    conn: Db,
    config: Config,
    dir: Annotated[int | None, Query(ge=1)] = None,
    tout: bool = False,
    proposer: Annotated[str | None, Query(max_length=40)] = None,
) -> Response:
    """Tidying (D-041): the plan and a preview of the result; nothing is changed.

    Adjustments (elements left in place, other categories or folder names)
    come in the query string and are checked again before use."""
    scan = _scan_or_404(conn, scan_id)
    node = _folder_or_404(conn, scan_id, dir)
    view = organize.organize_view(
        conn,
        config,
        scan,
        node,
        adjustments_or_refusal(request.query_params.multi_items()),
        show_all=tout,
        propose=proposer,
        # The categories the user had unfolded stay so after "Mettre à jour l'aperçu".
        unfolded=request.query_params.getlist("ouvert"),
    )
    return render(
        request,
        "organize.html",
        scan=scan,
        title=analysis_title(config, scan),
        node=node,
        crumbs=nodes_db.breadcrumb(conn, scan_id, node),
        **fields_of(view),
        show_all=tout,
        categories=CATEGORIES,
        development=DEVELOPMENT,
        query=request.url.query,
        base_query="&".join(
            f"{quote(key)}={quote(value)}"
            for key, value in request.query_params.multi_items()
            if key not in ("tout", "proposer")
        ),
        no_subfolders=NO_SUBFOLDERS,
        # A group holds at least MIN_MEMBERS elements and never all of them.
        min_to_propose=subfolders.MIN_MEMBERS + 1,
    )


@router.get("/scans/{scan_id}/basket")
def basket_page(request: Request, scan_id: int, conn: Db, config: Config) -> Response:
    """The basket. Its content lives in the browser; the list is fetched by app.js."""
    scan = _scan_or_404(conn, scan_id)
    return render(request, "basket.html", scan=scan, title=analysis_title(config, scan))


@router.get("/scans/{scan_id}/parasites")
def parasites_page(
    request: Request,
    scan_id: int,
    conn: Db,
    config: Config,
    min_confidence: Annotated[int, Query(ge=0, le=100)] = 30,
) -> Response:
    """« À nettoyer »: the parasite findings above a confidence threshold,
    each with its explanation and, when known, how to build it back."""
    scan = _scan_or_404(conn, scan_id)
    view = views.cleanup_view(
        conn, scan_id, root_display(config, scan), min_confidence=min_confidence
    )
    return render(
        request,
        "parasites.html",
        scan=scan,
        title=analysis_title(config, scan),
        **fields_of(view),
        min_confidence=min_confidence,
    )


@router.get("/scans/{scan_id}/similar")
def similar_page(request: Request, scan_id: int, conn: Db, config: Config) -> Response:
    """Folders that are almost the same (D-058): facts from the duplicates search."""
    scan = _scan_or_404(conn, scan_id)
    report = similar_trees.similar_folders(conn, scan_id)
    return render(
        request,
        "similar.html",
        scan=scan,
        title=analysis_title(config, scan),
        prefix=path_prefix(config, scan),
        report=report,
        **fields_of(views.similar_note(conn, scan_id)),
    )


@router.get("/scans/{scan_id}/images")
def similar_images_page(
    request: Request,
    scan_id: int,
    conn: Db,
    config: Config,
    limit: Annotated[int, Query(ge=1, le=10_000)] = 50,
) -> Response:
    """Similar images (D-069): the page computes the signatures in the browser,
    then shows the groups found among the images already signed."""
    scan = _scan_or_404(conn, scan_id)
    try:
        report = similar_images.similar_images(conn, scan_id)
    except similar_images.SignaturesChangedError as exc:
        raise HTTPException(409, f"{exc}.") from exc
    return render(
        request,
        "similar_images.html",
        scan=scan,
        title=analysis_title(config, scan),
        prefix=path_prefix(config, scan),
        report=report,
        groups=report.groups[:limit],
        limit=limit,
        dupes_run=dupes_db.latest_run(conn, scan_id, micro=False),
    )


@router.get("/scans/{scan_id}/similar/{a_id}/{b_id}")
def similar_pair_page(
    request: Request,
    scan_id: int,
    a_id: Annotated[int, PathParam(ge=1)],
    b_id: Annotated[int, PathParam(ge=1)],
    conn: Db,
    config: Config,
) -> Response:
    """Two folders compared file by file: facts, then suppositions apart."""
    scan = _scan_or_404(conn, scan_id)
    for entry_id in (a_id, b_id):
        node = nodes_db.get_node(conn, scan_id, entry_id)
        if node is None or node.kind != "dir":
            raise HTTPException(404, "Ce dossier n'existe pas dans cette analyse.")
    if a_id == b_id:
        raise HTTPException(404, "Un dossier comparé à lui-même : rien à montrer.")
    run = similar_trees.latest_run(conn, scan_id)
    if run is None:
        raise HTTPException(404, "Les doublons n'ont pas encore été cherchés pour cette analyse.")
    knowledge = similar_trees.knowledge_of(conn, scan_id, run)
    try:
        pair = similar_trees.compare(conn, scan_id, a_id, b_id, knowledge)
    except similar_trees.TooLargeError as exc:
        raise HTTPException(
            413, "Un des deux dossiers contient trop de fichiers pour être comparé ici."
        ) from exc
    return render(
        request,
        "similar_pair.html",
        scan=scan,
        title=analysis_title(config, scan),
        prefix=path_prefix(config, scan),
        pair=pair,
        complete=run.complete,
        shown=similar_trees.SHOWN,
        **fields_of(views.similar_note(conn, scan_id)),
    )


@router.get("/dupes/{run_id}")
def dupes_page(
    request: Request,
    run_id: int,
    conn: Db,
    config: Config,
    limit: Annotated[int, Query(ge=1, le=10_000)] = 50,
    copies: Annotated[int, Query(ge=1, le=10_000)] = 10,
) -> Response:
    """The duplicate groups of a run, ``limit`` groups and ``copies`` copies
    per group at most, with the copy suggested for keeping."""
    run = dupes_db.get_run(conn, run_id)
    if run is None:
        raise HTTPException(404, "Cette recherche de doublons n'existe pas.")
    scan = _scan_or_404(conn, run["scan_id"])
    view = views.dupes_view(conn, run)
    return render(
        request,
        "dupes.html",
        run=run,
        scan=scan,
        title=analysis_title(config, scan),
        **fields_of(view),
        prefix=path_prefix(config, scan),
        groups=view.report.groups[:limit],
        limit=limit,
        copies=copies,
    )


@router.get("/scans/{scan_id}/search")
def search_page(
    request: Request,
    scan_id: int,
    conn: Db,
    config: Config,
    form: Annotated[SearchForm, Query()],
) -> Response:
    """The search form and, once submitted, its result. Errors in the criteria
    (a bad regex...) are shown on the form, never as a server error."""
    scan = _scan_or_404(conn, scan_id)
    found = None
    error = None
    if form.submitted:
        try:
            found = views.run_search(
                conn, scan_id, spec_from_form(form), limit=form.limit, sort=Sort(form.sort)
            )
        except FilterError as exc:
            error = str(exc)
    return render(
        request,
        "search.html",
        scan=scan,
        title=analysis_title(config, scan),
        form=form,
        advanced_open=form.has_advanced,
        result=None if found is None else found.result,
        error=error,
        description=None if found is None else found.description,
        query=request.url.query,
    )
