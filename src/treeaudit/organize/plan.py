"""Tidying plan: where each element of a folder would go (D-041, step A).

Computed from the index only: nothing on the disk is read or changed. The
plan is later turned into a script the user reviews and runs (script.py).

From the most careful to the finest:
1. blocks: projects, git repositories, software and games move whole;
2. homogeneous folders (all their files of one category, e.g. an album)
   move whole, under their own name: the user's own sorting is kept;
   A folder made mostly of vector images, icons or tiny images (an icon
   set, a theme's images) is "Graphismes", never photos (D-072);
3. loose files of mixed folders move one by one, by type (and by year for
   photos and videos, optionally by month: the date the photo was taken, read
   from it beforehand by a job the user starts (D-071), else a date in the
   name, else the modification date, D-056).
Hidden entries, links, special files, names a command cannot carry
unambiguously, and the destination folder itself stay where they are.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import date

from treeaudit.core.sizes import shown_file_size
from treeaudit.db.photos import READER as PHOTO_DATE_READER
from treeaudit.duplicates.groups import SOFTWARE_DIRS
from treeaudit.organize.adjustments import DESTINATION, AdjustmentError, Adjustments
from treeaudit.organize.categories import (
    BY_YEAR,
    CODE,
    DOCUMENTS,
    GRAPHICS,
    INSTALL_DIRS,
    MUSIC,
    NEUTRAL_FILES,
    PHOTOS,
    PROJECT_MARKERS,
    PROJECT_SUFFIXES,
    PROJECTS,
    SOFTWARE,
    VIDEOS,
    WEAK_PROJECT_MARKERS,
    category_of,
)
from treeaudit.organize.dates import NAME, NAME_YEAR, TAKEN, TAKEN_YEAR, photo_date
from treeaudit.shellcmd import is_displayable

MAX_ENTRIES = 300_000
"""Beyond this, the plan would take too long and the script be too big: choose
a sub-folder instead."""

EXCLUDED = "laissé en place à ta demande"


class PlanTooLargeError(ValueError):
    """The chosen folder holds more than MAX_ENTRIES entries."""


@dataclass(frozen=True, slots=True)
class Move:
    """One element and where it would go. Sizes are for display; the script
    checks a file's size and date again before moving it."""

    entry_id: int
    source: str
    """Path relative to the chosen folder."""
    target: str
    """Path relative to the chosen folder, below DESTINATION."""
    kind: str  # "file" or "dir"
    category: str
    size: int
    files: int
    mtime_s: int
    reason: str
    renamed: bool = False
    """The target name got a "(2)": another element of the plan takes the first."""
    subfolder: str | None = None
    space: int = 0
    """What the explorer shows: a file's size, or the place a folder uses."""
    taken: date | None = None
    """The day a photo was taken, read from the file (D-071): the same-day
    sub-folders trust it before any date of the name or of the file."""


@dataclass(frozen=True, slots=True)
class Kept:
    """An element left where it is, and why."""

    path: str
    reason: str
    entry_id: int | None = None
    """Set when the user asked for it: the page can offer to move it again."""


@dataclass
class Plan:
    """Where each element of the chosen folder would go, and what stays."""

    start: str
    """The chosen folder, relative to the analysed root ("" for the root)."""
    adjustments: Adjustments = field(default_factory=Adjustments)
    moves: list[Move] = field(default_factory=list)
    kept: list[Kept] = field(default_factory=list)
    not_tidied: dict[str, list[int]] = field(default_factory=dict)
    """Category the user did not choose -> [elements, files, bytes] left where
    they are: counted, not listed (there can be thousands of photos)."""

    def categories(self) -> dict[str, tuple[int, int, int]]:
        """Category -> (elements moved, files, bytes), in display order."""
        totals: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
        for move in self.moves:
            total = totals[move.category]
            total[0] += 1
            total[1] += move.files
            total[2] += move.space
        return {name: (t[0], t[1], t[2]) for name, t in sorted(totals.items())}

    @property
    def destination(self) -> str:
        """The folder everything is gathered in, inside the chosen folder."""
        return self.adjustments.destination

    @property
    def excluded(self) -> list[Kept]:
        """Elements the user chose to leave in place."""
        return [kept for kept in self.kept if kept.entry_id is not None]

    @property
    def renamed(self) -> list[Move]:
        """Elements whose name gets a number to avoid a clash."""
        return [move for move in self.moves if move.renamed]


