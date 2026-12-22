"""The cleanup commands TreeAudit proposes for a selection (D-025, D-045).

The interface only sends numbers (findings, groups, basket entries), never
paths: every path is read back from the index here, then goes through
``shellcmd.cleanup_command`` and its double check. TreeAudit never runs a
command; it shows it, the user reads it and runs it.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from treeaudit.app.analyses import final_scan, get_scan, root_display
from treeaudit.app.errors import ConflictError, InvalidRequestError, NotFoundError
from treeaudit.app.explorer import Basket, resolve_basket
from treeaudit.core.config import AppConfig
from treeaudit.db import dupes as dupes_db
from treeaudit.db import scans as scans_db
from treeaudit.duplicates.groups import guarded_places, load_groups
from treeaudit.duplicates.report import SelectionError, override_keep
from treeaudit.parasites.cached import parasite_findings
from treeaudit.shellcmd import Action, CleanupCommand, cleanup_command
from treeaudit.similar import images as similar_images

INCOMPLETE_WARNING = "L'analyse est incomplète : vérifie les éléments avant de lancer."
SIMILAR_WARNING = (
    "Ressemblantes ne veut pas dire identiques : les photos d'une rafale sont des prises "
    "différentes. Regarde les aperçus avant de lancer la commande."
)


@dataclass(frozen=True, slots=True)
class Proposal:
    """A command to show, and what the user must know before running it."""

    command: str | None
    """None when nothing is left to write (every target refused or unwritable)."""
    count: int
    """Elements the selection names (some may be left out, see ``skipped``)."""
    skipped: list[str]
    """Elements whose path cannot be written safely in a command."""
    warnings: list[str]
    freed: int | None = None
    """Bytes the command gives back, what it leaves out not counted."""
    outside_green: list[int] = field(default_factory=list)
    """Findings chosen outside the « sans risque » band (parasites only)."""


def left_out(result: CleanupCommand[Any]) -> set[int]:
    """Targets the command does not name (unwritable path, refused by the
    double check), by identity: what they hold is not freed (audit of
    2026-11-25: the freed figure counted them)."""
    return {id(t) for t in result.skipped} | {id(t) for t, _ in result.refused}


def refused_warnings(result: CleanupCommand[Any]) -> list[str]:
    """One line per target the double check refused, with why (shellcmd)."""
    return [
        f"Refusé par la double vérification : {target.rel_path_display or '(dossier analysé)'}"
        f" — {reason}"
        for target, reason in result.refused
    ]


def parasite_command(
    conn: sqlite3.Connection,
    config: AppConfig,
    scan_id: int,
    numbers: Sequence[int],
    action: Action,
    *,
    min_confidence: int,
) -> Proposal:
    """The command for the findings chosen by their number, at the confidence
    threshold of the page that showed them (the numbers depend on it)."""
    scan = get_scan(conn, scan_id)
    findings = parasite_findings(conn, scan_id, min_confidence=min_confidence)
    by_number = {f.number: f for f in findings}
    unknown = sorted(set(numbers) - set(by_number))
    if unknown:
        raise InvalidRequestError(f"détections inconnues : {unknown[:10]}")
    selected = [by_number[n] for n in sorted(set(numbers))]
    result = cleanup_command(
        action,
        selected,
        root_display(config, scan),
        scanned=scan["subpath"],
        protected=config.protected_paths(),
        archive_name=f"scan{scan_id}-parasites.tar.gz",
    )
    return Proposal(
        command=result.text,
        count=len(selected),
        skipped=[f.rel_path_display for f in result.skipped],
        warnings=refused_warnings(result),
        outside_green=[f.number for f in selected if f.band.value != "green"],
    )


def dupes_command(
    conn: sqlite3.Connection,
    config: AppConfig,
    run_id: int,
    groups: Sequence[int],
    keep: Mapping[int, int],
    action: Action,
) -> Proposal:
    """The command removing every copy not kept in the chosen groups.
    ``keep``: group number -> 1-based copy to keep instead of the suggestion.
    Protected copies are always kept."""
    run = dupes_db.get_run(conn, run_id)
    scan = scans_db.get_scan(conn, run["scan_id"]) if run is not None else None
    if run is None or scan is None:
        raise NotFoundError("analyse inconnue")
    report = load_groups(conn, run_id)
    by_number = {g.number: g for g in report.groups}
    unknown = sorted(set(groups) - set(by_number))
    if unknown:
        raise InvalidRequestError(f"groupes inconnus : {unknown[:10]}")
    selected = []
    try:
        for number in sorted(set(groups)):
            group = by_number[number]
            if number in keep:
                group = override_keep(group, keep[number])
            selected.append(group)
    except SelectionError as exc:
        raise InvalidRequestError(str(exc)) from exc
    targets = [copy for group in selected for copy in group.removable]
    size_of = {id(copy): group.size for group in selected for copy in group.removable}
    result = cleanup_command(
        action,
        targets,
        root_display(config, scan),
        scanned=scan["subpath"],
        protected=config.protected_paths(),
    )
    out = left_out(result)
    return Proposal(
        command=result.text,
        count=len(targets),
        freed=sum(g.recoverable for g in selected)
        - sum(size_of[id(copy)] for copy in targets if id(copy) in out),
        skipped=[c.rel_path_display for c in result.skipped],
        warnings=refused_warnings(result),
    )


def images_command(
    conn: sqlite3.Connection,
    config: AppConfig,
    scan_id: int,
    groups: Sequence[int],
    keep: Mapping[int, int],
    action: Action,
    *,
    version: str,
) -> Proposal:
    """The command removing the images proposed in the chosen groups of
    similar images: only images directly like the kept one, never a protected
    one (D-069). ``version`` is the one of the groups the user saw."""
    scan = final_scan(conn, scan_id)
    try:
        report = similar_images.similar_images(conn, scan_id)
    except similar_images.SignaturesChangedError as exc:
        raise ConflictError(str(exc)) from exc
    if version != report.version:
        raise ConflictError("de nouvelles images ont été traitées depuis : recharge la page")
    unknown = sorted(n for n in set(groups) if not 1 <= n <= len(report.groups))
    if unknown:
        raise InvalidRequestError(f"groupes inconnus : {unknown[:10]}")
    guarded = guarded_places(conn, scan_id)
    selected = []
    try:
        for number in sorted(set(groups)):
            group = report.groups[number - 1]
            if number in keep:
                group = similar_images.override_keep(group, keep[number], guarded)
            selected.append(group)
    except similar_images.SelectionError as exc:
        raise InvalidRequestError(str(exc)) from exc
    targets = [member.image for group in selected for member in group.removable]
    if not targets:
        raise InvalidRequestError("Rien à proposer dans ces groupes.")
    result = cleanup_command(
        action,
        targets,
        root_display(config, scan),
        scanned=scan["subpath"],
        protected=config.protected_paths(),
    )
    warnings = [SIMILAR_WARNING]
    if scan["status"] != "complete":
        warnings.append(INCOMPLETE_WARNING)
    out = left_out(result)
    return Proposal(
        command=result.text,
        count=len(targets),
        freed=sum(image.size for image in targets if id(image) not in out),
        skipped=[image.rel_path_display for image in result.skipped],
        warnings=warnings + refused_warnings(result),
    )


def scan_basket(
    conn: sqlite3.Connection, scan_id: int, entries: Sequence[int]
) -> tuple[sqlite3.Row, Basket]:
    """The analysis and what its basket holds, read back from the index (D-036)."""
    scan = get_scan(conn, scan_id)
    return scan, resolve_basket(conn, scan_id, entries)


def basket_command(
    conn: sqlite3.Connection,
    config: AppConfig,
    scan_id: int,
    entries: Sequence[int],
    action: Action,
) -> Proposal:
    """The command for the basket. Paths come from the index, never from the interface."""
    scan, basket = scan_basket(conn, scan_id, entries)
    warnings: list[str] = []
    if basket.root_refused:
        warnings.append("Le dossier analysé entier n'est jamais proposé : il a été retiré.")
    if basket.unknown:
        warnings.append(
            f"{len(basket.unknown)} élément(s) n'existent pas dans cette analyse : ignorés."
        )
    if not basket.items:
        raise InvalidRequestError("Le panier est vide.")
    for item in basket.items:
        if item.protection:
            warnings.append(f"Protégé ({item.protection}) : {item.rel_path_display}")
    if scan["status"] != "complete":
        warnings.append(INCOMPLETE_WARNING)
    warnings.append(
        "Commande préparée d'après l'analyse : si le disque a changé depuis, relance une analyse."
    )
    result = cleanup_command(
        action,
        basket.items,
        root_display(config, scan),
        scanned=scan["subpath"],
        protected=config.protected_paths(),
        archive_name=f"scan{scan_id}-panier.tar.gz",
    )
    warnings += refused_warnings(result)
    out = left_out(result)
    return Proposal(
        command=result.text,
        count=len(basket.items),
        freed=basket.total - sum(i.allocated or 0 for i in basket.items if id(i) in out),
        skipped=[item.rel_path_display for item in result.skipped],
        warnings=warnings,
    )
