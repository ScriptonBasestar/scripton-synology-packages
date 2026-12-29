"""Maintain the lock file, fetch locked artifacts and lock release upstreams.

Trust model:
- ``lock`` verifies each artifact against pinned keys or GitHub release identity and
  records its SHA-256 in ``upstream.lock.json``. Release files require GPG and a checksum
  or an explicit GitHub release attestation, except for separately approved B digests. An
  apt upstream signs repository metadata (checked in ``apt``).
- ``build`` only accepts an artifact whose SHA-256 matches the lock entry, so
  builds are reproducible and every download location stays untrusted.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from .manifest import AptUpstream, Package, ReleaseUpstream

LOCK_SCHEMA = 2
# Schema 1 (one entry per version and arch) is read only by ``lock``, to migrate it.
_MIGRATABLE_SCHEMA = 1
_CHUNK = 1 << 20
_TIMEOUT_SECONDS = 120
_USER_AGENT = "spkbuild (scripton-synology-packages)"


class UpstreamError(Exception):
    """Downloading or verifying an upstream artifact failed."""


@dataclass(frozen=True)
class AptOrigin:
    """Where a locked .deb came from, for re-fetching, review and release notes."""

    repository: str  # source name in the manifest
    package: str
    deb_version: str
    source: str  # Debian source package
    source_version: str
    archive_url: str


@dataclass(frozen=True)
class LockEntry:
    asset: str
    url: str
    sha256: str
    # Signer identity for A, explicit unsigned marker for B.
    signed_by: str
    apt: AptOrigin | None = None

    def to_json(self) -> dict[str, str]:
        data = {
            "asset": self.asset,
            "url": self.url,
            "sha256": self.sha256,
            "signed_by": self.signed_by,
        }
        if self.apt is not None:
            data.update(asdict(self.apt))
        return data

    @classmethod
    def from_json(cls, data: dict[str, str]) -> LockEntry:
        common = {"asset", "url", "sha256", "signed_by"}
        if not all(isinstance(value, str) and value for value in data.values()):
            raise ValueError("lock entry values must be non-empty strings")
        origin = {key: value for key, value in data.items() if key not in common}
        # Both constructors reject unknown and missing keys with TypeError.
        return cls(
            **{key: value for key, value in data.items() if key in common},
            apt=AptOrigin(**origin) if origin else None,
        )


Lock = dict[str, dict[str, tuple[LockEntry, ...]]]  # version -> arch -> entries


def download(url: str, dest: Path) -> None:
    """Download url to dest atomically (via a .part file)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with (
            urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as resp,
            part.open("wb") as out,
        ):
            shutil.copyfileobj(resp, out, _CHUNK)
    except OSError as exc:
        part.unlink(missing_ok=True)
        raise UpstreamError(f"download failed: {url}: {exc}") from exc
    part.replace(dest)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_lock(pkg: Package, *, migrate: bool = False) -> Lock:
    """Load the lock file. Only ``lock`` passes migrate=True to accept schema 1."""
    if not pkg.lock_path.exists():
        return {}
    try:
        data = json.loads(pkg.lock_path.read_text(encoding="utf-8"))
        schema = data.get("schema")
        accepted = (LOCK_SCHEMA, _MIGRATABLE_SCHEMA) if migrate else (LOCK_SCHEMA,)
        if schema not in accepted:
            raise UpstreamError(
                f"{pkg.lock_path}: unsupported schema {schema} (expected {LOCK_SCHEMA}); "
                f"run 'make lock PKG={pkg.name} REFRESH=1'"
            )
        lock: Lock = {}
        for version, arches in data["artifacts"].items():
            for arch, value in arches.items():
                entries = [value] if schema == _MIGRATABLE_SCHEMA else value
                if not isinstance(entries, list) or not entries:
                    raise ValueError(f"{version}/{arch}: expected a non-empty list")
                lock.setdefault(version, {})[arch] = tuple(
                    LockEntry.from_json(entry) for entry in entries
                )
        return lock
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise UpstreamError(f"{pkg.lock_path}: malformed lock file: {exc}") from exc