@dataclass
class _Node:
    """An entry of the chosen folder, with its children, loaded from the index;
    the fields after ``children`` summarise a folder's whole subtree."""

    entry_id: int
    parent_id: int | None
    name: bytes
    name_display: str
    rel_path: bytes
    rel_display: str
    kind: str
    extension: str | None
    size: int
    allocated: int
    mtime_ns: int
    taken: str | None = None
    """When the photo was taken, as stored by the job of D-071 (camera clock)."""
    children: list[_Node] = field(default_factory=list)
    # Filled bottom-up for folders:
    categories: Counter[str] = field(default_factory=Counter)
    years: Counter[int] = field(default_factory=Counter)
    files: int = 0
    total: int = 0
    small_images: int = 0
    """Tiny images in the formats of icons (ICON_FORMATS, below SMALL_IMAGE)."""
    space: int = 0
    """Place used on the disk by the folder and everything below, as the explorer
    shows it (a file shows its own size)."""
    unmovable: bool = False
    """Holds something that must stay put (hidden, link, special, bad name)."""
    has_block: bool = False
    """Holds a project or a program: never moved as a "homogeneous" folder."""
    has_link: bool = False
    """Holds a symlink, a special file or a name a script cannot carry: a
    relative link would point elsewhere once the folder moves."""


def _load(conn: sqlite3.Connection, scan_id: int, start_id: int) -> _Node:
    """The chosen folder's subtree as a tree of nodes, children sorted by path.
    PlanTooLargeError beyond MAX_ENTRIES (it is held in memory); KeyError if
    the folder is not in the analysis."""
    rows = conn.execute(
        LOAD_SQL, (start_id, scan_id, scan_id, PHOTO_DATE_READER, MAX_ENTRIES + 1)
    ).fetchall()
    if len(rows) > MAX_ENTRIES:
        raise PlanTooLargeError(len(rows))
    nodes = {
        row["entry_id"]: _Node(
            entry_id=row["entry_id"],
            parent_id=row["parent_id"],
            name=bytes(row["name"]),
            name_display=row["name_display"],
            rel_path=bytes(row["rel_path"]),
            rel_display=row["rel_path_display"],
            kind=row["kind"],
            extension=row["extension"],
            size=row["size"],
            allocated=row["allocated_size"],
            mtime_ns=row["mtime_ns"],
            taken=row["taken"],
        )
        for row in rows
    }
    if start_id not in nodes:
        raise KeyError(start_id)
    for node in nodes.values():
        if node.entry_id != start_id and node.parent_id in nodes:
            nodes[node.parent_id].children.append(node)
    for node in nodes.values():
        node.children.sort(key=lambda n: n.rel_path)
    return nodes[start_id]


# The join order and the index are forced: left to itself, SQLite walked down
# with the inode index and read every entry of the analysis for each folder
# (152 970 entries: more than ten minutes instead of a fraction of a second).
LOAD_SQL = (
    "WITH RECURSIVE sub(id) AS ("
    "  SELECT ? UNION ALL"
    "  SELECT e.entry_id FROM sub CROSS JOIN entry e INDEXED BY entry_by_parent"
    "  ON e.scan_id = ? AND e.parent_id = sub.id"
    ") "
    "SELECT e.entry_id, e.parent_id, e.name, e.name_display, e.rel_path, "
    "e.rel_path_display, e.kind, e.extension, e.size, e.allocated_size, e.mtime_ns, d.taken "
    "FROM sub CROSS JOIN entry e ON e.scan_id = ? AND e.entry_id = sub.id "
    "LEFT JOIN photo_date d ON d.scan_id = e.scan_id AND d.entry_id = e.entry_id "
    "AND d.reader = ? LIMIT ?"
)


def _hidden(node: _Node) -> bool:
    return node.name.startswith(b".")


