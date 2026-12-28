"""Validate and store an optional default backup destination."""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from lifecycle_backup import destination, resolve_share


def validate(share_name, backup_path, create=False):
    share = resolve_share(share_name)
    backup = destination(backup_path, share, create=create)
    if backup.exists() and not os.access(backup, os.W_OK | os.X_OK):
        raise ValueError("backup directory is not writable by the package user")
    if backup == share / "backups" or share / "backups" in backup.parents:
        return "@data/" + str(backup.relative_to(share))
    return str(backup)


def store(share_name, backup_path):
    value = validate(share_name, backup_path, create=True)
    folder = resolve_share(share_name) / "instances" / "primary" / "custom" / "conf"
    target = folder / "backup-destination"
    if target.is_symlink():
        raise ValueError("backup preference must not be a symbolic link")
    fd, temporary = tempfile.mkstemp(prefix=".backup-destination-", dir=str(folder))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(value + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, str(target))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


if __name__ == "__main__":
    try:
        if len(sys.argv) != 4 or sys.argv[1] not in ("validate", "store"):
            raise ValueError("usage: backup_preference.py validate|store SHARE BACKUP_DIR")
        if sys.argv[1] == "validate":
            validate(sys.argv[2], sys.argv[3])
        else:
            store(sys.argv[2], sys.argv[3])
    except (OSError, ValueError) as error:
        print("error: " + str(error), file=sys.stderr)
        raise SystemExit(1) from error
