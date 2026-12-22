"""HTML pages (server-rendered, French UI, plain words).

The interface is a guided path: choose a folder, analyse it, read a short
summary, then clean up. Technical vocabulary (rules, digests, exclusions,
errors) stays in folded "details" sections.

File names come from audited disks and are untrusted: templates are rendered
with autoescaping on and StrictUndefined, never with ``|safe``; the JavaScript
only uses ``textContent`` (see static/app.js) and the CSP forbids inline code.
"""

from __future__ import annotations

import errno
import os
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

import jinja2
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates

from treeaudit import __version__
from treeaudit.app import explorer, queries
from treeaudit.app.analyses import root_display
from treeaudit.archive.listing import list_archives
from treeaudit.core.config import ROOT_ID_PATTERN, AppConfig, RootConfig
from treeaudit.core.datadir import index_size
from treeaudit.core.sizes import decimal, human_size, is_sparse
from treeaudit.db import dupes as dupes_db
from treeaudit.db import photos as photos_db
from treeaudit.db import scans as scans_db
from treeaudit.duplicates.groups import load_groups
from treeaudit.duplicates.reader import GONE_MESSAGE
from treeaudit.filters.search import Sort, search
from treeaudit.filters.spec import FilterError, compile_filter, describe
from treeaudit.organize import plan as organize_plan
from treeaudit.organize import subfolders
from treeaudit.organize.subfolders import NO_SUBFOLDERS
from treeaudit.parasites.cached import parasite_findings
from treeaudit.parasites.commands import recreate_command
from treeaudit.parasites.detect import DEFAULT_MIN_CONFIDENCE, Band
from treeaudit.photos import exif
from treeaudit.preview.images import looks_like_image
from treeaudit.projects.detect import PROJECT, SOFTWARE, find_projects
from treeaudit.roots.registry import RootStatus
from treeaudit.roots.validation import REASON_MESSAGES, RejectReason
from treeaudit.scanner.walker import SubpathError, parse_subpath
from treeaudit.shellcmd import host_path, is_displayable, safe_root, visible
from treeaudit.similar import images as similar_images
from treeaudit.similar import trees as similar_trees
from treeaudit.web import summaries
from treeaudit.web.api import Config, Db, Jobs, accepted_root, browse_root
from treeaudit.web.live import refresh_roots
from treeaudit.web.search_form import SearchForm, spec_from_form

TEMPLATES_DIR = Path(__file__).parent / "templates"

STATUS_LABELS = {
    "complete": "terminée",
    "incomplete": "incomplète",
    "cancelled": "annulée",
    "failed": "échouée",
    "running": "en cours",
    "pending": "en attente",
}
_MONTHS = (
    "janv.",
    "févr.",
    "mars",
    "avr.",
    "mai",
    "juin",
    "juil.",
    "août",
    "sept.",
    "oct.",
    "nov.",
    "déc.",
)


def _date(value: int | str | None) -> str:
    """'20 oct. 2026' from a scan timestamp (ISO text) or an mtime in nanoseconds."""
    if value is None:
        return "-"
    if isinstance(value, str):
        moment = datetime.fromisoformat(value)
    else:
        try:
            moment = datetime.fromtimestamp(value / 1e9, UTC)
        except (OverflowError, OSError, ValueError):  # a file dated year 300 000
            return "date invalide"
    return f"{moment.day} {_MONTHS[moment.month - 1]} {moment.year}"


def _datetime(value: int) -> str:
    """'20 oct. 2026 à 14:05' (local time) from an mtime in nanoseconds."""
    try:
        moment = datetime.fromtimestamp(value / 1e9).astimezone()
    except (OverflowError, OSError, ValueError):
        return "date invalide"
    return f"{moment.day} {_MONTHS[moment.month - 1]} {moment.year} à {moment:%H:%M}"


