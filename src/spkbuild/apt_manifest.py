"""The ``kind = "apt"`` upstream of a package manifest."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .debversion import upstream_part
from .tomltable import FPR_RE, HTTPS_RE, NAME_RE, ManifestError, Table

_DEB_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
_GLIBC_VERSION_RE = re.compile(r"^\d+\.\d+$")
_ARCHIVE_FIELDS = ("{filename}", "{sha1}", "{source_version}", "{asset}")
_SOURCE_PAGE_FIELDS = ("{source}", "{source_version}", "{pool_dir}")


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
    component: str | None
    signing_keys: tuple[SigningKey, ...]
    # Durable download fallback for pool files the repository later drops.
    archive_url: str
    # Where the corresponding source code of a package is published.
    source_page: str

    @property
    def pinned_fprs(self) -> frozenset[str]:
        return frozenset(key.fpr for key in self.signing_keys)


@dataclass(frozen=True)
class AptUpstream:
    """An explicit set of Debian packages pinned through signed repository metadata."""

    sources: dict[str, AptSource]
    # Packages whose upstream version must equal the channel version; a release
    # exists once all of them offer it on every arch.
    versioned_source: str
    versioned_packages: tuple[str, ...]
    # Shared libraries and data: the highest version across these sources.
    library_sources: tuple[str, ...]
    library_packages: tuple[str, ...]
    # Libraries taken from other sources than library_sources.
    package_sources: dict[str, tuple[str, ...]]
    arch_map: dict[str, str]
    # DSM provides these; every other needed library must be in the payload.
    host_glibc: str
    host_libs: tuple[str, ...]
    # Glob patterns (``*`` stays within one path segment, ``**`` does not).
    payload: tuple[str, ...]
    source_url: str
    license_from_package: str | None = None
    debian_repack: bool = False
    exclude_payload: tuple[str, ...] = ()
    runtime_versions: tuple[str, ...] = ()
    runtime_packages: tuple[str, ...] = ()
    runtime_payload: tuple[str, ...] = ()

    def channel_version(self, deb_version: str) -> str:
        """Map Debian repack releases to upstream channels, keeping the lock verbatim."""
        version = upstream_part(deb_version)
        if self.debian_repack:
            return re.sub(r"\+ds[0-9]*\Z", "", version)
        return version

    def runtime(self, version: str) -> AptUpstream:
        """Select one independently locked, relocatable version of a bundled runtime."""
        if version not in self.runtime_versions:
            return self
        major = version.split(".", 1)[0]
        return replace(
            self,
            versioned_packages=tuple(p.replace("{major}", major) for p in self.runtime_packages),
            payload=tuple(p.replace("{major}", major) for p in self.runtime_payload),
            runtime_versions=(),
        )

    @property
    def package_names(self) -> tuple[str, ...]:
        return self.versioned_packages + self.library_packages

    def allowed_sources(self, package: str) -> tuple[str, ...]:
        if package in self.versioned_packages:
            return (self.versioned_source,)
        return self.package_sources.get(package, self.library_sources)

    def source(self, version: str) -> str:
        return self.source_url.format(version=version)


def _url_template(t: Table, key: str, fields: tuple[str, ...]) -> str:
    value = t.get_str(key, HTTPS_RE)
    placeholders = re.findall(r"\{[^{}]*\}", value)
    if not placeholders or any(p not in fields for p in placeholders):
        raise ManifestError(f"{t.ctx}.{key}: must use only {fields}")
    return value


def _parse_source(name: str, t: Table) -> AptSource:
    if not NAME_RE.fullmatch(name):
        raise ManifestError(f"{t.ctx}: invalid source name '{name}'")
    keys: list[SigningKey] = []
    for index, raw in enumerate(t.get_list("signing_keys")):
        key_t = Table(raw, f"{t.ctx}.signing_keys[{index}]")
        keys.append(
            SigningKey(fpr=key_t.get_str("fpr", FPR_RE), url=key_t.get_str("url", HTTPS_RE))
        )
        key_t.finish()
    if not keys:
        raise ManifestError(f"{t.ctx}.signing_keys: at least one key is required")
    flat = t.get_bool("flat") if t.has("flat") else False
    suites = t.get_str_list("suites", NAME_RE)
    if flat and (len(suites) != 1 or t.has("component")):
        raise ManifestError(f"{t.ctx}: flat sources require one codename and no component")
    source = AptSource(
        name=name,
        url=t.get_str("url", HTTPS_RE).rstrip("/"),
        suites=suites,
        component=None if flat else t.get_str("component", NAME_RE),
        signing_keys=tuple(keys),
        archive_url=_url_template(t, "archive_url", _ARCHIVE_FIELDS),
        source_page=_url_template(t, "source_page", _SOURCE_PAGE_FIELDS),
    )
    if flat and "{pool_dir}" in source.source_page:
        raise ManifestError(f"{t.ctx}: flat sources have no pool directory")
    t.finish()
    return source


def parse_apt_upstream(t: Table, arches: tuple[str, ...]) -> AptUpstream:
    sources_t = t.get_table("sources")
    sources = {
        name: _parse_source(name, sources_t.get_table(name)) for name in list(sources_t.raw())
    }
    sources_t.finish()

    select_t = t.get_table("select")
    versioned_t = select_t.get_table("versioned")
    versioned_source = versioned_t.get_str("source")
    versioned = versioned_t.get_str_list("packages", _DEB_NAME_RE)
    versioned_t.finish()
    package_sources: dict[str, tuple[str, ...]] = {}
    libraries: tuple[str, ...] = ()
    library_sources: tuple[str, ...] = ()
    if select_t.has("libraries"):
        libraries_t = select_t.get_table("libraries")
        library_sources = libraries_t.get_str_list("sources")
        libraries = libraries_t.get_str_list("packages", _DEB_NAME_RE)
        if libraries_t.has("package_sources"):
            overrides_t = libraries_t.get_table("package_sources")
            for package in list(overrides_t.raw()):
                if package not in libraries:
                    raise ManifestError(f"{overrides_t.ctx}: '{package}' is not a listed library")
                package_sources[package] = overrides_t.get_str_list(package)
            overrides_t.finish()
        libraries_t.finish()
    select_t.finish()
    selected = {versioned_source, *library_sources}.union(*package_sources.values())
    unknown = sorted(selected - set(sources))
    if unknown:
        raise ManifestError(f"{select_t.ctx}: unknown source(s) {', '.join(unknown)}")
    unused = sorted(set(sources) - selected)
    if unused:
        raise ManifestError(f"{sources_t.ctx}: unused source(s) {', '.join(unused)}")
    overlap = sorted(set(versioned) & set(libraries))
    if overlap:
        raise ManifestError(f"{select_t.ctx}: selected twice: {', '.join(overlap)}")

    arch_t = t.get_table("arch_map")
    arch_map = {arch: arch_t.get_str(arch, NAME_RE) for arch in arches}
    arch_t.finish()
    payload = t.get_str_list("payload")
    exclude_payload = t.get_str_list("exclude_payload") if t.has("exclude_payload") else ()
    for pattern in (*payload, *exclude_payload):
        if pattern.startswith("/") or ".." in pattern.split("/"):
            raise ManifestError(f"{t.ctx}.payload: '{pattern}' must be a relative path pattern")
    source_url = t.get_str("source_url", HTTPS_RE)
    if "{version}" not in source_url:
        raise ManifestError(f"{t.ctx}.source_url: must contain {{version}}")
    license_package = None
    if t.has("license_from_package"):
        license_package = t.get_str("license_from_package", _DEB_NAME_RE)
        if versioned != (license_package,) or libraries:
            raise ManifestError(f"{t.ctx}.license_from_package: expected the sole selected package")
    runtime_versions = (
        t.get_str_list("runtime_versions", re.compile(r"^\d+\.\d+$"))
        if t.has("runtime_versions")
        else ()
    )
    runtime_packages = t.get_str_list("runtime_packages") if t.has("runtime_packages") else ()
    runtime_payload = t.get_str_list("runtime_payload") if t.has("runtime_payload") else ()
    if bool(runtime_versions) != bool(runtime_packages and runtime_payload):
        raise ManifestError(
            f"{t.ctx}: runtime versions, packages and payload must be specified together"
        )
    if len(set(runtime_versions)) != len(runtime_versions):
        raise ManifestError(f"{t.ctx}: duplicate runtime version")
    if any(
        not _DEB_NAME_RE.fullmatch(p.replace("{major}", "18")) or "{major}" not in p
        for p in runtime_packages
    ):
        raise ManifestError(f"{t.ctx}: invalid runtime package template")
    if any(p.startswith("/") or ".." in p.split("/") for p in runtime_payload):
        raise ManifestError(f"{t.ctx}: invalid runtime payload path")
    upstream = AptUpstream(
        license_from_package=license_package,
        debian_repack=t.get_bool("debian_repack") if t.has("debian_repack") else False,
        sources=sources,
        versioned_source=versioned_source,
        versioned_packages=versioned,
        library_sources=library_sources,
        library_packages=libraries,
        package_sources=package_sources,
        arch_map=arch_map,
        host_glibc=t.get_str("host_glibc", _GLIBC_VERSION_RE),
        host_libs=t.get_str_list("host_libs", allow_empty=True),
        payload=payload,
        source_url=source_url,
        exclude_payload=exclude_payload,
        runtime_versions=runtime_versions,
        runtime_packages=runtime_packages,
        runtime_payload=runtime_payload,
    )
    t.finish()
    return upstream