def _summarize(node: _Node) -> None:
    """Bottom-up: categories, years and size of the files below each folder."""
    stack: list[tuple[_Node, bool]] = [(node, False)]
    while stack:
        current, done = stack.pop()
        if current.kind != "dir":
            continue
        if not done:
            current.space = current.allocated
            stack.append((current, True))
            stack.extend((child, False) for child in current.children)
            continue
        for child in current.children:
            if child.kind == "dir":
                current.categories.update(child.categories)
                current.years.update(child.years)
                current.small_images += child.small_images
                current.files += child.files
                current.total += child.total
                current.space += child.space
                current.unmovable |= child.unmovable or _hidden(child)
                current.has_block |= child.has_block or _is_block(child)
                current.has_link |= child.has_link or not is_displayable(child.rel_path)
            elif child.kind == "file":
                current.files += 1
                current.total += child.size
                current.space += child.allocated
                if child.name in NEUTRAL_FILES:
                    continue
                if not is_displayable(child.rel_path):
                    current.has_link = True
                if _hidden(child) or not is_displayable(child.rel_path):
                    current.unmovable = True
                    continue
                category = category_of(child.extension, child.size, child.name)
                current.categories[category] += 1
                if child.extension in ICON_FORMATS and child.size < SMALL_IMAGE:
                    current.small_images += 1
                if category in BY_YEAR:
                    day, _ = photo_date(child.name_display, child.mtime_ns, child.taken)
                    current.years[0 if day is None else day.year] += 1
            else:  # symlink or special file: never moved alone
                current.unmovable = True
                current.has_link = True


def _block_kind(node: _Node) -> str | None:
    """ "Projets", "Logiciels" or None."""
    names = {child.name for child in node.children}
    if names & (PROJECT_MARKERS - WEAK_PROJECT_MARKERS) or any(
        n.endswith(PROJECT_SUFFIXES) for n in names
    ):
        return PROJECTS
    if (node.name in SOFTWARE_DIRS or node.name.endswith(b".app")) and not _mostly_personal(node):
        return SOFTWARE
    # Its parent is the program: Steam/steamapps, a Wine prefix's drive_c, a
    # copied "C:" with Program Files... moving the inner folder alone breaks it.
    if any(
        child.kind == "dir" and child.name in INSTALL_DIRS and not _mostly_personal(child)
        for child in node.children
    ):
        return SOFTWARE
    extensions = {child.extension for child in node.children if child.kind == "file"}
    if "exe" in extensions and "dll" in extensions:  # an installed Windows program
        return SOFTWARE
    if names & WEAK_PROJECT_MARKERS and not node.has_block:
        return PROJECTS
    return None


CODE_SHARE = 3 / 4


def _code_folder(node: _Node) -> bool:
    """A folder of code without any project marker: code files at its own
    level, at least one sub-folder, and three quarters of its files code.

    Found on a real disk: a Python application whose requirements file had
    another name was about to be split into Rangé/Code/pages, config... Moved
    whole, its layout is kept; a personal folder with a few scripts among
    photos and documents stays below the share and is sorted as before.

    Never with a symlink, a special file or an unwritable name inside (found by
    the audit of 2026-11-25); hidden files are fine (an app's settings follow it).

    Decided only when the folder itself is reached, never when judging its
    parent: a project known by a weak marker (requirements.txt) holding such a
    folder must still move whole (found on the same disk).
    """
    own_code = any(
        child.kind == "file" and category_of(child.extension, child.size, child.name) == CODE
        for child in node.children
    )
    has_folder = any(child.kind == "dir" for child in node.children)
    counted = sum(node.categories.values())
    return (
        own_code
        and has_folder
        and not node.has_link  # audit of 2026-11-25: a moved link would point elsewhere
        and counted > 0
        and node.categories[CODE] >= CODE_SHARE * counted
    )


PERSONAL = frozenset({PHOTOS, VIDEOS, GRAPHICS, MUSIC, DOCUMENTS})


def _mostly_personal(node: _Node) -> bool:
    """More than half of the files below are photos, videos, music or documents.

    A folder named like a program's (venv, node_modules, vendor...) is then not
    taken for one on the strength of its name (rule 11 of CLAUDE.md).
    """
    counted = sum(node.categories.values())
    personal = sum(node.categories[category] for category in PERSONAL)
    return counted > 0 and personal * 2 > counted


