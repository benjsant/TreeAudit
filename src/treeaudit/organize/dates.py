"""The date of a photo or a video, for Ranger (D-056, D-071): the day it
was taken, read from it beforehand, else a date written in its name, else
its modification date.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime


def year_of(mtime_ns: int) -> int:
    """The year of a modification date (UTC); 0 when it cannot be one."""
    try:
        return datetime.fromtimestamp(mtime_ns / 1e9, UTC).year
    except (OverflowError, OSError, ValueError):
        return 0


# A full date in a name, as cameras and phones write it: 20230512, 2024-01-02,
# 2019_07_14. A year alone ("DSC_2019") may be a counter: not taken.
_NAME_DATE = re.compile(
    r"(?<!\d)((?:19|20)\d\d)([-_.]?)(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])(?!\d)"
)
FIRST_PHOTO_YEAR = 1990
NAME_YEAR = "année tirée du nom"
TAKEN_YEAR = "date de prise de vue"
TAKEN, NAME, MODIFIED = "taken", "name", "modified"
"""Where the date of a photo comes from, the most reliable first (D-071)."""


def name_date(name: str, mtime_year: int) -> date | None:
    """A date written in the name, if it is plausible (D-056).

    A copy (a backup, a USB disk) gives a file the date of the copy: the date in
    the name, never later than the modification date, is then the right one.
    """
    for match in _NAME_DATE.finditer(name):
        year = int(match.group(1))
        if year < FIRST_PHOTO_YEAR or (mtime_year != 0 and year > mtime_year):
            continue
        try:
            return date(year, int(match.group(3)), int(match.group(4)))
        except ValueError:  # 31 February
            continue
    return None


def _name_year(name: str, mtime_year: int) -> int | None:
    found = name_date(name, mtime_year)
    return None if found is None else found.year


def _modified_day(mtime_ns: int) -> date | None:
    try:
        return datetime.fromtimestamp(mtime_ns / 1e9, UTC).date()
    except (OverflowError, OSError, ValueError):
        return None


def taken_date(taken: str | None, mtime_year: int) -> date | None:
    """The day a photo was taken, as read from it (D-071), if it is plausible:
    like a date of the name, from 1990 on and never after the modification
    date. A camera whose clock was never set starts from a factory date, the
    first of January at midnight sharp (2000, 2001...): not believed either."""
    if taken is None:
        return None
    try:
        moment = datetime.strptime(taken, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    if moment.year < FIRST_PHOTO_YEAR or (mtime_year != 0 and moment.year > mtime_year):
        return None
    if (moment.month, moment.day, moment.hour, moment.minute, moment.second) == (1, 1, 0, 0, 0):
        return None
    return moment.date()


def photo_date(name: str, mtime_ns: int, taken: str | None) -> tuple[date | None, str]:
    """(day, where it comes from): the day the photo was taken, else a date
    written in its name, else its modification date; None when unknown."""
    mtime_year = year_of(mtime_ns)
    found = taken_date(taken, mtime_year)
    if found is not None:
        return found, TAKEN
    found = name_date(name, mtime_year)
    if found is not None:
        return found, NAME
    return _modified_day(mtime_ns), MODIFIED
