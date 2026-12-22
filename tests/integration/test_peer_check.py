"""Only the account TreeAudit runs as is served (D-077, web/peer.py)."""

from __future__ import annotations

import argparse
import http.client
import os
import socket
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient

from treeaudit.core.config import AppConfig
from treeaudit.web.app import create_app
from treeaudit.web.peer import PeerCheck, owners, same_account
from treeaudit.web.security import OTHER_ACCOUNT_MESSAGE

HEADER = (
    "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt"
    "   uid  timeout inode\n"
)


def _hex(host: str, port: int) -> str:
    packed = socket.inet_aton(host)
    return f"{int.from_bytes(packed, sys.byteorder):08X}:{port:04X}"


def _line(
    client: tuple[str, int], server: tuple[str, int], uid: int | str, state: str = "01"
) -> str:
    return (
        f"   1: {_hex(*client)} {_hex(*server)} {state} 00000000:00000000 00:00000000 "
        f"00000000  {uid}        0 123456 1 0000000000000000 20 4 30 10 -1\n"
    )


CLIENT, SERVER = ("127.0.0.1", 51602), ("127.0.0.1", 8765)


def test_owner_of_the_client_end_is_found() -> None:
    lines = [
        HEADER,
        _line(SERVER, CLIENT, 1000),  # the server's own end: not the one asked
        _line(CLIENT, SERVER, 1001),
        _line(("127.0.0.1", 40000), SERVER, 1002),
    ]
    assert owners(lines, CLIENT, SERVER) == {1001}


def test_a_closed_connection_left_in_the_table_is_ignored() -> None:
    lines = [HEADER, _line(CLIENT, SERVER, 0, state="06"), _line(CLIENT, SERVER, 1000)]
    assert owners(lines, CLIENT, SERVER) == {1000}
    assert owners([HEADER, _line(CLIENT, SERVER, 0, state="06")], CLIENT, SERVER) == set()


def test_a_missing_connection_has_no_owner() -> None:
    assert owners([HEADER, _line(("127.0.0.1", 1), SERVER, 1000)], CLIENT, SERVER) == set()


@pytest.mark.parametrize(
    ("client", "server"),
    [
        (("testclient", 50000), SERVER),  # what Starlette's TestClient reports
        (("127.1", 51602), SERVER),  # inet_aton would accept it; never in /proc
        (CLIENT, ("127.0.0.1", 70000)),
        (("", 51602), SERVER),
    ],
)
def test_addresses_that_are_not_plain_ip_are_refused(
    client: tuple[str, int], server: tuple[str, int]
) -> None:
    assert owners([HEADER, _line(CLIENT, SERVER, 1000)], client, server) is None


def test_an_unreadable_uid_makes_the_table_untrusted() -> None:
    assert owners([HEADER, _line(CLIENT, SERVER, "x")], CLIENT, SERVER) is None


def _check_on(tmp_path: Path, content: str, uid: int) -> PeerCheck:
    table = tmp_path / "tcp"
    table.write_text(content)
    return same_account(uid=uid, tables={4: str(table), 6: str(table)})


def test_same_account_needs_exactly_one_owner_who_is_us(tmp_path: Path) -> None:
    assert _check_on(tmp_path, HEADER + _line(CLIENT, SERVER, 1000), 1000)(CLIENT, SERVER)
    assert not _check_on(tmp_path, HEADER + _line(CLIENT, SERVER, 1001), 1000)(CLIENT, SERVER)
    assert not _check_on(tmp_path, HEADER, 1000)(CLIENT, SERVER)
    two = HEADER + _line(CLIENT, SERVER, 1000) + _line(CLIENT, SERVER, 1001)
    assert not _check_on(tmp_path, two, 1000)(CLIENT, SERVER)


def test_same_account_fails_closed(tmp_path: Path) -> None:
    missing = same_account(tables={4: str(tmp_path / "none"), 6: str(tmp_path / "none")})
    assert not missing(CLIENT, SERVER)
    assert not same_account()(("::1", 51602), SERVER)  # client and server of two families
    assert not same_account()(("testclient", 50000), SERVER)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextmanager
def _real_server(tmp_path: Path, check: PeerCheck | None) -> Iterator[int]:
    config = AppConfig(data_dir=str(tmp_path / "data"), roots=())
    app = create_app(config, (), mounts=lambda: (), home=lambda: None, peer_check=check)
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            threading.Event().wait(0.02)
        assert server.started
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def _get(port: int, path: str) -> tuple[int, dict[str, str], str]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return (
            response.status,
            {k.lower(): v for k, v in response.getheaders()},
            response.read().decode(),
        )
    finally:
        connection.close()


def test_a_real_connection_of_our_account_is_served(tmp_path: Path) -> None:
    with _real_server(tmp_path, same_account()) as port:
        assert _get(port, "/health")[0] == 200
        assert _get(port, "/")[0] == 200
        assert _get(port, "/static/app.css")[0] == 200


def test_a_real_connection_of_another_account_is_refused(tmp_path: Path) -> None:
    with _real_server(tmp_path, same_account(uid=os.getuid() + 1)) as port:
        for path in ("/health", "/", "/api/roots", "/static/app.css", "/nowhere"):
            status, headers, body = _get(port, path)
            assert status == 403, path
            assert body == OTHER_ACCOUNT_MESSAGE
            assert headers["cache-control"] == "no-store"
            assert "default-src 'self'" in headers["content-security-policy"]


def test_a_refused_post_does_not_reach_the_api(tmp_path: Path) -> None:
    with _real_server(tmp_path, same_account(uid=os.getuid() + 1)) as port:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request(
            "POST",
            "/api/scans",
            body=b'{"root_id": "x", "subpath": ""}',
            headers={"Content-Type": "application/json", "X-TreeAudit-Request": "1"},
        )
        response = connection.getresponse()
        assert (response.status, response.read().decode()) == (403, OTHER_ACCOUNT_MESSAGE)
        connection.close()


def test_the_test_client_is_refused_when_the_check_is_on(tmp_path: Path) -> None:
    # TestClient reports no real address: the check must refuse, not wave it through.
    config = AppConfig(data_dir=str(tmp_path / "data"), roots=())
    app = create_app(config, (), mounts=lambda: (), home=lambda: None, peer_check=same_account())
    response = TestClient(app, base_url="http://127.0.0.1:8765").get("/health")
    assert response.status_code == 403


@pytest.mark.parametrize("container_mode", [False, True])
def test_serve_turns_the_check_on_natively(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, container_mode: bool
) -> None:
    from treeaudit.cli import serve as serve_module
    from treeaudit.web import app as app_module

    config = AppConfig(data_dir=str(tmp_path / "data"), roots=(), container_mode=container_mode)
    monkeypatch.setattr(serve_module, "load_with_disks", lambda args: (config, []))
    seen: dict[str, Any] = {}
    real_create_app = app_module.create_app

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return real_create_app(*args, **kwargs)

    class NotRun:
        def __init__(self, config: uvicorn.Config) -> None:
            self.should_exit = False

        def run(self) -> None:
            return None

    monkeypatch.setattr(app_module, "create_app", spy)
    monkeypatch.setattr(uvicorn, "Server", NotRun)
    assert serve_module.serve(argparse.Namespace(config=None)) == 0
    assert (seen["peer_check"] is None) is container_mode
