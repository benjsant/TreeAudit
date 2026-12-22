"""Why a request to the application cannot be answered, in words for the user.

Three kinds, whatever the interface: the thing asked for does not exist, the
request itself is wrong, or the state forbids it now. The web interface turns
them into 404, 422 and 409; a window shows the message.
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
