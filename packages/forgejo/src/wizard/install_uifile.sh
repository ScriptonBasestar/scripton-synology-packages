#!/bin/sh
set -eu
exec /usr/bin/python3 -I - "$(dirname "$0")" >"${SYNOPKG_TEMP_LOGFILE}" <<'PY'
import json
import os
import re
import sys
from pathlib import Path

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
            if field.get("key") in ("wizard_share_name", "wizard_default_backup"):
                field.pop("store", None)
                field["api_store"] = shares_api
                field["displayField"] = "name"
                field["valueField"] = "name" if field["key"] == "wizard_share_name" else "real_path"
                field["autoSelect"] = False
                field["forceSelection"] = False
                if field["key"] == "wizard_default_backup":
                    field["emptyText"] = "/volume1/backups/forgejo"
# DSM 7.2.2 introduced the custom Vue wizard renderer. Keep the legacy
# editable field on older systems or if DSM does not supply a build number.
version = os.environ.get("SYNOPKG_DSM_VERSION_BUILD", "")
if not version:
    try:
        match = re.search(r'^buildnumber="?(\d+)"?$', Path("/etc.defaults/VERSION").read_text(), re.M)
        version = match.group(1) if match else ""
    except OSError:
        pass
builds = re.findall(r"\d+", version)
if builds and int(builds[-1]) >= 72806:
    for page in pages:
        page["items"] = [
            item for item in page["items"]
            if not any(field.get("key") == "wizard_default_backup"
                       for field in item.get("subitems", []))
        ]
    source = (Path(sys.argv[1]) / "backup_browser.js").read_text(encoding="utf-8")
    options = {"key": "wizard_default_backup", "initial": "", "korean": ko}
    pages.insert(1, {"custom_render_fn": source.replace("__BACKUP_OPTIONS__", json.dumps(options)),
                     "custom_render_name": "forgejo_backup_browser"})
print(json.dumps(pages, ensure_ascii=True))
PY
