"""Filesystem identities shared by live file registrations and their migration."""

import os


def physical_file_key(path: str) -> str:
    try:
        stat = os.stat(path)
    except OSError:
        pass
    else:
        if stat.st_ino:
            return f"inode:{stat.st_dev}:{stat.st_ino}"
    return "path:" + os.path.normcase(os.path.realpath(path))
