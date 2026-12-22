"""Resolve one DSM resource link, then stay within the package's fixed channel."""

import os
import re
import stat
import sys
from pathlib import Path

PACKAGE = "@PKG_ID@"
CHANNEL = "@CHANNEL_DIR@"
SHARES = Path("/var/packages") / PACKAGE / "shares"


def directory(path, device):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_dev != device or path.is_mount():
        raise ValueError("invalid channel directory or mount: " + str(path))


def dedicated(path):
    if CHANNEL not in ("lts", "stable") or PACKAGE != "scripton-forgejo-" + CHANNEL:
        raise ValueError("invalid Forgejo channel")
    real = path.resolve(strict=True)
    if (path.name != PACKAGE or real.name != PACKAGE or len(real.parts) != 3
            or not re.fullmatch(r"volume[0-9]+", real.parent.name)):
        raise ValueError("expected the dedicated DSM shared folder " + PACKAGE)
    return real


def check_contents(path):
    for entry in path.iterdir():
        if entry.name not in (CHANNEL, "#recycle", "@eaDir", "@tmp"):
            raise ValueError("unrelated data in " + PACKAGE + "; installation stopped")
        directory(entry, path.stat().st_dev)


def preflight():
    # A missing share is the normal first install. Do not mistake an access
    # failure, a dangling link or a duplicate volume name for absence.
    matches = []
    for volume in Path("/").iterdir():
        if not re.fullmatch(r"volume[0-9]+", volume.name):
            continue
        candidate = volume / PACKAGE
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode) or dedicated(candidate) != candidate:
            raise ValueError("invalid DSM shared folder " + PACKAGE)
        matches.append(candidate)
    if not matches:
        return "new"
    if len(matches) != 1:
        raise ValueError("duplicate DSM shared folder " + PACKAGE)
    path = matches[0]
    check_contents(path)
    root = path / CHANNEL
    if not os.path.lexists(root):
        return "new"
    if root.lstat().st_uid != os.geteuid():
        raise ValueError("unexpected owner of " + str(root))
    for part in ("instances", "primary", "custom", "conf"):
        root = root / part
        if not os.path.lexists(root):
            return "new"
        directory(root, path.stat().st_dev)
    config = root / "app.ini"
    if not os.path.lexists(config):
        return "new"
    if not stat.S_ISREG(config.lstat().st_mode):
        raise ValueError("invalid Forgejo configuration")
    return "existing"


def check_share(path, prepare):
    real = dedicated(path)
    if prepare:
        check_contents(path)
    root = path / CHANNEL
    if prepare and not os.path.lexists(root):
        root.mkdir(mode=0o700)
    directory(root, real.stat().st_dev)
    if root.lstat().st_uid != os.geteuid() or not os.access(root, os.R_OK | os.W_OK | os.X_OK):
        raise ValueError("expected a private channel directory owned by " + PACKAGE)
    return root


def channel_root(prepare=False):
    links = list(SHARES.iterdir())
    if len(links) != 1 or not links[0].is_symlink():
        raise ValueError("expected one DSM shared-folder link")
    root = check_share(links[0], prepare)
    device = root.stat().st_dev
    instances = root / "instances"
    primary = instances / "primary"
    for path in (instances, primary):
        if prepare and not os.path.lexists(path):
            path.mkdir(mode=0o700)
        directory(path, device)
    if os.path.lexists(root / "backups"):
        directory(root / "backups", device)
    lock = root / ".forgejo-instances.lock"
    if os.path.lexists(lock):
        info = lock.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("unsafe channel lock")
    for work in instances.iterdir():
        directory(work, device)
        for part in ("custom", "custom/conf", "data", "repositories", "log", "home"):
            if os.path.lexists(work / part):
                directory(work / part, device)
        if (work / "custom/conf/app.ini").is_symlink():
            raise ValueError("configuration must not be a symbolic link")
    return root


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["preflight"]:
            print(preflight())
        elif sys.argv[1:] == ["prepare"]:
            print(channel_root(prepare=True))
        elif sys.argv[1:] == ["current"]:
            print(channel_root())
        else:
            raise ValueError("invalid layout operation")
    except (ValueError, OSError, RuntimeError) as exc:
        sys.exit("Forgejo " + CHANNEL + ": " + str(exc))
