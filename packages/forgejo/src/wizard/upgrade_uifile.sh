#!/bin/sh
set -eu
exec /usr/bin/python3 -I - "$(dirname "$0")" >"${SYNOPKG_TEMP_LOGFILE}" <<'PY'
import configparser
import html
import json
import os
import sys
from pathlib import Path

ko = os.environ.get("SYNOPKG_DSM_LANGUAGE") == "krn"
template = "upgrade_options_krn" if ko else "upgrade_options"
with (Path(sys.argv[1]) / template).open(encoding="utf-8") as stream:
    pages = json.load(stream)
try:
    share, = Path("/var/packages/@PKG_ID@/shares").iterdir()
    instances = share / "instances"
    names = ["primary"]
    if instances.is_dir():
        names.extend(sorted(entry.name for entry in instances.iterdir()
                            if not entry.is_symlink() and (entry / ".registered").is_file()))
    parser = configparser.RawConfigParser()
    with (share / "custom/conf/app.ini").open(encoding="utf-8") as stream:
        parser.read_string("[DEFAULT]\n" + stream.read())
    host = html.escape(parser.get("server", "DOMAIN", fallback=""))
    port = parser.getint("server", "HTTP_PORT")
    inventory = ", ".join(html.escape(name) for name in names)
    if ko:
        preview = ("백업 대상: {}<br>현재 기본 도메인: {}<br>DDNS를 선택하면 아래 호스트를 "
                   "DOMAIN과 HTTPS ROOT_URL에 적용합니다. HTTP 대상은 127.0.0.1:{}입니다. "
                   "SSH_DOMAIN이 기존 도메인과 같으면 함께 변경합니다. 추가 인스턴스는 기존 설정을 유지합니다.")
    else:
        preview = ("Backup includes: {}<br>Current primary domain: {}<br>DDNS sets DOMAIN and HTTPS ROOT_URL "
                   "to the public host below and binds HTTP to 127.0.0.1:{}. SSH_DOMAIN follows if it matched "
                   "DOMAIN. Additional instances keep their settings.")
    description = preview.format(inventory, host, port)
except (OSError, ValueError, configparser.Error):
    description = "현재 설정 정보를 읽을 수 없습니다." if ko else "Could not read the current configuration."
pages[0]["items"].insert(0, {"desc": description})
print(json.dumps(pages, ensure_ascii=True))
PY
