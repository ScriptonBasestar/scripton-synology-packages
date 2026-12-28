#!/bin/sh
set -eu
exec /usr/bin/python3 -I - >"${SYNOPKG_TEMP_LOGFILE}" <<'PY'
import html
import json
import os
from pathlib import Path

ko = os.environ.get("SYNOPKG_DSM_LANGUAGE") == "krn"
lines = [
    "패키지 프로그램을 제거합니다. 전용 공유 폴더와 그 안의 데이터는 남습니다." if ko else
    "Removal keeps the dedicated shared folder and its contents.",
]
try:
    entry, = Path("/var/packages/@PKG_ID@/shares").iterdir()
    share = entry.resolve(strict=True)
    if not share.is_dir():
        raise ValueError()
except (OSError, ValueError, RuntimeError):
    lines.append("공유 폴더를 확인하지 못했습니다. 제거 전에 원래 폴더 이름을 확인하세요." if ko else
                 "Could not identify the shared folder. Check its original name before removal.")
else:
    lines.append(("보존 경로 · " if ko else "Retained path · ") + str(share))
    lines.append(("재설치할 공유 폴더 · " if ko else "Shared folder for reinstallation · ") + entry.name)
lines.append(@REINSTALL_KO@ if ko else @REINSTALL_EN@)
print(json.dumps([{"step_title": "제거 및 데이터 보존" if ko else "Removal and retained data",
                   "items": [{"desc": html.escape(line)} for line in lines]}]))
PY
