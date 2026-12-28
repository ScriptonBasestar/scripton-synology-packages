"""Portable runtime contracts. Only unconditional dependencies belong in DSM PKG_DEPS."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .tomltable import ManifestError, Table

if TYPE_CHECKING:
    from .manifest import Package

_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.-]*")
_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+)*(?:-[0-9]+)?")
SPK_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+)*-[1-9][0-9]*")
_ROLES = {"service", "database", "cache", "tool"}


@dataclass(frozen=True)
class Dependency:
    package: str
    role: str
    required: bool
    external: bool
    minimum: str | None = None
    feature: str | None = None
    client_modes: tuple[str, ...] = ()
    manual_client_fallback: str | None = None
    remote_modes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Lifecycle:
    data_schema: int
    config_schema: int
    upgrade: str
    backup: tuple[str, ...]
    via: dict[str, tuple[str, ...]]
    migrations: tuple[tuple[str, str], ...] = ()


def _migrations(t: Table, config: int, data: int) -> tuple[tuple[str, str], ...]:
    if not t.has("migrations"):
        return ()
    remaining = {"config": config, "data": data}
    steps = []
    seen = set()
    for index, item in enumerate(t.get_list("migrations")):
        row = Table(item, f"{t.ctx}.migrations[{index}]")
        name = row.get_str("id", _ID)
        area = row.get_str("area")
        row.finish()
        if name in seen or area not in remaining or remaining[area] <= 1:
            raise ManifestError(f"{row.ctx}: invalid or duplicate migration")
        remaining[area] -= 1
        seen.add(name)
        steps.append((name, area))
    return tuple(steps)


def schema_steps(policy: Lifecycle, config: int, data: int) -> list[dict]:
    """Walk backwards from the target. Only fully committed boundaries can resume."""
    current = {"config": policy.config_schema, "data": policy.data_schema}
    observed = {"config": config, "data": data}
    pending = []
    for name, area in reversed(policy.migrations):
        if observed == current:
            break
        after = current.copy()
        current[area] -= 1
        pending.append({"id": name, "before": current.copy(), "after": after})
    if observed != current:
        area = "config" if config != current["config"] else "data"
        raise ManifestError(f"no supported {area} schema migration from {observed}")
    return pending[::-1]


def lifecycle(top: Table, targets: dict[str, str]) -> Lifecycle | None:
    if not top.has("lifecycle"):
        return None
    t = top.get_table("lifecycle")
    via = {}
    if t.has("via"):
        routes = t.get_table("via")
        for channel in routes.raw():
            if channel not in targets:
                raise ManifestError(f"{routes.ctx}: unknown channel {channel}")
            steps = routes.get_str_list(channel, SPK_VERSION)
            keys = [version_key(step) for step in steps]
            target = version_key(targets[channel])
            if (
                not keys
                or keys != sorted(set(keys))
                or keys[-1] >= target
                or keys[0][0][0] != target[0][0]
            ):
                raise ManifestError(f"{routes.ctx}: expected ascending earlier same-major SPKs")
            via[channel] = steps
        routes.finish()
    config, data = t.get_int("config_schema"), t.get_int("data_schema")
    value = Lifecycle(
        data,
        config,
        t.get_str("upgrade"),
        t.get_str_list("backup"),
        via,
        _migrations(t, config, data),
    )
    t.finish()
    if min(value.data_schema, value.config_schema) < 1:
        raise ManifestError(f"{t.ctx}: schema versions must be positive")
    if value.upgrade not in {"service", "same-major", "cluster"}:
        raise ManifestError(f"{t.ctx}: unknown upgrade strategy")
    if set(value.backup) - {
        "configuration",
        "data",
        "database",
        "repositories",
        "attachments",
        "lfs",
        "roles",
        "rdb",
    }:
        raise ManifestError(f"{t.ctx}: unknown backup resource")
    return value


def dependencies(top: Table, legacy: list[str]) -> tuple[Dependency, ...]:
    result = [
        Dependency(name, "service", True, not name.startswith("scripton-")) for name in legacy
    ]
    if top.has("dependencies"):
        group = top.get_table("dependencies")
        for name in list(group.raw()):
            if not _ID.fullmatch(name):
                raise ManifestError(f"{group.ctx}: invalid package id {name!r}")
            t = group.get_table(name)
            role = t.get_str("role")
            required = t.get_bool("required")
            external = t.get_bool("external") if t.has("external") else False
            minimum = t.get_str("minimum", _VERSION) if t.has("minimum") else None
            feature = (
                t.get_str("feature", re.compile("[a-z][a-z0-9_-]*")) if t.has("feature") else None
            )
            modes = t.get_str_list("client_modes", _ID) if t.has("client_modes") else ()
            fallback = (
                t.get_str("manual_client_fallback", _ID)
                if t.has("manual_client_fallback")
                else None
            )
            remote = t.get_str_list("remote_modes", _ID) if t.has("remote_modes") else ()
            if not set(remote) <= set(modes) or feature in remote:
                raise ManifestError(f"{t.ctx}: remote connections require a manual client mode")
            if modes and (role != "database" or feature not in modes):
                raise ManifestError(f"{t.ctx}: include the database feature in client_modes")
            if fallback and ("manual" not in modes or fallback == name):
                raise ManifestError(f"{t.ctx}: invalid alternate manual client")
            t.finish()
            if role not in _ROLES or required == bool(feature):
                raise ManifestError(
                    f"{t.ctx}: check role and specify feature only for optional use"
                )
            if external and name.startswith("scripton-"):
                raise ManifestError(f"{t.ctx}: internal package cannot be external")
            result.append(
                Dependency(
                    name, role, required, external, minimum, feature, modes, fallback, remote
                )
            )
        group.finish()
    if len({item.package.lower() for item in result}) != len(result):
        raise ManifestError(f"{top.ctx}: duplicate dependency")
    return tuple(result)


def pkg_deps(items: tuple[Dependency, ...]) -> bytes:
    lines = []
    for item in items:
        if item.required:
            lines.append(f"[{item.package}]\n")
            if item.minimum:
                lines.append(f"pkg_min_ver={item.minimum}\n")
    return "".join(lines).encode()


def version_key(value: str) -> tuple[tuple[int, ...], int]:
    base, _, rev = value.partition("-")
    parts = [int(v) for v in base.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts), int(rev or 0)


def graph(packages: list[Package]) -> dict[str, set[str]]:
    providers = {}
    edges: dict[str, set[str]] = {pkg.name: set() for pkg in packages}
    for pkg in packages:
        for ch in pkg.channels.values():
            if ch.id in providers:
                raise ManifestError(f"duplicate package id: {ch.id}")
            providers[ch.id] = (pkg, ch)
    for pkg in packages:
        for dep in pkg.dependencies:
            if dep.external:
                if dep.package in providers:
                    raise ManifestError(f"{pkg.name}: internal provider marked external")
                continue
            if dep.package not in providers:
                raise ManifestError(f"{pkg.name}: missing provider {dep.package}")
            provider, ch = providers[dep.package]
            if dep.minimum and version_key(ch.spk_version) < version_key(dep.minimum):
                raise ManifestError(f"{pkg.name}: {dep.package} needs {dep.minimum} or later")
            if dep.required and not set(pkg.arches) <= set(provider.arches):
                raise ManifestError(f"{pkg.name}: missing architecture for {dep.package}")
            edges[pkg.name].add(provider.name)

    done: set[str] = set()

    def visit(name: str, path: tuple[str, ...]) -> None:
        if name in path:
            raise ManifestError("dependency cycle: " + " -> ".join((*path, name)))
        if name not in done:
            for provider in sorted(edges[name]):
                visit(provider, (*path, name))
            done.add(name)

    for name in edges:
        visit(name, ())
    return edges


def describe(pkg: Package) -> dict:
    from dataclasses import asdict

    return {
        "dependencies": [asdict(dep) for dep in pkg.dependencies],
        "lifecycle": asdict(pkg.lifecycle) if pkg.lifecycle else None,
    }


def upgrade_plan(
    pkg: Package,
    channel: str,
    installed: str,
    *,
    config_schema: int | None = None,
    data_schema: int | None = None,
) -> dict:
    if not SPK_VERSION.fullmatch(installed):
        raise ManifestError("expected an installed DSM version including revision")
    target = pkg.channels[channel]
    if not pkg.lifecycle:
        raise ManifestError(f"{pkg.name}: no declared upgrade policy")
    policy = pkg.lifecycle
    old, new = version_key(installed), version_key(target.spk_version)
    if new < old:
        raise ManifestError("downgrade is not an upgrade path")
    if policy.upgrade == "same-major" and installed.split(".")[0] != target.version.split(".")[0]:
        raise ManifestError("direct major change is not supported")
    if (config_schema is None) != (data_schema is None):
        raise ManifestError("provide both installed config and data schemas")
    pending = []
    if config_schema is not None and data_schema is not None:
        for name, source in (("config", config_schema), ("data", data_schema)):
            if type(source) is not int or source < 1:
                raise ManifestError(f"invalid installed {name} schema")
        pending = schema_steps(policy, config_schema, data_schema)
    elif policy.migrations:
        raise ManifestError("provide both installed schemas for a migration plan")
    steps = [step for step in policy.via.get(channel, ()) if version_key(step) > old]
    return {
        "package": target.id,
        "installed": installed,
        "schema_check": "unknown"
        if config_schema is None
        else ("migration" if pending else "matched"),
        "schema_steps": [] if steps else pending,
        "target": target.spk_version,
        "action": "intermediate"
        if steps
        else "migrate"
        if pending
        else ("unchanged" if installed == target.spk_version else "preflight"),
        "intermediate": steps,
        "check_cluster_separately": policy.upgrade == "cluster",
        "require_upgrade_backup": bool(pending)
        or (policy.upgrade == "same-major" and installed.rsplit("-", 1)[0] != target.version),
        **describe(pkg),
    }
