"""Resolve and pin Debian packages through signed apt repository metadata.

Trust chain: Release.gpg (pinned primary keys) -> Release SHA256 list ->
Packages index -> .deb SHA-256. Nothing downloaded is believed until the previous
link vouches for it. ``Release`` and its detached signature are used; the inline
``InRelease`` form is never parsed.

Freshness: only some suites publish ``Valid-Until`` (bookworm-security does,
bookworm, bookworm-updates and PGDG do not), so old but validly signed metadata
can be replayed. An expired ``Release`` is rejected, and ``lock`` refuses to
replace a pin with an older package version.
"""

from __future__ import annotations

import gzip
import hashlib
import lzma
import re
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

from .apt_manifest import AptSource, AptUpstream
from .debversion import compare_versions, version_key
from .manifest import Package
from .upstream import (
    AptOrigin,
    Lock,
    LockEntry,
    UpstreamError,
    archive_verified,
    download,
    entry_problems,
    gnupg_home,
    import_key,
    pruned_changes,
    read_lock,
    required_artifacts,
    run_gpg,
    sha256_file,
    write_lock,
)

# Preference order: smallest first. PGDG publishes no .xz index.
_INDEX_FORMATS: tuple[tuple[str, Callable[[bytes], bytes]], ...] = (
    ("Packages.xz", lzma.decompress),
    ("Packages.gz", gzip.decompress),
    ("Packages", bytes),
)


@dataclass(frozen=True)
class Release:
    codename: str
    acquire_by_hash: bool
    valid_until: datetime | None
    sha256: dict[str, tuple[str, int]]  # path below the suite -> (digest, size)


@dataclass(frozen=True)
class Candidate:
    """One package version offered by a verified index."""

    repository: str
    package: str
    version: str
    filename: str
    sha256: str
    size: int
    source: str
    source_version: str
    signed_by: str


# ERRSIG is judged separately: an unpinned co-signer legitimately produces it.
_REJECTING_MULTI_STATUS = frozenset({"BADSIG", "EXPSIG", "EXPKEYSIG", "REVKEYSIG"})


def accepted_signers(status: list[list[str]], pinned: frozenset[str]) -> frozenset[str]:
    """Decide which pinned primary keys vouch for a possibly multi-signed file.

    status holds gpg's status lines split on whitespace: [0] is "[GNUPG:]", [1]
    the keyword and the rest its arguments (gnupg doc/DETAILS). Decide from these
    lines only: gpg exits non-zero (with a FAILURE line) whenever any one signature
    cannot be checked, even in a file to accept. Each signature starts at NEWSIG.

    Return the pinned primary fingerprints that made a good signature, or raise
    UpstreamError. Rules:

    1. Accept only with at least one GOODSIG whose matching VALIDSIG names a
       pinned primary fingerprint. VALIDSIG [2] is the signing (sub)key
       fingerprint, which ends with the GOODSIG key id ([2]); VALIDSIG [11] is
       the primary fingerprint.
    2. Any BADSIG, EXPSIG, EXPKEYSIG or REVKEYSIG rejects the file, whoever
       signed it.
    3. ERRSIG is tolerated only for an unpinned co-signer: its rc ([7]) is "9"
       (missing key), a NO_PUBKEY line for the same key id ([2]) follows, and its
       fingerprint ([8], "-" or absent when gpg does not know it) is not pinned.
       Any other ERRSIG rejects the file.
    """
    good = {f[2] for f in status if f[1] == "GOODSIG" and len(f) > 2}
    signers: set[str] = set()
    for index, fields in enumerate(status):
        keyword = fields[1]
        line = " ".join(fields[1:])
        if keyword in _REJECTING_MULTI_STATUS:
            raise UpstreamError(f"signature rejected: {line}")
        if keyword == "ERRSIG":
            missing_key = (
                len(fields) > 7
                and fields[7] == "9"
                and any(f[1:3] == ["NO_PUBKEY", fields[2]] for f in status[index + 1 :])
            )
            if not missing_key or (len(fields) > 8 and fields[8] in pinned):
                raise UpstreamError(f"signature cannot be checked: {line}")
        pinned_valid = keyword == "VALIDSIG" and len(fields) > 11 and fields[11] in pinned
        if pinned_valid and any(fields[2].endswith(key_id) for key_id in good):
            signers.add(fields[11])
    if not signers:
        raise UpstreamError("no good signature from a pinned key")
    return frozenset(signers)


