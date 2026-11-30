"""Load and validate packages/<name>/package.toml manifests.

Validation is strict: unknown keys, wrong types and malformed values raise
ManifestError so typos never silently change a package.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
SUPPORTED_ARCHES = ("x86_64", "aarch64")
SUPPORTED_COMPRESSION = ("xz", "none")
SUPPORTED_UPSTREAM_KINDS = ("release", "apt")
# How a channel follows upstream: "latest" also reports newer major versions,
# "major" stays on its major line silently (e.g. an LTS line).
SUPPORTED_TRACKS = ("latest", "major")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_VERSION_RE = re.compile(r"^\d+(\.\d+)*$")
_DSM_VERSION_RE = re.compile(r"^\d+\.\d+-\d+$")
_PORT_NAME_RE = re.compile(r"^[a-z][a-z0-9]*$")
_VAR_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_FPR_RE = re.compile(r"^[0-9A-F]{40}$")
_DEB_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
_GLIBC_VERSION_RE = re.compile(r"^\d+\.\d+$")
_HTTPS_RE = re.compile(r"^https://[^\s]+$")
_ARCHIVE_FIELDS = ("{filename}", "{sha1}")
# INFO values are written as key="value"; these characters would break the format.
_INFO_UNSAFE_RE = re.compile(r'["\n\r\\]')


class ManifestError(Exception):
    """A package manifest is missing, malformed or inconsistent."""


@dataclass(frozen=True)
class ReleaseUpstream:
    """One signed binary per arch, published as a versioned release."""

    url: str
    compression: str
    signature_suffix: str
    checksum_suffix: str
    signing_key_fpr: str
    signing_key_url: str
    install_as: str
    assets: dict[str, str]
    releases_api: str
    tag_format: str
    source_url: str

    def asset_name(self, arch: str, version: str) -> str:
        return self.assets[arch].format(version=version)

    def asset_url(self, arch: str, version: str) -> str:
        return self.url.format(version=version, asset=self.asset_name(arch, version))

    def source(self, version: str) -> str:
        return self.source_url.format(version=version)


@dataclass(frozen=True)
class SigningKey:
    fpr: str
    url: str


@dataclass(frozen=True)
class AptSource:
    """One apt repository: where it lives and which primary keys may sign it."""

    name: str
    url: str
    suites: tuple[str, ...]
    component: str
    signing_keys: tuple[SigningKey, ...]
    # Durable download fallback for pool files the repository later drops.
    archive_url: str

    @property
    def pinned_fprs(self) -> frozenset[str]:
        return frozenset(key.fpr for key in self.signing_keys)


@dataclass(frozen=True)
class AptUpstream:
    """An explicit set of Debian packages pinned through signed repository metadata."""

    sources: dict[str, AptSource]
    # Packages whose upstream version must equal the channel version; the first
    # one also defines which upstream releases exist.
    versioned_source: str
    versioned_packages: tuple[str, ...]
    # Shared libraries and data: the highest version across these sources.
    library_sources: tuple[str, ...]
    library_packages: tuple[str, ...]
    arch_map: dict[str, str]
    # DSM provides these; every other needed library must be in the payload.
    host_glibc: str
    host_libs: tuple[str, ...]
    # Glob patterns (``*`` stays within one path segment, ``**`` does not).
    payload: tuple[str, ...]
    source_url: str

    @property
    def package_names(self) -> tuple[str, ...]:
        return self.versioned_packages + self.library_packages

    def allowed_sources(self, package: str) -> tuple[str, ...]:
        if package in self.versioned_packages:
            return (self.versioned_source,)
        return self.library_sources

    def source(self, version: str) -> str:
        return self.source_url.format(version=version)


Upstream = ReleaseUpstream | AptUpstream


@dataclass(frozen=True)
class Channel:
    name: str
    id: str
    displayname: str
    version: str
    revision: int
    track: str
    changelog: str
    admin_port: str | None  # None: no web UI, so no DSM shortcut
    ports: dict[str, int]
    vars: dict[str, str]

    @property
    def spk_version(self) -> str:
        return f"{self.version}-{self.revision}"

    @property
    def release_tag(self) -> str:
        """GitHub release tag; published tags are never rebuilt."""
        return f"{self.id}-v{self.spk_version}"


@dataclass(frozen=True)
class Package:
    name: str
    root: Path
    description: str
    description_krn: str
    maintainer: str
    maintainer_url: str
    support_url: str
    helpurl: str
    license: str
    os_min_ver: str
    arches: tuple[str, ...]
    install_dep_packages: tuple[str, ...]
    upstream: Upstream
    channels: dict[str, Channel]

    @property
    def src_dir(self) -> Path:
        return self.root / "src"

    @property
    def lock_path(self) -> Path:
        return self.root / "upstream.lock.json"

    @property
    def license_path(self) -> Path:
        return self.root / "LICENSE"


class _Table:
    """Typed accessor over one TOML table that tracks consumed keys."""

    def __init__(self, data: Any, ctx: str) -> None:
        if not isinstance(data, dict):
            raise ManifestError(f"{ctx}: expected a table")
        self._data = data
        self._ctx = ctx
        self._seen: set[str] = set()

    def _get(self, key: str, kind: type, required: bool) -> Any:
        self._seen.add(key)
        if key not in self._data:
            if required:
                raise ManifestError(f"{self._ctx}: missing required key '{key}'")
            return None
        value = self._data[key]
        # bool is a subclass of int; reject it where an int is expected.
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            raise ManifestError(f"{self._ctx}.{key}: expected {kind.__name__}")
        return value

    def get_str(self, key: str, pattern: re.Pattern[str] | None = None) -> str:
        value = self._get(key, str, required=True)
        if not value:
            raise ManifestError(f"{self._ctx}.{key}: must not be empty")
        if pattern is not None and not pattern.fullmatch(value):
            raise ManifestError(f"{self._ctx}.{key}: '{value}' does not match {pattern.pattern}")
        return value

    def get_int(self, key: str) -> int:
        return self._get(key, int, required=True)

    def get_list(self, key: str) -> list[Any]:
        return self._get(key, list, required=True)

    def get_table(self, key: str) -> _Table:
        return _Table(self._get(key, dict, required=True), f"{self._ctx}.{key}")

    def get_str_list(self, key: str, pattern: re.Pattern[str] | None = None) -> tuple[str, ...]:
        values = self.get_list(key)
        if not values or not all(isinstance(v, str) and v for v in values):
            raise ManifestError(f"{self._ctx}.{key}: expected a non-empty list of strings")
        if len(set(values)) != len(values):
            raise ManifestError(f"{self._ctx}.{key}: must not contain duplicates")
        for value in values:
            if pattern is not None and not pattern.fullmatch(value):
                raise ManifestError(
                    f"{self._ctx}.{key}: '{value}' does not match {pattern.pattern}"
                )
        return tuple(values)

    def has(self, key: str) -> bool:
        return key in self._data

    def raw(self) -> dict[str, Any]:
        return self._data

    def finish(self) -> None:
        unknown = sorted(set(self._data) - self._seen)
        if unknown:
            raise ManifestError(f"{self._ctx}: unknown key(s) {', '.join(unknown)}")


def _info_safe(value: str, ctx: str) -> str:
    if _INFO_UNSAFE_RE.search(value):
        raise ManifestError(f"{ctx}: must not contain quotes, backslashes or newlines")
    return value


def _parse_upstream(t: _Table, arches: tuple[str, ...]) -> Upstream:
    kind = t.get_str("kind")
    if kind not in SUPPORTED_UPSTREAM_KINDS:
        raise ManifestError(f"{t._ctx}.kind: must be one of {SUPPORTED_UPSTREAM_KINDS}")
    if kind == "apt":
        return _parse_apt_upstream(t, arches)
    return _parse_release_upstream(t, arches)


def _parse_apt_source(name: str, t: _Table) -> AptSource:
    if not _NAME_RE.fullmatch(name):
        raise ManifestError(f"{t._ctx}: invalid source name '{name}'")
    keys: list[SigningKey] = []
    for index, raw in enumerate(t.get_list("signing_keys")):
        key_t = _Table(raw, f"{t._ctx}.signing_keys[{index}]")
        keys.append(
            SigningKey(fpr=key_t.get_str("fpr", _FPR_RE), url=key_t.get_str("url", _HTTPS_RE))
        )
        key_t.finish()
    if not keys:
        raise ManifestError(f"{t._ctx}.signing_keys: at least one key is required")
    archive_url = t.get_str("archive_url", _HTTPS_RE)
    placeholders = re.findall(r"\{[^{}]*\}", archive_url)
    if not placeholders or any(p not in _ARCHIVE_FIELDS for p in placeholders):
        raise ManifestError(f"{t._ctx}.archive_url: must use only {_ARCHIVE_FIELDS}")
    source = AptSource(
        name=name,
        url=t.get_str("url", _HTTPS_RE).rstrip("/"),
        suites=t.get_str_list("suites", _NAME_RE),
        component=t.get_str("component", _NAME_RE),
        signing_keys=tuple(keys),
        archive_url=archive_url,
    )
    t.finish()
    return source


def _parse_apt_upstream(t: _Table, arches: tuple[str, ...]) -> AptUpstream:
    sources_t = t.get_table("sources")
    sources = {
        name: _parse_apt_source(name, sources_t.get_table(name)) for name in list(sources_t.raw())
    }
    sources_t.finish()

    select_t = t.get_table("select")
    versioned_t = select_t.get_table("versioned")
    versioned_source = versioned_t.get_str("source")
    versioned = versioned_t.get_str_list("packages", _DEB_NAME_RE)
    versioned_t.finish()
    libraries_t = select_t.get_table("libraries")
    library_sources = libraries_t.get_str_list("sources")
    libraries = libraries_t.get_str_list("packages", _DEB_NAME_RE)
    libraries_t.finish()
    select_t.finish()
    unknown = sorted({versioned_source, *library_sources} - set(sources))
    if unknown:
        raise ManifestError(f"{select_t._ctx}: unknown source(s) {', '.join(unknown)}")
    unused = sorted(set(sources) - {versioned_source, *library_sources})
    if unused:
        raise ManifestError(f"{sources_t._ctx}: unused source(s) {', '.join(unused)}")
    overlap = sorted(set(versioned) & set(libraries))
    if overlap:
        raise ManifestError(f"{select_t._ctx}: selected twice: {', '.join(overlap)}")

    arch_t = t.get_table("arch_map")
    arch_map = {arch: arch_t.get_str(arch, _NAME_RE) for arch in arches}
    arch_t.finish()
    payload = t.get_str_list("payload")
    for pattern in payload:
        if pattern.startswith("/") or ".." in pattern.split("/"):
            raise ManifestError(f"{t._ctx}.payload: '{pattern}' must be a relative path pattern")
    source_url = t.get_str("source_url", _HTTPS_RE)
    if "{version}" not in source_url:
        raise ManifestError(f"{t._ctx}.source_url: must contain {{version}}")
    upstream = AptUpstream(
        sources=sources,
        versioned_source=versioned_source,
        versioned_packages=versioned,
        library_sources=library_sources,
        library_packages=libraries,
        arch_map=arch_map,
        host_glibc=t.get_str("host_glibc", _GLIBC_VERSION_RE),
        host_libs=t.get_str_list("host_libs"),
        payload=payload,
        source_url=source_url,
    )
    t.finish()
    return upstream


def _parse_release_upstream(t: _Table, arches: tuple[str, ...]) -> ReleaseUpstream:
    compression = t.get_str("compression")
    if compression not in SUPPORTED_COMPRESSION:
        raise ManifestError(f"{t._ctx}.compression: must be one of {SUPPORTED_COMPRESSION}")
    url = t.get_str("url")
    for field in ("{version}", "{asset}"):
        if field not in url:
            raise ManifestError(f"{t._ctx}.url: must contain {field}")
    assets_t = t.get_table("assets")
    assets: dict[str, str] = {}
    for arch in arches:
        asset = assets_t.get_str(arch)
        if "{version}" not in asset:
            raise ManifestError(f"{assets_t._ctx}.{arch}: must contain {{version}}")
        assets[arch] = asset
    assets_t.finish()
    for key in ("tag_format", "source_url"):
        if "{version}" not in t.raw().get(key, "{version}"):
            raise ManifestError(f"{t._ctx}.{key}: must contain {{version}}")
    install_as = t.get_str("install_as")
    if install_as.startswith("/") or ".." in Path(install_as).parts:
        raise ManifestError(f"{t._ctx}.install_as: must be a relative path inside the payload")
    upstream = ReleaseUpstream(
        url=url,
        compression=compression,
        signature_suffix=t.get_str("signature_suffix"),
        checksum_suffix=t.get_str("checksum_suffix"),
        signing_key_fpr=t.get_str("signing_key_fpr", _FPR_RE),
        signing_key_url=t.get_str("signing_key_url"),
        install_as=install_as,
        assets=assets,
        releases_api=t.get_str("releases_api"),
        tag_format=t.get_str("tag_format"),
        source_url=t.get_str("source_url"),
    )
    t.finish()
    return upstream


def _parse_channel(name: str, t: _Table) -> Channel:
    ports_t = t.get_table("ports")
    ports: dict[str, int] = {}
    for port_name in ports_t.raw():
        if not _PORT_NAME_RE.fullmatch(port_name):
            raise ManifestError(f"{ports_t._ctx}: invalid port name '{port_name}'")
        port = ports_t.get_int(port_name)
        # Packages run as an unprivileged user and cannot bind privileged ports.
        if not 1024 <= port <= 65535:
            raise ManifestError(f"{ports_t._ctx}.{port_name}: must be within 1024-65535")
        ports[port_name] = port
    ports_t.finish()
    if not ports:
        raise ManifestError(f"{ports_t._ctx}: at least one port is required")

    admin_port = t.get_str("admin_port") if t.has("admin_port") else None
    if admin_port is not None and admin_port not in ports:
        raise ManifestError(f"{t._ctx}.admin_port: '{admin_port}' is not a declared port")

    vars_t = t.get_table("vars")
    variables: dict[str, str] = {}
    for var_name in vars_t.raw():
        if not _VAR_NAME_RE.fullmatch(var_name):
            raise ManifestError(f"{vars_t._ctx}: invalid variable name '{var_name}'")
        variables[var_name] = vars_t.get_str(var_name)
    vars_t.finish()

    revision = t.get_int("revision")
    if revision < 1:
        raise ManifestError(f"{t._ctx}.revision: must be >= 1")

    track = t.get_str("track")
    if track not in SUPPORTED_TRACKS:
        raise ManifestError(f"{t._ctx}.track: must be one of {SUPPORTED_TRACKS}")

    channel = Channel(
        name=name,
        id=t.get_str("id", _ID_RE),
        displayname=_info_safe(t.get_str("displayname"), f"{t._ctx}.displayname"),
        version=t.get_str("version", _VERSION_RE),
        revision=revision,
        track=track,
        changelog=_info_safe(t.get_str("changelog"), f"{t._ctx}.changelog"),
        admin_port=admin_port,
        ports=ports,
        vars=variables,
    )
    t.finish()
    return channel


def load_package(root: Path) -> Package:
    manifest_path = root / "package.toml"
    try:
        with manifest_path.open("rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError as exc:
        raise ManifestError(f"{manifest_path}: not found") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"{manifest_path}: {exc}") from exc

    top = _Table(data, str(manifest_path))
    if top.get_int("schema") != SCHEMA_VERSION:
        raise ManifestError(f"{manifest_path}: unsupported schema (expected {SCHEMA_VERSION})")

    p = top.get_table("package")
    name = p.get_str("name", _NAME_RE)
    if name != root.name:
        raise ManifestError(f"{p._ctx}.name: '{name}' must match directory '{root.name}'")

    arches_raw = p.get_list("arches")
    if not arches_raw or len(set(arches_raw)) != len(arches_raw):
        raise ManifestError(f"{p._ctx}.arches: must be a non-empty list without duplicates")
    for arch in arches_raw:
        if arch not in SUPPORTED_ARCHES:
            raise ManifestError(f"{p._ctx}.arches: unsupported '{arch}' {SUPPORTED_ARCHES}")
    arches = tuple(arches_raw)

    deps = p.get_list("install_dep_packages")
    if not all(isinstance(d, str) and _NAME_RE.fullmatch(d.lower()) for d in deps):
        raise ManifestError(f"{p._ctx}.install_dep_packages: expected package identifiers")

    fields = {
        key: _info_safe(p.get_str(key), f"{p._ctx}.{key}")
        for key in (
            "description",
            "description_krn",
            "maintainer",
            "maintainer_url",
            "support_url",
            "helpurl",
            "license",
        )
    }
    os_min_ver = p.get_str("os_min_ver", _DSM_VERSION_RE)
    p.finish()

    upstream = _parse_upstream(top.get_table("upstream"), arches)

    channels_t = top.get_table("channels")
    channels = {
        ch_name: _parse_channel(ch_name, channels_t.get_table(ch_name))
        for ch_name in list(channels_t.raw())
    }
    channels_t.finish()
    if not channels:
        raise ManifestError(f"{manifest_path}: at least one channel is required")
    top.finish()

    return Package(
        name=name,
        root=root,
        os_min_ver=os_min_ver,
        arches=arches,
        install_dep_packages=tuple(deps),
        upstream=upstream,
        channels=channels,
        **fields,
    )


def discover_packages(repo_root: Path) -> list[Package]:
    packages_dir = repo_root / "packages"
    roots = sorted(p.parent for p in packages_dir.glob("*/package.toml"))
    if not roots:
        raise ManifestError(f"{packages_dir}: no package manifests found")
    return [load_package(root) for root in roots]


def find_package(repo_root: Path, name: str) -> Package:
    root = repo_root / "packages" / name
    if not (root / "package.toml").is_file():
        raise ManifestError(f"unknown package '{name}' (no {root / 'package.toml'})")
    return load_package(root)
