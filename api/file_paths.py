"""Filesystem identities and content digests shared by live file registrations and their migration."""

import hashlib
import os
import stat
from collections.abc import Callable

_DIGEST_CHUNK_SIZE = 1024 * 1024


def physical_file_key(path: str) -> str:
    try:
        st = os.stat(path)
    except OSError:
        pass
    else:
        if st.st_ino:
            return f"inode:{st.st_dev}:{st.st_ino}"
    return "path:" + os.path.normcase(os.path.realpath(path))


def compute_fd_sha256(fd: int) -> str:
    """Compute SHA-256 hex digest of an open regular-file descriptor without mutating its offset.

    Verifies ``fstat`` before and after reading so concurrent in-place overwrites during the read
    are detected immediately.
    """
    pre_st = os.fstat(fd)
    if not stat.S_ISREG(pre_st.st_mode):
        raise ValueError("Descriptor does not refer to a regular file")

    hasher = hashlib.sha256()
    pread = getattr(os, "pread", None)
    if pread is not None:
        offset = 0
        while True:
            chunk = pread(fd, _DIGEST_CHUNK_SIZE, offset)
            if not chunk:
                break
            hasher.update(chunk)
            offset += len(chunk)
    else:
        saved_offset = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            while True:
                chunk = os.read(fd, _DIGEST_CHUNK_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
        finally:
            try:
                os.lseek(fd, saved_offset, os.SEEK_SET)
            except OSError:
                pass

    post_st = os.fstat(fd)
    if (
        (post_st.st_dev, post_st.st_ino) != (pre_st.st_dev, pre_st.st_ino)
        or post_st.st_size != pre_st.st_size
        or post_st.st_mtime_ns != pre_st.st_mtime_ns
    ):
        raise ValueError("File changed while computing content digest")
    return hasher.hexdigest()


def compute_file_sha256(path: str, *, expected_key: str | None = None) -> str:
    """Compute SHA-256 hex digest of *path*, optionally verifying its physical inode key."""
    open_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    fd = os.open(path, open_flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Path is not a regular file: {path}")
        if expected_key is not None and expected_key.startswith("inode:"):
            if f"inode:{st.st_dev}:{st.st_ino}" != expected_key:
                raise ValueError(f"Physical file key mismatch while hashing: {path}")
        return compute_fd_sha256(fd)
    finally:
        os.close(fd)


def open_verified_file_digest(
    path: str,
    *,
    expected_key: str | None = None,
    verify_current: Callable[[], None] | None = None,
    with_digest: bool = True,
) -> tuple[int, str | None]:
    """Open one regular file, verify its physical key, and optionally hash that same fd."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Path is not a regular file: {path}")
        if expected_key is not None and expected_key.startswith("inode:"):
            actual_key = f"inode:{st.st_dev}:{st.st_ino}"
            if actual_key != expected_key:
                raise ValueError(f"Physical file key mismatch while opening: {path}")
        if verify_current is not None:
            verify_current()
        digest = compute_fd_sha256(fd) if with_digest else None
        return fd, digest
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
