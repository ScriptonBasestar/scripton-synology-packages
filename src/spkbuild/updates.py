"""Detect upstream changes and bump channel versions in package.toml.

Policy: a channel follows new releases of its own major line automatically
(hotfixes and minor releases). A newer major is never applied; channels with
track = "latest" report it so a human can decide (port, data and upgrade
notes usually change with a major).

An apt upstream can also change underneath an unchanged version: a bundled
library or the Debian revision moves. That is shipped by bumping ``revision``.
"""

from __future__ import annotations

import json
import re
import tempfile
import urllib.request
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .apt import Candidate, Drift, find_drift, load_candidates
from .manifest import (
    AptUpstream,
    Channel,
    ManifestError,
    Package,
    ReleaseUpstream,
    load_package,
)
from .upstream import UpstreamError, entry_problems, read_lock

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
    # Changed bundled packages of the current version (apt); empty when patch is set,
    # because locking the new version resolves every package again.
    drift: tuple[Drift, ...] = ()
    # Why drift could not be checked: a newer release is only partly published
    # (apt). Nothing is applied for it; the run waits for the remaining packages.
    pending: tuple[str, ...] = ()
    runtime_patches: tuple[str, ...] = ()
    runtime_candidate: str | None = None
    review_candidate: str | None = None


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _major(version: str) -> int:
    return _version_key(version)[0]


