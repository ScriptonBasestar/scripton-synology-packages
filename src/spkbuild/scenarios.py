"""Strict, package-owned verification requirements shared by validation and CI."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

from .manifest import Package, ReleaseUpstream
from .policy import SPK_VERSION, version_key
from .tomltable import NAME_RE, ManifestError, Table

_PROGRAM = re.compile(r"[a-zA-Z0-9_+.-]+(?:/[a-zA-Z0-9_+.-]+)+")
_HEALTH = re.compile(r"/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*/?")


@dataclass(frozen=True)
class Scenarios:
    suite: Literal["archive", "stack"]
    programs: tuple[str, ...]
    health_path: str | None
    health_status: int | None
    fresh: bool
    reuse: bool
    upgrade: bool
    previous_versions: dict[str, str]
    backup: bool
    restore: bool
    integration: tuple[str, ...]


def _check_programs(pkg: Package, programs: tuple[str, ...], ctx: str) -> None:
    upstream = pkg.upstream
    if isinstance(upstream, ReleaseUpstream):
        if programs != (upstream.install_as,):
            raise ManifestError(f"{ctx}: expected release executable {upstream.install_as}")
        return
    for program in programs:
        path = PurePosixPath(program)
        if (
            not _PROGRAM.fullmatch(program)
            or {"..", "."}.intersection(program.split("/"))
            or not any(path.full_match(pattern) for pattern in upstream.payload)
            or any(path.full_match(pattern) for pattern in upstream.exclude_payload)
        ):
            raise ManifestError(f"{ctx}: invalid or unbundled executable '{program}'")


def _previous_versions(pkg: Package, upgrade: Table, enabled: bool) -> dict[str, str]:
    if not upgrade.has("from"):
        return {}
    sources = upgrade.get_table("from")
    if not enabled or not sources.raw():
        raise ManifestError(f"{sources.ctx}: expected enabled upgrade and at least one channel")
    versions = {}
    for name in sources.raw():
        if name not in pkg.channels:
            raise ManifestError(f"{sources.ctx}: unknown channel '{name}'")
        channel = pkg.channels[name]
        source = sources.get_str(name, SPK_VERSION)
        # A known migration baseline survives later packaging and patch bumps.
        old, target = version_key(source), version_key(channel.spk_version)
        if old >= target or old[0][0] != target[0][0]:
            raise ManifestError(
                f"{sources.ctx}.{name}: expected older same-major SPK than {channel.spk_version}"
            )
        versions[name] = source
    sources.finish()
    return versions


def load_scenarios(pkg: Package) -> Scenarios:
    """Read the required tests.toml. Declared lifecycle cases describe coverage, not results."""
    path = pkg.root / "tests.toml"
    try:
        with path.open("rb") as stream:
            table = Table(tomllib.load(stream), str(path))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ManifestError(f"{path}: {exc}") from exc
    if table.get_int("schema") != 1:
        raise ManifestError(f"{path}: unsupported schema (expected 1)")
    match table.get_str("suite"):
        case "archive" | "stack" as suite:
            pass
        case _:
            raise ManifestError(f"{path}: expected archive or stack suite")
    programs = table.get_str_list("programs", _PROGRAM)
    _check_programs(pkg, programs, str(path))
    integration = table.get_str_list("integration", NAME_RE, allow_empty=True)
    for name in integration:
        if name == pkg.name or not (pkg.root.parent / name / "package.toml").is_file():
            raise ManifestError(f"{path}: unknown or self-referencing integration '{name}'")

    install = table.get_table("install")
    fresh = install.get_bool("fresh")
    reuse = install.get_bool("reuse")
    install.finish()
    upgrade = table.get_table("upgrade")
    previous = upgrade.get_bool("previous_revision")
    previous_versions = _previous_versions(pkg, upgrade, previous)
    upgrade.finish()
    recovery = table.get_table("recovery")
    backup = recovery.get_bool("backup")
    restore = recovery.get_bool("restore")
    recovery.finish()
    if not fresh or (restore and not backup):
        raise ManifestError(f"{path}: require fresh install and a backup for restore")

    health_path = None
    health_status = None
    if table.has("health"):
        health = table.get_table("health")
        health_path = health.get_str("path", _HEALTH)
        if health.has("status"):
            health_status = health.get_int("status")
            if not 100 <= health_status <= 599:
                raise ManifestError(f"{health.ctx}.status: expected an HTTP status code")
        health.finish()
    if any(("http" in ch.ports) != (health_path is not None) for ch in pkg.channels.values()):
        raise ManifestError(f"{path}: health path required exactly for HTTP services")
    table.finish()
    return Scenarios(
        suite=suite,
        programs=programs,
        health_path=health_path,
        health_status=health_status,
        fresh=fresh,
        reuse=reuse,
        upgrade=previous,
        previous_versions=previous_versions,
        backup=backup,
        restore=restore,
        integration=integration,
    )
