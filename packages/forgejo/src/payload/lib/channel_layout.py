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


def validate_name(name):
    if (not name or name.strip() != name or not re.fullmatch(r"[\w -]+", name)
            or len(name.encode("utf-8")) > 32):
        raise ValueError("invalid DSM shared folder name")
    reserved = {
        "scripton-forgejo", "scripton-forgejo-lts", "scripton-forgejo-stable",
        "scripton-postgresql",
        "home", "homes", "web", "web_packages", "docker", "photo", "music", "video", "public",
        "surveillance", "usbshare", "netbackup",
    }
    if name != PACKAGE and name.casefold() in reserved:
        raise ValueError("choose a dedicated empty share, not a system or another package's folder")


def dedicated(path):
    validate_name(path.name)
    if CHANNEL not in ("lts", "stable") or PACKAGE != "scripton-forgejo-" + CHANNEL:
        raise ValueError("invalid Forgejo channel")
    real = path.resolve(strict=True)
    if (real.name != path.name or len(real.parts) != 3
            or not re.fullmatch(r"volume[0-9]+", real.parent.name)):
        raise ValueError("invalid DSM shared folder " + path.name)
    return real


def check_contents(path):
    for entry in path.iterdir():
        if entry.name not in (CHANNEL, "#recycle", "@eaDir", "@tmp"):
            raise ValueError("빈 공유 폴더를 선택하세요. Not empty: " + path.name)
        directory(entry, path.stat().st_dev)


def preflight(name, choice, mode):
    validate_name(name)
    if choice not in ("manual", "default", "select", "create") or (
        choice == "default" and name != PACKAGE
    ):
        raise ValueError("invalid shared folder selection")
    # A missing share is the normal first install. Do not mistake an access
    # failure, a dangling link or a duplicate volume name for absence.
    matches = []
    for volume in Path("/").iterdir():
        if not re.fullmatch(r"volume[0-9]+", volume.name):
            continue
        candidate = volume / name
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode) or dedicated(candidate) != candidate:
            raise ValueError("invalid DSM shared folder " + name)
        matches.append(candidate)
    if not matches:
        if choice == "select" or mode == "reuse":
            raise ValueError("selected shared folder not found")
        return "new"
    if choice == "create":
        raise ValueError("이미 있는 이름입니다. 다른 이름을 입력하세요.")
    if len(matches) != 1:
        raise ValueError("duplicate DSM shared folder " + name)
    path = matches[0]
    check_contents(path)
    root = path / CHANNEL
    if not os.path.lexists(root):
        return "new"
    if mode == "fresh":
        raise ValueError("새 설치에는 빈 공유 폴더를 선택하세요. Select an empty shared folder.")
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


def check_share(path, prepare, fresh):
    real = dedicated(path)
    root = path / CHANNEL
    if prepare:
        check_contents(path)
        if fresh and os.path.lexists(root):
            raise ValueError("expected an empty shared folder before creating the channel")
    if prepare and not os.path.lexists(root):
        root.mkdir(mode=0o700)
    directory(root, real.stat().st_dev)
    if root.lstat().st_uid != os.geteuid() or not os.access(root, os.R_OK | os.W_OK | os.X_OK):
        raise ValueError("expected a private channel directory owned by " + PACKAGE)
    return root


def channel_root(prepare=False, expected=None, fresh=False):
    links = list(SHARES.iterdir())
    if len(links) != 1 or not links[0].is_symlink():
        raise ValueError("expected one DSM shared-folder link")
    if expected is not None and links[0].name != expected:
        raise ValueError("DSM linked a different share than selected")
    root = check_share(links[0], prepare, fresh)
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
        if len(sys.argv) == 5 and sys.argv[1] == "preflight":
            print(preflight(*sys.argv[2:]))
        elif len(sys.argv) == 4 and sys.argv[1] == "prepare":
            print(channel_root(prepare=True, expected=sys.argv[2], fresh=sys.argv[3] == "fresh"))
        elif len(sys.argv) == 3 and sys.argv[1] == "reuse":
            print(channel_root(expected=sys.argv[2]))
        elif sys.argv[1:] == ["current"]:
            print(channel_root())
        else:
            raise ValueError("invalid layout operation")
    except (ValueError, OSError, RuntimeError) as exc:
        sys.exit("Forgejo " + CHANNEL + ": " + str(exc))
