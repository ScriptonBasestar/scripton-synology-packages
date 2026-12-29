"""Validate package inventory without depending on a YAML library."""

import argparse
import json
import re
import sys
from pathlib import Path

from spkbuild.manifest import load_package


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            sys.exit(f"duplicate catalog field: {key}")
        result[key] = value
    return result


def check():
    data = json.loads(Path("package-index.yaml").read_text(), object_pairs_hook=unique)
    indexed = {}
    for row in data["packages"]:
        name = row["name"].lower()
        if not re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", name) or name in indexed:
            sys.exit(f"invalid or duplicate product: {name}")
        indexed[name] = row
        folder = Path("packages") / name
        built = (folder / "package.toml").is_file()
        if row["status"] != ("implemented" if built else "planned"):
            sys.exit(f"{name}: status differs from manifest availability")
        if built:
            package = load_package(folder)
            if (row.get("verification_grade"), row.get("dsm_support")) != (
                package.verification_grade,
                package.dsm_support,
            ):
                sys.exit(f"{name}: verification grade or DSM support differs from manifest")
        elif "verification_grade" in row or "dsm_support" in row:
            sys.exit(f"{name}: planned packages have no verified grades")
        if not built and not row.get("blocker", "").strip():
            sys.exit(f"{name}: planned package needs a blocker")
        if folder.exists() or "path" in row:
            if row.get("path") != str(folder) or not folder.is_dir():
                sys.exit(f"{name}: invalid catalog path")
            for filename in ("AGENTS.md", "README.md"):
                if not (folder / filename).is_file():
                    sys.exit(f"{name}: missing {filename}")
    missing = {p.parent.name for p in Path("packages").glob("*/package.toml")} - indexed.keys()
    if missing:
        sys.exit(f"missing catalog entries: {sorted(missing)}")
    for name, row in indexed.items():
        peers = set()
        for kind, targets in row.get("integrations", {}).items():
            if kind not in ("required", "optional") or not isinstance(targets, list):
                sys.exit(f"{name}: invalid integration type")
            for peer in targets:
                if peer == name or peer in peers or peer not in indexed:
                    sys.exit(f"{name}: invalid integration {peer}")
                if (
                    row["status"] == "implemented"
                    and kind == "required"
                    and indexed[peer]["status"] != "implemented"
                ):
                    sys.exit(f"{name}: required integration unavailable: {peer}")
                peers.add(peer)
    return sorted(indexed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--names", action="store_true")
    names = check()
    if parser.parse_args().names:
        print(*names, sep="\n")
    else:
        print(f"ok: {len(names)} catalog entries")
