"""Load and validate packages/<name>/package.toml manifests.

Validation is strict: unknown keys, wrong types and malformed values raise
ManifestError so typos never silently change a package.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from . import policy
from .apt_manifest import AptUpstream, parse_apt_upstream
from .tomltable import FPR_RE, NAME_RE, ManifestError, Table

SCHEMA_VERSION = 1
SUPPORTED_ARCHES = ("x86_64", "aarch64")
SUPPORTED_COMPRESSION = ("xz", "none", "tar.gz", "zip")
SUPPORTED_UPSTREAM_KINDS = ("release", "apt")
# How a channel follows upstream: "latest" also reports newer major versions,
# "major" stays on its major line silently (e.g. an LTS line).
SUPPORTED_TRACKS = ("latest", "major")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
_VERSION_RE = re.compile(r"^\d+(\.\d+)*$")
_DSM_VERSION_RE = re.compile(r"^\d+\.\d+-\d+$")
_PORT_NAME_RE = re.compile(r"^[a-z][a-z0-9]*$")
_VAR_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
# INFO values are written as key="value"; these characters would break the format.
_INFO_UNSAFE_RE = re.compile(r'["\n\r\\]')


@dataclass(frozen=True)
class ReleaseUpstream:
    """One verified binary per arch, published as a versioned release."""

    url: str
    compression: str
    github_release: str | None
    archive_member: str | None
    signature_suffix: str
    checksum_suffix: str
    signing_key_fpr: str
    signing_key_url: str
    install_as: str
    assets: dict[str, str]
    releases_api: str
    tag_format: str
    source_url: str

    approved_sha256: dict[str, str] | None = None
    approved_version: str | None = None
    zip_limit_mib: int = 512

    def asset_name(self, arch: str, version: str) -> str:
        return self.assets[arch].format(version=version)

    def asset_url(self, arch: str, version: str) -> str:
        return self.url.format(version=version, asset=self.asset_name(arch, version))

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
    mode: str
    ports: dict[str, int]
    vars: dict[str, str]
    package_version: str | None = None

    @property
    def spk_version(self) -> str:
        return f"{self.package_version or self.version}-{self.revision}"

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
    distributor: str
    distributor_url: str
    support_url: str
    helpurl: str
    license: str
    os_min_ver: str
    arches: tuple[str, ...]
    # Arches whose SPK has not been installed on a real device; release notes say so.
    unverified_arches: tuple[str, ...]
    dependencies: tuple[policy.Dependency, ...]
    lifecycle: policy.Lifecycle | None
    upstream: Upstream
    channels: dict[str, Channel]
    dsm_support_url: str | None = None

    @property
    def verification_grade(self) -> str:
        return (
            "B"
            if isinstance(self.upstream, ReleaseUpstream) and self.upstream.approved_sha256
            else "A"
        )

    @property
    def dsm_support(self) -> str:
        return "official" if self.dsm_support_url else "community"

    @property
    def grade_label(self) -> str:
        support = "공식 DSM 지원" if self.dsm_support_url else "자체 DSM 패키징"
        verification = (
            "A · 서명 또는 릴리스 증명"
            if self.verification_grade == "A"
            else "B · 승인 해시 일치, 배포자 서명 미확인"
        )
        return f"{support} / {verification}"

    @property
    def install_dep_packages(self) -> tuple[str, ...]:
        return tuple(dep.package for dep in self.dependencies if dep.required)

    @property
    def src_dir(self) -> Path:
        return self.root / "src"

    @property
    def lock_path(self) -> Path:
        return self.root / "upstream.lock.json"

    @property
    def license_path(self) -> Path:
        return self.root / "LICENSE"


def _info_safe(value: str, ctx: str) -> str:
    if _INFO_UNSAFE_RE.search(value):
        raise ManifestError(f"{ctx}: must not contain quotes, backslashes or newlines")
    return value


def _parse_upstream(t: Table, arches: tuple[str, ...]) -> Upstream:
    kind = t.get_str("kind")
    if kind not in SUPPORTED_UPSTREAM_KINDS:
        raise ManifestError(f"{t.ctx}.kind: must be one of {SUPPORTED_UPSTREAM_KINDS}")
    if kind == "apt":
        return parse_apt_upstream(t, arches)
    return _parse_release_upstream(t, arches)


def _parse_release_upstream(t: Table, arches: tuple[str, ...]) -> ReleaseUpstream:
    compression = t.get_str("compression")
    if compression not in SUPPORTED_COMPRESSION:
        raise ManifestError(f"{t.ctx}.compression: must be one of {SUPPORTED_COMPRESSION}")
    url = t.get_str("url")
    for field in ("{version}", "{asset}"):
        if field not in url:
            raise ManifestError(f"{t.ctx}.url: must contain {field}")
    repo = None
    reviewed = t.has("reviewed_github")
    if reviewed or t.has("github_release"):
        repo = t.get_str(
            "reviewed_github" if reviewed else "github_release",
            re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$"),
        )
        tag = t.get_str("tag_format")
        if (
            tag not in ("v{version}", "{version}")
            or url != f"https://github.com/{repo}/releases/download/{tag}/{{asset}}"
        ):
            raise ManifestError(
                f"{t.ctx}: GitHub asset URL must match the repository and version tag"
            )
    member = None
    if compression in ("tar.gz", "zip"):
        member = t.get_str("archive_member", re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._+-]*$"))
    limit = 512
    if compression == "zip" and t.has("zip_limit_mib"):
        limit = t.get_int("zip_limit_mib")
        if not 1 <= limit <= 1024:
            raise ManifestError(f"{t.ctx}: zip_limit_mib must be in 1..1024")
    approved = None
    version = None
    if reviewed:
        version = t.get_str("approved_version", re.compile(r"[0-9]+(?:\.[0-9]+){1,3}"))
        pins = t.get_table("approved_sha256")
        approved = {arch: pins.get_str(arch, re.compile("[0-9a-f]{64}")) for arch in arches}
        pins.finish()
        if t.raw().get("releases_api") != f"https://api.github.com/repos/{repo}/releases":
            raise ManifestError(f"{t.ctx}: reviewed digest requires matching GitHub releases API")
    assets_t = t.get_table("assets")
    assets: dict[str, str] = {}
    for arch in arches:
        asset = assets_t.get_str(arch)
        if repo and not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", asset.replace("{version}", "1")
        ):
            raise ManifestError(f"{assets_t.ctx}.{arch}: invalid GitHub asset name")
        if not repo and "{version}" not in asset:
            raise ManifestError(f"{assets_t.ctx}.{arch}: must contain {{version}}")
        assets[arch] = asset
    assets_t.finish()
    for key in ("tag_format", "source_url"):
        if "{version}" not in t.raw().get(key, "{version}"):
            raise ManifestError(f"{t.ctx}.{key}: must contain {{version}}")
    install_as = t.get_str("install_as")
    if install_as.startswith("/") or ".." in Path(install_as).parts:
        raise ManifestError(f"{t.ctx}.install_as: must be a relative path inside the payload")
    upstream = ReleaseUpstream(
        url=url,
        compression=compression,
        github_release=repo,
        approved_sha256=approved,
        approved_version=version,
        zip_limit_mib=limit,
        archive_member=member,
        signature_suffix="" if repo else t.get_str("signature_suffix"),
        checksum_suffix="" if repo else t.get_str("checksum_suffix"),
        signing_key_fpr="" if repo else t.get_str("signing_key_fpr", FPR_RE),
        signing_key_url="" if repo else t.get_str("signing_key_url"),
        install_as=install_as,
        assets=assets,
        releases_api=t.get_str("releases_api"),
        tag_format=t.get_str("tag_format"),
        source_url=t.get_str("source_url"),
    )
    t.finish()
    return upstream


def _parse_channel(name: str, t: Table) -> Channel:
    ports_t = t.get_table("ports")
    ports: dict[str, int] = {}
    for port_name in ports_t.raw():
        if not _PORT_NAME_RE.fullmatch(port_name):
            raise ManifestError(f"{ports_t.ctx}: invalid port name '{port_name}'")
        port = ports_t.get_int(port_name)
        # Packages run as an unprivileged user and cannot bind privileged ports.
        if not 1024 <= port <= 65535:
            raise ManifestError(f"{ports_t.ctx}.{port_name}: must be within 1024-65535")
        ports[port_name] = port
    ports_t.finish()
    mode = t.get_str("mode") if t.has("mode") else "service"
    if mode not in ("cli", "service"):
        raise ManifestError(f"{t.ctx}.mode: expected cli or service")
    if mode == "cli" and ports:
        raise ManifestError(f"{ports_t.ctx}: CLI packages cannot declare ports")
    if mode == "service" and not ports:
        raise ManifestError(f"{ports_t.ctx}: at least one port is required")

    admin_port = t.get_str("admin_port") if t.has("admin_port") else None
    if admin_port is not None and admin_port not in ports:
        raise ManifestError(f"{t.ctx}.admin_port: '{admin_port}' is not a declared port")

    vars_t = t.get_table("vars")
    variables: dict[str, str] = {}
    for var_name in vars_t.raw():
        if not _VAR_NAME_RE.fullmatch(var_name):
            raise ManifestError(f"{vars_t.ctx}: invalid variable name '{var_name}'")
        variables[var_name] = vars_t.get_str(var_name)
    vars_t.finish()

    revision = t.get_int("revision")
    if revision < 1:
        raise ManifestError(f"{t.ctx}.revision: must be >= 1")

    track = t.get_str("track")
    if track not in SUPPORTED_TRACKS:
        raise ManifestError(f"{t.ctx}.track: must be one of {SUPPORTED_TRACKS}")

    channel = Channel(
        name=name,
        id=t.get_str("id", _ID_RE),
        displayname=_info_safe(t.get_str("displayname"), f"{t.ctx}.displayname"),
        version=t.get_str("version", _VERSION_RE),
        package_version=t.get_str("package_version", _VERSION_RE)
        if t.has("package_version")
        else None,
        revision=revision,
        track=track,
        changelog=_info_safe(t.get_str("changelog"), f"{t.ctx}.changelog"),
        admin_port=admin_port,
        mode=mode,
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

    top = Table(data, str(manifest_path))
    if top.get_int("schema") != SCHEMA_VERSION:
        raise ManifestError(f"{manifest_path}: unsupported schema (expected {SCHEMA_VERSION})")

    p = top.get_table("package")
    name = p.get_str("name", NAME_RE)
    if name != root.name:
        raise ManifestError(f"{p.ctx}.name: '{name}' must match directory '{root.name}'")

    arches_raw = p.get_list("arches")
    if not arches_raw or len(set(arches_raw)) != len(arches_raw):
        raise ManifestError(f"{p.ctx}.arches: must be a non-empty list without duplicates")
    for arch in arches_raw:
        if arch not in SUPPORTED_ARCHES:
            raise ManifestError(f"{p.ctx}.arches: unsupported '{arch}' {SUPPORTED_ARCHES}")
    arches = tuple(arches_raw)
    unverified: tuple[str, ...] = ()
    if p.has("unverified_arches"):
        unverified = p.get_str_list("unverified_arches")
        if not set(unverified) <= set(arches):
            raise ManifestError(f"{p.ctx}.unverified_arches: must be a subset of arches")

    deps = p.get_list("install_dep_packages")
    if not all(isinstance(d, str) and NAME_RE.fullmatch(d.lower()) for d in deps):
        raise ManifestError(f"{p.ctx}.install_dep_packages: expected package identifiers")

    fields = {
        key: _info_safe(p.get_str(key), f"{p.ctx}.{key}")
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
    if p.has("distributor") != p.has("distributor_url"):
        raise ManifestError(f"{p.ctx}: distributor and distributor_url must be specified together")
    for key, fallback in (("distributor", "maintainer"), ("distributor_url", "maintainer_url")):
        fields[key] = (
            _info_safe(p.get_str(key), f"{p.ctx}.{key}") if p.has(key) else fields[fallback]
        )
    os_min_ver = p.get_str("os_min_ver", _DSM_VERSION_RE)
    support = (
        p.get_str("dsm_support_url", re.compile(r"https://[^\s<>]+"))
        if p.has("dsm_support_url")
        else None
    )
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
    if (
        isinstance(upstream, ReleaseUpstream)
        and upstream.approved_sha256
        and {ch.version for ch in channels.values()} != {upstream.approved_version}
    ):
        raise ManifestError(f"{manifest_path}: every B release needs matching version approval")
    dependencies = policy.dependencies(top, deps)
    lifecycle = policy.lifecycle(top, {key: ch.spk_version for key, ch in channels.items()})
    top.finish()

    return Package(
        name=name,
        root=root,
        os_min_ver=os_min_ver,
        arches=arches,
        unverified_arches=unverified,
        dsm_support_url=support,
        dependencies=dependencies,
        lifecycle=lifecycle,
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
