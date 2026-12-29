"""Generate the static DSM Package Center source (GitHub Pages).

Layout written to the output directory:
  <arch>/index.json      {"packages": [...]} for one DSM arch
  icons/<id>-<size>.png  thumbnails referenced by the entries
  index.html             human landing page (copied from pages/)

A static host cannot filter by the arch DSM sends with its request, so each
arch gets its own index and users register the URL matching `uname -m`.
Entries follow the shape SynoCommunity spkrepo serves
(spkrepo/domain/catalog.py build_entry_data).

Every entry describes the released SPK itself: md5 and size are computed from
its bytes, and metadata and icons are read from its INFO and icon members. A
rebuild would differ (SOURCE_DATE_EPOCH is the HEAD commit time), and the
manifest at HEAD may hold unreleased packaging changes.
"""

from __future__ import annotations

import json
import re
import shutil
import tarfile
from pathlib import Path

from .assemble import AssembleError, md5_file, spk_filename
from .manifest import Channel, Package
from .policy import describe, graph, pkg_deps

# SPK member -> thumbnail size it is published as.
_ICON_MEMBERS = {"PACKAGE_ICON.PNG": 64, "PACKAGE_ICON_256.PNG": 256}
_INFO_LINE_RE = re.compile(r'^([a-z_]+)="([^"]*)"$')


def release_asset_url(repo: str, ch: Channel, filename: str) -> str:
    return f"https://github.com/{repo}/releases/download/{ch.release_tag}/{filename}"


def _member(spk: Path, name: str, *, absent_ok: bool = False) -> bytes:
    try:
        with tarfile.open(spk, mode="r:") as tar:
            members = [item for item in tar if item.name == name]
            if not members and absent_ok:
                return b""
            if len(members) != 1 or not members[0].isfile() or members[0].size == 0:
                raise AssembleError(f"{spk.name}: expected one nonempty regular {name}")
            fh = tar.extractfile(members[0])
            if fh is None:
                raise AssembleError(f"{spk.name}: {name} is not a regular file")
            return fh.read()
    except KeyError as exc:
        raise AssembleError(f"{spk.name}: missing {name}") from exc
    except tarfile.TarError as exc:
        raise AssembleError(f"{spk.name}: not a readable SPK: {exc}") from exc


def read_info(spk: Path) -> dict[str, str]:
    info: dict[str, str] = {}
    for line in _member(spk, "INFO").decode("utf-8").splitlines():
        match = _INFO_LINE_RE.fullmatch(line)
        if match is None:
            raise AssembleError(f"{spk.name}: malformed INFO line {line!r}")
        info[match.group(1)] = match.group(2)
    return info


def catalog_entry(info: dict[str, str], spk: Path, link: str, icon_base: str) -> dict[str, object]:
    retina = f"{icon_base}-256.png"
    try:
        # Every package ships a LICENSE and an install wizard, so DSM must show both:
        # no quiet install, upgrade or start (spkrepo derive_quick_flags).
        return {
            "package": info["package"],
            "version": info["version"],
            "dname": info["displayname"],
            "desc": info["description"],
            "link": link,
            "md5": md5_file(spk),
            "size": spk.stat().st_size,
            "thumbnail": [f"{icon_base}-64.png"],
            "thumbnail_retina": [retina, retina],
            "snapshot": [],
            "qinst": False,
            "qupgrade": False,
            "qstart": False,
            "startable": info["startable"],
            "deppkgs": info.get("install_dep_packages") or None,
            "conflictpkgs": None,
            "changelog": info["changelog"],
            "maintainer": info["maintainer"],
            "maintainer_url": info["maintainer_url"],
            "distributor": info["distributor"],
            "distributor_url": info["distributor_url"],
        }
    except KeyError as exc:
        raise AssembleError(f"{spk.name}: INFO lacks {exc}") from exc


def write_catalog(
    repo_root: Path,
    packages: list[Package],
    dist: Path,
    repo: str,
    site_url: str,
    out: Path,
) -> list[Path]:
    """Write the package source into out (which must not exist); return the indexes."""
    site_url = site_url.rstrip("/")
    if not site_url.startswith("https://"):
        raise AssembleError(f"site url must use https: '{site_url}'")
    if out.exists():
        raise AssembleError(f"{out}: output directory already exists")
    landing = repo_root / "pages" / "index.html"
    if not landing.is_file():
        raise AssembleError(f"{landing}: landing page is missing")

    graph(packages)
    compatibility = []
    by_arch: dict[str, list[dict[str, object]]] = {}
    icons: dict[Path, bytes] = {}
    for pkg in packages:
        for ch in pkg.channels.values():
            for arch in pkg.arches:
                name = spk_filename(pkg, ch, arch)
                spk = dist / name
                if not spk.is_file():
                    raise AssembleError(f"{spk}: released SPK is missing ({ch.release_tag})")
                info = read_info(spk)
                expected = {"package": ch.id, "version": ch.spk_version, "arch": arch}
                actual = {key: info.get(key) for key in expected}
                if actual != expected:
                    raise AssembleError(f"{name}: INFO {actual} does not match {expected}")
                if info.get("install_dep_packages", "") != ":".join(pkg.install_dep_packages):
                    raise AssembleError(f"{name}: released INFO dependencies do not match manifest")
                if info.get("os_min_ver") != pkg.os_min_ver:
                    raise AssembleError(f"{name}: released minimum DSM version differs")
                if _member(spk, "PKG_DEPS", absent_ok=True) != pkg_deps(pkg.dependencies):
                    raise AssembleError(f"{name}: released PKG_DEPS does not match manifest")
                # Icons are identical across arches; any release's copy will do.
                for member, size in _ICON_MEMBERS.items():
                    icons.setdefault(out / "icons" / f"{ch.id}-{size}.png", _member(spk, member))
                link = release_asset_url(repo, ch, name)
                entry = catalog_entry(info, spk, link, f"{site_url}/icons/{ch.id}")
                entry["desc"] = f"[{pkg.grade_label}] {entry['desc']}"
                by_arch.setdefault(arch, []).append(entry)
                compatibility.append(
                    {
                        "id": ch.id,
                        "channel": ch.name,
                        "version": ch.spk_version,
                        "arch": arch,
                        "os_min_ver": info["os_min_ver"],
                        "link": link,
                        "verification_grade": pkg.verification_grade,
                        "dsm_support": pkg.dsm_support,
                        "dsm_support_url": pkg.dsm_support_url,
                        "unverified": arch in pkg.unverified_arches,
                        "policy": describe(pkg),
                    }
                )

    written: list[Path] = []
    for arch, entries in sorted(by_arch.items()):
        index = out / arch / "index.json"
        index.parent.mkdir(parents=True)
        index.write_text(json.dumps({"packages": entries}, indent=2) + "\n", encoding="utf-8")
        written.append(index)
    sidecar = out / "compatibility.json"
    sidecar.write_text(
        json.dumps({"schema": 1, "packages": compatibility}, indent=2) + "\n", encoding="utf-8"
    )
    written.append(sidecar)
    for dest, data in icons.items():
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    shutil.copyfile(landing, out / "index.html")
    return written
