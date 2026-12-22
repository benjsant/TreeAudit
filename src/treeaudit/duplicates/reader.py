"""Safe reading of files of a root, designated by their path relative to the root.

Every directory on the way is opened relative to its parent with O_NOFOLLOW,
starting from a descriptor of the root, so a symlink swapped in since the scan
can never lead outside the root. A file must still be the one recorded in the
index (same device, inode, size and modification time) and a regular file:
O_NONBLOCK guarantees that a FIFO swapped in its place cannot block the reader.

Only the directories of the current path stay open (like the walker), so
reading files in path order reuses descriptors and keeps their number bounded.
"""

from __future__ import annotations

import errno as errno_codes
import os
import stat
import time
from dataclasses import dataclass
from types import TracebackType

from treeaudit.core.errors import TreeAuditError
from treeaudit.roots.mountinfo import MountInfoError, read_mountinfo

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_NOATIME = getattr(os, "O_NOATIME", 0)


class RootChangedError(TreeAuditError):
    """The root is no longer the directory that was scanned."""


class FileChangedError(Exception):
    """The file differs from the index (replaced, modified or not a regular file)."""


class RootGoneError(TreeAuditError):
    """The root cannot be reached any more (a disk unplugged, the folder
    removed or replaced) while files were being read: no file of it can be read
    now, not only the one that failed (D-074)."""


GONE_ERRNOS = frozenset(
    {
        errno_codes.EIO,
        errno_codes.ENODEV,
        errno_codes.ENXIO,
        errno_codes.ENOENT,
        errno_codes.ESTALE,
        errno_codes.ENOTCONN,
        errno_codes.ESHUTDOWN,
    }
)
"""Errors a file of a vanished disk gives. After one of them the root is looked
at again; a refused permission (EACCES) is only ever the file's own problem."""
DEVICE_ERRNOS = frozenset({errno_codes.EIO, errno_codes.ENODEV, errno_codes.ENXIO})
"""Errors of the device itself. A disk unplugged gives them while it is still
mounted, for a moment: its root still opens and lists from the kernel's cache.
After one of them the root is looked at again for a short while."""
GONE_WAIT = 0.25
GONE_TRIES = 6
"""Up to 1.25 s after a device error before taking it as the file's own (a bad
sector): the time for the kernel to remove an unplugged disk."""
GONE_MESSAGE = "dossier indisponible : disque débranché, ou dossier déplacé ou remplacé"
"""Why a reading stopped when the root went away, shown as is to the user."""
ROOT_ABSENT_MESSAGE = (
    "le dossier de cette analyse n'est plus proposé (disque débranché, ou rebranché "
    "sous un autre nom) : rebranche le disque, ou refais une analyse"
)
"""Why a reading cannot start: the scan's root is no longer offered."""


def device_present(dev: int) -> bool:
    """Whether the block device holding a file system is still there. The
    kernel removes its entry as soon as a disk is unplugged, even while it is
    still mounted. A file system without a block device of its own (btrfs,
    FUSE, tmpfs: major 0) cannot be checked this way: True."""
    major, minor = os.major(dev), os.minor(dev)
    if major == 0:
        return True
    return os.path.exists(f"/sys/dev/block/{major}:{minor}")


MISSING_DISK_SOURCE = "<missing disk>"
"""How btrfs names the device of a file system whose disk went away. Pulled
out, a btrfs key stays mounted, and its root still opens and lists from the
kernel's cache; it has no block device of its own to look for (major 0)."""


def disk_missing_under(path: str) -> bool:
    """Whether the mount holding ``path`` lost its disk (btrfs). Unknown (the
    mount table unreadable): False, as the other looks still decide."""
    try:
        entry = read_mountinfo().mount_for(os.path.normpath(path))
    except (OSError, MountInfoError):
        return False
    return entry is not None and entry.source == MISSING_DISK_SOURCE


@dataclass(frozen=True, slots=True)
class Expected:
    """Identity of a file as recorded by the scan."""

    dev: int
    ino: int
    size: int
    mtime_ns: int

    def matches(self, st: os.stat_result) -> bool:
        """Still the same regular file, unchanged: same inode, size and
        modification time to the nanosecond."""
        return (
            stat.S_ISREG(st.st_mode)
            and st.st_dev == self.dev
            and st.st_ino == self.ino
            and st.st_size == self.size
            and st.st_mtime_ns == self.mtime_ns
        )


