"""Sub-folders proposed by fixed rules for one category of a tidying plan (D-050).

Deterministic and explainable, for everyone (no AI, no graphics card):
1. themes: a name holding a known word ("facture", "impôts", "payslip"…) goes
   to that theme's sub-folder; a subject ("garage": the car) wins over a kind
   of paper ("facture");
2. shared words: among what is left, the names sharing a rare word ("maths",
   "Dupont", "Daft Punk") are grouped under that word, the most shared first.
3. days: photos and videos, often named by a camera, go to the day they were
   taken ("2019-07-14"), when at least MIN_DAY share it (D-057; the date read
   from the photo first, D-071). Those whose name holds no word at all
   (IMG_1234, DSC_0042) cannot share one: their days compete with the shared
   words, the fullest first; the others' days come after the words.
A sub-folder holds at least two elements and never all of them (it would sort
nothing); its name goes through the same checks as a name typed by the user.
Photos and videos are already sorted by year by the plan itself. Nothing
changes until the user accepts the proposals (organize/plan.py).
"""

from __future__ import annotations

import functools
import heapq
import itertools
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from treeaudit.organize.adjustments import clean_folder_name
from treeaudit.organize.categories import CATEGORIES, MUSIC, PHOTOS, PROJECTS, SOFTWARE, VIDEOS
from treeaudit.organize.dates import name_date
from treeaudit.organize.plan import Move

MAX_SUBFOLDERS = 30
NO_SUBFOLDERS = frozenset({PROJECTS, SOFTWARE})
"""Moved whole, as they are: never split into sub-folders."""
MIN_MEMBERS = 2
MAX_NAME_WORDS = 2
DEVICE_DIGITS = 6
DEVICE_SHARE = 0.8
MIN_DAY = 5
"""Photos of one day below this are not worth a sub-folder (D-057)."""
COPY_GAP_S = 1
"""Files of one day mostly this close together were written by a copy."""

# Names that say nothing of the content: where the files came from, or one of
# the plan's own categories (D-049, seen on a real folder).
GENERIC_NAMES = frozenset(
    name.casefold()
    for name in (
        *CATEGORIES,
        "Téléchargements",
        "Telechargements",
        "Downloads",
        "Bureau",
        "Desktop",
        "Divers",
        "Fichiers",
        "Dossiers",
        "Nouveau dossier",
        "Temp",
        "Général",
        "General",
        "Misc",
        "Supports",
        "aucun",
    )
)
# A name made of these words only, or starting with one ("Autres documents
# divers"), sorts nothing (D-049).
_VAGUE_WORDS = frozenset({"autre", "autres", "divers", "diverses", "misc", "varié", "variés"})


def is_generic_name(name: str) -> bool:
    """A name that says nothing of the content (D-049): never proposed."""
    words = name.replace("_", " ").replace("-", " ").casefold().split()
    if not words:
        return True
    filler = _VAGUE_WORDS | {"document", "documents", "fichier", "fichiers"}
    return (
        name.casefold() in GENERIC_NAMES
        or " ".join(words) in GENERIC_NAMES
        or words[0] in _VAGUE_WORDS
        or all(word in filler for word in words)
    )


@dataclass(frozen=True, slots=True)
class Suggestions:
    """Sub-folders proposed for one category of a plan (D-050). Shown only:
    nothing reaches the plan until the user accepts it (Adjustments)."""

    category: str
    subfolders: tuple[str, ...]
    """Proposed names, at most MAX_SUBFOLDERS."""
    by_entry: dict[int, str]
    """Entry id -> suggested sub-folder (elements without one are absent)."""
    reasons: Mapping[int, str] = field(default_factory=dict)
    """Entry id -> why the sub-folder is proposed."""
    more: bool = False
    """More groups exist beyond MAX_SUBFOLDERS: offered once these are accepted."""


@dataclass(frozen=True, slots=True)
class _Theme:
    folder: str
    words: frozenset[str]
    """Normalized words, or two words separated by a space for a phrase. A word
    of 5 letters or more also matches the longer words it starts."""
    subject: bool
    """What the paper is about (it wins) rather than what kind of paper it is."""


