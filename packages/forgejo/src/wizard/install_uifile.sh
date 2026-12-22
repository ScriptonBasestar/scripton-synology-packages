#!/bin/sh
set -eu
exec /usr/bin/python3 -I - "$(dirname "$0")" >"${SYNOPKG_TEMP_LOGFILE}" <<'PY'
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import instance_settings as policy

ko = os.environ.get("SYNOPKG_DSM_LANGUAGE") == "krn"
source = "install_options_krn" if ko else "install_options"
with (Path(sys.argv[1]) / source).open(encoding="utf-8") as stream:
    pages = json.load(stream)

# File Station lists actual shares through the logged-in DSM session.
shares_api = {"api": "SYNO.FileStation.List", "method": "list_share", "version": 2,
              "baseParams": {"additional": '["real_path"]'}, "root": "shares",
              "fields": ["name", {"name": "real_path", "mapping": "additional.real_path"}]}
for page in pages:
    for item in page["items"]:
        for field in item.get("subitems", []):
            if (field.get("key") == "wizard_db_type"
                    and Path("/var/packages/scripton-postgresql/target/lib/pg_issuer.py").is_file()):
                field["defaultValue"] = "postgres-auto"
            if field.get("key") == "wizard_default_backup":
                field.pop("store", None)
                field["api_store"] = shares_api
                field["displayField"] = "name"
                field["valueField"] = "real_path"
                field["autoSelect"] = False
                field["forceSelection"] = False
                field["emptyText"] = "/volume1/backups/forgejo"
# Report listener collisions as a hint. Installation validates the selected
# ports again after the old service has stopped.
occupied = set()
for socket_table in ("/proc/net/tcp", "/proc/net/tcp6"):
    try:
        for row in Path(socket_table).read_text().splitlines()[1:]:
            fields = row.split()
            if len(fields) > 3 and fields[3] == "0A":
                occupied.add(int(fields[1].rsplit(":", 1)[1], 16))
    except (OSError, ValueError):
        continue
default_ports = [int("@PORT_HTTP@"), int("@PORT_SSH@")]
busy_ports = [port for port in default_ports if port in occupied]
if busy_ports:
    pages[1]["items"].append({"desc": (
        "현재 사용 중인 기본 포트: " if ko else "Default ports currently in use: "
    ) + ", ".join(map(str, busy_ports)) + (
        ". 기존 설치를 재사용할 때는 기존 포트를 유지합니다." if ko else
        ". Reused installations keep their existing ports."
    )})
# DSM 7.2.2 introduced the custom Vue wizard renderer. Keep the legacy
# editable field on older systems or if DSM does not supply a build number.
version = os.environ.get("SYNOPKG_DSM_VERSION_BUILD", "")
if not version:
    try:
        match = re.search(r'^buildnumber="?(\d+)"?$', Path("/etc.defaults/VERSION").read_text(), re.M)
        version = match.group(1) if match else ""
    except OSError:
        pass
fields = policy.schema(ko)
existing = policy.existing_shares(ko)
builds = re.findall(r"\d+", version)
if builds and int(builds[-1]) >= 72806:
    for page in pages:
        page["items"] = [
            item for item in page["items"]
            if not any(field.get("key") == "wizard_default_backup"
                       for field in item.get("subitems", []))
        ]
    # The modern port editor shares the same field names as the legacy page.
    port_source = (Path(sys.argv[1]) / "install_ports.js").read_text(encoding="utf-8")
    port_options = {"http": "@PORT_HTTP@", "ssh": "@PORT_SSH@",
                    "korean": ko, "occupied": sorted(occupied)}
    port_page = next(index for index, page in enumerate(pages)
                     if any(field.get("key") == "wizard_http_port"
                            for item in page.get("items", [])
                            for field in item.get("subitems", [])))
    pages[port_page] = {
        "custom_render_fn": port_source.replace("__PORT_OPTIONS__", json.dumps(port_options)),
        "custom_render_name": "forgejo_install_ports"
    }
    source = (Path(sys.argv[1]) / "backup_browser.js").read_text(encoding="utf-8")
    options = {"key": "wizard_default_backup", "initial": "@data/backups", "korean": ko}
    pages.insert(1, {"custom_render_fn": source.replace("__BACKUP_OPTIONS__", json.dumps(options)),
                     "custom_render_name": "forgejo_backup_browser"})
    admin_page = next(index for index, page in enumerate(pages)
                      if any(field.get("key") == "wizard_admin_password"
                             for item in page.get("items", [])
                             for field in item.get("subitems", [])))
    generator = (Path(sys.argv[1]) / "install_password.js").read_text(encoding="utf-8")
    location = (Path(sys.argv[1]) / "install_location.js").read_text(encoding="utf-8")
    options = {"ko": ko, "page": pages.pop(admin_page), "defaultShare": "@PKG_ID@",
               "fields": fields, "existing": existing}
    # One form owns the install mode and its conditional account requirements.
    pages[0] = {
        "custom_render_fn": generator.replace("__LOCATION_MIXIN__", location).replace(
            "__ADMIN_OPTIONS__", json.dumps(options)),
        "custom_render_name": "forgejo_install_admin"
    }
else:
    import html
    hint = "새 설치에만 적용합니다. 기존 설정은 유지됩니다." if ko else "New installations only. Existing settings are preserved."
    items = [{"desc": hint}]
    for field in fields:
        option = {"key": policy.PREFIX + field["key"], "desc": field["label"],
                  "defaultValue": field["initial"], "validator": {"allowBlank": False}}
        choices = field["options"]
        if choices:
            option.update({"editable": False, "store": list(choices.items())})
        items.append({"type": "combobox" if choices else "textfield", "subitems": [option]})
    for name, summary in existing.items():
        if summary:
            items.append({"desc": html.escape(name + " — " + " / ".join(summary))})
    pages.append({"step_title": "서비스와 접근 정책" if ko else "Service and access", "items": items})
print(json.dumps(pages, ensure_ascii=True))
PY