def _open(name: bytes | str, flags: int, dir_fd: int | None) -> int:
    """Open with O_NOATIME when the kernel allows it (owner only)."""
    if _NOATIME:
        try:
            return os.open(name, flags | _NOATIME, dir_fd=dir_fd)
        except PermissionError as exc:
            if exc.errno != errno_codes.EPERM:
                raise
    return os.open(name, flags, dir_fd=dir_fd)


class TreeReader:
    """Opens files below a root without ever following a symlink."""

    def __init__(self, root_path: str, expected_root: tuple[int, int]) -> None:
        self.root_path = root_path
        self.expected_root = expected_root
        # (component, fd) from the root (component b"") down to the current dir.
        self._stack: list[tuple[bytes, int]] = []

    def __enter__(self) -> TreeReader:
        fd = _open(self.root_path, DIR_FLAGS, None)
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) != self.expected_root:
            os.close(fd)
            raise RootChangedError(f"{self.root_path} is not the scanned directory anymore")
        self._stack = [(b"", fd)]
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._truncate(0)

    @property
    def open_descriptors(self) -> int:
        """Directories held open right now (for tests: the count stays bounded)."""
        return len(self._stack)

    def _truncate(self, keep: int) -> None:
        while len(self._stack) > keep:
            _, fd = self._stack.pop()
            os.close(fd)

    def _directory(self, components: list[bytes]) -> int:
        """Descriptor of the directory reached through ``components`` from the root."""
        common = 0
        while (
            common < len(components)
            and common + 1 < len(self._stack)
            and self._stack[common + 1][0] == components[common]
        ):
            common += 1
        self._truncate(common + 1)
        for component in components[common:]:
            fd = _open(component, DIR_FLAGS, self._stack[-1][1])
            self._stack.append((component, fd))
        return self._stack[-1][1]

    def root_available(self) -> bool:
        """Whether the root can still be opened (without following a symlink),
        is still the scanned directory and can still be listed. Asked only
        after a failure: a disk unplugged answers EIO or is not mounted there
        any more."""
        try:
            fd = _open(self.root_path, DIR_FLAGS, None)
        except OSError:
            return False
        try:
            st = os.fstat(fd)
            if (st.st_dev, st.st_ino) != self.expected_root or not device_present(st.st_dev):
                return False
            if disk_missing_under(self.root_path):
                return False
            with os.scandir(fd) as entries:  # one entry is enough to know
                next(entries, None)
        except OSError:
            return False
        finally:
            os.close(fd)
        return True

    def check_root_after(self, exc: OSError) -> None:
        """Raise RootGoneError if ``exc`` can come from a vanished disk and the
        root is indeed gone; otherwise the failure is the file's own. After a
        device error the root is looked at again for a moment (GONE_TRIES)."""
        if exc.errno not in GONE_ERRNOS:
            return
        tries = GONE_TRIES if exc.errno in DEVICE_ERRNOS else 1
        for attempt in range(tries):
            if attempt:
                time.sleep(GONE_WAIT)
            if not self.root_available():
                raise RootGoneError(GONE_MESSAGE) from exc

    def open_file(self, rel_path: bytes, expected: Expected) -> int:
        """Open a regular file of the root for reading; the caller closes it.

        Raises OSError if a component cannot be opened (missing, permission,
        replaced by a symlink) and FileChangedError if the file is not the one
        recorded in the index.
        """
        *directories, name = rel_path.split(b"/")
        if not name or b"" in directories:
            raise FileChangedError("invalid relative path")
        try:
            parent = self._directory(directories)
        except OSError:
            self._truncate(1)  # forget a partially opened chain
            raise
        fd = _open(name, FILE_FLAGS, parent)
        if not expected.matches(os.fstat(fd)):
            os.close(fd)
            raise FileChangedError("file differs from the scan")
        return fd


def check_unchanged(fd: int, expected: Expected) -> None:
    """Raise FileChangedError if the open file changed while it was being read."""
    if not expected.matches(os.fstat(fd)):
        raise FileChangedError("file modified while it was being read")
