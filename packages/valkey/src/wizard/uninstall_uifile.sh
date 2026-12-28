#!/bin/sh
set -eu
exec /usr/bin/python3 -I - >"${SYNOPKG_TEMP_LOGFILE}" <<'PY'
import html
import json
import os
from pathlib import Path

ko = os.environ.get("SYNOPKG_DSM_LANGUAGE") == "krn"
root = Path("/var/packages/@PKG_ID@/shares")
lines = ["패키지 프로그램을 제거합니다. 공유 폴더, 인스턴스 데이터와 백업은 보존됩니다." if ko else
         "The package software is removed. Shared folders, instance data and backups are kept."]
try:
    shares = [p.resolve(strict=True) for p in root.iterdir() if p.is_dir()]
    if len(shares) != 1:
        raise ValueError()
    share = shares[0]
    lines.append(("보존할 공유 폴더 · " if ko else "Retained shared folder · ") + str(share))
    instances = share / "instances"
    if instances.is_symlink() or not instances.is_dir():
        raise ValueError()
    names = []
    for item in sorted(instances.iterdir()):
        marker = item / "instance.json"
        if item.is_symlink() or marker.is_symlink():
            raise ValueError()
        if item.is_dir() and marker.is_file():
            names.append(item.name)
    lines.append(("등록된 인스턴스 · " if ko else "Registered instances · ") +
                 (", ".join(names) or ("없음" if ko else "None")))
    lines.append(("재설치 시 기존 공유 폴더를 선택하세요 · " if ko else
                  "Select this existing shared folder when reinstalling · ") + share.name)
except (ValueError, OSError):
    lines.append("현재 경로를 확인할 수 없습니다. 데이터는 보존됩니다. 재설치 시 원래 공유 폴더를 선택하세요." if ko else
                 "Could not inspect the share. Data is retained. Select the original share when reinstalling.")
print(json.dumps([{"step_title": "제거 및 데이터 보존" if ko else "Removal and retained data",
                   "items": [{"desc": html.escape(line)} for line in lines]}]))
PY
