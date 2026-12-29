"""spkbuild command line: validate, lock, build, update and release Synology packages."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from . import candidates, impact, policy, scenarios, source_build, source_lock
from .apt import lock_apt_package
from .assemble import (
    AssembleError,
    build_spk,
    icon_paths,
    render_templates,
)
from .catalog import write_catalog
from .manifest import AptUpstream, ManifestError, Package, discover_packages, find_package
from .notes import release_notes
from .service_ui import GUIDES
from .updates import (
    apply_revision,
    apply_runtime_patches,
    apply_version,
    plan,
    plan_apt,
    release_versions,
    write_report,
)
from .upstream import (
    UpstreamError,
    fetch_locked,
    lock_problems,
    lock_release_package,
    read_lock,
    required_artifacts,
)

_ERRORS = (ManifestError, UpstreamError, AssembleError)


def _repo_root() -> Path:
    cwd = Path.cwd().resolve()
    for candidate in (cwd, *cwd.parents):
        if (candidate / "packages").is_dir() and (candidate / "pyproject.toml").is_file():
            return candidate
    raise ManifestError(f"{cwd}: not inside the repository (no packages/ with pyproject.toml)")


def _source_date_epoch(repo_root: Path) -> int:
    """SOURCE_DATE_EPOCH, else the HEAD commit time, so builds are reproducible."""
    env = os.environ.get("SOURCE_DATE_EPOCH")
    if env is not None:
        if not env.isdigit():
            raise AssembleError(f"SOURCE_DATE_EPOCH must be an integer, got '{env}'")
        return int(env)
    result = subprocess.run(
        ["git", "-C", str(repo_root), "log", "-1", "--format=%ct"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip().isdigit():
        raise AssembleError(
            "cannot determine build timestamp: set SOURCE_DATE_EPOCH or build from a commit "
            f"({result.stderr.strip()})"
        )
    return int(result.stdout.strip())


def _check(repo_root: Path) -> list[str]:
    problems: list[str] = []
    source_lock.validate(repo_root)
    packages = discover_packages(repo_root)
    impact.plan(packages, None)
    seen_ids: dict[str, str] = {}
    seen_ports: dict[int, str] = {}
    for pkg in packages:
        if not pkg.license_path.is_file():
            problems.append(f"{pkg.name}: missing {pkg.license_path.name}")
        try:
            icon_paths(pkg)
        except AssembleError as exc:
            problems.append(str(exc))
        problems.extend(lock_problems(pkg, read_lock(pkg)))
        for ch in pkg.channels.values():
            owner = f"{pkg.name}/{ch.name}"
            if ch.id in seen_ids:
                problems.append(f"{owner}: package id '{ch.id}' already used by {seen_ids[ch.id]}")
            seen_ids[ch.id] = owner
            # Distinct ports let every channel of every package be installed side by side.
            for port in ch.ports.values():
                if port in seen_ports:
                    problems.append(f"{owner}: port {port} already used by {seen_ports[port]}")
                seen_ports[port] = owner
            try:
                for arch in pkg.arches:
                    render_templates(pkg, ch, arch)
            except AssembleError as exc:
                problems.append(str(exc))
    return problems


def cmd_impact(args: argparse.Namespace) -> int:
    root = _repo_root()
    changes = impact.changed_paths(root, args.base) if args.base else None
    print(json.dumps(impact.plan(discover_packages(root), changes, stack_only=args.stack_only)))
    return 0


def cmd_upgrade_plan(args: argparse.Namespace) -> int:
    pkg = find_package(_repo_root(), args.package)
    if args.channel not in pkg.channels:
        raise ManifestError(f"{pkg.name}: select a valid channel")
    print(
        json.dumps(
            policy.upgrade_plan(
                pkg,
                args.channel,
                args.installed,
                config_schema=args.installed_config_schema,
                data_schema=args.installed_data_schema,
            ),
            indent=2,
        )
    )
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    problems = _check(_repo_root())
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 1
    print("ok: all package manifests, templates and lock files are consistent")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    packages = discover_packages(_repo_root())
    if args.json:
        rows = [
            {
                "package": pkg.name,
                "channel": ch.name,
                "id": ch.id,
                "version": ch.version,
                "spk_version": ch.spk_version,
                "tag": ch.release_tag,
                "displayname": ch.displayname,
                "verification_grade": pkg.verification_grade,
                "dsm_support": pkg.dsm_support,
                "dsm_support_url": pkg.dsm_support_url,
                "arches": list(pkg.arches),
                "service_manager": pkg.name in GUIDES,
                "policy": policy.describe(pkg),
                "scenarios": asdict(scenarios.load_scenarios(pkg)),
            }
            for pkg in packages
            for ch in pkg.channels.values()
        ]
        print(json.dumps(rows, indent=2))
        return 0
    # Human-readable table; the headers match the `make build` variables.
    # Scripts use --json.
    table = [("PKG", "CHANNEL", "ID", "VERSION", "ARCH", "VERIFY", "DSM_SUPPORT", "PORTS")]
    for pkg in packages:
        for ch in pkg.channels.values():
            ports = ", ".join(f"{name}={port}" for name, port in ch.ports.items())
            table.append(
                (
                    pkg.name,
                    ch.name,
                    ch.id,
                    ch.spk_version,
                    " ".join(pkg.arches),
                    pkg.verification_grade,
                    pkg.dsm_support,
                    ports,
                )
            )
    widths = [max(len(row[i]) for row in table) for i in range(len(table[0]) - 1)]
    for row in table:
        cells = [cell.ljust(width) for cell, width in zip(row, widths, strict=False)]
        print("  ".join([*cells, row[-1]]))
    return 0


def _selected(repo_root: Path, name: str | None) -> list[Package]:
    return [find_package(repo_root, name)] if name else discover_packages(repo_root)


def cmd_lock(args: argparse.Namespace) -> int:
    repo_root = _repo_root()
    for pkg in _selected(repo_root, args.package):
        cache = repo_root / "build" / "cache" / pkg.name
        if isinstance(pkg.upstream, AptUpstream):
            changes = lock_apt_package(
                pkg, cache, refresh=args.refresh, allow_downgrade=args.allow_downgrade
            )
        else:
            changes = lock_release_package(pkg, cache, refresh=args.refresh)
        for change in changes or ["already up to date"]:
            print(f"{pkg.name}: {change}")
    return 0


def cmd_prefetch(args: argparse.Namespace) -> int:
    root = _repo_root()
    cache = Path(args.from_cache) if args.from_cache else root / "build/cache"
    packages = (
        [find_package(root, name) for name in args.packages]
        if args.packages
        else discover_packages(root)
    )
    for pkg in packages:
        paths = set()
        if args.arch and args.arch not in pkg.arches:
            raise ManifestError(f"{pkg.name}: unsupported arch {args.arch}")
        for version, arch in required_artifacts(pkg):
            if args.arch and args.arch != arch:
                continue
            paths.update(fetch_locked(pkg, version, arch, cache / pkg.name, offline=args.offline))
        print(f"{pkg.name}: {len(paths)} verified objects", flush=True)
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    repo_root = _repo_root()
    pkg = find_package(repo_root, args.package)
    policy.graph(discover_packages(repo_root))
    if args.channel and args.channel not in pkg.channels:
        raise ManifestError(f"{pkg.name}: unknown channel '{args.channel}' {sorted(pkg.channels)}")
    if args.arch and args.arch not in pkg.arches:
        raise ManifestError(f"{pkg.name}: unknown arch '{args.arch}' {list(pkg.arches)}")

    channels = [pkg.channels[args.channel]] if args.channel else list(pkg.channels.values())
    arches = [args.arch] if args.arch else list(pkg.arches)
    epoch = _source_date_epoch(repo_root)
    cache = repo_root / "build" / "cache" / pkg.name
    out_dir = Path(args.out).resolve() if args.out else repo_root / "dist"

    for ch in channels:
        for arch in arches:
            artifacts = fetch_locked(pkg, ch.version, arch, cache, offline=args.offline)
            runtimes = {}
            if isinstance(pkg.upstream, AptUpstream):
                runtimes = {
                    version: fetch_locked(pkg, version, arch, cache, offline=args.offline)
                    for version in pkg.upstream.runtime_versions
                    if version != ch.version
                }
            result = build_spk(
                pkg, ch, arch, artifacts, repo_root / "build" / "work", out_dir, epoch, runtimes
            )
            print(f"built {result.path}")
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    repo_root = _repo_root()
    found = []
    for pkg in _selected(repo_root, args.package):
        if isinstance(pkg.upstream, AptUpstream):
            updates = plan_apt(pkg)
        else:
            updates = plan(pkg, release_versions(pkg))
        for update in updates:
            where = f"{update.package}/{update.channel}"
            if update.review_candidate:
                print(
                    f"{where}: {update.review_candidate} requires B digest approval (not applied)"
                )
            if update.patch:
                print(f"{where}: {update.current} -> {update.patch}")
                if args.apply:
                    pkg = apply_version(pkg, update.channel, update.patch)
            for d in update.drift:
                print(f"{where}: rebuild needed: {d.arch} {d.package} {d.locked} -> {d.offered}")
            if update.drift and args.apply:
                pkg = apply_revision(pkg, update.channel, update.drift)
            if update.runtime_patches:
                print(f"{where}: new bundled runtimes {', '.join(update.runtime_patches)}")
                if args.apply:
                    pkg = apply_runtime_patches(
                        pkg,
                        update.channel,
                        update.runtime_patches,
                        bump=not update.patch and not update.drift,
                    )
            if update.pending:
                print(
                    f"{where}: waiting: {update.current} is replaced only in part "
                    f"({', '.join(update.pending)}); bundled packages are not checked"
                )
            if update.runtime_candidate:
                print(f"{where}: runtime candidate {update.runtime_candidate} (review only)")
            if update.major:
                print(f"{where}: new major {update.major} available (not applied)")
        found.extend(updates)
    if not found:
        print("all channels are up to date")
    if args.report:
        write_report(Path(args.report), found)
    if args.apply and any(u.patch or u.drift or u.runtime_patches for u in found):
        for name in sorted({u.package for u in found if u.drift}):
            print(f"next: make lock PKG={name} REFRESH=1")
        print("next: make lock, then make validate and build the changed packages")
    return 0


def cmd_release_notes(args: argparse.Namespace) -> int:
    pkg = find_package(_repo_root(), args.package)
    if args.channel not in pkg.channels:
        raise ManifestError(f"{pkg.name}: unknown channel '{args.channel}' {sorted(pkg.channels)}")
    print(
        release_notes(
            pkg,
            pkg.channels[args.channel],
            Path(args.dist).resolve(),
            split_provenance=args.split_provenance,
        )
    )
    return 0


def cmd_catalog(args: argparse.Namespace) -> int:
    repo_root = _repo_root()
    written = write_catalog(
        repo_root,
        discover_packages(repo_root),
        Path(args.dist).resolve(),
        args.repo,
        args.site_url,
        Path(args.out).resolve(),
    )
    for index in written:
        print(f"wrote {index}")
    return 0


def cmd_source_build(args: argparse.Namespace) -> int:
    result = source_build.run(
        _repo_root(), args.package, args.arch, args.command == "source-builder"
    )
    print(json.dumps(result, indent=2))
    return 0


def cmd_source_lock(args: argparse.Namespace) -> int:
    result = source_lock.run(_repo_root(), args.package, args.inspect)
    print(json.dumps(result, indent=2))
    return 0


def cmd_candidates(args: argparse.Namespace) -> int:
    rows = candidates.planned(_repo_root(), args.package)
    for row in rows:
        if args.refresh:
            row.update(candidates.inspect(row))
        if not args.json:
            print(candidates.describe(row), flush=True)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    return int(any("error" in row for row in rows))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="spkbuild", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("validate", help="validate manifests, templates and lock files (no network)")
    changes = sub.add_parser("impact", help="plan package builds and integration coverage")
    scope = changes.add_mutually_exclusive_group()
    scope.add_argument("--base", help="full commit ID to compare with HEAD (default: full)")
    scope.add_argument("--stack-only", action="store_true", help="only Linux integration fixtures")
    upgrade = sub.add_parser("upgrade-plan", help="inspect same-channel DSM upgrade prerequisites")
    upgrade.add_argument("package")
    upgrade.add_argument("--channel", required=True)
    upgrade.add_argument("--installed-config-schema", type=int)
    upgrade.add_argument("--installed-data-schema", type=int)
    upgrade.add_argument("--installed", required=True, help="installed SPK version with revision")
    list_p = sub.add_parser("list", help="list packages and channels")
    list_p.add_argument("--json", action="store_true", help="machine-readable output")

    for action, description in (
        ("source-builder", "inspect and archive preloaded native Linux builder images"),
        ("source-build", "build locked source twice offline and compare static executables"),
    ):
        target = sub.add_parser(action, help=description)
        target.add_argument("package")
        target.add_argument("--arch", choices=("x86_64", "aarch64"))

    src = sub.add_parser("source-lock", help="verify signed source inputs and lock them")
    src.add_argument("package")
    src.add_argument(
        "--inspect", action="store_true", help="report evidence without writing a lock"
    )

    pending = sub.add_parser("candidates", help="list planned packages and their blockers")
    pending.add_argument("package", nargs="?", help="planned product name (default: all)")
    pending.add_argument("--refresh", action="store_true", help="read upstream metadata online")
    pending.add_argument("--json", action="store_true", help="machine-readable output")

    lock = sub.add_parser("lock", help="verify upstream artifacts and update upstream.lock.json")
    lock.add_argument("package", nargs="?", help="package name (default: all)")
    lock.add_argument(
        "--refresh", action="store_true", help="re-download and re-verify existing entries"
    )

    lock.add_argument(
        "--allow-downgrade",
        action="store_true",
        help="apt only: accept package versions older than the locked ones",
    )

    update = sub.add_parser("update", help="check upstream for newer releases (network)")
    update.add_argument("package", nargs="?", help="package name (default: all)")
    update.add_argument(
        "--apply", action="store_true", help="bump channels to the newest release of their major"
    )
    update.add_argument("--report", help="write the findings as JSON to this file")

    notes = sub.add_parser("release-notes", help="print Markdown release notes for built SPKs")
    notes.add_argument("package")
    notes.add_argument("--channel", required=True)
    notes.add_argument("--dist", default="dist", help="directory holding the built SPKs")
    notes.add_argument(
        "--split-provenance",
        action="store_true",
        help="write upstream details to a new <tag>-provenance.md in --dist and print a summary",
    )

    catalog = sub.add_parser(
        "catalog", help="write the static Package Center source from released SPKs"
    )
    catalog.add_argument("--dist", required=True, help="directory holding every released SPK")
    catalog.add_argument("--repo", required=True, help="GitHub repository, OWNER/NAME")
    catalog.add_argument("--site-url", required=True, help="https URL the source is served at")
    catalog.add_argument("--out", required=True, help="output directory (must not exist)")

    prefetch = sub.add_parser("prefetch", help="archive and verify locked artifacts")
    prefetch.add_argument("packages", nargs="*", help="package names (default: all)")
    prefetch.add_argument("--arch", help="limit to one DSM architecture")
    prefetch.add_argument("--from-cache", help="import from a previous build/cache directory")

    build = sub.add_parser("build", help="build .spk files from locked artifacts")
    build.add_argument("package")
    for command in (prefetch, build):
        command.add_argument(
            "--offline",
            action="store_true",
            default=os.environ.get("SPKBUILD_OFFLINE") == "1",
            help="never download missing artifacts",
        )
    build.add_argument("--channel", help="channel name (default: all)")
    build.add_argument("--arch", help="DSM arch (default: all declared)")
    build.add_argument("--out", help="output directory (default: dist/)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    handler = {
        "validate": cmd_validate,
        "list": cmd_list,
        "candidates": cmd_candidates,
        "source-lock": cmd_source_lock,
        "source-builder": cmd_source_build,
        "source-build": cmd_source_build,
        "lock": cmd_lock,
        "impact": cmd_impact,
        "upgrade-plan": cmd_upgrade_plan,
        "build": cmd_build,
        "prefetch": cmd_prefetch,
        "update": cmd_update,
        "release-notes": cmd_release_notes,
        "catalog": cmd_catalog,
    }
    try:
        return handler[args.command](args)
    except _ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
