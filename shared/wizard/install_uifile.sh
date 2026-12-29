#!/bin/sh
set -eu
exec /usr/bin/python3 -I - "$(dirname "$0")" >"${SYNOPKG_TEMP_LOGFILE}" <<'PY'
import json
import os
import re
import sys
from pathlib import Path

directory = Path(sys.argv[1])
ko = os.environ.get("SYNOPKG_DSM_LANGUAGE") == "krn"
options = "install_options_krn" if ko else "install_options"
pages = json.loads((directory / options).read_text(encoding="utf-8"))
version = os.environ.get("SYNOPKG_DSM_VERSION_BUILD", "")
if not version:
    try:
        match = re.search(r'^buildnumber="?(\d+)"?$', Path("/etc.defaults/VERSION").read_text(), re.M)
        version = match.group(1) if match else ""
    except OSError:
        pass
builds = re.findall(r"\d+", version)
if builds and int(builds[-1]) >= 72806:
    source = (directory / "install_form.js").read_text(encoding="utf-8")
    context = json.dumps({"pages": pages, "ko": ko}, ensure_ascii=True)
    pages = [{"custom_render_fn": source.replace("__INSTALL_OPTIONS__", context),
              "custom_render_name": "scripton_install_form"}]
else:
    for page in pages:
        for item in page["items"]:
            for field in item.get("subitems", []):
                if field["key"] == "wizard_share_name":
                    item["type"] = "combobox"
                    field.update(editable=True, forceSelection=False, autoSelect=False,
                                 displayField="name", valueField="name",
                                 api_store={"api": "SYNO.FileStation.List", "method": "list_share",
                                            "version": 2, "root": "shares", "fields": ["name"]})
print(json.dumps(pages, ensure_ascii=True))
PY