def verify_detached_multi(
    home: Path, signed: Path, signature: Path, pinned: frozenset[str]
) -> frozenset[str]:
    """Verify a detached signature file that may carry several signatures."""
    # --no-batch: in batch mode gpg exits at the first signature it cannot check,
    # hiding every later one (a pinned signer, or a bad signature).
    result = run_gpg(
        home, "--no-batch", "--status-fd", "1", "--verify", str(signature), str(signed)
    )
    status = [
        fields
        for fields in (line.split() for line in result.stdout.splitlines())
        if len(fields) > 1 and fields[0] == "[GNUPG:]"
    ]
    signers = accepted_signers(status, pinned)
    # Backstop for the verdict above: never report success without a pinned signer.
    if not signers or not signers <= pinned:
        raise UpstreamError(f"{signed.name}: no pinned signer\n{result.stderr.strip()}")
    return signers


def _primary_fprs(colon_lines: list[str]) -> set[str]:
    """Primary key fingerprints in a ``gpg --with-colons`` key listing.

    A primary's fpr record follows "pub", possibly after others (Debian archive
    keys list "rvk" records first); fpr records after "sub" belong to subkeys.
    """
    primaries: set[str] = set()
    owner = ""
    for fields in (line.split(":") for line in colon_lines):
        if fields[0] in ("pub", "sub"):
            owner = fields[0]
        elif fields[0] == "fpr" and owner == "pub":
            primaries.add(fields[9])
    return primaries


@contextmanager
def _source_keyring(source: AptSource, tmp: Path) -> Iterator[Path]:
    """A keyring holding only this source's keys, each checked against its pin."""
    with gnupg_home() as home:
        for index, key in enumerate(source.signing_keys):
            import_key(home, key.url, tmp / f"{source.name}-{index}.asc")
            listed = run_gpg(home, "--with-colons", "--list-keys", key.fpr).stdout.splitlines()
            if key.fpr not in _primary_fprs(listed):
                raise UpstreamError(f"{key.url}: does not contain primary key {key.fpr}")
        yield home


def parse_stanzas(text: str) -> Iterator[dict[str, str]]:
    """Parse Debian control data: "Key: value" lines, indented continuations."""
    stanza: dict[str, str] = {}
    key = ""
    for line in text.splitlines():
        if not line.strip():
            if stanza:
                yield stanza
            stanza, key = {}, ""
        elif line[0] in " \t":
            if not key:
                raise UpstreamError(f"continuation line without a field: {line!r}")
            stanza[key] += "\n" + line.strip()
        else:
            key, colon, value = line.partition(":")
            if not colon or key in stanza:
                raise UpstreamError(f"malformed or repeated control field: {line!r}")
            stanza[key] = value.strip()
    if stanza:
        yield stanza


def parse_release(text: str) -> Release:
    stanzas = list(parse_stanzas(text))
    if len(stanzas) != 1:
        raise UpstreamError(f"Release: expected one stanza, found {len(stanzas)}")
    fields = stanzas[0]
    try:
        hashes: dict[str, tuple[str, int]] = {}
        for line in fields["SHA256"].split("\n"):
            if line:
                digest, size, path = line.split()
                hashes[path] = (digest, int(size))
        valid_until = None
        if "Valid-Until" in fields:
            valid_until = parsedate_to_datetime(fields["Valid-Until"])
            if valid_until.tzinfo is None:
                raise ValueError("Valid-Until has no time zone")
        return Release(
            codename=fields["Codename"],
            acquire_by_hash=fields.get("Acquire-By-Hash") == "yes",
            valid_until=valid_until,
            sha256=hashes,
        )
    except (KeyError, ValueError) as exc:
        raise UpstreamError(f"Release: missing or malformed field: {exc}") from exc