def _get_json(url: str, *, timeout: int = _TIMEOUT_SECONDS) -> tuple[object, str | None]:
    request = urllib.request.Request(
        url, headers={"User-Agent": _USER_AGENT, "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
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
        raise UpstreamError(f"{pkg.name}: not a release upstream")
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
            review = patch if pkg.verification_grade == "B" else None
            updates.append(
                ChannelUpdate(
                    pkg.name,
                    ch.name,
                    ch.id,
                    ch.version,
                    None if review else patch,
                    major,
                    review_candidate=review,
                )
            )
    return updates


def apt_versions(up: AptUpstream, candidates: dict[str, list[Candidate]]) -> list[str]:
    """Releases that every versioned package offers on every arch, newest first.

    A release that is only partly published is not proposed yet.
    """
    offered = [
        {up.channel_version(c.version) for c in found if c.package == name}
        for found in candidates.values()
        for name in up.versioned_packages
    ]
    common = set.intersection(*offered)
    releases = (v for v in common if _RELEASE_VERSION_RE.fullmatch(v))
    return sorted(releases, key=_version_key, reverse=True)


def superseded(up: AptUpstream, version: str, candidates: dict[str, list[Candidate]]) -> list[str]:
    """Where a newer release of the same major has already replaced ``version``.

    The suites keep only the newest version of a package, so while a release is
    partly published some arch can no longer supply the current one. A version
    that is gone without such a successor, on any arch, is an error.
    """
    found: list[str] = []
    for arch, offered in candidates.items():
        for name in up.versioned_packages:
            releases = {up.channel_version(c.version) for c in offered if c.package == name}
            if version in releases:
                continue
            newer = [
                v
                for v in releases
                if _RELEASE_VERSION_RE.fullmatch(v)
                and _major(v) == _major(version)
                and _version_key(v) > _version_key(version)
            ]
            if not newer:
                raise UpstreamError(f"not published: {name} {version} ({arch})")
            found.append(f"{arch} {name} {max(newer, key=_version_key)}")
    return found


def plan_apt(pkg: Package) -> list[ChannelUpdate]:
    """Like plan, plus drift (or the reason to wait) for channels without a new release."""
    up = pkg.upstream
    if not isinstance(up, AptUpstream):
        raise UpstreamError(f"{pkg.name}: not an apt upstream")
    index_up = up
    probe = None
    if up.runtime_versions:
        names = set(up.versioned_packages)
        for version in up.runtime_versions:
            names.update(up.runtime(version).versioned_packages)
        # Only inspect the next major in the signed indexes. Never add it to a
        # lock, the default runtime, or an existing cluster without approval.
        if pkg.name == "postgresql":
            next_major = max(map(_major, up.runtime_versions)) + 1
            version = f"{next_major}.0"
            probe = replace(up, runtime_versions=(version,)).runtime(version)
            names.update(probe.versioned_packages)
        index_up = replace(up, versioned_packages=tuple(sorted(names)))
    with tempfile.TemporaryDirectory(prefix="spkbuild-apt-") as tmp:
        candidates = {arch: load_candidates(index_up, arch, Path(tmp)) for arch in pkg.arches}
    candidate = None
    if probe:
        candidate = next(
            (v for v in apt_versions(probe, candidates) if _major(v) == next_major), None
        )
    planned = {u.channel: u for u in plan(pkg, apt_versions(up, candidates))}
    lock = read_lock(pkg)
    updates: list[ChannelUpdate] = []
    for ch in pkg.channels.values():
        update = planned.get(ch.name)
        if up.runtime_versions:
            latest = {}
            for version in up.runtime_versions:
                major = _major(version)
                if major not in latest or _version_key(version) > _version_key(latest[major]):
                    latest[major] = version
            patches = []
            for major, current in latest.items():
                versions = apt_versions(up.runtime(current), candidates)
                patches.extend(
                    v
                    for v in versions
                    if _major(v) == major and _version_key(v) > _version_key(current)
                )
            newest = tuple(
                sorted(
                    {
                        max((v for v in patches if _major(v) == major), key=_version_key)
                        for major in latest
                        if any(_major(v) == major for v in patches)
                    },
                    key=_version_key,
                )
            )
            if newest:
                update = replace(
                    update or ChannelUpdate(pkg.name, ch.name, ch.id, ch.version, None, None),
                    runtime_patches=newest,
                )
        if update is None or update.patch is None:
            locked = {arch: lock.get(ch.version, {}).get(arch, ()) for arch in pkg.arches}
            for arch, entries in locked.items():
                if not entries or entry_problems(pkg, ch.version, arch, entries):
                    raise UpstreamError(
                        f"{pkg.name}: {ch.version}/{arch} lock does not match the manifest; "
                        f"run 'make lock PKG={pkg.name}'"
                    )
            # A rebuild resolves every arch again, so it is impossible while any
            # arch has already dropped the current version.
            pending = superseded(up, ch.version, candidates)
            drift: list[Drift] = []
            if not pending:
                for arch, entries in locked.items():
                    drift.extend(find_drift(up, ch.version, arch, entries, candidates[arch]))
            if drift or pending:
                base = update or ChannelUpdate(pkg.name, ch.name, ch.id, ch.version, None, None)
                update = replace(base, drift=tuple(drift), pending=tuple(pending))
        if candidate:
            base = update or ChannelUpdate(pkg.name, ch.name, ch.id, ch.version, None, None)
            update = replace(base, runtime_candidate=candidate)
        if update is not None:
            updates.append(update)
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


def _edit_channel(
    pkg: Package, ch: Channel, version: str, revision: int, changelog: str
) -> Package:
    """Rewrite a channel's version, revision and changelog lines.

    Edits package.toml as text so comments and layout survive, then reloads the
    manifest to prove the edit produced exactly the intended values.
    """
    path = pkg.root / "package.toml"
    text = path.read_text(encoding="utf-8")
    start, end = _channel_section(text, ch)
    section = text[start:end]
    section = _replace_once(
        section, rf'^version = "{re.escape(ch.version)}"$', f'version = "{version}"', "version"
    )
    section = _replace_once(section, r"^revision = \d+$", f"revision = {revision}", "revision")
    section = _replace_once(
        section, r'^changelog = ".*"$', f'changelog = "{changelog}"', "changelog"
    )
    path.write_text(text[:start] + section + text[end:], encoding="utf-8")

    reloaded = load_package(pkg.root)
    got = reloaded.channels[ch.name]
    if (got.version, got.revision, got.changelog) != (version, revision, changelog):
        raise ManifestError(f"{path}: edit of channel '{ch.name}' did not apply cleanly")
    return reloaded


def apply_version(pkg: Package, channel: str, version: str) -> Package:
    """Advance the upstream version without resetting an independent SPK release line."""
    if pkg.verification_grade == "B":
        raise ManifestError(f"{pkg.name}: new B version requires new approvals")
    ch = pkg.channels[channel]
    changelog = ch.changelog.replace(ch.version, version)
    if changelog == ch.changelog:
        changelog = f"{pkg.name} {version}."
    revision = ch.revision + 1 if ch.package_version else 1
    return _edit_channel(pkg, ch, version, revision, changelog)


def apply_revision(pkg: Package, channel: str, drift: tuple[Drift, ...]) -> Package:
    """Bump a channel's revision so that changed bundled packages get released."""
    ch = pkg.channels[channel]
    names = ", ".join(sorted({d.package for d in drift}))
    # No version in this text: apply_version must not carry it over to a new release.
    return _edit_channel(
        pkg, ch, ch.version, ch.revision + 1, f"Updated bundled packages: {names}."
    )


def apply_runtime_patches(
    pkg: Package, channel: str, versions: tuple[str, ...], bump: bool
) -> Package:
    """Add new minors without removing any already published runtime."""
    up = pkg.upstream
    if not isinstance(up, AptUpstream) or not up.runtime_versions:
        raise ManifestError("runtime updates require a runtime-enabled apt package")
    all_versions = sorted(set(up.runtime_versions) | set(versions), key=_version_key)
    path = pkg.root / "package.toml"
    text = path.read_text(encoding="utf-8")
    value = ", ".join(f'"{version}"' for version in all_versions)
    text = _replace_once(
        text, r"^runtime_versions = \[.*\]$", f"runtime_versions = [{value}]", "runtime_versions"
    )
    path.write_text(text, encoding="utf-8")
    pkg = load_package(pkg.root)
    if bump:
        ch = pkg.channels[channel]
        pkg = _edit_channel(
            pkg, ch, ch.version, ch.revision + 1, "PostgreSQL 런타임 마이너 버전을 추가했습니다."
        )
    return pkg


def write_report(path: Path, updates: list[ChannelUpdate]) -> None:
    path.write_text(json.dumps([asdict(u) for u in updates], indent=2) + "\n", encoding="utf-8")
