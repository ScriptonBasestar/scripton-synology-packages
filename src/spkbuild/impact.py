"""Compute CI scope from the same runtime dependencies that drive DSM packaging."""

import re
import subprocess
from pathlib import Path

from .manifest import ManifestError, Package
from .policy import graph
from .scenarios import load_scenarios


def changed_paths(root: Path, base: str) -> list[str]:
    if not re.fullmatch("[a-f0-9]{40}", base):
        raise ManifestError("impact requires a full base commit ID")
    result = subprocess.run(
        ["git", "diff", "--no-renames", "--name-only", "-z", base, "HEAD", "--"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise ManifestError("cannot compare base commit; fetch base history or request full CI")
    return [name.decode(errors="replace") for name in result.stdout.split(b"\0") if name]


def plan(packages: list[Package], changes: list[str] | None, *, stack_only: bool = False) -> dict:
    edges = graph(packages)
    stack = set()
    for pkg in packages:
        scenarios = load_scenarios(pkg)
        if scenarios.suite == "stack":
            stack.add(pkg.name)
        if not edges[pkg.name] <= set(scenarios.integration):
            raise ManifestError(f"{pkg.name}: missing dependency in tests.toml integration")
        edges[pkg.name].update(scenarios.integration)
    # These are the only services actually started by pg-runtime-ci.sh.
    if stack != {"postgresql", "forgejo", "valkey"}:
        raise ManifestError("stack suite does not match the Linux runtime fixture")
    # Miniflux keeps its archive checks and also runs against PostgreSQL.
    fixtures = stack | {"miniflux"}
    selected = set(edges)
    if stack_only:
        selected = fixtures.copy()
    elif changes is not None:
        selected = set()
        for path in changes:
            if path.startswith(("docs/", "pages/")) or path in {"README.md", "AGENTS.md"}:
                continue
            parts = path.split("/")
            if len(parts) < 3 or parts[0] != "packages" or parts[1] not in edges:
                selected = set(edges)
                break
            selected.add(parts[1])
        # Rebuild reverse dependants transitively, then add their runtime fixtures.
        while True:
            more = {name for name, deps in edges.items() if deps & selected} - selected
            if not more:
                break
            selected.update(more)
        while True:
            more = {dep for name in selected for dep in edges[name]} - selected
            if not more:
                break
            selected.update(more)
        if selected & fixtures:
            selected.update(fixtures)
    return {
        "packages": sorted(selected),
        "archive": sorted(selected - stack),
        "stack": sorted(selected & stack),
        "stack_only": stack_only,
    }
