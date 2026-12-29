"""Markdown release notes for the built SPKs of one channel."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from .assemble import AssembleError, spk_filename
from .manifest import AptUpstream, Channel, Package
from .upstream import LockEntry, UpstreamError, read_lock, sha256_file

# Human-facing release notes are Korean (repository documentation language).
_ARCH_LABELS = {"x86_64": "Intel/AMD 64비트", "aarch64": "ARM 64비트"}


def _release_artifacts(pkg: Package, ch: Channel, lock: dict[str, tuple]) -> list[str]:
    lines = [
        "### 업스트림",
        "",
        f"- 소스 코드 ({pkg.license}): {pkg.upstream.source(ch.version)}",
        f"- {pkg.grade_label}",
        "",
        "| 아키텍처 | 파일 | SHA-256 | 검증 근거 |",
        "| --- | --- | --- | --- |",
    ]
    for arch in pkg.arches:
        lines += [
            f"| `{arch}` | [{e.asset}]({e.url}) | `{e.sha256}` | `{e.signed_by}` |"
            for e in lock[arch]
        ]
    return lines


def _source_link(up: AptUpstream, entry: LockEntry) -> str:
    origin = entry.apt
    source = up.sources[origin.repository]
    pool_dir = entry.url.removeprefix(source.url + "/").rsplit("/", 1)[0]
    return source.source_page.format(
        source=origin.source,
        source_version=quote(origin.source_version, safe="+~"),
        pool_dir=pool_dir,
    )


def _apt_artifacts(
    pkg: Package, ch: Channel, lock: dict[str, tuple], version: str | None = None
) -> list[str]:
    up = pkg.upstream
    version = version or ch.version
    prefix = "" if version == ch.version else f"runtimes/{version}/"
    lines = [
        f"### PostgreSQL 런타임 {version}" if up.runtime_versions else "### 업스트림",
        "",
        f"- {pkg.license} 소스 코드: {up.source(version)}",
        "- 이 SPK는 아래 Debian 패키지를 다시 포장한 것입니다. 저장소 서명(`Release.gpg`)을",
        "  고정한 키로 검증하고, 서명된 색인의 SHA-256과 일치하는 파일만 씁니다.",
        "- 동봉한 패키지는 각자의 라이선스를 따릅니다. 라이선스 정보는 SPK 안",
        f"  `{prefix}usr/share/doc/<패키지>/copyright`에 있습니다.",
        "  대응 소스 코드는 아래 표에 있습니다.",
    ]
    for arch in pkg.arches:
        lines += [
            "",
            f"<details><summary><code>{arch}</code> 구성 패키지 {len(lock[arch])}개</summary>",
            "",
            "| 패키지 | 버전 | 저장소 | SHA-256 | 서명 키 |",
            "| --- | --- | --- | --- | --- |",
        ]
        lines += [
            f"| [{e.apt.package}]({e.url}) | `{e.apt.deb_version}` | {e.apt.repository} "
            f"| `{e.sha256}` | `{e.signed_by}` |"
            for e in lock[arch]
        ]
        lines += ["", "</details>"]

    # One row per source package; arches share them unless their versions differ.
    sources = {
        (e.apt.source, e.apt.source_version, _source_link(up, e))
        for arch in pkg.arches
        for e in lock[arch]
    }
    lines += [
        "",
        f"<details><summary>대응 소스 패키지 {len(sources)}개</summary>",
        "",
        "| 소스 패키지 | 버전 | 위치 |",
        "| --- | --- | --- |",
    ]
    lines += [f"| {name} | `{version}` | <{link}> |" for name, version, link in sorted(sources)]
    lines += ["", "</details>"]
    return lines


def release_notes(pkg: Package, ch: Channel, dist: Path, *, split_provenance: bool = False) -> str:
    """Notes for the SPKs of ch in dist, which must all be built and locked."""
    all_locks = read_lock(pkg)
    lock = all_locks.get(ch.version, {})
    spks = {arch: dist / spk_filename(pkg, ch, arch) for arch in pkg.arches}
    for arch, path in spks.items():
        if not path.is_file():
            raise AssembleError(f"{path}: not built (run 'make build PKG={pkg.name}')")
        if arch not in lock:
            raise UpstreamError(f"{pkg.name}: {ch.version}/{arch} is not locked")

    lines = [
        f"## {ch.displayname} {ch.spk_version} (`{ch.id}`)",
        "",
        pkg.grade_label
        + (f" · [공식 지원 근거]({pkg.dsm_support_url})" if pkg.dsm_support_url else ""),
        "",
        ch.changelog,
        "",
        f"[설치와 첫 사용 안내](https://github.com/ScriptonBasestar/scripton-synology-packages/blob/{ch.release_tag}/packages/{pkg.name}/README.md)",
        "",
        "### 채널과 업데이트 확인",
        "",
        f"- 앱 채널 `{ch.name}` · 릴리스 태그 `{ch.release_tag}`",
        "- 시험판 여부는 릴리스의 Pre-release 표시를 확인하세요. "
        "채널 이름이나 Latest 표시만으로 선택하지 마세요.",
        f"- 이전 파일은 Releases에서 `{ch.id}-v`로 시작하는 태그를 찾고 "
        "설치된 패키지 ID와 아키텍처를 대조하세요.",
        "- 이전 파일을 내려받을 수 있어도 데이터 호환성이 보장되지는 않습니다. "
        "업데이트 전에 지원 경로와 복원 가능한 백업을 확인하세요.",
    ]
    if pkg.install_dep_packages:
        dependencies = ", ".join(f"`{name}`" for name in pkg.install_dep_packages)
        lines.append(f"- DSM 필수 패키지 ID {dependencies}")
    lines += [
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
    ]
    if pkg.unverified_arches:
        names = ", ".join(f"`{arch}`" for arch in pkg.unverified_arches)
        lines += [f"**실장비 미검증:** {names} 파일은 실제 NAS에 설치해 확인하지 않았습니다.", ""]
    artifacts = _apt_artifacts if isinstance(pkg.upstream, AptUpstream) else _release_artifacts
    provenance = artifacts(pkg, ch, lock)
    if isinstance(pkg.upstream, AptUpstream):
        for version in pkg.upstream.runtime_versions:
            if version == ch.version:
                continue
            runtime_lock = all_locks.get(version, {})
            if any(arch not in runtime_lock for arch in pkg.arches):
                raise UpstreamError(f"{pkg.name}: {version} runtime is not locked for every arch")
            provenance += ["", *_apt_artifacts(pkg, ch, runtime_lock, version)]
    if split_provenance:
        path = dist / f"{ch.release_tag}-provenance.md"
        try:
            with path.open("x", encoding="utf-8") as output:
                output.write("\n".join(provenance) + "\n")
            digest = sha256_file(path)
        except OSError as exc:
            raise AssembleError(f"{path}: cannot write provenance: {exc}") from exc
        lines += [
            "### 업스트림",
            "",
            f"소스·라이선스·검증 근거는 첨부 파일 `{path.name}`에서 확인하세요.",
            "",
            f"`SHA-256 {digest}`",
        ]
    else:
        lines += provenance
    lines += ["", "### SPK SHA-256", "", "```"]
    lines += [f"{sha256_file(p)}  {p.name}" for p in spks.values()]
    lines += [
        "```",
        "",
        "같은 커밋에서 아래 명령으로 빌드하면 바이트까지 같은 파일이 나옵니다.",
        "",
        f"`make build PKG={pkg.name} CHANNEL={ch.name}`",
    ]
    return "\n".join(lines)
