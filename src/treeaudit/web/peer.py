"""Who opened a connection to the local server (D-077).

Listening on 127.0.0.1 keeps other machines out, not the other accounts of
this one: any of them can connect to the port. The kernel knows which account
owns each TCP socket and shows it in /proc/self/net/tcp (tcp6 for IPv6), the
table of the server's own network namespace. A request is served only if the
socket at the other end of its connection belongs to the account TreeAudit
runs as. No
secret is involved, so none can leak (an address given to the browser shows in
its command line, which every account can read).

The check fails closed: a connection that cannot be found, an address that is
not a plain IPv4 or IPv6 one, or a table that cannot be read, is refused.
"""

from __future__ import annotations

import logging
import os
import socket
import sys
from collections.abc import Callable, Iterable

TCP_TABLES = {4: "/proc/self/net/tcp", 6: "/proc/self/net/tcp6"}
TIME_WAIT = "06"

Address = tuple[str, int]
PeerCheck = Callable[[Address, Address], bool]
"""Called with the client and server addresses of a request's connection."""

_log = logging.getLogger(__name__)


def version_of(host: str) -> int | None:
    """4 or 6 for a plain IPv4 or IPv6 address, None for anything else."""
    for family, version in ((socket.AF_INET, 4), (socket.AF_INET6, 6)):
        try:
            socket.inet_pton(family, host)
        except (OSError, TypeError, ValueError):
            continue
        return version
    return None


def _hex_address(address: Address) -> str | None:
    """An address as /proc/net/tcp(6) writes it, or None.

    The address is printed as stored (network order), one native 32-bit
    integer per 4 bytes; the port is printed in host order."""
    host, port = address
    version = version_of(host)
    if version is None or not isinstance(port, int) or not 0 <= port <= 0xFFFF:
        return None
    packed = socket.inet_pton(socket.AF_INET if version == 4 else socket.AF_INET6, host)
    words = (packed[i : i + 4] for i in range(0, len(packed), 4))
    return "".join(f"{int.from_bytes(w, sys.byteorder):08X}" for w in words) + f":{port:04X}"


def owners(lines: Iterable[str], client: Address, server: Address) -> set[int] | None:
    """Accounts owning the client's end of the connection client -> server.

    ``lines`` is the content of /proc/net/tcp or tcp6; None if an address is
    not a plain IP address or the table is not as expected."""
    local, remote = _hex_address(client), _hex_address(server)
    if local is None or remote is None:
        return None
    found: set[int] = set()
    for line in lines:
        fields = line.split()
        # sl local_address rem_address st tx:rx tr:when retrnsmt uid ...
        if len(fields) < 8 or fields[1] != local or fields[2] != remote:
            continue
        if fields[3] == TIME_WAIT:  # a closed connection: no owner left (shown as 0)
            continue
        try:
            found.add(int(fields[7]))
        except ValueError:
            return None
    return found


def same_account(uid: int | None = None, tables: dict[int, str] | None = None) -> PeerCheck:
    """A PeerCheck accepting only connections opened by ``uid`` (default: ours)."""
    expected = os.getuid() if uid is None else uid
    paths = TCP_TABLES if tables is None else tables

    def check(client: Address, server: Address) -> bool:
        version = version_of(client[0])
        if version is None or version != version_of(server[0]):
            return False
        try:
            with open(paths[version], encoding="ascii", errors="replace") as file:
                found = owners(file, client, server)
        except OSError as exc:
            _log.warning("connection owner unknown: %s", exc.strerror or exc)
            return False
        return found == {expected}

    return check
