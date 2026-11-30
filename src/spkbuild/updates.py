"""Detect upstream releases and bump channel versions in package.toml.

Policy: a channel follows new releases of its own major line automatically
(hotfixes and minor releases). A newer major is never applied; channels with
track = "latest" report it so a human can decide (port, data and upgrade
notes usually change with a major).
"""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

from .manifest import Channel, ManifestError, Package, ReleaseUpstream, load_package
from .upstream import UpstreamError

_TIMEOUT_SECONDS = 60
_USER_AGENT = "spkbuild (scripton-synology-packages)"
_PAGE_SIZE = 50
_MAX_PAGES = 20
_RELEASE_VERSION_RE = re.compile(r"\d+(\.\d+){1,3}")
_NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


@dataclass(frozen=True)
class ChannelUpdate:
    package: str
    channel: str
    id: str
    current: str
    # Newest release of the current major line, when newer than current.
    patch: str | None
    # Newest release of a higher major line, reported for track = "latest".
    major: str | None


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _major(version: str) -> int:
    return _version_key(version)[0]


def _get_json(url: str) -> tuple[object, str | None]:
    request = urllib.request.Request(
        url, headers={"User-Agent": _USER_AGENT, "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as resp:
            body = json.load(resp)
            link = resp.headers.get("Link")
    except (OSError, ValueError) as exc:
        raise UpstreamError(f"release list failed: {url}: {exc}") from exc
    match = _NEXT_LINK_RE.search(link or "")
    return body, match.group(1) if match else None


def release_versions(pkg: Package) -> list[str]:
    """Published (non-draft, non-prerelease) upstream versions, newest first.

    The API lists releases newest first, so paging stops once every channel's
    current version has been seen: older releases cannot be updates.
    """
    up = pkg.upstream
    if not isinstance(up, ReleaseUpstream):
        raise UpstreamError(f"{pkg.name}: update checks for apt upstreams are not implemented yet")
    prefix, _, suffix = up.tag_format.partition("{version}")
    wanted = {ch.version for ch in pkg.channels.values()}
    versions: list[str] = []
    sep = "&" if "?" in up.releases_api else "?"
    url: str | None = f"{up.releases_api}{sep}limit={_PAGE_SIZE}&per_page={_PAGE_SIZE}&page=1"
    pages = 0
    while url is not None and wanted - set(versions):
        pages += 1
        if pages > _MAX_PAGES:
            raise UpstreamError(
                f"{pkg.name}: current versions {sorted(wanted - set(versions))} not found "
                f"in the newest {_MAX_PAGES * _PAGE_SIZE} releases of {up.releases_api}"
            )
        body, url = _get_json(url)
        if not isinstance(body, list):
            raise UpstreamError(f"{up.releases_api}: expected a JSON list of releases")
        if not body:
            break
        for release in body:
            if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
                continue
            tag = release.get("tag_name")
            if not isinstance(tag, str) or not (tag.startswith(prefix) and tag.endswith(suffix)):
                continue
            version = tag[len(prefix) : len(tag) - len(suffix)]
            if _RELEASE_VERSION_RE.fullmatch(version):
                versions.append(version)
    missing = wanted - set(versions)
    if missing:
        raise UpstreamError(f"{pkg.name}: current versions {sorted(missing)} are not published")
    return sorted(set(versions), key=_version_key, reverse=True)


def plan(pkg: Package, versions: list[str]) -> list[ChannelUpdate]:
    """Channels with a newer release of their major line or (track=latest) a newer major."""
    updates: list[ChannelUpdate] = []
    for ch in pkg.channels.values():
        current = _version_key(ch.version)
        newer = [v for v in versions if _version_key(v) > current]
        patch = next((v for v in newer if _major(v) == _major(ch.version)), None)
        major = None
        if ch.track == "latest":
            major = next((v for v in newer if _major(v) > _major(ch.version)), None)
        if patch or major:
            updates.append(ChannelUpdate(pkg.name, ch.name, ch.id, ch.version, patch, major))
    return updates


def _channel_section(text: str, ch: Channel) -> tuple[int, int]:
    header = re.search(rf"^\[channels\.{re.escape(ch.name)}\][ \t]*$", text, re.MULTILINE)
    if header is None:
        raise ManifestError(f"[channels.{ch.name}] header not found (inline tables unsupported)")
    following = re.compile(r"^\[", re.MULTILINE).search(text, header.end())
    return header.end(), following.start() if following else len(text)


def _replace_once(section: str, pattern: str, repl: str, what: str) -> str:
    result, count = re.subn(pattern, repl, section, flags=re.MULTILINE)
    if count != 1:
        raise ManifestError(f"expected exactly one {what} line, found {count}")
    return result


def apply_version(pkg: Package, channel: str, version: str) -> Package:
    """Set a channel's upstream version, reset its revision and refresh the changelog.

    Edits package.toml as text so comments and layout survive, then reloads the
    manifest to prove the edit produced exactly the intended values.
    """
    ch = pkg.channels[channel]
    path = pkg.root / "package.toml"
    text = path.read_text(encoding="utf-8")
    start, end = _channel_section(text, ch)
    section = text[start:end]
    section = _replace_once(
        section, rf'^version = "{re.escape(ch.version)}"$', f'version = "{version}"', "version"
    )
    section = _replace_once(section, r"^revision = \d+$", "revision = 1", "revision")
    changelog = ch.changelog.replace(ch.version, version)
    if changelog == ch.changelog:
        changelog = f"{pkg.name} {version}."
    section = _replace_once(
        section, r'^changelog = ".*"$', f'changelog = "{changelog}"', "changelog"
    )
    path.write_text(text[:start] + section + text[end:], encoding="utf-8")

    reloaded = load_package(pkg.root)
    got = reloaded.channels[channel]
    if (got.version, got.revision, got.changelog) != (version, 1, changelog):
        raise ManifestError(f"{path}: version edit for channel '{channel}' did not apply cleanly")
    return reloaded


def write_report(path: Path, updates: list[ChannelUpdate]) -> None:
    path.write_text(json.dumps([asdict(u) for u in updates], indent=2) + "\n", encoding="utf-8")
