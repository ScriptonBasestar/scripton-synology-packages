"""Inspect signed Git inputs without a checkout. Never execute upstream build scripts."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

from .tomltable import FPR_RE, HTTPS_RE, NAME_RE, ManifestError, Table
from .upstream import UpstreamError, archive_root, download, sha256_file

_OID = re.compile("[0-9a-f]{40}")
_SHA = re.compile("[0-9a-f]{64}")
_TAG = re.compile(r"v?[0-9]+(?:\.[0-9]+){2}")
_ARCHES = {"x86_64": "x86_64-linux-gnu-gcc", "aarch64": "aarch64-linux-gnu-gcc"}
_RECIPES = {"victorialogs": ("VictoriaMetrics/VictoriaLogs", "victoria-logs-community-v1")}


def _read(folder: Path) -> dict:
    path = folder / "source.toml"
    try:
        t = Table(tomllib.loads(path.read_text(encoding="utf-8")), str(path))
    except (OSError, ValueError) as exc:
        raise ManifestError(f"{path}: {exc}") from exc
    if t.get_int("schema") != 1:
        raise ManifestError(f"{path}: expected source schema 1")
    pair = (t.get_str("repository"), t.get_str("recipe"))
    if _RECIPES.get(folder.name) != pair:
        raise ManifestError(f"{path}: unsupported repository or recipe")
    t.get_str("tag", _TAG)
    for field in ("tag_object", "commit", "tree"):
        t.get_str(field, _OID)
    t.get_str("key_url", HTTPS_RE)
    if t.has("snapshot_sha256"):
        t.get_str("snapshot_sha256", _SHA)
    primary = t.get_str("observed_primary", FPR_RE)
    if t.has("authority"):
        auth = t.get_table("authority")
        if auth.get_str("release_primary", FPR_RE) != primary:
            raise ManifestError(f"{path}: observed key differs from release key")
        if auth.get_str("reference", HTTPS_RE) == t.raw()["key_url"]:
            raise ManifestError(f"{path}: independent release authority reference required")
        auth.finish()
    platforms = t.get_table("platforms")
    for arch in _ARCHES:
        platforms.get_str(arch, re.compile(r"docker\.io/library/golang@sha256:[a-f0-9]{64}"))
    platforms.finish()
    if len(set(platforms.raw().values())) != len(_ARCHES):
        raise ManifestError(f"{path}: each target requires its own platform digest")
    if t.has("builders"):
        builders = t.get_table("builders")
        for arch in _ARCHES:
            item = builders.get_table(arch)
            if item.get_str("source", HTTPS_RE) != "https://" + platforms.raw()[arch]:
                raise ManifestError(f"{arch}: builder does not match pinned platform")
            item.get_str("image_id", re.compile("sha256:[0-9a-f]{64}"))
            item.get_str("sha256", _SHA)
            item.get_str("go_version", re.compile(r"[0-9]+\.[0-9]+\.[0-9]+"))
            item.get_str("gcc_version", re.compile(r"[0-9][0-9a-zA-Z.+:~-]*"))
            item.finish()
        builders.finish()
    t.finish()
    return t.raw()


def _path(folder: Path, source: dict) -> Path:
    return folder / "source-locks" / (source["tag"] + ".json")


def _require_inputs(source: dict) -> None:
    if "authority" not in source:
        raise ManifestError("missing independently reviewed release authority; use --inspect")
    if "snapshot_sha256" not in source:
        raise ManifestError("missing reviewed snapshot_sha256; use --inspect")
    if "builders" not in source:
        raise ManifestError("missing pinned builder bundles for both architectures")


def validate(root: Path) -> None:
    for path in (root / "packages").glob("*/source.toml"):
        source = _read(path.parent)
        lock = _path(path.parent, source)
        if lock.is_symlink() or lock.parent.is_symlink():
            raise ManifestError(f"unexpected source lock link: {lock}")
        if lock.exists():
            _require_inputs(source)
            try:
                data = json.loads(lock.read_text())
                if not isinstance(data, dict) or data.get("inputs") != source:
                    raise ValueError("source inputs differ from existing lock")
                if data != _record(source, data["snapshot_sha256"], data["source_date_epoch"]):
                    raise ValueError("invalid source lock")
            except (OSError, KeyError, TypeError, ValueError) as exc:
                raise ManifestError(f"{lock}: {exc}") from exc


def _run(tmp: Path, *args: str, stdin: bytes = b"", output=None, status=False) -> bytes:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp),
        "GNUPGHOME": str(tmp),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "https",
        "LC_ALL": "C",
    }
    result = subprocess.run(
        args,
        cwd=tmp,
        env=env,
        input=stdin,
        stdout=output or subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=180,
        check=False,
    )
    if result.returncode:
        reason = result.stderr.decode(errors="replace").strip()[-500:]
        raise UpstreamError(f"{args[0]} {args[1]} failed: {reason}")
    return result.stderr if status else result.stdout


def _git(tmp: Path, *args: str, **kwargs) -> bytes:
    return _run(tmp, "git", "--git-dir=repo.git", *args, **kwargs)


def _verify(tmp: Path, kind: str, oid: str, primary: str) -> None:
    raw = _git(tmp, f"verify-{kind}", "--raw", oid, status=True)
    lines = [line.split() for line in raw.splitlines() if line.startswith(b"[GNUPG:] ")]
    valid = [line for line in lines if len(line) >= 12 and line[1] == b"VALIDSIG"]
    codes = {line[1] for line in lines if len(line) > 1}
    if (
        len(valid) != 1
        or valid[0][11] != primary.encode()
        or b"GOODSIG" not in codes
        or codes
        & {
            b"BADSIG",
            b"ERRSIG",
            b"EXPSIG",
            b"EXPKEYSIG",
            b"REVKEYSIG",
            b"KEYREVOKED",
            b"KEYEXPIRED",
        }
    ):
        raise UpstreamError(f"{kind}: expected one valid OpenPGP signature by {primary}")


def _snapshot(tmp: Path, source: dict, dest: Path) -> None:
    # Preserve the signed objects and all reachable tree entries, not commit history.
    ids = {source[k].encode() for k in ("tag_object", "commit", "tree")}
    for entry in _git(tmp, "ls-tree", "-rzt", source["tree"]).split(b"\0"):
        if not entry:
            continue
        meta, _, name = entry.partition(b"\t")
        mode, _, oid = meta.split()
        if mode not in (b"040000", b"100644", b"100755") or name.endswith(b".gitmodules"):
            raise UpstreamError("links and submodules are unsupported in source snapshots")
        ids.add(oid)
    with dest.open("xb") as out:
        _git(tmp, "cat-file", "--batch", stdin=b"\n".join(sorted(ids)) + b"\n", output=out)
    with dest.open("rb") as stream:
        for oid in sorted(ids):
            actual, kind, size = stream.readline().split()
            if actual != oid or kind not in (b"blob", b"tree", b"commit", b"tag"):
                raise UpstreamError("unexpected Git object")
            length = int(size)
            prefix = stream.read(min(256, length))
            if kind == b"blob" and prefix.startswith(b"version https://git-lfs.github.com/spec/"):
                raise UpstreamError("Git LFS inputs are unsupported")
            stream.seek(length - len(prefix), os.SEEK_CUR)
            if stream.read(1) != b"\n":
                raise UpstreamError("truncated Git object")
        if stream.read(1):
            raise UpstreamError("unexpected trailing object data")


def _inspect(tmp: Path, source: dict, dest: Path) -> dict:
    key = tmp / "key.gpg"
    download(source["key_url"], key)
    _run(tmp, "gpg", "--no-options", "--batch", "--no-autostart", "--import", str(key))
    _run(tmp, "git", "init", "--bare", "--template=", "repo.git")
    ref = "refs/tags/" + source["tag"]
    url = "https://github.com/" + source["repository"] + ".git"
    _git(
        tmp, "-c", "fetch.fsckObjects=true", "fetch", "--depth=1", "--no-tags", url, f"{ref}:{ref}"
    )
    _git(tmp, "fsck", "--full", "--no-dangling")
    return _verified_record(tmp, source, dest)


def _verified_record(tmp: Path, source: dict, dest: Path) -> dict:
    ref = "refs/tags/" + source["tag"]
    expected = [source[k].encode() for k in ("tag_object", "commit", "tree")]
    if _git(tmp, "rev-parse", ref, ref + "^{commit}", ref + "^{tree}").splitlines() != expected:
        raise UpstreamError("tag moved or source object mismatch")
    header = _git(tmp, "cat-file", "tag", ref).splitlines()[:3]
    if header != [b"object " + expected[1], b"type commit", b"tag " + source["tag"].encode()]:
        raise UpstreamError("annotated tag name or target mismatch")
    _verify(tmp, "tag", source["tag_object"], source["observed_primary"])
    _verify(tmp, "commit", source["commit"], source["observed_primary"])
    _snapshot(tmp, source, dest)
    epoch = int(_git(tmp, "show", "-s", "--format=%ct", source["commit"]))
    return _record(source, sha256_file(dest), epoch)


def _record(source: dict, digest: str, epoch: int) -> dict:
    if not _SHA.fullmatch(digest) or type(epoch) is not int or epoch < 0:
        raise ValueError("invalid snapshot digest or timestamp")
    if source.get("snapshot_sha256", digest) != digest:
        raise ValueError("snapshot differs from reviewed source")
    return {
        "schema": 1,
        "inputs": source,
        "snapshot_sha256": digest,
        "source_date_epoch": epoch,
        "compilers": _ARCHES,
        "go_flags": ["-mod=vendor", "-trimpath", "-buildvcs=false", "-tags=netgo,osusergo"],
        "cgo_enabled": True,
        "link_flags": ["-s", "-w", "-buildid="],
        "external_link_flags": ["-static", "-Wl,--build-id=none"],
    }


def _publish(path: Path, src: Path, *, executable: bool = False) -> None:
    # Create-only publication even when two lock commands race.
    if path.parent.parent.is_symlink() or path.parent.is_symlink() or path.is_symlink():
        raise UpstreamError(f"unexpected link: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        pending = Path(staging) / "pending"
        shutil.copyfile(src, pending)
        if executable:
            pending.chmod(0o755)
        try:
            os.link(pending, path)
        except FileExistsError:
            if sha256_file(path) != sha256_file(src):
                raise UpstreamError(f"refusing to replace different locked bytes: {path}") from None


def inputs(root: Path, name: str) -> tuple[Path, dict]:
    if not NAME_RE.fullmatch(name):
        raise ManifestError("invalid source package name")
    folder = root / "packages" / name
    if folder.is_symlink():
        raise ManifestError("linked source directory")
    return folder, _read(folder)


def run(root: Path, name: str, inspect: bool) -> dict:
    folder, source = inputs(root, name)
    try:
        if not inspect:
            _require_inputs(source)
            for arch, bundle in source["builders"].items():
                path = archive_root() / "sha256" / bundle["sha256"] / "builder.tar"
                if (
                    path.is_symlink()
                    or path.parent.is_symlink()
                    or path.parent.parent.is_symlink()
                    or not path.is_file()
                    or sha256_file(path) != bundle["sha256"]
                ):
                    raise UpstreamError(f"{arch}: builder bundle digest mismatch")
        with tempfile.TemporaryDirectory(prefix="spk-source-") as directory:
            tmp = Path(directory)
            snapshot = tmp / "source.gitobjects"
            record = _inspect(tmp, source, snapshot)
            lock = _path(folder, source)
            if lock.is_symlink() or lock.parent.is_symlink():
                raise UpstreamError(f"unexpected link: {lock}")
            encoded = (json.dumps(record, sort_keys=True, indent=2) + "\n").encode()
            if lock.exists() and lock.read_bytes() != encoded:
                raise UpstreamError(f"{lock}: existing lock differs from verified inputs")
            if not inspect:
                dest = archive_root() / "sha256" / record["snapshot_sha256"] / snapshot.name
                _publish(dest, snapshot)
                _publish(dest.with_name("signer.gpg"), tmp / "key.gpg")
                data = tmp / "lock.json"
                data.write_bytes(encoded)
                _publish(lock, data)
            return {"written_or_matched": not inspect, **record}
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise UpstreamError(f"{name}: {exc}") from exc
