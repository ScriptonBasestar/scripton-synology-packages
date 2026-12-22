#!/bin/sh
set -eu
exec /usr/bin/python3 -I - "$(dirname "$0")" >"${SYNOPKG_TEMP_LOGFILE}" <<'PY'
import configparser
import html
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import instance_settings as policy

ko = os.environ.get("SYNOPKG_DSM_LANGUAGE") == "krn"
template = "upgrade_options_krn" if ko else "upgrade_options"
with (Path(sys.argv[1]) / template).open(encoding="utf-8") as stream:
    pages = json.load(stream)
try:
    sys.path.insert(0, "/var/packages/@PKG_ID@/target/lib")
    from channel_layout import channel_root
    share = channel_root()
    instances = share / "instances"
    names = ["primary"]
    if instances.is_dir():
        names.extend(sorted(entry.name for entry in instances.iterdir() if entry.name != "primary"
                            if not entry.is_symlink() and (entry / ".registered").is_file()))
    parser = configparser.RawConfigParser()
    with (share / "instances/primary/custom/conf/app.ini").open(encoding="utf-8") as stream:
        parser.read_string("[DEFAULT]\n" + stream.read())
    host = html.escape(parser.get("server", "DOMAIN", fallback=""))
    port = parser.getint("server", "HTTP_PORT")
    ssh_port = parser.getint("server", "SSH_LISTEN_PORT", fallback=parser.getint("server", "SSH_PORT"))
    inventory = ", ".join(html.escape(name) for name in names)
    share_path = html.escape(str(share.resolve()))
    if ko:
        preview = ("백업 대상: {}<br>현재 데이터 공유 폴더: {}<br>현재 기본 도메인: {}<br>"
                   "기본 인스턴스 HTTP 포트: {}, SSH 포트: {}.<br>"
                   "업데이트는 기존 데이터 경로와 포트를 유지하므로 여기에서 변경하지 않습니다.")
    else:
        preview = ("Backup includes: {}<br>Current data share: {}<br>Current primary domain: {}<br>"
                   "Primary instance HTTP port: {}, SSH port: {}.<br>"
                   "An update preserves the current data path and ports.")
    description = preview.format(inventory, share_path, host, port, ssh_port)
    for name in names:
        path = instances / name / "custom/conf/app.ini"
        try:
            values = policy.summary(path.read_text(encoding="utf-8"), ko)
            detail = " / ".join(values)
        except (OSError, ValueError):
            detail = "설정 확인 불가" if ko else "Settings unavailable"
        description += "<br>" + html.escape(name + " — " + detail)
except (OSError, ValueError, ImportError, configparser.Error):
    description = "현재 설정 정보를 읽을 수 없습니다." if ko else "Could not read the current configuration."
# File Station lists shares through the logged-in DSM session.
field = pages[0]["items"][0]["subitems"][0]
field.pop("store", None)
field["api_store"] = {"api": "SYNO.FileStation.List", "method": "list_share", "version": 2,
                      "baseParams": {"additional": '["real_path"]'}, "root": "shares",
                      "fields": ["name", {"name": "real_path", "mapping": "additional.real_path"}]}
field["displayField"] = "name"
field["valueField"] = "real_path"
field["autoSelect"] = False
field["forceSelection"] = False
field["emptyText"] = "/volume1/backups/forgejo"
try:
    value = (share / "instances/primary/custom/conf/backup-destination").read_text(encoding="utf-8").strip()
    if (value.startswith("/") or value == "@data/backups" or value.startswith("@data/backups/")) and "\n" not in value and "\r" not in value:
        field["defaultValue"] = value
except (OSError, NameError):
    pass
version = os.environ.get("SYNOPKG_DSM_VERSION_BUILD", "")
if not version:
    try:
        match = re.search(r'^buildnumber="?(\d+)"?$', Path("/etc.defaults/VERSION").read_text(), re.M)
        version = match.group(1) if match else ""
    except OSError:
        pass
builds = re.findall(r"\d+", version)
if builds and int(builds[-1]) >= 72806:
    pages[0]["items"] = [
        item for item in pages[0]["items"]
        if not any(part.get("key") == "wizard_upgrade_backup"
                   for part in item.get("subitems", []))
    ]
    source = (Path(sys.argv[1]) / "backup_browser.js").read_text(encoding="utf-8")
    options = {"key": "wizard_upgrade_backup", "initial": field["defaultValue"],
               "korean": ko, "upgrade": True}
    pages.append({"custom_render_fn": source.replace("__BACKUP_OPTIONS__", json.dumps(options)),
                  "custom_render_name": "forgejo_backup_browser"})
pages[0]["items"].insert(0, {"desc": description})
print(json.dumps(pages, ensure_ascii=True))
PY
