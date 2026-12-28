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
versions = set("@PG_RUNTIME_VERSIONS@".split())
versions.add("@UPSTREAM_VERSION@")
ordered = sorted(versions, key=lambda value: tuple(map(int, value.split("."))))
latest = {version.split(".")[0]: version for version in ordered}
support = {"15": "2027-11-11", "16": "2028-11-09", "17": "2029-11-08",
           "18": "2030-11-14", "19": "2031-11-19"}
for page in pages:
    for item in page.get("items", []):
        for field in item.get("subitems", []):
            if field.get("key") == "wizard_pg_runtime":
                field["store"] = []
                for major in sorted(latest, key=int, reverse=True):
                    label = ("PostgreSQL " + major + " · "
                             + ("최신 추적" if ko else "latest in major")
                             + " (" + latest[major] + ")")
                    if major in support:
                        label += " · " + ("지원 종료 " if ko else "EOL ") + support[major]
                    field["store"].append(["major:" + major, label])
                    for version in reversed([value for value in ordered if value.split(".")[0] == major]):
                        field["store"].append(["pin:" + version, version + " · " +
                                               ("정확한 버전 고정" if ko else "pin exact version")])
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
    options = {"korean": ko, "defaultShare": "scripton-postgresql"}
    pages[0] = {"custom_render_fn": script.replace("__LOCATION_OPTIONS__", json.dumps(options)),
                "custom_render_name": "postgresql_install_location"}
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
