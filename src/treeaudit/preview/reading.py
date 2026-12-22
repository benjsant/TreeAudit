"""Reading the start of an indexed file to show it (D-046, D-078).

The file is read like the duplicates do (duplicates/reader.py): every folder
opened with O_NOFOLLOW from the root, the file must be the one of the index
(device, inode, size, date, a regular file) before and after it is read.
Files inside private folders are never read (D-037). Nothing read here is
logged, stored or sent anywhere: the bytes go back to the caller only.
"""

from __future__ import annotations

import os

from treeaudit.duplicates.reader import (
    Expected,
    FileChangedError,
    RootChangedError,
    TreeReader,
    check_unchanged,
)

_CHUNK = 1024 * 1024


class PreviewError(Exception):
    """No preview for this file; the message says why, in French."""


class RootUnavailableError(PreviewError):
    """The analysed folder itself cannot be opened or was replaced (a disk
    unplugged): no file of it can be read now, not only this one."""


def inside(rel_path: bytes, folders: frozenset[bytes]) -> bool:
    """``rel_path`` is one of ``folders`` or below one of them."""
    return any(rel_path == f or rel_path.startswith(f + b"/") for f in folders)


def read_start(
    root_path: str,
    expected_root: tuple[int, int],
    rel_path: bytes,
    expected: Expected,
    limit: int,
    *,
    private_paths: frozenset[bytes] = frozenset(),
) -> bytes:
    """The first ``limit`` bytes (or all, if smaller) of the file at ``rel_path``,
    exactly as the analysis saw it."""
    if inside(rel_path, private_paths):
        raise PreviewError("dossier privé : jamais lu")
    wanted = min(expected.size, limit)
    reader = TreeReader(root_path, expected_root)
    try:
        reader.__enter__()
    except (RootChangedError, OSError) as exc:
        raise RootUnavailableError(
            "dossier analysé introuvable ou remplacé : disque débranché ?"
        ) from exc
    try:
        fd = reader.open_file(rel_path, expected)
        try:
            parts: list[bytes] = []
            remaining = wanted
            while remaining > 0:
                chunk = os.read(fd, min(_CHUNK, remaining))
                if not chunk:
                    break
                parts.append(chunk)
                remaining -= len(chunk)
            check_unchanged(fd, expected)
        finally:
            os.close(fd)
    except (RootChangedError, FileChangedError) as exc:
        raise PreviewError("fichier modifié depuis l'analyse : relance une analyse") from exc
    except OSError as exc:
        raise PreviewError("fichier illisible ou déplacé depuis l'analyse") from exc
    finally:
        reader.__exit__(None, None, None)
    content = b"".join(parts)
    if remaining or len(content) != wanted:
        raise PreviewError("fichier modifié pendant la lecture")
    return content
