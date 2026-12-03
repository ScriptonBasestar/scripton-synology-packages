#!/bin/sh
set -eu
exec /usr/bin/python3 -I - "$(dirname "$0")" >"${SYNOPKG_TEMP_LOGFILE}" <<'PY'
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ko = os.environ.get("SYNOPKG_DSM_LANGUAGE") == "krn"
source = "install_options_krn" if ko else "install_options"
with (Path(sys.argv[1]) / source).open(encoding="utf-8") as stream:
    pages = json.load(stream)

# synoshare enumerates actual DSM shares rather than arbitrary volume directories.
choices = []
try:
    output = subprocess.run(["/usr/syno/sbin/synoshare", "--enum"], capture_output=True,
                            text=True, timeout=5, check=True).stdout.splitlines()
    for name in output[4:]:
        name = name.strip()
        if not re.fullmatch(r"[\w _-]+", name):
            continue
        try:
            resolved = subprocess.run(["/usr/syno/sbin/synoshare", "--get-real-path", name],
                                      capture_output=True, text=True, timeout=5, check=True).stdout.strip()
        except subprocess.CalledProcessError:
            mapping = subprocess.run(["/usr/syno/sbin/synoshare", "--getmap", name],
                                     capture_output=True, text=True, timeout=5, check=True).stdout
            found = re.search(r"\[(/volume[0-9]+/[^\]\n]+)\]", mapping)
            resolved = found.group(1) if found else ""
        path = Path(resolved)
        if (path.is_absolute() and len(path.parts) == 3
                and re.fullmatch(r"volume[0-9]+", path.parts[1])
                and path.name == name and path.is_dir()):
            choices.append((name, str(path)))
except (OSError, subprocess.SubprocessError):
    pass

for page in pages:
    for item in page["items"]:
        for field in item.get("subitems", []):
            if field.get("key") == "wizard_share_name":
                field["store"] = [[name, name] for name, _ in choices]
                if not any(row[0] == "@PKG_ID@" for row in field["store"]):
                    field["store"].insert(0, ["@PKG_ID@", "@PKG_ID@"])
            elif field.get("key") == "wizard_default_backup":
                field["store"] = [[path, path] for _, path in choices]
print(json.dumps(pages, ensure_ascii=True))
PY