def write_lock(pkg: Package, lock: Lock) -> None:
    data = {
        "schema": LOCK_SCHEMA,
        "artifacts": {
            version: {
                arch: [entry.to_json() for entry in lock[version][arch]]
                for arch in sorted(lock[version])
            }
            for version in sorted(lock)
        },
    }
    pkg.lock_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def required_artifacts(pkg: Package) -> list[tuple[str, str]]:
    """(version, arch) pairs referenced by the manifest's channels."""
    versions = {ch.version for ch in pkg.channels.values()}
    if isinstance(pkg.upstream, AptUpstream):
        versions.update(pkg.upstream.runtime_versions)
    versions = sorted(versions)
    return [(version, arch) for version in versions for arch in pkg.arches]


def _release_problems(
    up: ReleaseUpstream, version: str, arch: str, entries: tuple[LockEntry, ...]
) -> list[str]:
    if len(entries) != 1 or entries[0].apt is not None:
        return ["expected exactly one release artifact"]
    entry = entries[0]
    if entry.asset != up.asset_name(arch, version):
        return ["lock asset differs from manifest"]
    if up.approved_sha256:
        if (
            version != up.approved_version
            or entry.sha256 != up.approved_sha256.get(arch)
            or entry.signed_by != _review_identity(up, version)
        ):
            return ["B approval differs from locked digest, version or identity"]
    elif up.github_release:
        if entry.signed_by != _release_identity(up, version):
            return ["GitHub release identity differs from manifest"]
    elif not re.fullmatch("[0-9A-F]{40}", entry.signed_by):
        return ["expected a GPG signer fingerprint"]
    if entry.url != up.asset_url(arch, version):
        return ["lock url differs from manifest"]
    return []


def _apt_problems(
    up: AptUpstream, version: str, arch: str, entries: tuple[LockEntry, ...]
) -> list[str]:
    problems: list[str] = []
    expected = up.package_names(arch)
    locked: list[str] = []
    for entry in entries:
        origin = entry.apt
        if origin is None:
            return [f"{entry.asset}: not an apt lock entry"]
        locked.append(origin.package)
        if origin.package not in expected:
            continue  # reported by the selection comparison below
        repository = up.sources.get(origin.repository)
        if repository is None or origin.repository not in up.allowed_sources(origin.package):
            problems.append(f"{origin.package}: source '{origin.repository}' is not selected")
            continue
        if not entry.url.startswith(repository.url + "/"):
            problems.append(f"{origin.package}: lock url differs from manifest")
        if not set(entry.signed_by.split(",")) <= repository.pinned_fprs:
            problems.append(f"{origin.package}: signer is not a pinned key")
        versioned = origin.package in up.versioned_packages
        if versioned and up.channel_version(origin.deb_version) != version:
            problems.append(f"{origin.package}: {origin.deb_version} is not {version}")
    if sorted(locked) != sorted(expected):
        missing = sorted(set(expected) - set(locked))
        extra = sorted(set(locked) - set(expected))
        problems.append(f"locked packages differ from selection (missing {missing}, extra {extra})")
    return problems


def entry_problems(
    pkg: Package, version: str, arch: str, entries: tuple[LockEntry, ...]
) -> list[str]:
    """Why the locked entries no longer satisfy the manifest; empty when they do."""
    up = pkg.upstream
    if isinstance(up, AptUpstream):
        return _apt_problems(up.runtime(version), version, arch, entries)
    return _release_problems(up, version, arch, entries)


def lock_problems(pkg: Package, lock: Lock) -> list[str]:
    """Differences between the manifest and its lock file; empty when in sync."""
    problems: list[str] = []
    required = required_artifacts(pkg)
    for version, arch in required:
        entries = lock.get(version, {}).get(arch)
        if entries is None:
            problems.append(f"{pkg.name}: {version}/{arch} is not locked")
            continue
        problems.extend(
            f"{pkg.name}: {version}/{arch} {problem}"
            for problem in entry_problems(pkg, version, arch, entries)
        )
    stale = {(v, a) for v, arches in lock.items() for a in arches} - set(required)
    problems.extend(f"{pkg.name}: {v}/{a} is locked but unused" for v, a in sorted(stale))
    return problems


