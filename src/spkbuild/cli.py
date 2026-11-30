"""spkbuild command line: validate, lock, build, update and release Synology packages."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from .apt import lock_apt_package
from .assemble import (
    AssembleError,
    build_spk,
    icon_paths,
    render_templates,
    spk_filename,
)
from .catalog import write_catalog
from .manifest import AptUpstream, ManifestError, Package, discover_packages, find_package
from .updates import (
    apply_revision,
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
    sha256_file,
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
                for arch in pkg.arches:
                    render_templates(pkg, ch, arch)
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
                "arches": list(pkg.arches),
            }
            for pkg in packages
            for ch in pkg.channels.values()
        ]
        print(json.dumps(rows, indent=2))
        return 0
    # Human-readable table; the headers match the `make build` variables.
    # Scripts use --json.
    table = [("PKG", "CHANNEL", "ID", "VERSION", "ARCH", "PORTS")]
    for pkg in packages:
        for ch in pkg.channels.values():
            ports = ", ".join(f"{name}={port}" for name, port in ch.ports.items())
            table.append((pkg.name, ch.name, ch.id, ch.spk_version, " ".join(pkg.arches), ports))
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
            artifacts = fetch_locked(pkg, ch.version, arch, cache)
            result = build_spk(
                pkg, ch, arch, artifacts, repo_root / "build" / "work", out_dir, epoch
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
            if update.patch:
                print(f"{where}: {update.current} -> {update.patch}")
                if args.apply:
                    pkg = apply_version(pkg, update.channel, update.patch)
            for d in update.drift:
                print(f"{where}: rebuild needed: {d.arch} {d.package} {d.locked} -> {d.offered}")
            if update.drift and args.apply:
                pkg = apply_revision(pkg, update.channel, update.drift)
            if update.major:
                print(f"{where}: new major {update.major} available (not applied)")
        found.extend(updates)
    if not found:
        print("all channels are up to date")
    if args.report:
        write_report(Path(args.report), found)
    if args.apply and any(u.patch or u.drift for u in found):
        for name in sorted({u.package for u in found if u.drift}):
            print(f"next: make lock PKG={name} REFRESH=1")
        print("next: make lock, then make validate and build the changed packages")
    return 0


# Human-facing release notes are Korean (repository documentation language).
_ARCH_LABELS = {"x86_64": "Intel/AMD 64비트", "aarch64": "ARM 64비트"}


def cmd_release_notes(args: argparse.Namespace) -> int:
    repo_root = _repo_root()
    pkg = find_package(repo_root, args.package)
    if args.channel not in pkg.channels:
        raise ManifestError(f"{pkg.name}: unknown channel '{args.channel}' {sorted(pkg.channels)}")
    ch = pkg.channels[args.channel]
    dist = Path(args.dist).resolve()
    lock = read_lock(pkg).get(ch.version, {})
    spks = {arch: dist / spk_filename(pkg, ch, arch) for arch in pkg.arches}
    for arch, path in spks.items():
        if not path.is_file():
            raise AssembleError(f"{path}: not built (run 'make build PKG={pkg.name}')")
        if arch not in lock:
            raise UpstreamError(f"{pkg.name}: {ch.version}/{arch} is not locked")

    lines = [
        f"## {ch.displayname} {ch.spk_version} (`{ch.id}`)",
        "",
        ch.changelog,
        "",
        "### 어떤 파일을 받나요",
        "",
        "NAS에 SSH로 접속해 `uname -m` 결과와 같은 아키텍처를 고릅니다.",
        "",
        "| `uname -m` | CPU | 파일 |",
        "| --- | --- | --- |",
    ]
    lines += [f"| `{a}` | {_ARCH_LABELS[a]} | `{p.name}` |" for a, p in spks.items()]
    lines += [
        "",
        "그 밖의 아키텍처(32비트 ARM `armv7l` 등)는 지원하지 않습니다.",
        f"DSM {pkg.os_min_ver} 이상, 패키지 센터 → 수동 설치.",
        "",
        "### 업스트림",
        "",
        f"- 소스 코드 ({pkg.license}): {pkg.upstream.source(ch.version)}",
        "- 서명 검증을 거쳐 고정된 업스트림 바이너리:",
        "",
        "| 아키텍처 | 파일 | SHA-256 | 서명 키 |",
        "| --- | --- | --- | --- |",
    ]
    for arch in pkg.arches:
        lines += [
            f"| `{arch}` | [{e.asset}]({e.url}) | `{e.sha256}` | `{e.signed_by}` |"
            for e in lock[arch]
        ]
    lines += ["", "### SPK SHA-256", "", "```"]
    lines += [f"{sha256_file(p)}  {p.name}" for p in spks.values()]
    lines += [
        "```",
        "",
        "같은 커밋에서 아래 명령으로 빌드하면 바이트까지 같은 파일이 나옵니다.",
        "",
        f"`make build PKG={pkg.name} CHANNEL={ch.name}`",
    ]
    print("\n".join(lines))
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="spkbuild", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("validate", help="validate manifests, templates and lock files (no network)")
    list_p = sub.add_parser("list", help="list packages and channels")
    list_p.add_argument("--json", action="store_true", help="machine-readable output")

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

    catalog = sub.add_parser(
        "catalog", help="write the static Package Center source from released SPKs"
    )
    catalog.add_argument("--dist", required=True, help="directory holding every released SPK")
    catalog.add_argument("--repo", required=True, help="GitHub repository, OWNER/NAME")
    catalog.add_argument("--site-url", required=True, help="https URL the source is served at")
    catalog.add_argument("--out", required=True, help="output directory (must not exist)")

    build = sub.add_parser("build", help="build .spk files from locked artifacts")
    build.add_argument("package")
    build.add_argument("--channel", help="channel name (default: all)")
    build.add_argument("--arch", help="DSM arch (default: all declared)")
    build.add_argument("--out", help="output directory (default: dist/)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    handler = {
        "validate": cmd_validate,
        "list": cmd_list,
        "lock": cmd_lock,
        "build": cmd_build,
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
