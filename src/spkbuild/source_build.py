"""Native Linux builders for signed, vendored sources. No upstream scripts run on host."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import zlib
from datetime import UTC, datetime
from pathlib import Path

from . import elf
from . import source_lock as lock
from .upstream import UpstreamError, archive_root, sha256_file

_TARGETS = {"x86_64": ("amd64", 62), "aarch64": ("arm64", 183)}
_GO = "1.27.5"


def _docker(tmp: Path, *args: str, src=None, out=None) -> bytes:
    host = os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock")
    if not host.startswith("unix:///"):
        raise UpstreamError("only a local Unix Docker socket is supported")
    config = tmp / "docker"
    config.mkdir(exist_ok=True)
    result = subprocess.run(
        ["docker", "--config", str(config), "--host", host, *args],
        cwd=tmp,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp)},
        stdin=src or subprocess.DEVNULL,
        stdout=out or subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=1800,
        check=False,
    )
    if result.returncode:
        raise UpstreamError(
            f"docker {args[0]} failed: {result.stderr.decode(errors='replace')[-800:]}"
        )
    return result.stdout or b""


def _container(arch: str, image: str) -> list[str]:
    return [
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=512",
        "--memory=6g",
        "--cpus=4",
        "--user=65534:65534",
        "--platform=linux/" + _TARGETS[arch][0],
        "--tmpfs=/work:rw,exec,nosuid,nodev,size=4g,mode=1777",
        "--workdir=/work",
        "--entrypoint=/usr/bin/env",
        "-i",
        image,
        "-i",
        "PATH=/usr/local/go/bin:/usr/bin:/bin",
        "HOME=/work",
        "TMPDIR=/work",
        "GOCACHE=/work/cache",
        "GOPATH=/work/gopath",
        "GOTOOLCHAIN=local",
        "GOENV=off",
        "GOWORK=off",
        "GOPROXY=off",
        "TZ=UTC",
        "LC_ALL=C",
        "CGO_ENABLED=1",
        "GOOS=linux",
        "GOARCH=" + _TARGETS[arch][0],
        "CC=" + lock._ARCHES[arch],
    ]


def _probe(tmp: Path, source: dict, arch: str) -> dict:
    ref = source["platforms"][arch]
    target = _TARGETS[arch][0]
    raw = _docker(tmp, "image", "inspect", "--format", "{{.Os}}/{{.Architecture}} {{.Id}}", ref)
    platform, image = raw.decode().split()
    if platform != "linux/" + target or not re.fullmatch("sha256:[a-f0-9]{64}", image):
        raise UpstreamError(f"{arch}: unexpected local builder identity")
    command = 'go env GOVERSION; "$CC" -dumpfullversion; "$CC" -dumpmachine'
    go, gcc, machine = (
        _docker(tmp, *_container(arch, image), "/bin/sh", "-ec", command).decode().splitlines()
    )
    if (
        go != "go" + _GO
        or machine + "-gcc" != lock._ARCHES[arch]
        or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", gcc)
    ):
        raise UpstreamError(f"{arch}: unexpected compiler versions or target")
    return {"source": "https://" + ref, "image_id": image, "go_version": _GO, "gcc_version": gcc}


def _check_bundle(path: Path, digest: str) -> None:
    if (
        path.parent.parent.is_symlink()
        or path.parent.is_symlink()
        or path.is_symlink()
        or not path.is_file()
        or sha256_file(path) != digest
    ):
        raise UpstreamError(f"missing or altered builder archive: {path}")


def _prepare(tmp: Path, source: dict, arch: str) -> dict:
    info = _probe(tmp, source, arch)
    expected = source.get("builders", {}).get(arch)
    if expected:
        if {**info, "sha256": expected["sha256"]} != expected:
            raise UpstreamError(f"{arch}: local builder differs from reviewed configuration")
        cached = archive_root() / "sha256" / expected["sha256"] / "builder.tar"
        if cached.exists() or cached.is_symlink():
            _check_bundle(cached, expected["sha256"])
            return expected
    bundle = tmp / (arch + ".tar")
    _docker(
        tmp,
        "image",
        "save",
        "--platform=linux/" + _TARGETS[arch][0],
        "-o",
        str(bundle),
        info["image_id"],
    )
    digest = sha256_file(bundle)
    if expected and digest != expected["sha256"]:
        raise UpstreamError(f"{arch}: exported builder differs from reviewed bundle")
    lock._publish(archive_root() / "sha256" / digest / "builder.tar", bundle)
    return {**info, "sha256": digest}


def _restore(tmp: Path, source: dict, archive: Path, key: Path) -> tuple[dict, Path]:
    """Recreate a shallow bare repo from the locked cat-file stream, with no checkout."""
    if sha256_file(archive) != source["snapshot_sha256"]:
        raise UpstreamError("source snapshot digest mismatch")
    lock._run(tmp, "gpg", "--no-options", "--batch", "--no-autostart", "--import", str(key))
    lock._run(tmp, "git", "init", "--bare", "--template=", "repo.git")
    repo = tmp / "repo.git"
    blobs = {}
    with archive.open("rb") as f:
        while header := f.readline(128):
            oid, kind, size = header.decode("ascii").split()
            if not lock._OID.fullmatch(oid) or kind not in ("blob", "tree", "tag", "commit"):
                raise UpstreamError("unexpected snapshot header")
            length = int(size)
            if not 0 <= length <= 256 * 1024 * 1024:
                raise UpstreamError("invalid Git object size")
            pos = f.tell()
            data = f.read(length)
            if len(data) != length or f.read(1) != b"\n":
                raise UpstreamError("truncated source snapshot")
            obj = repo / "objects" / oid[:2] / oid[2:]
            obj.parent.mkdir(exist_ok=True)
            with obj.open("xb") as out:
                out.write(zlib.compress(f"{kind} {length}\0".encode() + data))
            if kind == "blob":
                blobs[oid] = (pos, length)
        (repo / "shallow").write_text(source["commit"] + "\n")
        (repo / "refs/tags" / source["tag"]).write_text(source["tag_object"] + "\n")
        lock._git(tmp, "fsck", "--full", "--no-dangling")
        record = lock._verified_record(tmp, source, tmp / "verified.gitobjects")
        tree = lock._git(tmp, "ls-tree", "-rz", source["tree"])
        tar = tmp / "source.tar"
        with tarfile.open(tar, "w") as stream:
            for entry in tree.split(b"\0"):
                if not entry:
                    continue
                meta, _, name = entry.partition(b"\t")
                mode, kind, oid = meta.decode().split()
                if (
                    kind != "blob"
                    or mode not in ("100644", "100755")
                    or any(part in (b"", b".", b"..", b".git") for part in name.split(b"/"))
                ):
                    raise UpstreamError("invalid build source path or mode")
                offset, size = blobs[oid]
                item = tarfile.TarInfo(name.decode())
                item.size = size
                item.mode = int(mode, 8) & 0o777
                item.mtime = record["source_date_epoch"]
                f.seek(offset)
                stream.addfile(item, f)
    if sha256_file(archive) != record["snapshot_sha256"]:
        raise UpstreamError("source snapshot changed during restoration")
    return record, tar


def _compile(tmp: Path, record: dict, arch: str, tar: Path, path: Path) -> str:
    source = record["inputs"]
    epoch = record["source_date_epoch"]
    stamp = datetime.fromtimestamp(epoch, UTC).strftime("%Y%m%d-%H%M%S")
    version = f"victoria-logs-{stamp}-{source['tag']}-{source['commit'][:12]}"
    linker = " ".join(record["link_flags"])
    external = " ".join(record["external_link_flags"])
    flags = (
        f"{linker} -extldflags '{external}' -X "
        "github.com/VictoriaMetrics/VictoriaMetrics/lib/buildinfo.Version=" + version
    )
    script = (
        "mkdir src; cd src; tar -xf -; "
        'go build "$@" -o /work/server ./app/victoria-logs >&2; cat /work/server'
    )
    options = _container(arch, source["builders"][arch]["image_id"])
    with tar.open("rb") as src, path.open("xb") as out:
        _docker(
            tmp,
            *options,
            f"SOURCE_DATE_EPOCH={epoch}",
            "/usr/bin/timeout",
            "-k",
            "10s",
            "25m",
            "/bin/sh",
            "-ec",
            script,
            "build",
            *record["go_flags"],
            "-ldflags",
            flags,
            src=src,
            out=out,
        )
    info = elf.parse_elf(path.read_bytes())
    if info.machine != _TARGETS[arch][1] or info.needed:
        raise UpstreamError(f"{arch}: expected a static target ELF")
    return sha256_file(path)


def _build(root: Path, tmp: Path, folder: Path, source: dict, arches: list[str]) -> dict:
    lock._require_inputs(source)
    path = lock._path(folder, source)
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise UpstreamError(f"missing regular source lock: {path}")
    objects = archive_root() / "sha256"
    snapshot = objects / source["snapshot_sha256"]
    if objects.is_symlink() or snapshot.is_symlink():
        raise UpstreamError("linked input archive directory")
    files = [snapshot / "source.gitobjects", snapshot / "signer.gpg"]
    for f in files:
        if f.is_symlink() or not f.is_file():
            raise UpstreamError(f"missing regular archive input: {f}")
    for f in files:
        shutil.copyfile(f, tmp / f.name)
    record, tar = _restore(tmp, source, tmp / "source.gitobjects", tmp / "signer.gpg")
    if path.read_bytes() != (json.dumps(record, sort_keys=True, indent=2) + "\n").encode():
        raise UpstreamError("source lock differs from verified inputs")
    results = {}
    for arch in arches:
        builder = source["builders"][arch]
        bundle = objects / builder["sha256"] / "builder.tar"
        _check_bundle(bundle, builder["sha256"])
        if {**_probe(tmp, source, arch), "sha256": builder["sha256"]} != builder:
            raise UpstreamError(f"{arch}: local builder differs from lock")
        first = _compile(tmp, record, arch, tar, tmp / arch)
        if _compile(tmp, record, arch, tar, tmp / (arch + ".repeat")) != first:
            raise UpstreamError(f"{arch}: repeated builds differ")
        results[arch] = first
    for arch, digest in results.items():
        dest = (
            root
            / "build"
            / "source"
            / folder.name
            / source["tag"]
            / arch
            / digest
            / "victoria-logs"
        )
        lock._publish(dest, tmp / arch, executable=True)
    return results


def run(root: Path, package: str, arch: str | None, prepare: bool) -> dict:
    folder, source = lock.inputs(root, package)
    arches = [arch] if arch else list(_TARGETS)
    try:
        with tempfile.TemporaryDirectory(prefix="spk-build-") as name:
            tmp = Path(name)
            if prepare:
                return {a: _prepare(tmp, source, a) for a in arches}
            return _build(root, tmp, folder, source, arches)
    except (OSError, ValueError, KeyError, elf.ElfError, subprocess.TimeoutExpired) as exc:
        raise UpstreamError(f"{package}: {exc}") from exc
