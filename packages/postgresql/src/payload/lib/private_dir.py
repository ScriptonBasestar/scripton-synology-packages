"""Create a private directory for a new PostgreSQL cluster on a DSM share."""

import os
import stat
import subprocess
import sys


def create(path):
    # mkdir must succeed: never change permissions on existing NAS data.
    os.mkdir(path, 0o700)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_uid != os.geteuid():
            raise PermissionError("new directory owner differs from package user: " + str(path))
        os.fchmod(fd, 0o700)
        mode = stat.S_IMODE(os.fstat(fd).st_mode)
        if mode != 0o700:
            # Some DSM shares present an inherited Windows ACL as mode 0777.
            # Remove it only on the newly created empty directory.
            acl = "/usr/syno/bin/synoacltool"
            if os.path.isfile(acl):
                subprocess.run([acl, "-del", "/proc/self/fd/%d/." % fd],
                               pass_fds=(fd,), stdout=subprocess.DEVNULL, check=False)
                os.fchmod(fd, 0o700)
                mode = stat.S_IMODE(os.fstat(fd).st_mode)
            if mode != 0o700:
                raise PermissionError("%s: expected 0700, got %04o; check shared folder ACL" %
                                      (path, mode))
    except OSError:
        if os.path.samestat(os.fstat(fd), os.stat(path, follow_symlinks=False)):
            os.rmdir(path)
        raise
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        create(sys.argv[1])
    except OSError as error:
        sys.exit(str(error))