def _candidates(
    repository: str, text: str, wanted: set[str], debarch: str, signed_by: str, index_dir: str
) -> Iterator[Candidate]:
    for stanza in parse_stanzas(text):
        name = stanza.get("Package")
        if name not in wanted or stanza.get("Architecture") not in (debarch, "all"):
            continue
        try:
            version = stanza["Version"]
            # "Source: name (version)"; both default to the binary package's own.
            source, _, source_version = stanza.get("Source", name).partition(" ")
            filename = stanza["Filename"]
            # A flat index can only name files at its own root.
            if not index_dir:
                filename = filename.removeprefix("./")
            directory, separator, asset = filename.rpartition("/")
            adjacent = (
                directory == index_dir
                and bool(separator) == bool(index_dir)
                and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+_~-]*\.deb", asset)
            )
            pooled = bool(index_dir) and filename.startswith("pool/")
            if not (pooled or adjacent) or ".." in filename.split("/"):
                raise ValueError(f"unexpected Filename '{filename}'")
            compare_versions(version, version)  # reject malformed versions here
            yield Candidate(
                repository=repository,
                package=name,
                version=version,
                filename=filename,
                sha256=stanza["SHA256"],
                size=int(stanza["Size"]),
                source=source,
                source_version=source_version.strip("()") or version,
                signed_by=signed_by,
            )
        except (KeyError, ValueError) as exc:
            raise UpstreamError(f"{repository}: bad index entry for {name}: {exc}") from exc


def _suite_index(
    source: AptSource, suite: str, debarch: str, home: Path, tmp: Path
) -> tuple[str, str]:
    """(verified Packages text, signer fingerprints) of one suite and architecture."""
    base = source.url if source.component is None else f"{source.url}/dists/{suite}"
    prefix = "" if source.component is None else f"{source.component}/binary-{debarch}/"
    # A repository without by-hash files may publish a new Release between our two
    # downloads; one retry covers that race, anything else is an error.
    for attempt in (1, 2):
        release_path = tmp / f"{source.name}-{suite}.Release"
        signature_path = release_path.with_name(release_path.name + ".gpg")
        download(f"{base}/Release", release_path)
        download(f"{base}/Release.gpg", signature_path)
        signers = verify_detached_multi(home, release_path, signature_path, source.pinned_fprs)
        release = parse_release(release_path.read_text(encoding="utf-8"))
        if release.codename != suite:
            raise UpstreamError(f"{base}: Release is for '{release.codename}', not '{suite}'")
        if release.valid_until is not None and release.valid_until < datetime.now(UTC):
            raise UpstreamError(f"{base}: Release expired at {release.valid_until}")

        listed = [f for f in _INDEX_FORMATS if f"{prefix}{f[0]}" in release.sha256]
        if not listed:
            raise UpstreamError(f"{base}: Release lists no Packages index under {prefix or 'root'}")
        name, decompress = listed[0]
        digest, size = release.sha256[f"{prefix}{name}"]
        leaf = f"by-hash/SHA256/{digest}" if release.acquire_by_hash else name
        index_path = tmp / f"{source.name}-{suite}-{debarch}-{name}"
        download(f"{base}/{prefix}{leaf}", index_path)
        if index_path.stat().st_size == size and sha256_file(index_path) == digest:
            text = decompress(index_path.read_bytes()).decode("utf-8")
            return text, ",".join(sorted(signers))
        if release.acquire_by_hash or attempt == 2:
            break
    raise UpstreamError(f"{base}/{prefix}{name}: does not match the signed Release")


def load_candidates(up: AptUpstream, arch: str, tmp: Path) -> list[Candidate]:
    """Every selected package version that any configured suite offers for arch."""
    debarch = up.arch_map[arch]
    found: list[Candidate] = []
    for source in up.sources.values():
        wanted = {
            name for name in up.package_names(arch) if source.name in up.allowed_sources(name)
        }
        if not wanted:
            continue
        with _source_keyring(source, tmp) as home:
            for suite in source.suites:
                text, signed_by = _suite_index(source, suite, debarch, home, tmp)
                index_dir = (
                    ""
                    if source.component is None
                    else f"dists/{suite}/{source.component}/binary-{debarch}"
                )
                found.extend(_candidates(source.name, text, wanted, debarch, signed_by, index_dir))
    return found