SMALL_IMAGE = 16 * 1024
"""Below this, a PNG, GIF, BMP or WebP is an icon or a button: a screenshot
weighs far more. JPEG never counts: an old phone or web photo can be that
small (the tests' albums are, too)."""
ICON_FORMATS = frozenset({"png", "gif", "bmp", "webp"})


def _graphics_folder(node: _Node) -> bool:
    """A folder of images only, most of them vector images, icons or tiny
    images (D-072): an icon set, a theme's or a web page's images. It moves
    whole to "Graphismes", never into a year of "Photos"."""
    counted = sum(node.categories.values())
    images = node.categories[PHOTOS] + node.categories[GRAPHICS]
    drawn = node.categories[GRAPHICS] + node.small_images
    return counted > 0 and images == counted and drawn * 2 > counted


def _is_block(node: _Node) -> bool:
    return node.kind == "dir" and _block_kind(node) is not None


class _Planner:
    """Builds one plan: decides, from the top of the chosen folder down, what
    moves whole, what is opened, and what stays (see the module docstring)."""

    def __init__(self, start: _Node, adjustments: Adjustments) -> None:
        self.start = start
        self.adjust = adjustments
        self.plan = Plan(start=start.rel_display, adjustments=adjustments)
        self.taken: set[str] = set()

    def _relative(self, node: _Node) -> str:
        return node.rel_display[len(self.start.rel_display) :].lstrip("/")

    def _keep(self, node: _Node, reason: str) -> None:
        self.plan.kept.append(Kept(self._relative(node), reason))

    def _target(
        self,
        category: str,
        year: int | None,
        sub: str | None,
        name: str,
        is_dir: bool,
        month: int | None = None,
    ) -> tuple[str, bool]:
        """Target path below the destination, and whether it was renamed:
        a name already given in this plan gets " (2)", " (3)"... before a
        file's extension, at the end of a folder's name (found on a real
        disk: "KeePassXC-2.7.10-Win64" became "KeePassXC-2.7 (2).10-Win64").
        Clashes with files already on the disk are left to the script, which
        never overwrites (mv -n)."""
        folder = f"{self.adjust.destination}/{self.adjust.folder(category)}"
        folder += f"/{year}" if year else ""
        folder += f"/{year}-{month:02d}" if year and month else ""
        folder += f"/{sub}" if sub else ""
        target = f"{folder}/{name}"
        number = 1
        stem, dot, suffix = name.rpartition(".")
        if is_dir or not stem:  # a folder, or no extension (or a dot only at the start)
            stem, dot, suffix = name, "", ""
        while target in self.taken:
            number += 1
            target = f"{folder}/{stem} ({number}){dot}{suffix}"
        self.taken.add(target)
        return target, number > 1

    def _move(self, node: _Node, category: str, reason: str) -> None:
        """Add a move to the plan, in the user's category if they chose one.
        Photos and videos go into a year: a file's own (photo_date), a
        folder's most frequent one; none for a folder without any photo or
        video (the user put it there). With ``by_month``, a file also goes
        into its month; an album keeps its year only, under its own name."""
        chosen = self.adjust.categories.get(node.entry_id)
        if chosen is not None and chosen != category:
            category, reason = chosen, "catégorie choisie par toi"
        if not self.adjust.tidies(category):
            left = self.plan.not_tidied.setdefault(category, [0, 0, 0])
            left[0] += 1
            left[1] += node.files if node.kind == "dir" else 1
            left[2] += (
                node.space if node.kind == "dir" else shown_file_size(node.size, node.allocated)
            )
            return
        year: int | None = None
        month: int | None = None
        taken: date | None = None
        if category in BY_YEAR:
            if node.kind == "dir":
                # No photo nor video inside (a folder the user put here): no year.
                common = node.years.most_common(1)
                year = (common[0][0] or None) if common else None
            else:
                day, source = photo_date(node.name_display, node.mtime_ns, node.taken)
                if day is not None:
                    year = day.year
                    month = day.month if self.adjust.by_month else None
                if source == TAKEN:
                    taken = day
                    reason = f"{reason} · {TAKEN_YEAR}"
                elif source == NAME:
                    reason = f"{reason} · {NAME_YEAR}"
        sub = self.adjust.subfolders.get(node.entry_id)
        target, renamed = self._target(
            category, year, sub, node.name_display, node.kind == "dir", month
        )
        self.plan.moves.append(
            Move(
                entry_id=node.entry_id,
                source=self._relative(node),
                target=target,
                kind="dir" if node.kind == "dir" else "file",
                category=category,
                size=node.total if node.kind == "dir" else node.size,
                files=node.files if node.kind == "dir" else 1,
                mtime_s=node.mtime_ns // 1_000_000_000,
                reason=reason,
                renamed=renamed,
                subfolder=sub,
                space=node.space
                if node.kind == "dir"
                else shown_file_size(node.size, node.allocated),
                taken=taken,
            )
        )

    def run(self) -> Plan:
        """The plan for every child of the chosen folder; a folder already
        named like the destination stays where it is."""
        for child in self.start.children:
            if child.kind == "dir" and child.name_display == self.adjust.destination:
                self._keep(child, "dossier de destination")
                continue
            self._visit(child)
        return self.plan

    def _visit(self, node: _Node) -> None:
        """Decide for one element, the most careful case first: kept, moved
        whole (file, project or program, homogeneous folder), or opened and
        its children decided one by one."""
        if node.entry_id in self.adjust.excluded:
            self.plan.kept.append(Kept(self._relative(node), EXCLUDED, node.entry_id))
            return
        if not is_displayable(node.rel_path):
            self._keep(node, "nom impossible à écrire sans ambiguïté dans une commande")
            return
        if _hidden(node):
            self._keep(node, "élément caché (réglages, données d'application)")
            return
        if node.kind == "symlink":
            self._keep(node, "raccourci (lien symbolique)")
            return
        if node.kind == "other":
            self._keep(node, "fichier spécial")
            return
        if node.kind == "file":
            if node.name in NEUTRAL_FILES:
                return  # desktop clutter: left with its folder
            self._move(
                node, category_of(node.extension, node.size, node.name), "fichier rangé par type"
            )
            return
        block = _block_kind(node)
        if block is not None:
            reason = "projet, déplacé en entier" if block == PROJECTS else "logiciel ou jeu"
            self._move(node, block, reason)
            return
        if _code_folder(node):
            self._move(node, PROJECTS, "dossier de code, déplacé en entier")
            return
        if not node.files:
            self._keep(node, "dossier vide")
            return
        if not node.unmovable and not node.has_block and _graphics_folder(node):
            self._move(node, GRAPHICS, "icônes ou graphismes, dossier gardé tel quel")
            return
        if len(node.categories) == 1 and not node.unmovable and not node.has_block:
            (category,) = node.categories
            self._move(node, category, "dossier homogène, gardé tel quel")
            return
        if set(node.categories) == {PHOTOS, GRAPHICS} and not node.unmovable and not node.has_block:
            # Mostly photos with a drawing or two (a logo, a map): still an album.
            self._move(node, PHOTOS, "dossier homogène, gardé tel quel")
            return
        for child in node.children:
            self._visit(child)


