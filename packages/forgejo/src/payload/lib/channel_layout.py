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


def check_share(path):
    # Only the DSM-provided first link may redirect to a physical path.
    real = path.resolve(strict=True)
    if (len(real.parts) != 3 or not re.fullmatch(r"volume[0-9]+", real.parent.name)
            or real.name != path.name or not re.fullmatch(r"[\w -]+", path.name)):
        raise ValueError("expected a top-level DSM shared folder")
    if CHANNEL not in ("lts", "stable"):
        raise ValueError("invalid Forgejo channel")
    root = path / CHANNEL
    device = real.stat().st_dev
    directory(root, device)
    peer = path / ("stable" if CHANNEL == "lts" else "lts")
    if not os.access(path, os.X_OK) or os.access(path, os.W_OK):
        raise ValueError("allow traversal but no shared-root write for " + PACKAGE)
    if any(os.access(peer, flag) for flag in (os.R_OK, os.W_OK, os.X_OK)):
        raise ValueError("remove sibling channel access for " + PACKAGE)
    if not os.access(root, os.R_OK | os.W_OK | os.X_OK):
        raise ValueError("grant " + PACKAGE + " access only to " + str(root))
    for old in ("custom", "data", "repositories", "instances"):
        if os.path.lexists(path / old):
            raise ValueError("legacy Forgejo root detected, use a new dedicated share")
    return root


def channel_root(prepare=False):
    links = list(SHARES.iterdir())
    if len(links) != 1 or not links[0].is_symlink():
        raise ValueError("expected one DSM shared-folder link")
    root = check_share(links[0])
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
        if len(sys.argv) == 3 and sys.argv[1] == "preflight":
            name = sys.argv[2]
            if not name.strip() or not re.fullmatch(r"[\w -]+", name):
                raise ValueError("invalid shared folder name")
            matches = [v / name for v in Path("/").glob("volume[0-9]*")
                       if re.fullmatch(r"volume[0-9]+", v.name) and (v / name).is_dir()]
            if not matches:
                raise ValueError(f"DSM에서 공유 폴더 {name} 및 하위 폴더 {name}/{CHANNEL}을 만들고 "
                                 "설치 화면에서 공유 폴더 이름과 접근 권한을 확인하세요")
            if len(matches) != 1:
                raise ValueError(f"여러 볼륨에 {name} 폴더가 있습니다. 고유한 공유 폴더를 선택하세요")
            if matches[0].is_symlink():
                raise ValueError(f"{name}은 심볼릭 링크입니다. 실제 DSM 공유 폴더를 선택하세요")
            print(check_share(matches[0]))
        elif sys.argv[1:] == ["prepare"]:
            print(channel_root(prepare=True))
        elif sys.argv[1:] == ["current"]:
            print(channel_root())
        else:
            raise ValueError("invalid layout operation")
    except (ValueError, OSError, RuntimeError) as exc:
        sys.exit("Forgejo " + CHANNEL + ": " + str(exc))
