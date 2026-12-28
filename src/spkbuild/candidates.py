"""Read-only inventory of planned products. No release asset is trusted or downloaded."""

from __future__ import annotations

import json
import lzma
import re
import tempfile
import zlib
from http.client import HTTPException
from pathlib import Path

from .apt import _candidates, _source_keyring, _suite_index
from .apt_manifest import AptSource, SigningKey
from .manifest import ManifestError
from .updates import _get_json
from .upstream import UpstreamError

_REPO = re.compile(
    r"https://(github\.com|codeberg\.org)/([A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*)"
)
_ABS = "https://advplyr.github.io/audiobookshelf-ppa"
_ARCHES = {"x86_64": "amd64", "aarch64": "arm64"}


def planned(root: Path, package: str | None = None) -> list[dict]:
    try:
        rows = json.loads((root / "package-index.yaml").read_text(encoding="utf-8"))["packages"]
        selected = []
        for row in rows:
            if row["status"] != "planned":
                continue
            name = row["name"].lower()
            if package and package.lower() != name:
                continue
            url = row["upstream"]
            if not (_REPO.fullmatch(url) or (name == "audiobookshelf" and url == _ABS)):
                raise ManifestError(f"{name}: unsupported candidate upstream")
            selected.append({"name": name, "upstream": url, "blocker": row["blocker"]})
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ManifestError(f"invalid package-index.yaml: {exc}") from exc
    if package and not selected:
        raise ManifestError(f"{package}: expected a planned product in package-index.yaml")
    return selected


def _audiobookshelf() -> dict:
    # Verify the flat index with the observed publisher key. No .deb is fetched.
    source = AptSource(
        name="audiobookshelf",
        url=_ABS,
        suites=("stable",),
        component=None,
        signing_keys=(SigningKey("2A66FC9BBA2B1B660B23377EACCE5827FEB85B22", _ABS + "/KEY.gpg"),),
        archive_url=_ABS + "/{asset}",
        source_page="https://github.com/advplyr/audiobookshelf/tree/v{source_version}",
    )
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        with _source_keyring(source, tmp) as home:
            text, signer = _suite_index(source, "stable", "amd64", home, tmp)
    versions = {}
    for arch, debarch in _ARCHES.items():
        entries = _candidates(source.name, text, {source.name}, debarch, signer, "")
        versions[arch] = sorted({entry.version for entry in entries})
    return {"signed_index": signer, "versions": versions}


def _release(row: dict) -> dict:
    host, repo = _REPO.fullmatch(row["upstream"]).groups()
    api = "https://api.github.com" if host == "github.com" else "https://codeberg.org/api/v1"
    release, _ = _get_json(f"{api}/repos/{repo}/releases/latest", timeout=15)
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        raise UpstreamError("expected a published stable release")
    tag, assets = release.get("tag_name"), release.get("assets")
    if not isinstance(tag, str) or not tag or not isinstance(assets, list):
        raise UpstreamError("missing release tag or asset list")
    names = set()
    for asset in assets:
        if not isinstance(asset, dict) or not isinstance(asset.get("name"), str):
            raise UpstreamError("invalid release asset")
        names.add(asset["name"])
    files = {}
    for arch, alias in _ARCHES.items():
        pattern = re.compile(rf"(?:^|[-_.])(?:{alias}|{arch})(?:$|[-_.])", re.I)
        files[arch] = sorted(
            n
            for n in names
            if pattern.search(n)
            and "linux" in n.lower()
            and not n.lower().endswith((".asc", ".sig", ".sha256", ".txt", ".sha512"))
            and not (
                row["name"] == "victorialogs"
                and (not n.startswith("victoria-logs-") or "enterprise" in n)
            )
        )
    return {
        "tag": tag,
        "asset_count": len(names),
        "linux_files": files,
        "signature_files": sorted(n for n in names if n.lower().endswith((".asc", ".sig"))),
        "immutable": release.get("immutable"),
    }


def inspect(row: dict) -> dict:
    try:
        return _audiobookshelf() if row["upstream"] == _ABS else _release(row)
    except (
        UpstreamError,
        OSError,
        ValueError,
        EOFError,
        HTTPException,
        lzma.LZMAError,
        zlib.error,
    ) as exc:
        return {"error": str(exc)}


def describe(row: dict) -> str:
    lines = [f"{row['name']}  {row['upstream']}", f"  {row['blocker']}"]
    if "error" in row:
        lines.append(f"  조회 실패: {row['error']}")
    elif "signed_index" in row:
        lines.append(f"  apt 색인 서명: {row['signed_index']}")
        for arch, versions in row["versions"].items():
            lines.append(f"  {arch}: {', '.join(versions) or '없음'}")
    elif "tag" in row:
        lines.append(f"  {row['tag']} · 첨부 {row['asset_count']}개 · 파일명 기준, 서명 미검증")
        immutable = row["immutable"]
        state = ("예" if immutable else "아니요") if isinstance(immutable, bool) else "알 수 없음"
        lines.append(f"  릴리스 변경 잠금(immutable): {state}")
        for arch, names in row["linux_files"].items():
            lines.append(f"  {arch}: {', '.join(names) or '일치 없음'}")
        lines.append(f"  .asc/.sig: {', '.join(row['signature_files']) or '없음'}")
    return "\n".join("".join(c if c.isprintable() else " " for c in line) for line in lines)