def _age(value: int | None) -> str:
    """'il y a 3 ans' from an mtime in nanoseconds."""
    if value is None:
        return "date inconnue"
    days = (datetime.now(UTC).timestamp() - value / 1e9) / 86_400
    if days < 31:
        return "ce mois-ci"
    if days < 365:
        return f"il y a {int(days // 30.4)} mois"
    years = int(days // 365.25)
    return "il y a 1 an" if years == 1 else f"il y a {years} ans"


GALLERY_PAGE_SIZE = 40

_THIN_SPACE = chr(0x202F)  # French thousands separator


def _number(value: int) -> str:
    """150355 -> '150 355' (French thousands separator)."""
    return f"{value:,}".replace(",", _THIN_SPACE)


# Why a file could not be read, in words; the system's message stays in a tooltip.
_ERRNO_REASONS = {
    errno.EACCES: "accès refusé",
    errno.EPERM: "accès refusé",
    errno.ENOENT: "n'existe plus",
    errno.EIO: "erreur de lecture : disque débranché ou abîmé ?",
    errno.ENODEV: "disque débranché",
    errno.ENXIO: "disque débranché",
    errno.ENOTCONN: "disque débranché",
    errno.ELOOP: "remplacé par un lien symbolique, non suivi",
    errno.ENOTDIR: "n'est plus un dossier",
    errno.ENAMETOOLONG: "chemin trop long",
}


def _reason(error: Mapping[str, Any]) -> str:
    """A scan or duplicate-search error said in French."""
    if error["operation"] == "changed":
        return "a changé depuis l'analyse (ou le disque a été débranché) : relance l'analyse"
    if error["operation"] == "verify" and error["errno"] is None:
        return "même empreinte mais contenu différent : pas compté comme doublon"
    return _ERRNO_REASONS.get(error["errno"]) or str(error["message"])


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
    env.filters["size"] = human_size
    env.filters["decimal"] = decimal
    env.filters["reason"] = _reason
    env.filters["date"] = _date
    env.filters["datetime"] = _datetime
    env.filters["number"] = _number
    env.filters["age"] = _age
    env.filters["status"] = lambda value: STATUS_LABELS.get(value, value)
    env.globals["version"] = __version__
    return env


templates = Jinja2Templates(env=_environment())
router = APIRouter(default_response_class=HTMLResponse)


def render(request: Request, name: str, status_code: int = 200, **context: Any) -> Response:
    """Render a page with what every page shows: the running job, whether
    disks and archives are available, whether TreeAudit can be quit."""
    jobs = request.app.state.jobs
    job = jobs.current
    context.setdefault("running_job", job.snapshot() if job is not None and job.running else None)
    context.setdefault("external_enabled", request.app.state.external_enabled)
    context.setdefault("can_quit", request.app.state.quit is not None)
    context.setdefault("live_disks", request.app.state.detect is not None)
    archive = request.app.state.archive_status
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


def path_prefix(config: AppConfig, scan: sqlite3.Row) -> str:
    """Host path of the analysed root, ending with "/": shown before relative paths."""
    return root_display(config, scan).rstrip("/") + "/"


def analysis_where(config: AppConfig, scan: sqlite3.Row) -> str:
    """Where an analysis was made, as the user knows it: the disk or folder and
    the sub-folder (an unknown root keeps its identifier)."""
    root = config.get_root(scan["root_id"])
    shown = root.shown_path.rstrip("/") if root is not None else f"« {scan['root_id']} »"
    return f"{shown}/{scan['subpath']}" if scan["subpath"] else shown


def analysis_title(config: AppConfig, scan: sqlite3.Row) -> str:
    """Short name of what was analysed: the folder name, as the user knows it."""
    shown = root_display(config, scan).rstrip("/")
    if scan["subpath"]:
        shown = f"{shown}/{scan['subpath']}"
    return os.path.basename(shown) or shown or str(scan["root_id"])


def _free_pages(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA freelist_count").fetchone()
    return int(row[0]) if row is not None else 0


@router.get("/")
def index(request: Request, conn: Db) -> Response:
    """Home page: the analyses, the roots refused and why, the index size.
    The roots are checked again first: a disk may have been plugged in."""
    refresh_roots(request.app)
    config: AppConfig = request.app.state.config
    statuses: dict[str, RootStatus] = request.app.state.statuses
    refused = [
        {"label": s.root.label, "message": REASON_MESSAGES[s.reason]}
        for s in statuses.values()
        # Not mounted in the container = not configured: nothing to report.
        if s.reason is not None and s.reason is not RejectReason.NOT_MOUNTED and not s.root.external
    ]
    analyses = [
        {
            "scan": scan,
            "title": analysis_title(config, scan),
            "where": analysis_where(config, scan),
            "available": statuses.get(scan["root_id"]) is not None
            and statuses[scan["root_id"]].accepted,
        }
        for scan in scans_db.list_scans(conn, limit=100)
    ]
    return render(
        request,
        "index.html",
        analyses=analyses,
        refused=refused,
        can_analyse=any(s.accepted for s in statuses.values())
        or request.app.state.external_enabled,
        index_size=index_size(config.data_dir),
        # Nothing to compact on a fresh install; after forgetting the last
        # analysis, its free pages are what compacting gives back.
        can_compact=bool(analyses) or _free_pages(conn) > 0,
        compacted=request.query_params.get("compacte") is not None,
        container_mode=config.container_mode,
    )


@router.get("/scan/new")
def new_scan(
    request: Request,
    root: Annotated[str | None, Query(pattern=f"^{ROOT_ID_PATTERN.pattern}$")] = None,
    path: Annotated[str, Query(max_length=4096)] = "",
) -> Response:
    """Choose what to analyse: a root (skipped when there is only one), then
    a folder in it with the folder picker."""
    if root is None:
        refresh_roots(request.app)  # the disks plugged in now (native mode)
    statuses: dict[str, RootStatus] = request.app.state.statuses
    accepted = [s for s in statuses.values() if s.accepted]
    external_enabled: bool = request.app.state.external_enabled
    if root is None:
        if len(accepted) == 1 and not external_enabled:
            root = accepted[0].root.id
        else:
            return render(
                request,
                "scan_new.html",
                roots=[s for s in accepted if not s.root.detected],
                home=[_disk_card(s.root) for s in accepted if s.root.personal],
                internal=[_disk_card(s.root) for s in accepted if s.root.internal],
                disks=[
                    _disk_card(s.root) for s in accepted if s.root.external and not s.root.internal
                ],
                refused_disks=_refused_disks(request, statuses),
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
        listing = browse_root(request.app.state.config, status.root, path)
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


def _disk_card(root: RootConfig) -> dict[str, Any]:
    """An accepted disk or folder with its disk's usage (statvfs, metadata only)."""
    try:
        st = os.statvfs(root.path)
    except OSError:
        total = used = None
    else:
        total = st.f_blocks * st.f_frsize
        used = total - st.f_bfree * st.f_frsize
    return {"root": root, "total": total, "used": used}


def _refused_disks(request: Request, statuses: dict[str, RootStatus]) -> list[dict[str, str]]:
    """Disks not offered, and why: refused on the host, or again in the container."""
    refused = [
        {"name": disk.name, "message": disk.message or ""}
        for disk in request.app.state.external_disks
        if not disk.accepted
    ]
    refused += [
        {"name": s.root.label, "message": REASON_MESSAGES[s.reason]}
        for s in statuses.values()
        if s.root.external and s.reason is not None
    ]
    return refused


@router.get("/archives")
def archives_page(request: Request, config: Config) -> Response:
    """« Mes archives »: what the archive folder holds, read without
    following any link (D-034)."""
    status = request.app.state.archive_status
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
    return render(request, "job.html", job=None if job is None else job.snapshot())


@router.get("/scans/{scan_id}")
def summary_page(request: Request, scan_id: int, conn: Db, config: Config) -> Response:
    """The summary: what to clean, duplicates, where the space goes."""
    scan = _scan_or_404(conn, scan_id)
    start = queries.start_node(conn, scan_id)
    biggest = queries.children(conn, scan_id, start.entry_id, limit=5)[0] if start else []
    parasites = summaries.parasites_summary(conn, scan_id)

    def dupes_summary(micro: bool) -> dict[str, Any] | None:
        # Whatever its state: the summary tells a running or failed search too.
        run = dupes_db.latest_run(conn, scan_id, micro=micro, finished_only=False)
        if run is None:
            return None
        return {"run": run, **summaries.dupes_summary(conn, run["id"])}

    return render(
        request,
        "scan.html",
        scan=scan,
        title=analysis_title(config, scan),
        start=start,
        biggest=biggest,
        safe_count=parasites["safe_count"],
        safe_size=parasites["safe_size"],
        check_count=parasites["check_count"],
        check_size=parasites["check_size"],
        dupes=dupes_summary(micro=False),
        micro=dupes_summary(micro=True),
        extensions=scans_db.top_extensions(conn, scan_id, limit=15),
        errors=scans_db.list_errors(conn, scan_id, limit=50),
        exclusions=scans_db.list_exclusions(conn, scan_id, limit=50),
    )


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
    if dir is None:
        node = queries.start_node(conn, scan_id)
    else:
        node = queries.get_node(conn, scan_id, dir)
    if node is None or node.kind != "dir":
        raise HTTPException(404, "Ce dossier n'existe pas dans cette analyse.")
    nodes = explorer.sort_nodes(queries.all_children(conn, scan_id, node.entry_id), sort)
    images = [n for n in nodes if looks_like_image(n.kind, n.raw_path, n.size)]
    gallery = vue == "galerie" and bool(images)
    if gallery:
        # Few per page: a browser holds every decoded photo of the page in memory.
        listed, page_size = images, GALLERY_PAGE_SIZE
    else:
        listed, page_size = nodes, explorer.PAGE_SIZE
    pages = max(1, -(-len(listed) // page_size))
    page = min(page, pages)
    shown = listed[(page - 1) * page_size : page * page_size]
    source = explorer.MarkSource(conn, scan_id)
    marks = source.marks([(n.entry_id, n.raw_path, n.kind) for n in shown])
    return render(
        request,
        "space.html",
        scan=scan,
        title=analysis_title(config, scan),
        node=node,
        crumbs=queries.breadcrumb(conn, scan_id, node),
        children=shown,
        marks=marks,
        total_children=len(nodes),
        sort=sort,
        sorts=explorer.SORT_LABELS,
        page=page,
        pages=pages,
        dupes_run=source.dupes_run,
        image_count=len(images),
        gallery=gallery,
        vue="galerie" if gallery else "liste",
    )


@router.get("/scans/{scan_id}/entries/{entry_id}")
def entry_page(request: Request, scan_id: int, entry_id: int, conn: Db, config: Config) -> Response:
    """Everything TreeAudit knows about one file or folder."""
    scan = _scan_or_404(conn, scan_id)
    details = explorer.entry_details(conn, scan_id, entry_id)
    if details is None:
        raise HTTPException(404, "Cet élément n'existe pas dans cette analyse.")
    parent = (
        None if details.parent_id is None else queries.get_node(conn, scan_id, details.parent_id)
    )
    return render(
        request,
        "entry.html",
        scan=scan,
        title=analysis_title(config, scan),
        entry=details,
        prefix=path_prefix(config, scan),
        parent=parent,
        crumbs=queries.breadcrumb(conn, scan_id, parent) if parent is not None else [],
        dupes_run=dupes_db.latest_run(conn, scan_id, micro=False),
        image=looks_like_image(details.kind, details.rel_path, details.size),
        sparse=details.kind == "file" and is_sparse(details.size, details.allocated_size),
    )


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
    found = find_projects(conn, scan_id)
    counts = {group: sum(f.group == group for f in found) for group in (PROJECT, SOFTWARE)}
    shown = [f for f in found if voir == "tout" or f.group == voir]
    if tri == "date":  # the oldest first; unknown dates last
        shown.sort(key=lambda f: (f.last_change_ns is None, f.last_change_ns or 0))
    display = root_display(config, scan)
    return render(
        request,
        "projects.html",
        scan=scan,
        title=analysis_title(config, scan),
        found=shown,
        counts=counts,
        recreatable_size=sum(f.recreatable_size for f in found),
        recreate={
            finding.number: recreate_command(finding, display)
            for f in found
            for finding in f.recreatable
        },
        tri=tri,
        voir=voir,
        min_confidence=DEFAULT_MIN_CONFIDENCE,
    )


ORGANIZE_SHOWN = 30
"""Elements shown per category; all of them are in the script."""


def _grouped_by_subfolder(
    moves: list[organize_plan.Move], found: subfolders.Suggestions | None
) -> list[organize_plan.Move]:
    """The same moves, those going to one sub-folder next to each other.

    Proposed sub-folders first, in the order proposed (themes, then shared words), then the
    sub-folders already chosen, then the rest; only the display order changes.
    """
    proposed = found.by_entry if found is not None else {}
    rank = {name: index for index, name in enumerate(found.subfolders if found else ())}
    if not proposed and not any(move.subfolder for move in moves):
        return moves

    def key(move: organize_plan.Move) -> tuple[int, int, str]:
        idea = proposed.get(move.entry_id)
        if idea is not None:
            return (0, rank.get(idea, len(rank)), idea)
        if move.subfolder:
            return (1, 0, move.subfolder.casefold())
        return (2, 0, "")

    return sorted(moves, key=key)  # stable: the plan's order within a group


def _copies_of(
    conn: sqlite3.Connection, scan_id: int, moves: list[organize_plan.Move]
) -> dict[int, int]:
    """Entry -> identical files, for the files shown, once duplicates were searched."""
    run = dupes_db.latest_run(conn, scan_id, micro=False)
    files = [move.entry_id for move in moves if move.kind == "file"]
    if run is None or not files:
        return {}
    return explorer.copy_counts(conn, scan_id, run["id"], files)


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
    node = (
        queries.start_node(conn, scan_id) if dir is None else queries.get_node(conn, scan_id, dir)
    )
    if node is None or node.kind != "dir":
        raise HTTPException(404, "Ce dossier n'existe pas dans cette analyse.")
    plan, error = None, None
    photo_dates: photos_db.Counts | None = None
    try:
        adjustments = organize_plan.adjustments_from_query(request.query_params.multi_items())
        plan = organize_plan.make_plan(conn, scan_id, node.entry_id, adjustments)
        photo_dates = photos_db.counts(conn, scan_id, node.entry_id, extensions=exif.EXTENSIONS)
    except organize_plan.AdjustmentError as exc:
        error = f"Ajustement refusé : {exc}"
    except organize_plan.PlanTooLargeError:
        error = (
            f"Ce dossier contient plus de {organize_plan.MAX_ENTRIES:,} éléments : "
            "choisis un sous-dossier dans l'explorateur.".replace(",", "\u202f")
        )
    folder = host_path(root_display(config, scan), node.rel_path)
    by_category: dict[str, list[Any]] = {}
    if plan is not None:
        for move in plan.moves:
            by_category.setdefault(move.category, []).append(move)
    # Sub-folders by fixed rules (D-050): instant, for everyone, shown the same way.
    found = None
    if proposer in by_category and proposer not in NO_SUBFOLDERS:
        found = subfolders.propose(proposer, by_category[proposer])
    # The categories the user had unfolded stay so after "Mettre à jour l'aperçu".
    unfolded = {name for name in request.query_params.getlist("ouvert") if name in by_category}
    if found is not None:
        unfolded.add(found.category)
    if not unfolded and by_category:
        unfolded.add(next(iter(by_category)))
    shown_per_category = None if tout else ORGANIZE_SHOWN
    for name, moves in by_category.items():
        by_category[name] = _grouped_by_subfolder(moves, found)
    shown = [
        move
        for name, moves in by_category.items()
        for move in (
            moves
            if shown_per_category is None or (found and name == found.category)
            else moves[:shown_per_category]
        )
    ]
    return render(
        request,
        "organize.html",
        scan=scan,
        title=analysis_title(config, scan),
        node=node,
        crumbs=queries.breadcrumb(conn, scan_id, node),
        plan=plan,
        error=error,
        folder=folder,
        by_category=by_category,
        scripts_possible=safe_root(folder),
        shown_per_category=shown_per_category,
        copies=_copies_of(conn, scan_id, shown),
        show_all=tout,
        categories=organize_plan.CATEGORIES,
        development=organize_plan.DEVELOPMENT,
        query=request.url.query,
        base_query="&".join(
            f"{quote(key)}={quote(value)}"
            for key, value in request.query_params.multi_items()
            if key not in ("tout", "proposer")
        ),
        suggestions=found,
        photo_dates=photo_dates,
        unfolded=unfolded,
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
    display = root_display(config, scan)
    findings = parasite_findings(conn, scan_id, min_confidence=min_confidence)
    rows: list[dict[str, Any]] = [
        {"finding": f, "recreate": recreate_command(f, display)} for f in findings
    ]
    return render(
        request,
        "parasites.html",
        scan=scan,
        title=analysis_title(config, scan),
        safe=[r for r in rows if r["finding"].band is Band.GREEN],
        check=[r for r in rows if r["finding"].band is Band.ORANGE],
        doubt=[r for r in rows if r["finding"].band is Band.RED],
        min_confidence=min_confidence,
    )


def _similar_note(conn: sqlite3.Connection, scan_id: int) -> dict[str, Any]:
    """What the page says before any comparison: searches done or to do."""
    return {
        "run": dupes_db.latest_run(conn, scan_id, micro=False),
        "micro": similar_trees.latest_run(conn, scan_id, micro=True),
    }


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
        **_similar_note(conn, scan_id),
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
        node = queries.get_node(conn, scan_id, entry_id)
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
        **_similar_note(conn, scan_id),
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
    report = load_groups(conn, run_id)
    return render(
        request,
        "dupes.html",
        run=run,
        scan=scan,
        title=analysis_title(config, scan),
        report=report,
        prefix=path_prefix(config, scan),
        groups=report.groups[:limit],
        limit=limit,
        copies=copies,
        removable=sum(len(g.removable) for g in report.groups),
        recoverable=sum(g.recoverable for g in report.groups),
        errors=dupes_db.list_errors(conn, run_id, limit=50),
        # A search stopped by a disk unplugged (D-074); never an internal message.
        gone=GONE_MESSAGE if run["failure"] == GONE_MESSAGE else None,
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
    result = None
    error = None
    description = None
    if form.submitted:
        try:
            spec = spec_from_form(form)
            compiled = compile_filter(spec)
            description = describe(spec)
            result = search(
                conn, scan_id, compiled, limit=form.limit, sort=Sort(form.sort), time_budget=30.0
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
        result=result,
        error=error,
        description=description,
        query=request.url.query,
    )
