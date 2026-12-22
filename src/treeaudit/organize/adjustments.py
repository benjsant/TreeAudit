"""The user's adjustments to a Ranger plan (D-041, D-050): elements left in
place, other categories, sub-folders, other folder names, the categories to
tidy. Checked when built, whatever builds them; the web reads them from the
address of its page (web/organize_query.py).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from treeaudit.organize.categories import CATEGORIES
from treeaudit.shellcmd import is_displayable

DESTINATION = "Rangé"
MAX_FOLDER_NAME = 60
MAX_ADJUSTMENTS = 100_000


def clean_folder_name(text: str) -> str | None:
    """A folder name chosen by the user, or None if it is not acceptable.

    One plain name: no "/" (no sub-path, no escape upwards), not "." nor "..",
    not hidden nor starting with "-", no control character, short.
    """
    name = text.strip()
    if (
        not name
        or len(name) > MAX_FOLDER_NAME
        or name in (".", "..")
        or name.startswith((".", "-"))
        or "/" in name
        or "\\" in name
        or not is_displayable(name.encode())
    ):
        return None
    return name


class AdjustmentError(ValueError):
    """An adjustment of the plan that cannot be accepted."""


@dataclass(frozen=True, slots=True)
class Adjustments:
    """The user's changes to the plan: elements left in place, other categories,
    a sub-folder inside the category, other folder names. Each one is checked
    when built. Proposed sub-folders only
    ever reach the plan this way, once the user accepted them (D-050)."""

    excluded: frozenset[int] = frozenset()
    categories: Mapping[int, str] = field(default_factory=dict)
    subfolders: Mapping[int, str] = field(default_factory=dict)
    names: Mapping[str, str] = field(default_factory=dict)
    destination: str = DESTINATION
    only: frozenset[str] | None = None
    """The categories to tidy; None for all. Elements of the others stay."""
    by_month: bool = False
    """Photos and videos go into a month inside their year (D-071)."""

    def __post_init__(self) -> None:
        """Refuse what no form could send: an unknown category, a folder name
        that could escape or hide (AdjustmentError, in words for the user)."""
        if (
            len(self.excluded) + len(self.categories) + len(self.subfolders) + len(self.names)
            > MAX_ADJUSTMENTS
        ):
            raise AdjustmentError("trop d'ajustements")
        for category in (*self.categories.values(), *(self.only or ())):
            if category not in CATEGORIES:
                raise AdjustmentError(f"catégorie inconnue : {category}")
        for category, name in self.names.items():
            if category not in CATEGORIES or clean_folder_name(name) != name:
                raise AdjustmentError(f"nom de dossier refusé : {name}")
        for name in self.subfolders.values():
            if clean_folder_name(name) != name:
                raise AdjustmentError(f"nom de sous-dossier refusé : {name}")
        if clean_folder_name(self.destination) != self.destination:
            raise AdjustmentError(f"nom de dossier refusé : {self.destination}")

    def folder(self, category: str) -> str:
        """The folder name of a category: the user's if they renamed it."""
        return self.names.get(category, category)

    @property
    def any(self) -> bool:
        """The user changed something in the proposed plan."""
        return bool(
            self.excluded
            or self.categories
            or self.subfolders
            or self.names
            or self.destination != DESTINATION
            or self.only is not None
            or self.by_month
        )

    def tidies(self, category: str) -> bool:
        """This category is one the user chose to tidy."""
        return self.only is None or category in self.only
