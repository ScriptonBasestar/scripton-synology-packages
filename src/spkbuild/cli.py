"""spkbuild command line: validate, lock, build and list Synology packages."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from .assemble import AssembleError, build_spk, firewall_sc, icon_paths, render_templates
from .manifest import ManifestError, Package, discover_packages, find_package
from .upstream import UpstreamError, fetch_locked, lock_package, lock_problems, read_lock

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
    packages = discover_packages(repo_root)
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
                render_templates(pkg, ch)
                firewall_sc(ch)
            except AssembleError as exc:
                problems.append(str(exc))
    return problems


def cmd_validate(args: argparse.Namespace) -> int:
    problems = _check(_repo_root())
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 1
    print("ok: all package manifests, templates and lock files are consistent")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    for pkg in discover_packages(_repo_root()):
        for ch in pkg.channels.values():
            ports = ", ".join(f"{name}={port}" for name, port in ch.ports.items())
            print(
                f"{pkg.name}\t{ch.name}\t{ch.id}\t{ch.spk_version}\t{' '.join(pkg.arches)}\t{ports}"
            )
    return 0


def _selected(repo_root: Path, name: str | None) -> list[Package]:
    return [find_package(repo_root, name)] if name else discover_packages(repo_root)


def cmd_lock(args: argparse.Namespace) -> int:
    repo_root = _repo_root()
    for pkg in _selected(repo_root, args.package):
        cache = repo_root / "build" / "cache" / pkg.name
        changes = lock_package(pkg, cache, refresh=args.refresh)
        for change in changes or ["already up to date"]:
            print(f"{pkg.name}: {change}")
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    repo_root = _repo_root()
    pkg = find_package(repo_root, args.package)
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
            artifact = fetch_locked(pkg, ch.version, arch, cache)
            result = build_spk(
                pkg, ch, arch, artifact, repo_root / "build" / "work", out_dir, epoch
            )
            print(f"built {result.path}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="spkbuild", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("validate", help="validate manifests, templates and lock files (no network)")
    sub.add_parser("list", help="list packages and channels")

    lock = sub.add_parser("lock", help="verify upstream artifacts and update upstream.lock.json")
    lock.add_argument("package", nargs="?", help="package name (default: all)")
    lock.add_argument(
        "--refresh", action="store_true", help="re-download and re-verify existing entries"
    )

    build = sub.add_parser("build", help="build .spk files from locked artifacts")
    build.add_argument("package")
    build.add_argument("--channel", help="channel name (default: all)")
    build.add_argument("--arch", help="DSM arch (default: all declared)")
    build.add_argument("--out", help="output directory (default: dist/)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    handler = {"validate": cmd_validate, "list": cmd_list, "lock": cmd_lock, "build": cmd_build}
    try:
        return handler[args.command](args)
    except _ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