def pruned_changes(old: Lock, new: Lock) -> list[str]:
    return [
        f"pruned unused {version}/{arch}"
        for version, arches in sorted(old.items())
        for arch in sorted(arches)
        if arch not in new.get(version, {})
    ]


@contextmanager
def gnupg_home() -> Iterator[Path]:
    home = Path(tempfile.mkdtemp(prefix="spkbuild-gnupg-"))
    try:
        home.chmod(0o700)
        yield home
    finally:
        shutil.rmtree(home)


# Per-signature verdicts other than GOODSIG (gnupg doc/DETAILS emits exactly one
# per signature). KEYEXPIRED/KEYREVOKED are not used: gpg prints them for any
# expired subkey in the keyring, and the Forgejo key carries retired subkeys.
_REJECTED_GPG_STATUS = frozenset({"BADSIG", "ERRSIG", "EXPSIG", "EXPKEYSIG", "REVKEYSIG"})


def run_gpg(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    gpg = shutil.which("gpg")
    if gpg is None:
        raise UpstreamError("gpg is required to verify upstream signatures but was not found")
    return subprocess.run(
        [gpg, "--homedir", str(home), "--batch", "--no-tty", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )


def verify_signature(home: Path, artifact: Path, signature: Path, primary_fpr: str) -> str:
    """Verify signature and return the signing (sub)key fingerprint.

    The signature must be valid and made by a key whose primary fingerprint is
    primary_fpr; trust-db state is irrelevant because the fingerprint is pinned.
    gpg reports VALIDSIG for cryptographically correct signatures even when the key
    is expired or revoked, so the exit status, GOODSIG and the absence of every
    expiry/revocation status are all required as well (gnupg doc/DETAILS).
    """
    result = run_gpg(home, "--status-fd", "1", "--verify", str(signature), str(artifact))
    statuses = [line.split() for line in result.stdout.splitlines() if line.startswith("[GNUPG:]")]
    keywords = {fields[1] for fields in statuses if len(fields) > 1}
    rejected = sorted(keywords & _REJECTED_GPG_STATUS)
    if result.returncode != 0 or rejected or "GOODSIG" not in keywords:
        reason = ", ".join(rejected) or f"gpg exit status {result.returncode}"
        raise UpstreamError(
            f"{artifact.name}: signature not accepted ({reason})\n{result.stderr.strip()}"
        )
    valid = [fields for fields in statuses if len(fields) >= 12 and fields[1] == "VALIDSIG"]
    if len(valid) != 1:
        raise UpstreamError(f"{artifact.name}: expected exactly one VALIDSIG, got {len(valid)}")
    # [GNUPG:] VALIDSIG <fpr> <date> <ts> <expire> <ver> <reserved> <pk> <hash> <class>
    #          <primary-fpr>   (field 11 after the tag)
    fields = valid[0]
    if fields[11] != primary_fpr:
        raise UpstreamError(
            f"{artifact.name}: signed by primary key {fields[11]}, expected {primary_fpr}"
        )
    return fields[2]


def _upstream_checksum(path: Path, asset: str) -> str:
    """Parse a sha256sum-style file and return the digest for asset."""
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == asset:
            return parts[0].lower()
        if len(parts) == 1:
            return parts[0].lower()
    raise UpstreamError(f"{path.name}: no checksum for {asset}")


def import_key(home: Path, url: str, dest: Path) -> None:
    download(url, dest)
    result = run_gpg(home, "--import", str(dest))
    if result.returncode != 0:
        raise UpstreamError(f"importing signing key {url} failed: {result.stderr.strip()}")


def _release_identity(up: ReleaseUpstream, version: str) -> str:
    return f"github:{up.github_release}@{up.tag_format.format(version=version)}"


def _review_identity(up: ReleaseUpstream, version: str) -> str:
    return "unsigned:B:" + _release_identity(up, version)


def _verify_reviewed(
    up: ReleaseUpstream, version: str, arch: str, digest: str, metadata: Path
) -> str:
    asset = up.asset_name(arch, version)
    if (
        version != up.approved_version
        or not up.approved_sha256
        or up.approved_sha256.get(arch) != digest
    ):
        raise UpstreamError(f"{asset}: B digest is not approved for {version}/{arch}")
    tag = up.tag_format.format(version=version)
    download(f"{up.releases_api}/tags/{tag}", metadata)
    try:
        release = json.loads(metadata.read_bytes())
        matches = [item for item in release["assets"] if item["name"] == asset]
        if (
            release["tag_name"] != tag
            or release["draft"] is not False
            or len(matches) != 1
            or matches[0]["browser_download_url"] != up.asset_url(arch, version)
            or matches[0]["digest"] != "sha256:" + digest
        ):
            raise UpstreamError(f"{asset}: GitHub metadata disagrees with B approval")
    except (KeyError, TypeError, ValueError) as exc:
        raise UpstreamError(f"{asset}: invalid GitHub release metadata") from exc
    return _review_identity(up, version)


def _verify_github(up: ReleaseUpstream, version: str, artifact: Path) -> str:
    tag = up.tag_format.format(version=version)
    try:
        result = subprocess.run(
            [
                "gh",
                "release",
                "verify-asset",
                tag,
                str(artifact.resolve()),
                "--repo",
                f"github.com/{up.github_release}",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpstreamError(f"{artifact.name}: cannot verify GitHub release: {exc}") from exc
    if result.returncode:
        raise UpstreamError(
            f"{artifact.name}: GitHub release verification failed: {result.stderr.strip()}"
        )
    return _release_identity(up, version)


def lock_release_package(pkg: Package, cache_dir: Path, refresh: bool = False) -> list[str]:
    """Bring a release upstream's lock in sync with the manifest; return changes."""
    up = pkg.upstream
    if not isinstance(up, ReleaseUpstream):
        raise UpstreamError(f"{pkg.name}: not a release upstream")
    lock = read_lock(pkg, migrate=True)
    updated: Lock = {}
    changes: list[str] = []

    cache_dir.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(prefix="spkbuild-lock-", dir=cache_dir) as tmp_name,
        gnupg_home() as home,
    ):
        tmp = Path(tmp_name)
        key_imported = False
        for version, arch in required_artifacts(pkg):
            url = up.asset_url(arch, version)
            previous = lock.get(version, {}).get(arch)
            existing = previous[0] if previous else None
            if previous and not refresh and not _release_problems(up, version, arch, previous):
                updated.setdefault(version, {})[arch] = (existing,)
                continue

            asset = up.asset_name(arch, version)
            # Verify an isolated file before publishing to the shared build cache.
            artifact = tmp / asset
            download(url, artifact)
            digest = sha256_file(artifact)
            if up.approved_sha256:
                signed_by = _verify_reviewed(up, version, arch, digest, tmp / "release.json")
            elif up.github_release:
                signed_by = _verify_github(up, version, artifact)
            else:
                if not key_imported:
                    import_key(home, up.signing_key_url, tmp / "signing-key.asc")
                    key_imported = True
                signature = tmp / (asset + up.signature_suffix)
                checksum = tmp / (asset + up.checksum_suffix)
                download(url + up.signature_suffix, signature)
                download(url + up.checksum_suffix, checksum)
                signed_by = verify_signature(home, artifact, signature, up.signing_key_fpr)
                published = _upstream_checksum(checksum, asset)
                if digest != published:
                    raise UpstreamError(f"{asset}: sha256 {digest} != published {published}")

            if existing is not None and existing.url == url and existing.sha256 != digest:
                # Same release URL, different bytes: upstream replaced a published
                # artifact. Never re-pin silently; a human must investigate.
                raise UpstreamError(
                    f"{asset}: upstream bytes changed for a locked URL "
                    f"({existing.sha256} -> {digest}); lock left unchanged"
                )

            target = cache_dir / version if up.github_release else cache_dir
            target.mkdir(parents=True, exist_ok=True)
            artifact.replace(target / asset)
            entry = LockEntry(asset=asset, url=url, sha256=digest, signed_by=signed_by)
            archive_verified(pkg, entry, target)
            updated.setdefault(version, {})[arch] = (entry,)
            if existing != entry:
                changes.append(f"locked {version}/{arch} sha256={digest}")

    changes.extend(pruned_changes(lock, updated))
    write_lock(pkg, updated)
    return changes


def archive_verified(pkg: Package, entry: LockEntry, directory: Path) -> None:
    """Preserve a freshly verified lock input without performing another download."""
    _fetch_entry(pkg, entry, directory, offline=True)


def archive_root() -> Path:
    override = os.environ.get("SPKBUILD_ARCHIVE")
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    root = Path(override) if override else data / "spkbuild/objects"
    if not root.is_absolute():
        raise UpstreamError("SPKBUILD_ARCHIVE and XDG_DATA_HOME must be absolute")
    return root


def _fetch_entry(pkg: Package, entry: LockEntry, cache_dir: Path, *, offline: bool) -> Path:
    if not re.fullmatch(r"[a-f0-9]{64}", entry.sha256):
        raise UpstreamError(f"{pkg.name}: invalid locked SHA-256")
    if Path(entry.asset).name != entry.asset or entry.asset in ("", ".", ".."):
        raise UpstreamError(f"{pkg.name}: invalid locked filename")
    root = archive_root()
    directory = root / "sha256" / entry.sha256
    artifact = directory / entry.asset
    if directory.is_symlink() or directory.parent.is_symlink() or artifact.is_symlink():
        raise UpstreamError(f"unexpected link in archive: {artifact}")
    if artifact.is_file():
        if sha256_file(artifact) == entry.sha256:
            return artifact
        print(f"warning: {artifact}: corrupt archive object", file=sys.stderr)
    legacy = cache_dir / entry.asset
    directory.mkdir(parents=True, exist_ok=True)
    # Stage on the destination filesystem. Parallel builds never share partial files.
    with tempfile.TemporaryDirectory(dir=directory, prefix=".incoming-") as tmp:
        candidate = Path(tmp) / entry.asset
        if legacy.is_file() and not legacy.is_symlink():
            shutil.copyfile(legacy, candidate)
            if sha256_file(candidate) == entry.sha256:
                candidate.replace(artifact)
                return artifact
            print(f"warning: {legacy}: ignoring SHA-256 mismatch", file=sys.stderr)
        if offline:
            raise UpstreamError(f"{pkg.name}: offline cache miss: {entry.asset} ({entry.sha256})")
        _download_locked(pkg, entry, candidate)
        candidate.replace(artifact)
    return artifact


def _download_locked(pkg: Package, entry: LockEntry, artifact: Path) -> None:
    urls = [entry.url] if entry.apt is None else [entry.url, entry.apt.archive_url]
    failures: list[str] = []
    for url in urls:
        try:
            download(url, artifact)
        except UpstreamError as exc:
            failures.append(str(exc))
            continue
        digest = sha256_file(artifact)
        if digest == entry.sha256:
            return
        artifact.unlink()
        failures.append(f"{url}: sha256 {digest} != locked {entry.sha256}")
    raise UpstreamError(
        f"{entry.asset}: no source delivers the locked bytes; if upstream dropped the file, "
        f"re-lock with 'make lock PKG={pkg.name} REFRESH=1'\n  " + "\n  ".join(failures)
    )


def fetch_locked(
    pkg: Package, version: str, arch: str, cache_dir: Path, *, offline: bool = False
) -> list[Path]:
    """Return cached artifact paths whose SHA-256 match the lock, in lock order."""
    entries = read_lock(pkg).get(version, {}).get(arch)
    if entries is None:
        raise UpstreamError(
            f"{pkg.name}: {version}/{arch} is not locked; run 'make lock PKG={pkg.name}'"
        )
    problems = entry_problems(pkg, version, arch, entries)
    if problems:
        raise UpstreamError(f"{pkg.name}: {version}/{arch} {'; '.join(problems)}")
    if isinstance(pkg.upstream, ReleaseUpstream) and pkg.upstream.github_release:
        cache_dir = cache_dir / version
    return [_fetch_entry(pkg, entry, cache_dir, offline=offline) for entry in entries]