def _newest(name: str, pool: list[Candidate]) -> Candidate:
    best = max(pool, key=lambda c: version_key(c.version))
    tied = [c for c in pool if compare_versions(c.version, best.version) == 0]
    if len({c.sha256 for c in tied}) > 1:
        where = ", ".join(sorted(f"{c.repository}:{c.filename}" for c in tied))
        raise UpstreamError(f"{name} {best.version}: suites disagree on its bytes ({where})")
    return best


def select(
    up: AptUpstream, version: str, arch: str, candidates: list[Candidate]
) -> list[Candidate]:
    """One candidate per selected package for a channel version; all misses at once."""
    chosen: list[Candidate] = []
    missing: list[str] = []
    for name in up.package_names(arch):
        pool = [
            c for c in candidates if c.package == name and c.repository in up.allowed_sources(name)
        ]
        if name in up.versioned_packages:
            pool = [c for c in pool if up.channel_version(c.version) == version]
        if pool:
            chosen.append(_newest(name, pool))
        else:
            wanted = f"{name} {version}" if name in up.versioned_packages else name
            missing.append(f"{wanted} (in {', '.join(up.allowed_sources(name))})")
    if missing:
        raise UpstreamError(f"not published: {'; '.join(missing)}")
    return sorted(chosen, key=lambda c: c.package)


@dataclass(frozen=True)
class Drift:
    """A locked package for which the repositories now offer different bytes."""

    arch: str
    package: str
    locked: str
    offered: str


def find_drift(
    up: AptUpstream,
    version: str,
    arch: str,
    locked: tuple[LockEntry, ...],
    candidates: list[Candidate],
) -> list[Drift]:
    """What a fresh selection would change compared with a complete lock.

    An offer older than the pin is an error, not drift: it points at a stale
    mirror or replayed metadata, and ``lock`` would refuse it anyway.
    """
    pins = {e.apt.package: (e.apt.deb_version, e.sha256) for e in locked if e.apt is not None}
    drift: list[Drift] = []
    older: list[str] = []
    for candidate in select(up, version, arch, candidates):
        deb_version, sha256 = pins[candidate.package]
        if candidate.sha256 == sha256:
            continue
        if compare_versions(candidate.version, deb_version) < 0:
            older.append(f"{arch} {candidate.package} {deb_version} -> {candidate.version}")
        drift.append(Drift(arch, candidate.package, deb_version, candidate.version))
    if older:
        raise UpstreamError(
            "repositories offer versions older than the lock "
            "(stale or replayed metadata?)\n  " + "\n  ".join(older)
        )
    return drift


def _pin(up: AptUpstream, candidate: Candidate, cache_dir: Path) -> LockEntry:
    """Download the .deb, check it against the signed index and build its lock entry."""
    source = up.sources[candidate.repository]
    url = f"{source.url}/{candidate.filename}"
    asset = candidate.filename.rsplit("/", 1)[-1]
    artifact = cache_dir / asset
    if not artifact.exists() or sha256_file(artifact) != candidate.sha256:
        download(url, artifact)
    digest = sha256_file(artifact)
    if digest != candidate.sha256 or artifact.stat().st_size != candidate.size:
        artifact.unlink()
        raise UpstreamError(f"{asset}: sha256 {digest} does not match the signed index")
    # Only names a mirror's object (Debian snapshot); integrity rests on sha256.
    sha1 = hashlib.sha1(artifact.read_bytes()).hexdigest()
    return LockEntry(
        asset=asset,
        url=url,
        sha256=digest,
        signed_by=candidate.signed_by,
        apt=AptOrigin(
            repository=candidate.repository,
            package=candidate.package,
            deb_version=candidate.version,
            source=candidate.source,
            source_version=candidate.source_version,
            archive_url=source.archive_url.format(
                filename=candidate.filename,
                sha1=sha1,
                source_version=quote(candidate.source_version, safe="+~"),
                asset=quote(asset, safe="+~"),
            ),
        ),
    )


def _entry_changes(where: str, old: tuple[LockEntry, ...], new: tuple[LockEntry, ...]) -> list[str]:
    before = {e.apt.package: e.apt.deb_version for e in old if e.apt is not None}
    after = {e.apt.package: e.apt.deb_version for e in new if e.apt is not None}
    changes = [
        f"locked {where} {name} {before.get(name, '(new)')} -> {after.get(name, '(removed)')}"
        for name in sorted(before.keys() | after.keys())
        if before.get(name) != after.get(name)
    ]
    return changes