def make_plan(
    conn: sqlite3.Connection,
    scan_id: int,
    start_id: int,
    adjustments: Adjustments | None = None,
) -> Plan:
    """The plan for the folder ``start_id`` of a finished analysis."""
    start = _load(conn, scan_id, start_id)
    if start.kind != "dir":
        raise KeyError(start_id)
    _summarize(start)
    return _Planner(start, _free_destination(start, adjustments or Adjustments())).run()


def _free_destination(start: _Node, adjustments: Adjustments) -> Adjustments:
    """A destination that is a real folder, or not there yet (security review V1).

    A link (or a file) with the destination's name would take the moves
    elsewhere, outside the chosen folder: the default name gives way to
    "Rangé (2)"..., a name the user chose is refused."""
    taken = {child.name_display: child.kind for child in start.children}

    def clashes(name: str) -> bool:
        return taken.get(name, "dir") != "dir"

    if not clashes(adjustments.destination):
        return adjustments
    if adjustments.destination != DESTINATION:
        raise AdjustmentError(
            f"« {adjustments.destination} » existe déjà et n'est pas un dossier : "
            "choisis un autre nom"
        )
    number = 2
    while clashes(f"{DESTINATION} ({number})"):
        number += 1
    return replace(adjustments, destination=f"{DESTINATION} ({number})")