def _theme(folder: str, words: str, *, subject: bool = True) -> _Theme:
    return _Theme(folder, frozenset(w.replace("_", " ") for w in words.split()), subject)


_PAPER_THEMES = (
    _theme("Factures", "factur invoice bill echeancier", subject=False),
    _theme("Impôts", "impot imposition fiscal taxe tax revenu"),
    _theme("Salaires", "salaire paie paye payslip payroll"),
    _theme("Banque", "banque bancaire bank releve rib iban pret emprunt amortissement"),
    _theme(
        "Santé",
        "sante medical medecin ordonnance mutuelle dentiste securite_sociale secu cpam ameli "
        "vitale hopital irm radiologie laboratoire sang vaccin pharmacie health",
    ),
    _theme(
        "Emploi",
        "cv curriculum resume motivation candidature embauche recrutement pole_emploi "
        "france_travail contrat_travail cdi cdd",
    ),
    _theme(
        "Logement",
        "bail loyer quittance etat_lieux habitation appartement proprietaire locataire rent lease",
    ),
    _theme(
        "Voiture",
        "voiture auto carte_grise permis garage vidange controle_technique vehicule "
        "immatriculation pneu",
    ),
    _theme("Notices", "notice manuel manual garantie warranty", subject=False),
)
_PICTURE_THEMES = (
    _theme("Captures d'écran", "screenshot capture screen_recording", subject=False),
    _theme("WhatsApp", "whatsapp wa", subject=False),
)


def _themes_for(category: str) -> tuple[_Theme, ...]:
    if category in (PHOTOS, VIDEOS):
        return _PICTURE_THEMES
    if category == MUSIC:
        return ()
    return _PAPER_THEMES


# Words that tell nothing of what a file is about: never a reason to group.
_STOP_WORDS = frozenset(
    word
    for line in (
        "a au aux avec ce d de des du en et l la le les ma mes mon ne par pour",
        "sa ses son sur un une",
        "a an and at by for in is it my of on or the to with",
        "copie copy final finale new nouveau nouvelle old ancien version draft brouillon",
        "doc document fichier file dossier folder untitled sans nom titre export test scan",
        "img image dsc pxl photo pic picture video mov vid track piste",
        "janvier fevrier mars avril mai juin juillet aout septembre octobre novembre decembre",
        "jan fev feb mar apr avr jun jul aug sep sept oct nov dec",
        "january february march april may june july august september october november december",
        "ans",
    )
    for word in line.split()
)
_WORD_BREAKS = re.compile(r"[\W_]+")
_SEPARATORS = re.compile(r"[^0-9a-z]+")
_DIGITS = re.compile(r"[0-9]+")
_DIGITS_ONLY = re.compile(r"[^0-9]+")
# Inside a word, before a capital that follows a small letter ("Facture|EDF")
# or that starts a word after capitals ("PDF|Report").
_CAMEL = re.compile(r"(?<=[a-zà-ÿ])(?=[A-ZÀ-Þ])|(?<=[A-ZÀ-Þ])(?=[A-ZÀ-Þ][a-zà-ÿ])")


def _stem(name: str) -> str:
    stem, dot, extension = name.rpartition(".")
    return stem if dot and stem and 0 < len(extension) <= 5 else name


def _plain(text: str) -> str:
    folded = text.casefold().replace("œ", "oe").replace("æ", "ae")
    decomposed = unicodedata.normalize("NFKD", folded)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def words_of(name: str, split: Callable[[list[str]], bool] | None = None) -> list[tuple[str, str]]:
    """(normalized word, word as written) of a file name, in order.

    Case, accents and digits are dropped ("TD1" -> "td", "Réseaux" ->
    "reseaux"); words that say nothing of the content are left out. A glued
    word ("FactureEDF") is cut at its capitals only if ``split`` agrees, given
    the normalized pieces: "WhatsApp" must stay whole (D-055).
    """
    out: list[tuple[str, str]] = []
    for part in _WORD_BREAKS.split(_stem(name)):
        written = _DIGITS.sub("", part)
        pieces = _CAMEL.split(written)
        if len(pieces) < 2 or split is None or not split([_plain(p) for p in pieces]):
            pieces = [written]
        for piece_written in pieces:
            for piece in _SEPARATORS.split(_plain(piece_written)):
                if len(piece) >= 2 and piece not in _STOP_WORDS:
                    out.append((piece, piece_written))
    return out


