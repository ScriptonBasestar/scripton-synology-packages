#!/bin/sh
set -eu
exec /usr/bin/python3 -I - "$(dirname "$0")" >"${SYNOPKG_TEMP_LOGFILE}" <<'PY'
import configparser
import html
import json
import os
import re
import subprocess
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
        preview = ("백업 대상: {}<br>현재 기본 도메인: {}<br>"
                   "기본 인스턴스의 HTTP 포트: {}. 기존 접속 설정은 유지됩니다.")
    else:
        preview = ("Backup includes: {}<br>Current primary domain: {}<br>"
                   "Primary HTTP port: {}. Existing access settings are preserved.")
    description = preview.format(inventory, host, port)
except (OSError, ValueError, configparser.Error):
    description = "현재 설정 정보를 읽을 수 없습니다." if ko else "Could not read the current configuration."
# Offer known DSM shares; free-form absolute input remains available.
choices = []
try:
    output = subprocess.run(["/usr/syno/sbin/synoshare", "--enum"], capture_output=True,
                            text=True, timeout=5, check=True).stdout.splitlines()
    for name in output[4:]:
        name = name.strip()
        if not re.fullmatch(r"[\w _-]+", name):
            continue
        try:
            path = subprocess.run(["/usr/syno/sbin/synoshare", "--get-real-path", name],
                                  capture_output=True, text=True, timeout=5, check=True).stdout.strip()
        except subprocess.CalledProcessError:
            mapping = subprocess.run(["/usr/syno/sbin/synoshare", "--getmap", name],
                                     capture_output=True, text=True, timeout=5, check=True).stdout
            found = re.search(r"\[(/volume[0-9]+/[^\]\n]+)\]", mapping)
            path = found.group(1) if found else ""
        if re.fullmatch(r"/volume[0-9]+/[^/]+", path) and Path(path).is_dir():
            choices.append(path)
except (OSError, subprocess.SubprocessError):
    pass
field = pages[0]["items"][0]["subitems"][0]
field["store"] = [[path, path] for path in choices]
try:
    value = (share / "custom/conf/backup-destination").read_text(encoding="utf-8").strip()
    if value.startswith("/") and "\n" not in value and "\r" not in value:
        field["defaultValue"] = value
except (OSError, NameError):
    pass
pages[0]["items"].insert(0, {"desc": description})
print(json.dumps(pages, ensure_ascii=True))
PY
