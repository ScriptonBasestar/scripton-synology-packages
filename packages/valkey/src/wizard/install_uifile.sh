#!/bin/sh
set -eu
exec /usr/bin/python3 -I - "$(dirname "$0")" >"${SYNOPKG_TEMP_LOGFILE}" <<'PY'
import json
import os
import re
import sys
from pathlib import Path

ko = os.environ.get("SYNOPKG_DSM_LANGUAGE") == "krn"
template = "install_options_krn" if ko else "install_options"
with (Path(sys.argv[1]) / template).open(encoding="utf-8") as stream:
    pages = json.load(stream)
version = os.environ.get("SYNOPKG_DSM_VERSION_BUILD", "")
if not version:
    try:
        match = re.search(r'^buildnumber="?(\d+)"?$', Path("/etc.defaults/VERSION").read_text(), re.M)
        version = match.group(1) if match else ""
    except OSError:
        pass
builds = re.findall(r"\d+", version)
if builds and int(builds[-1]) >= 72806:
    script = (Path(sys.argv[1]) / "install_location.js").read_text(encoding="utf-8")
    options = {"korean": ko, "defaultShare": "@PKG_ID@"}
    pages[0] = {"custom_render_fn": script.replace("__LOCATION_OPTIONS__", json.dumps(options)),
                "custom_render_name": "valkey_install_location"}
else:
    for item in pages[0]["items"]:
        for field in item.get("subitems", []):
            if field["key"] == "wizard_share_name":
                item["type"] = "combobox"
                field.update(editable=True, forceSelection=False, autoSelect=False,
                             displayField="name", valueField="name",
                             api_store={"api": "SYNO.FileStation.List", "method": "list_share",
                                        "version": 2, "root": "shares", "fields": ["name"]})
print(json.dumps(pages, ensure_ascii=True))
PY
