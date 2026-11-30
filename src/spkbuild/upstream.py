"""Fetch upstream release artifacts, verify them and maintain the lock file.

Trust model:
- ``lock`` downloads each artifact, verifies its OpenPGP signature against the
  pinned *primary* key fingerprint, cross-checks the upstream checksum file and
  records the SHA-256 in ``upstream.lock.json``.
- ``build`` only accepts an artifact whose SHA-256 matches the lock entry, so
  builds are reproducible and need no network trust beyond the pinned hash.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .manifest import Package

LOCK_SCHEMA = 1
_CHUNK = 1 << 20
_TIMEOUT_SECONDS = 120
_USER_AGENT = "spkbuild (scripton-synology-packages)"


class UpstreamError(Exception):
    """Downloading or verifying an upstream artifact failed."""


@dataclass(frozen=True)
class LockEntry:
    asset: str
    url: str
    sha256: str
    signed_by: str

    def to_json(self) -> dict[str, str]:
        return {
            "asset": self.asset,
            "url": self.url,
            "sha256": self.sha256,
            "signed_by": self.signed_by,
        }


Lock = dict[str, dict[str, LockEntry]]  # version -> arch -> entry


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


def read_lock(pkg: Package) -> Lock:
    if not pkg.lock_path.exists():
        return {}
    try:
        data = json.loads(pkg.lock_path.read_text(encoding="utf-8"))
        if data.get("schema") != LOCK_SCHEMA:
            raise UpstreamError(f"{pkg.lock_path}: unsupported schema (expected {LOCK_SCHEMA})")
        return {
            version: {arch: LockEntry(**entry) for arch, entry in arches.items()}
            for version, arches in data["artifacts"].items()
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise UpstreamError(f"{pkg.lock_path}: malformed lock file: {exc}") from exc


def write_lock(pkg: Package, lock: Lock) -> None:
    data = {
        "schema": LOCK_SCHEMA,
        "artifacts": {
            version: {arch: lock[version][arch].to_json() for arch in sorted(lock[version])}
            for version in sorted(lock)
        },
    }
    pkg.lock_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def required_artifacts(pkg: Package) -> list[tuple[str, str]]:
    """(version, arch) pairs referenced by the manifest's channels."""
    versions = sorted({ch.version for ch in pkg.channels.values()})
    return [(version, arch) for version in versions for arch in pkg.arches]


def lock_problems(pkg: Package, lock: Lock) -> list[str]:
    """Differences between the manifest and its lock file; empty when in sync."""
    problems: list[str] = []
    required = required_artifacts(pkg)
    for version, arch in required:
        entry = lock.get(version, {}).get(arch)
        if entry is None:
            problems.append(f"{pkg.name}: {version}/{arch} is not locked")
        elif entry.url != pkg.upstream.asset_url(arch, version):
            problems.append(f"{pkg.name}: {version}/{arch} lock url differs from manifest")
    stale = {(v, a) for v, arches in lock.items() for a in arches} - set(required)
    problems.extend(f"{pkg.name}: {v}/{a} is locked but unused" for v, a in sorted(stale))
    return problems


@contextmanager
def _gnupg_home() -> Iterator[Path]:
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


def _gpg(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    gpg = shutil.which("gpg")
    if gpg is None:
        raise UpstreamError("gpg is required to verify upstream signatures but was not found")
    return subprocess.run(
        [gpg, "--homedir", str(home), "--batch", "--no-tty", *args],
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
    result = _gpg(home, "--status-fd", "1", "--verify", str(signature), str(artifact))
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


def lock_package(pkg: Package, cache_dir: Path, refresh: bool = False) -> list[str]:
    """Bring the lock file in sync with the manifest; return change descriptions."""
    lock = read_lock(pkg)
    updated: Lock = {}
    changes: list[str] = []
    up = pkg.upstream

    with tempfile.TemporaryDirectory(prefix="spkbuild-lock-") as tmp_name, _gnupg_home() as home:
        tmp = Path(tmp_name)
        key_imported = False
        for version, arch in required_artifacts(pkg):
            url = up.asset_url(arch, version)
            existing = lock.get(version, {}).get(arch)
            if existing is not None and existing.url == url and not refresh:
                updated.setdefault(version, {})[arch] = existing
                continue

            if not key_imported:
                key_file = tmp / "signing-key.asc"
                download(up.signing_key_url, key_file)
                result = _gpg(home, "--import", str(key_file))
                if result.returncode != 0:
                    raise UpstreamError(f"importing signing key failed: {result.stderr.strip()}")
                key_imported = True

            asset = up.asset_name(arch, version)
            artifact = cache_dir / asset
            signature = tmp / (asset + up.signature_suffix)
            checksum = tmp / (asset + up.checksum_suffix)
            download(url, artifact)
            download(url + up.signature_suffix, signature)
            download(url + up.checksum_suffix, checksum)

            signed_by = verify_signature(home, artifact, signature, up.signing_key_fpr)
            digest = sha256_file(artifact)
            published = _upstream_checksum(checksum, asset)
            if digest != published:
                artifact.unlink()
                raise UpstreamError(f"{asset}: sha256 {digest} != published {published}")

            if existing is not None and existing.url == url and existing.sha256 != digest:
                # Same release URL, different bytes: upstream replaced a published
                # artifact. Never re-pin silently; a human must investigate.
                raise UpstreamError(
                    f"{asset}: upstream bytes changed for a locked URL "
                    f"({existing.sha256} -> {digest}); lock left unchanged"
                )

            entry = LockEntry(asset=asset, url=url, sha256=digest, signed_by=signed_by)
            updated.setdefault(version, {})[arch] = entry
            if existing is None or existing.url != url:
                changes.append(f"locked {version}/{arch} sha256={digest}")

    for version, arches in sorted(lock.items()):
        for arch in sorted(arches):
            if arch not in updated.get(version, {}):
                changes.append(f"pruned unused {version}/{arch}")

    write_lock(pkg, updated)
    return changes


def fetch_locked(pkg: Package, version: str, arch: str, cache_dir: Path) -> Path:
    """Return a cached artifact path whose SHA-256 matches the lock entry."""
    entry = read_lock(pkg).get(version, {}).get(arch)
    if entry is None:
        raise UpstreamError(
            f"{pkg.name}: {version}/{arch} is not locked; run 'make lock PKG={pkg.name}'"
        )
    if entry.url != pkg.upstream.asset_url(arch, version):
        raise UpstreamError(f"{pkg.name}: lock url for {version}/{arch} differs from manifest")

    artifact = cache_dir / entry.asset
    if not artifact.exists() or sha256_file(artifact) != entry.sha256:
        download(entry.url, artifact)
        digest = sha256_file(artifact)
        if digest != entry.sha256:
            artifact.unlink()
            raise UpstreamError(f"{entry.asset}: sha256 {digest} != locked {entry.sha256}")
    return artifact
