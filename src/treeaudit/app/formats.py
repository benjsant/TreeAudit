"""How values are written for the user, in French: dates, ages, numbers,
the state of an analysis, why a file could not be read. Every interface
shows them the same way. Sizes are written by ``core.sizes`` (also used by
the engine's messages) and offered here too.
"""

from __future__ import annotations

import errno
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from treeaudit.core.sizes import decimal, human_size

__all__ = [
    "STATUS_LABELS",
    "age",
    "date",
    "date_time",
    "decimal",
    "error_reason",
    "human_size",
    "number",
    "status",
]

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


def date(value: int | str | None) -> str:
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


def date_time(value: int) -> str:
    """'20 oct. 2026 à 14:05' (local time) from an mtime in nanoseconds."""
    try:
        moment = datetime.fromtimestamp(value / 1e9).astimezone()
    except (OverflowError, OSError, ValueError):
        return "date invalide"
    return f"{moment.day} {_MONTHS[moment.month - 1]} {moment.year} à {moment:%H:%M}"


def age(value: int | None) -> str:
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


_THIN_SPACE = chr(0x202F)  # French thousands separator


def number(value: int) -> str:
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


def error_reason(error: Mapping[str, Any]) -> str:
    """A scan or duplicate-search error said in French."""
    if error["operation"] == "changed":
        return "a changé depuis l'analyse (ou le disque a été débranché) : relance l'analyse"
    if error["operation"] == "verify" and error["errno"] is None:
        return "même empreinte mais contenu différent : pas compté comme doublon"
    return _ERRNO_REASONS.get(error["errno"]) or str(error["message"])


def status(value: str) -> str:
    """The state of an analysis or a search in words ("terminée"...)."""
    return STATUS_LABELS.get(value, value)
