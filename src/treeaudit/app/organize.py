"""What the « Ranger » screen shows (D-041): the plan for a folder and a
preview of the result. Nothing is changed; the scripts are written apart.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from treeaudit.app import formats
from treeaudit.app.analyses import root_display
from treeaudit.app.explorer import copy_counts
from treeaudit.core.config import AppConfig
from treeaudit.db import dupes as dupes_db
from treeaudit.db import photos as photos_db
from treeaudit.db.nodes import Node
from treeaudit.organize import plan as organize_plan
from treeaudit.organize import subfolders
from treeaudit.organize.adjustments import AdjustmentError, Adjustments
from treeaudit.organize.subfolders import NO_SUBFOLDERS
from treeaudit.photos import exif
from treeaudit.shellcmd import host_path, safe_root

SHOWN_PER_CATEGORY = 30
"""Elements shown per category; all of them are in the script."""


@dataclass(frozen=True, slots=True)
class OrganizeView:
    """The plan for one folder, by category, and what helps reading it."""

    plan: organize_plan.Plan | None
    error: str | None
    """Why there is no plan: an adjustment refused, a folder too big."""
    folder: str
    """The folder as the user knows it (host path)."""
    by_category: dict[str, list[organize_plan.Move]]
    scripts_possible: bool
    """Its path can be written safely in a script."""
    shown_per_category: int | None
    """None: every element is shown."""
    copies: dict[int, int]
    """Entry -> identical files, for the files shown, once duplicates were searched."""
    suggestions: subfolders.Suggestions | None
    photo_dates: photos_db.Counts | None
    unfolded: set[str]
    """The categories shown unfolded."""


def grouped_by_subfolder(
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
    run = dupes_db.latest_run(conn, scan_id, micro=False)
    files = [move.entry_id for move in moves if move.kind == "file"]
    if run is None or not files:
        return {}
    return copy_counts(conn, scan_id, run["id"], files)


def organize_view(
    conn: sqlite3.Connection,
    config: AppConfig,
    scan: sqlite3.Row,
    folder: Node,
    adjustments: Adjustments | AdjustmentError,
    *,
    show_all: bool = False,
    propose: str | None = None,
    unfolded: Sequence[str] = (),
) -> OrganizeView:
    """The plan for ``folder`` of a finished analysis.

    ``adjustments``: the user's (elements left in place, other categories or
    folder names), or why they were refused: the screen then says so, with
    no plan. ``propose``: the category to propose sub-folders for (D-050).
    ``unfolded``: the categories the user had unfolded, kept so."""
    scan_id = scan["id"]
    plan, error = None, None
    photo_dates: photos_db.Counts | None = None
    try:
        if isinstance(adjustments, AdjustmentError):
            raise adjustments
        plan = organize_plan.make_plan(conn, scan_id, folder.entry_id, adjustments)
        photo_dates = photos_db.counts(conn, scan_id, folder.entry_id, extensions=exif.EXTENSIONS)
    except AdjustmentError as exc:
        error = f"Ajustement refusé : {exc}"
    except organize_plan.PlanTooLargeError:
        error = (
            f"Ce dossier contient plus de {formats.number(organize_plan.MAX_ENTRIES)} éléments : "
            "choisis un sous-dossier dans l'explorateur."
        )
    shown_folder = host_path(root_display(config, scan), folder.rel_path)
    by_category: dict[str, list[organize_plan.Move]] = {}
    if plan is not None:
        for move in plan.moves:
            by_category.setdefault(move.category, []).append(move)
    # Sub-folders by fixed rules (D-050): instant, for everyone, shown the same way.
    found = None
    if propose in by_category and propose not in NO_SUBFOLDERS:
        found = subfolders.propose(propose, by_category[propose])
    opened = {name for name in unfolded if name in by_category}
    if found is not None:
        opened.add(found.category)
    if not opened and by_category:
        opened.add(next(iter(by_category)))
    per_category = None if show_all else SHOWN_PER_CATEGORY
    for name, moves in by_category.items():
        by_category[name] = grouped_by_subfolder(moves, found)
    shown = [
        move
        for name, moves in by_category.items()
        for move in (
            moves
            if per_category is None or (found and name == found.category)
            else moves[:per_category]
        )
    ]
    return OrganizeView(
        plan=plan,
        error=error,
        folder=shown_folder,
        by_category=by_category,
        scripts_possible=safe_root(shown_folder),
        shown_per_category=per_category,
        copies=_copies_of(conn, scan_id, shown),
        suggestions=found,
        photo_dates=photo_dates,
        unfolded=opened,
    )
