"""Read a file the owner put on disk, only when it is a regular file, and never more than a fixed size.

A named pipe, a device such as /dev/zero, or a file swapped for one after a check would block or fill
memory. The file is opened without blocking, then checked on the open handle (fstat), so a swap between
the check and the read is caught too.
"""
from __future__ import annotations

import os
import stat

MAX_READ_BYTES = 256 * 1024


def read_regular(path, limit: int = MAX_READ_BYTES) -> bytes:
    """The file's bytes, at most limit. Raises OSError for a missing or unreadable file and ValueError for a
    file that is not regular or is larger than limit."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not a regular file")
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise ValueError("file is too large")
    return data
