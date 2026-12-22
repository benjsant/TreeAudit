"""Why a request to the application cannot be answered, in words for the user.

Four kinds, whatever the interface: the thing asked for does not exist, the
request itself is wrong, the state forbids it now, or the analysed folder
cannot be read now. The web interface turns them into 404, 422, 409 and
503; a window shows the message.
"""

from __future__ import annotations

from treeaudit.core.errors import TreeAuditError


class AppError(TreeAuditError):
    """A request that cannot be answered; ``str(error)`` is for the user."""


class NotFoundError(AppError):
    """The analysis, search, folder or element asked for does not exist."""


class InvalidRequestError(AppError):
    """The request names unknown elements or an impossible choice."""


class ConflictError(AppError):
    """Not possible in the current state (analysis running, results changed)."""


class UnavailableError(AppError):
    """The analysed folder cannot be read now (disk unplugged, folder replaced)."""