def _downgrades(
    up: AptUpstream, lock: Lock, version: str, arch: str, entries: list[LockEntry]
) -> list[str]:
    """Entries older than what is already locked for this arch.

    Libraries compare against every channel; versioned packages only against the
    same channel version, because channels differ in exactly those.
    """
    newest: dict[str, str] = {}
    for locked_version, arches in lock.items():
        for origin in (entry.apt for entry in arches.get(arch, ())):
            if origin is None:
                continue
            if origin.package in up.versioned_packages and locked_version != version:
                continue
            held = newest.get(origin.package)
            if held is None or compare_versions(origin.deb_version, held) > 0:
                newest[origin.package] = origin.deb_version
    return [
        f"{version}/{arch} {o.package} {newest[o.package]} -> {o.deb_version}"
        for o in (entry.apt for entry in entries)
        if o is not None
        and o.package in newest
        and compare_versions(o.deb_version, newest[o.package]) < 0
    ]


def lock_apt_package(
    pkg: Package, cache_dir: Path, refresh: bool = False, allow_downgrade: bool = False
) -> list[str]:
    """Bring an apt upstream's lock in sync with the manifest; return changes.

    Existing pins stay as long as they satisfy the manifest, so a packaging-only
    rebuild ships the same bytes. ``refresh`` resolves the selection again.
    """
    up = pkg.upstream
    if not isinstance(up, AptUpstream):
        raise UpstreamError(f"{pkg.name}: not an apt upstream")
    lock = read_lock(pkg, migrate=True)
    pinned_bytes = {
        entry.url: entry.sha256
        for arches in lock.values()
        for entries in arches.values()
        for entry in entries
    }
    updated: Lock = {}
    changes: list[str] = []
    downgrades: list[str] = []
    with tempfile.TemporaryDirectory(prefix="spkbuild-apt-") as tmp_name:
        indexes: dict[str, list[Candidate]] = {}
        index_up = up
        if up.runtime_versions:
            names = set(up.versioned_packages)
            for version in up.runtime_versions:
                names.update(up.runtime(version).versioned_packages)
            index_up = replace(up, versioned_packages=tuple(sorted(names)))
        for version, arch in required_artifacts(pkg):
            existing = lock.get(version, {}).get(arch, ())
            historical = version in up.runtime_versions and any(
                other.split(".")[0] == version.split(".")[0]
                and tuple(map(int, other.split("."))) > tuple(map(int, version.split(".")))
                for other in up.runtime_versions
            )
            if (
                existing
                and (not refresh or historical)
                and not entry_problems(pkg, version, arch, existing)
            ):
                updated.setdefault(version, {})[arch] = existing
                continue
            if arch not in indexes:
                indexes[arch] = load_candidates(index_up, arch, Path(tmp_name))
            entries: list[LockEntry] = []
            selected_up = up.runtime(version)
            for candidate in select(selected_up, version, arch, indexes[arch]):
                entry = _pin(up, candidate, cache_dir)
                if pinned_bytes.get(entry.url, entry.sha256) != entry.sha256:
                    # Pool files are immutable. Never re-pin silently.
                    raise UpstreamError(
                        f"{entry.asset}: upstream bytes changed for a locked URL "
                        f"({pinned_bytes[entry.url]} -> {entry.sha256}); lock left unchanged"
                    )
                archive_verified(pkg, entry, cache_dir)
                entries.append(entry)
            downgrades.extend(_downgrades(selected_up, lock, version, arch, entries))
            updated.setdefault(version, {})[arch] = tuple(entries)
            changes.extend(_entry_changes(f"{version}/{arch}", existing, tuple(entries)))

    if downgrades and not allow_downgrade:
        raise UpstreamError(
            "refusing to lock older versions (stale or replayed repository metadata?); "
            "lock left unchanged. If intended, add ALLOW_DOWNGRADE=1\n  " + "\n  ".join(downgrades)
        )
    changes.extend(pruned_changes(lock, updated))
    write_lock(pkg, updated)
    return changes
