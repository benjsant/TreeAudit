"""HTTP hardening for the local server (docs/DECISIONS.md D-010, D-018).

Even when bound to 127.0.0.1, the server is reachable by any web page open in the
user's browser. These middlewares make sure such a page can neither read
responses (Host check against DNS rebinding, no CORS) nor trigger actions
(custom header required on state-changing requests). Natively, the server also
answers only connections opened by the account it runs as (D-077, web/peer.py):
the other accounts of the machine can reach 127.0.0.1 too.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from treeaudit.web.peer import PeerCheck

ALLOWED_HOSTS = ("127.0.0.1", "localhost")
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_HEADER = "x-treeaudit-request"

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}

CallNext = Callable[[Request], Awaitable[Response]]


async def _require_csrf_header(request: Request, call_next: CallNext) -> Response:
    if request.method not in SAFE_METHODS:
        content_type = request.headers.get("content-type", "")
        if request.headers.get(CSRF_HEADER) != "1" or not content_type.startswith(
            "application/json"
        ):
            return JSONResponse(
                {"detail": "missing X-TreeAudit-Request header or JSON content type"},
                status_code=403,
            )
    return await call_next(request)


OTHER_ACCOUNT_MESSAGE = (
    "Accès refusé : ce TreeAudit appartient à un autre compte de cet ordinateur.\n"
)


def _same_account_only(check: PeerCheck) -> Callable[[Request, CallNext], Awaitable[Response]]:
    async def require_same_account(request: Request, call_next: CallNext) -> Response:
        client, server = request.scope.get("client"), request.scope.get("server")
        if client is None or server is None or not check(tuple(client), tuple(server)):
            return PlainTextResponse(OTHER_ACCOUNT_MESSAGE, status_code=403)
        return await call_next(request)

    return require_same_account


async def _add_security_headers(request: Request, call_next: CallNext) -> Response:
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


def install_security_middlewares(app: FastAPI, peer_check: PeerCheck | None) -> None:
    """Install the middlewares. The last one added is the outermost.

    ``peer_check`` is None only where the connection's owner cannot be seen:
    in Docker, connections come through the relay (D-077)."""
    app.middleware("http")(_require_csrf_header)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(ALLOWED_HOSTS))
    if peer_check is not None:
        # Before anything else reads the request; inside the headers, so that
        # a refusal gets them too.
        app.middleware("http")(_same_account_only(peer_check))
    # Outermost, so that responses produced by the other middlewares get the headers.
    app.middleware("http")(_add_security_headers)