def _key(word: str) -> str:
    """Plural and singular together: "reseaux" and "reseau", "maths" and "math"."""
    return word[:-1] if len(word) > 4 and word[-1] in "sx" else word


@dataclass(frozen=True, slots=True)
class _ThemeIndex:
    """Keywords -> positions of their themes, built once: a name is matched in
    a few dictionary lookups per word, not by trying every keyword."""

    themes: tuple[_Theme, ...]
    exact: dict[str, tuple[int, ...]]
    prefixes: dict[str, tuple[int, ...]]
    lengths: tuple[int, ...]
    phrases: dict[str, tuple[int, ...]]


@functools.cache
def _index(themes: tuple[_Theme, ...]) -> _ThemeIndex:
    """Keyword -> themes, built once per set of themes: exact words, phrases,
    and words of 5 letters or more also matched as the start of a longer
    word ("factur" in "facturation")."""
    exact: dict[str, list[int]] = defaultdict(list)
    prefixes: dict[str, list[int]] = defaultdict(list)
    phrases: dict[str, list[int]] = defaultdict(list)
    for position, theme in enumerate(themes):
        for keyword in theme.words:
            if " " in keyword:
                phrases[keyword].append(position)
            else:
                exact[keyword].append(position)
                if len(keyword) >= 5:
                    prefixes[keyword].append(position)
    return _ThemeIndex(
        themes,
        {k: tuple(v) for k, v in exact.items()},
        {k: tuple(v) for k, v in prefixes.items()},
        tuple(sorted({len(k) for k in prefixes})),
        {k: tuple(v) for k, v in phrases.items()},
    )


def _in_a_theme(index: _ThemeIndex, word: str) -> bool:
    return word in index.exact or any(
        word[:length] in index.prefixes for length in index.lengths if len(word) > length
    )


def _splitter(themes: tuple[_Theme, ...], names: Iterable[str]) -> Callable[[list[str]], bool]:
    """When to cut a glued word (D-055): a piece is a theme's word ("Facture"
    in "FactureEDF"), or every piece is also a word of its own in the other
    names of the category ("CompteRendu" next to "compte rendu"). Otherwise
    it stays whole: "WhatsApp", "YouTube"."""
    index = _index(themes)
    alone = {word for name in names for word, _ in words_of(name)}

    def split(pieces: list[str]) -> bool:
        kept = [p for p in pieces if len(p) >= 2]
        return any(_in_a_theme(index, p) for p in kept) or (
            bool(kept) and all(p in alone for p in kept)
        )

    return split


def _best_theme(
    themes: tuple[_Theme, ...], pairs: Sequence[tuple[str, str]]
) -> tuple[_Theme, str] | None:
    """The theme with the most matching words, a subject counting double.

    A keyword of 5 letters or more also matches the longer words it starts;
    a phrase matches two words in a row. Returns the theme and its first
    matching word, as written in the name.
    """
    index = _index(themes)
    hits: dict[int, list[str]] = defaultdict(list)
    words = [w for w, _ in pairs]
    for position, word in enumerate(words):
        by_phrase: tuple[int, ...] = ()
        if position + 1 < len(words):
            by_phrase = index.phrases.get(f"{word} {words[position + 1]}", ())
            for theme in by_phrase:
                hits[theme].append(f"{pairs[position][1]} {pairs[position + 1][1]}")
        found = set(index.exact.get(word, ()))
        for length in index.lengths:
            if len(word) > length:
                found.update(index.prefixes.get(word[:length], ()))
        for theme in found.difference(by_phrase):
            hits[theme].append(pairs[position][1])
    if not hits:
        return None
    best = max(
        hits,
        key=lambda t: ((2 if index.themes[t].subject else 1) * len(hits[t]), -t),
    )
    return index.themes[best], hits[best][0]


def _display(forms: Counter[str]) -> str:
    """The word as most often written: accented, then capitalized, spellings win."""
    form = max(
        forms.items(),
        key=lambda item: (
            not item[0].isascii(),
            item[1],
            item[0][:1].isupper() and not item[0].isupper(),
        ),
    )[0]
    return form[:1].upper() + form[1:] if form.islower() else form


