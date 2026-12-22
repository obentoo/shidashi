"""Paths another party may have prepared: who owns them, and writing without following links.

Two places hold entries Shidashi did not put there. Scratch defaults to a fixed name in
the world-writable /var/tmp, so any local user can create it first. A PKGDIR and the fork
points also hold what a container or a worker left, and a symbolic link among it would
send root's next write to a file of the link's author's choice.
"""

import os
import stat
from pathlib import Path
from typing import BinaryIO

from shidashi import config
from shidashi.invoker import invoking_user


class UntrustedPathError(Exception):
    """A path another user could have planted or can change; the message says what to do."""


def trusted_uids() -> frozenset[int]:
    """Whose directories this process may build in: root's, its own, and under ``sudo`` the
    invoking user's -- a ``vm start`` without root creates scratch as them, and whoever may
    run Shidashi as root gains nothing by owning it."""
    uids = {0, os.geteuid()}
    try:
        user = invoking_user()
    except LookupError:  # an unknown SUDO_USER adds nobody
        user = None
    if user is not None:
        uids.add(user.uid)
    return frozenset(uids)


def scratch_distrust(directory: Path, *, uids: frozenset[int]) -> str | None:
    """Why ``directory`` is not safe to write in for ``uids``; ``None`` when it is. I/O.

    A symbolic link is followed only when one of ``uids`` made it: an operator may keep
    scratch on another disk. Only the last component is checked, so a directory chosen
    with ``SHIDASHI_SCRATCH`` needs a parent others cannot write to (or a sticky one).
    """
    status = directory.lstat()
    if stat.S_ISLNK(status.st_mode):
        if status.st_uid not in uids:
            return f"it is a symbolic link made by uid {status.st_uid}"
        status = directory.stat()
    if not stat.S_ISDIR(status.st_mode):
        return "it is not a directory"
    if status.st_uid not in uids:
        return f"it belongs to uid {status.st_uid}"
    if status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return f"group or others can write to it (mode {stat.S_IMODE(status.st_mode):04o})"
    return None


def ensure_scratch() -> Path:
    """The scratch directory, created when missing, that no other local user controls.

    Raises :class:`UntrustedPathError` otherwise. It is refused, never repaired: a chown
    would keep the links already planted inside. Called before the first write there.
    """
    directory = config.scratch_dir()
    try:
        # 0755 whatever the umask leaves out of it; an existing one keeps its mode
        directory.mkdir(mode=0o755, parents=True, exist_ok=True)
        why = scratch_distrust(directory, uids=trusted_uids())
    except OSError as err:
        why = f"it cannot be created or examined ({err.strerror or err})"
    if why is not None:
        raise UntrustedPathError(
            f"refusing the scratch directory {directory}: {why}. Another user could redirect "
            "what is written there; look at it and remove it, or set SHIDASHI_SCRATCH to a "
            "directory only you or root can write to"
        )
    return directory


def open_fresh(path: Path) -> BinaryIO:
    """``path`` as a new empty file, replacing whatever entry had the name. I/O.

    The old entry is removed, never opened, so a link there loses only itself. One put
    back in between makes ``O_EXCL`` fail instead of being followed.
    """
    path.unlink(missing_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    return os.fdopen(os.open(path, flags, 0o666), "wb")


def leaves_root(root: Path, path: Path) -> bool:
    """Whether a symbolic link among ``path``'s parents takes it out of ``root``. I/O."""
    return not path.parent.resolve().is_relative_to(root.resolve())
