"""Ranger's adjustments as a page sends them: in the address of the page, so
that "back" and a reload show the same plan (D-041). Read here, then checked
again when the adjustments are built (organize.adjustments)."""

from __future__ import annotations

from collections.abc import Iterable

from treeaudit.organize.adjustments import (
    DESTINATION,
    MAX_ADJUSTMENTS,
    AdjustmentError,
    Adjustments,
    clean_folder_name,
)
from treeaudit.organize.categories import CATEGORIES


def adjustments_from_query(params: Iterable[tuple[str, str]]) -> Adjustments:
    """Read the adjustments from a page's query string, refusing anything odd.

    ``exclure=<id>``, ``categorie_<id>=<category>``, ``sous_<id>=<name>``,
    ``nom_<category>=<name>``, ``destination=<name>``, and the categories to
    tidy: ``ranger=<category>`` for each, with ``choix=1`` so that none ticked
    means none (a form sends no unticked box); ``par_mois=1`` for photos and
    videos by month. Empty values mean "unchanged"; other keys are ignored.
    """
    excluded: set[int] = set()
    categories: dict[int, str] = {}
    subfolders: dict[int, str] = {}
    names: dict[str, str] = {}
    destination = DESTINATION
    to_tidy: set[str] = set()
    choosing = False
    by_month = False
    for count, (key, value) in enumerate(params, start=1):
        if count > MAX_ADJUSTMENTS:
            raise AdjustmentError("trop d'ajustements")
        if key == "exclure":
            if not value.isdigit():
                raise AdjustmentError("élément inconnu")
            excluded.add(int(value))
        elif key.startswith("categorie_") and value:
            entry = key.removeprefix("categorie_")
            if not entry.isdigit() or value not in CATEGORIES:
                raise AdjustmentError(f"catégorie inconnue : {value}")
            categories[int(entry)] = value
        elif key.startswith("nom_") and value.strip():
            category = key.removeprefix("nom_")
            name = clean_folder_name(value)
            if category not in CATEGORIES or name is None:
                raise AdjustmentError(f"nom de dossier refusé : {value}")
            if name != category:
                names[category] = name
        elif key.startswith("sous_") and value.strip():
            entry = key.removeprefix("sous_")
            sub = clean_folder_name(value)
            if not entry.isdigit() or sub is None:
                raise AdjustmentError(f"nom de sous-dossier refusé : {value}")
            subfolders[int(entry)] = sub
        elif key == "ranger":
            if value not in CATEGORIES:
                raise AdjustmentError(f"catégorie inconnue : {value}")
            to_tidy.add(value)
            choosing = True
        elif key == "choix" and value == "1":
            choosing = True
        elif key == "par_mois" and value == "1":
            by_month = True
        elif key == "destination" and value.strip():
            chosen = clean_folder_name(value)
            if chosen is None:
                raise AdjustmentError(f"nom de dossier refusé : {value}")
            destination = chosen
    only = frozenset(to_tidy) if choosing and to_tidy != set(CATEGORIES) else None
    return Adjustments(
        frozenset(excluded), categories, subfolders, names, destination, only, by_month
    )


def adjustments_or_refusal(params: Iterable[tuple[str, str]]) -> Adjustments | AdjustmentError:
    """The adjustments read from the address, or why they are refused: the
    page then says so instead of showing a plan."""
    try:
        return adjustments_from_query(params)
    except AdjustmentError as exc:
        return exc