def _device_series(group: set[int], key: str, names: Mapping[int, str]) -> bool:
    """Photos named by a camera or an app: one word and a date or a long
    number, nothing else ("XY_20210305_101112", "MonAppli_20210305101112").
    It says where they come from, not what they show; a series named by a
    person keeps a short number ("Vacances 001"). Seen on a real folder
    (D-050). The name is judged before glued words are cut (D-055): cut,
    "MonAppli" would count as two words and escape."""
    device = 0
    for entry in group:
        whole = {_key(w) for w, _ in words_of(names[entry])}
        if (
            len(whole) == 1
            and key in next(iter(whole))
            and len(_DIGITS_ONLY.sub("", _stem(names[entry]))) >= DEVICE_DIGITS
        ):
            device += 1
    return device >= DEVICE_SHARE * len(group)


def _mtime_day(seconds: int) -> date | None:
    try:
        return datetime.fromtimestamp(seconds, UTC).date()
    except (OverflowError, OSError, ValueError):
        return None


def _looks_copied(times: list[int]) -> bool:
    """Files written one after another by a copy, not taken by a camera.

    A copy that does not keep dates writes many files per second; photos of
    one outing are seconds or minutes apart, even in bursts (D-057)."""
    ordered = sorted(times)
    gaps = sorted(b - a for a, b in itertools.pairwise(ordered))
    return bool(gaps) and gaps[len(gaps) // 2] <= COPY_GAP_S


def _days(moves: Sequence[Move]) -> dict[date, tuple[list[int], str]]:
    """Day -> (files taken that day, where the date comes from), fullest first.

    The date the photo was taken, read from it (D-071), first; else the date
    written in the name; else the modification date, unless the files of that
    day look like a copy. A day takes the most reliable source of its files.
    Folders (albums) keep their own sorting and are left out."""
    by_taken: dict[date, list[int]] = defaultdict(list)
    by_name: dict[date, list[int]] = defaultdict(list)
    by_mtime: dict[date, list[Move]] = defaultdict(list)
    for move in moves:
        if move.kind != "file":
            continue
        if move.taken is not None:
            by_taken[move.taken].append(move.entry_id)
            continue
        mtime_day = _mtime_day(move.mtime_s)
        found = name_date(
            move.source.rsplit("/", 1)[-1], 0 if mtime_day is None else mtime_day.year
        )
        if found is not None:
            by_name[found].append(move.entry_id)
        elif mtime_day is not None:
            by_mtime[mtime_day].append(move)
    days: dict[date, tuple[list[int], str]] = {}
    for day, entries in by_taken.items():
        days[day] = (entries, "date de prise de vue")
    for day, entries in by_name.items():
        if day in days:
            days[day] = (days[day][0] + entries, "date de prise de vue ou écrite dans le nom")
        else:
            days[day] = (entries, "date écrite dans le nom")
    for day, group in by_mtime.items():
        if day in days or _looks_copied([m.mtime_s for m in group]):
            continue
        days[day] = ([m.entry_id for m in group], "date de modification")
    fullest = sorted(days.items(), key=lambda item: (-len(item[1][0]), item[0]))
    return {day: found for day, found in fullest if len(found[0]) >= MIN_DAY}


def _accept(name: str, used: set[str], category: str) -> str | None:
    clean = clean_folder_name(name)
    if (
        clean is None
        or is_generic_name(clean)
        or clean.casefold() == category.casefold()
        or clean.casefold() in used
    ):
        return None
    return clean


def propose(category: str, moves: Sequence[Move]) -> Suggestions:
    """Sub-folders for the elements of one category of the plan, by fixed rules.

    Elements that already have a sub-folder (accepted or typed by the user)
    are left alone, and its name is not proposed again: proposing once more
    after accepting a batch offers the next groups."""
    names = {m.entry_id: m.source.rsplit("/", 1)[-1] for m in moves if m.subfolder is None}
    themes = _themes_for(category)
    split = _splitter(themes, names.values())
    words = {entry: words_of(name, split) for entry, name in names.items()}
    count = len(moves)
    by_entry: dict[int, str] = {}
    reasons: dict[int, str] = {}
    used: set[str] = {m.subfolder.casefold() for m in moves if m.subfolder is not None}
    order: list[str] = []
    # One group beyond the limit is looked for: it only tells that more exist.
    limit = MAX_SUBFOLDERS + 1

    def keep(folder: str, members: Sequence[int]) -> str | None:
        """The sub-folder's name if it is kept: enough members, but not all."""
        if len(order) >= limit or not MIN_MEMBERS <= len(members) < count:
            return None
        name = _accept(folder, used, category)
        if name is not None:
            used.add(name.casefold())
            order.append(name)
            for entry in members:
                by_entry[entry] = name
        return name

    # 1. Themes. Fewer than two members: left to the shared words.
    themed: dict[str, list[int]] = defaultdict(list)
    matched: dict[int, str] = {}
    for entry, pairs in words.items():
        found = _best_theme(themes, pairs)
        if found is not None:
            themed[found[0].folder].append(entry)
            matched[entry] = found[1]
    for folder, members in sorted(themed.items(), key=lambda item: (-len(item[1]), item[0])):
        if keep(folder, members) is not None:
            for entry in members:
                reasons[entry] = f"le nom contient « {matched[entry]} »"

    # 2. Shared words, the most shared first (a heap with lazy recounts),
    # and the days of photos whose name holds no word (no member in common
    # with any word: they go in the same heap, by size).
    holders: dict[str, set[int]] = defaultdict(set)
    forms: dict[str, Counter[str]] = defaultdict(Counter)
    for entry, pairs in words.items():
        if entry in by_entry:
            continue
        for word, written in pairs:
            holders[_key(word)].add(entry)
            forms[_key(word)][written] += 1
    heap: list[tuple[int, int, int, str]] = [
        (-len(e), -len(k), 1, k) for k, e in holders.items() if len(e) >= MIN_MEMBERS
    ]
    mute_days: dict[str, tuple[list[int], str]] = {}
    if category in (PHOTOS, VIDEOS):
        mute = [m for m in moves if m.entry_id in words and not words[m.entry_id]]
        for day, (members, source) in _days(mute).items():
            mute_days[day.isoformat()] = (members, f"même journée ({day:%d/%m/%Y}, {source})")
            heap.append((-len(members), 0, 0, day.isoformat()))
    heapq.heapify(heap)
    while heap and len(order) < limit:
        size, length, is_word, key = heapq.heappop(heap)
        if not is_word:
            members, why = mute_days[key]
            if keep(key, members) is not None:
                for entry in members:
                    reasons[entry] = why
            continue
        group = holders[key] - by_entry.keys()
        if len(group) < MIN_MEMBERS:
            continue
        if len(group) < -size:  # some were taken since: put it back at its true rank
            heapq.heappush(heap, (-len(group), length, is_word, key))
            continue
        if category in (PHOTOS, VIDEOS) and _device_series(group, key, names):
            continue
        # Words every member shares make the name, in the order they are
        # written: "Daft Punk", not "Daft"; "Cours Python", not "Chapitre".
        # A word every element shares tells them apart from nothing: "EDF",
        # not "Facture EDF", in a folder of bills.
        shared = [
            k
            for k in dict.fromkeys(_key(w) for w, _ in words[min(group)])
            if k == key or (len(k) >= 3 and group <= holders[k] and len(holders[k]) < count)
        ][:MAX_NAME_WORDS]
        name = keep(" ".join(_display(forms[k]) for k in shared), sorted(group))
        for entry in group if name is not None else ():
            reasons[entry] = f"mot en commun : « {name} »"

    # 3. Photos and videos left over: the day they were taken.
    if category in (PHOTOS, VIDEOS):
        rest = [m for m in moves if m.subfolder is None and m.entry_id not in by_entry]
        for day, (members, source) in _days(rest).items():
            if keep(day.isoformat(), members) is not None:
                for entry in members:
                    reasons[entry] = f"même journée ({day:%d/%m/%Y}, {source})"

    more = len(order) > MAX_SUBFOLDERS
    if more:
        extra = order.pop()
        for entry in [e for e, name in by_entry.items() if name == extra]:
            del by_entry[entry]
            reasons.pop(entry, None)
    return Suggestions(category, tuple(order), by_entry, reasons, more)
