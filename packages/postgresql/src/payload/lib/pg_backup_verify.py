"""Verify physical and logical backups offline without executing archived SQL."""

import fcntl
import gzip
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib
from pathlib import Path

import pg_migration as pg

CHUNK = 1024 * 1024
METADATA = {".runtime", ".registered", ".disabled", ".last-start.json", "manager/monitor.json"}


class VerifyError(ValueError):
    """A verification failure with an operator-safe message."""


def read_state(path):
    if not os.path.lexists(path):
        return None
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
        raise VerifyError("백업 검증 기록을 확인하세요.")
    result = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise VerifyError("백업 검증 기록을 확인하세요.")
    return result


def history(folder, record):
    result = read_state(folder / (record["archive"] + ".verified.json"))
    if (
        result
        and result.get("archive") == record["archive"]
        and result.get("sha256") == record["sha256"]
    ):
        return result
    return None


def open_lock(folder):
    fd = os.open(folder / ".verify.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    return os.fdopen(fd, "r+b")


def status(folder):
    result = read_state(folder / "verification.json")
    if not result or result["state"] != "running":
        return result or {"state": "none"}
    with open_lock(folder) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return result
        # Re-read under the lock so an already completed worker cannot be marked interrupted.
        result = read_state(folder / "verification.json")
        if result["state"] == "running":
            result.update(state="interrupted", message="검증이 중단되었습니다. 다시 실행하세요.")
            pg.atomic_json(folder / "verification.json", result)
        return result


def launch(folder, record, instance_lock):
    with open_lock(folder) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise VerifyError("이미 백업 검증이 진행 중입니다.") from error
        state = {
            "state": "running",
            "stage": "sha256",
            "archive": record["archive"],
            "sha256": record["sha256"],
        }
        pg.atomic_json(folder / "verification.json", state)
        try:
            subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    str(Path(__file__).with_name("pg_backup.py")),
                    "verify-worker",
                    str(folder),
                    record["archive"],
                ],
                pass_fds=(instance_lock, lock.fileno()),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            state.update(state="failed", message="백업 검증 작업을 시작하지 못했습니다.")
            pg.atomic_json(folder / "verification.json", state)
            raise
        return state


class BoundedStream:
    """Bound uncompressed offsets and individual reads, including PAX headers."""

    def __init__(self, stream, limit):
        self.stream = stream
        self.limit = limit

    def tell(self):
        return self.stream.tell()

    def read(self, size):
        if not 0 <= size <= CHUNK or self.tell() + size > self.limit:
            raise VerifyError("백업 크기 또는 압축 형식을 확인하세요.")
        return self.stream.read(size)

    def seek(self, offset, whence=0):
        if whence != 0 or not self.tell() <= offset <= self.limit:
            raise VerifyError("백업 파일의 위치가 올바르지 않습니다.")
        return self.stream.seek(offset)


def extract(stream, scratch, record):
    major = record["version"].split(".")[0]
    root = major + "/data"
    data = scratch / "data"
    available = shutil.disk_usage(scratch).free - 256 * CHUNK
    if available <= 0:
        raise VerifyError("임시 복원 공간이 부족합니다.")
    seen = set()
    metadata = {}
    with gzip.GzipFile(fileobj=stream) as expanded:
        reader = BoundedStream(expanded, available)
        with tarfile.open(fileobj=reader, mode="r:") as archive:
            for member in archive:
                name = member.name
                parts = name.split("/")
                if (
                    len(seen) >= 500000
                    or name in seen
                    or len(parts) > 32
                    or any(part in ("", ".", "..") for part in parts)
                    or member.sparse is not None
                    or member.size < 0
                ):
                    raise VerifyError("중복되거나 잘못된 백업 항목입니다.")
                seen.add(name)
                if member.isdir() and member.size == 0:
                    if name == root or name.startswith(root + "/"):
                        (data / name[len(root) + 1 :]).mkdir(mode=0o700, exist_ok=False)
                    elif name != "manager/issuance":
                        raise VerifyError("예상하지 않은 백업 폴더입니다.")
                    continue
                if not member.isfile():
                    raise VerifyError("백업에 링크 또는 특수 파일이 포함되어 있습니다.")
                if name in METADATA or name.startswith("manager/issuance/"):
                    if name in (".registered", ".runtime"):
                        if member.size > 128:
                            raise VerifyError("등록 정보 크기가 올바르지 않습니다.")
                        metadata[name] = archive.extractfile(member).read().decode("ascii").strip()
                    continue
                if not name.startswith(root + "/"):
                    raise VerifyError("예상하지 않은 백업 경로입니다.")
                target = data / name[len(root) + 1 :]
                with archive.extractfile(member) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output, length=CHUNK)
                if target.stat().st_size != member.size:
                    raise VerifyError("복원한 파일 크기가 다릅니다.")
        # Drain the gzip trailer to validate the stream CRC even after TAR end markers.
        while reader.read(CHUNK):
            pass
    if metadata.get(".registered") != record["id"] or metadata.get(".runtime", "").split() not in (
        ["major", record["version"]],
        ["pin", record["version"]],
    ):
        raise VerifyError("백업의 인스턴스와 런타임 정보가 다릅니다.")
    marker = data / "PG_VERSION"
    if marker.stat().st_size > 16 or marker.read_text(encoding="ascii").strip() != major:
        raise VerifyError("복원한 PostgreSQL 버전이 다릅니다.")
    for name in ("base", "global", "pg_wal", "pg_tblspc"):
        if not (data / name).is_dir():
            raise VerifyError("필수 데이터 폴더가 없습니다.")
    for name in ("global/pg_control", "postgresql.conf", "pg_hba.conf", "pg_ident.conf"):
        if not (data / name).is_file():
            raise VerifyError("필수 제어 또는 설정 파일이 없습니다.")
    if any(
        (data / name).exists() for name in ("postmaster.pid", "recovery.signal", "standby.signal")
    ):
        raise VerifyError("정상 종료된 독립 클러스터 백업을 선택하세요.")
    return data


def check_cluster(version, data):
    # pg_controldata can write a CRC warning to stderr even on successful exit.
    result = subprocess.run(
        [pg.PG, "pg_controldata", str(data)],
        capture_output=True,
        timeout=30,
        check=True,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(data.parent),
            "LC_ALL": "C",
            "SCRIPTON_PG_VERSION": version,
        },
    )
    if result.stderr or not re.search(
        rb"^Database cluster state:\s*shut down\s*$", result.stdout, re.MULTILINE
    ):
        raise VerifyError("제어 파일의 무결성과 정상 종료 상태를 확인하세요.")
    match = re.search(rb"^Data page checksum version:\s*([01])\s*$", result.stdout, re.MULTILINE)
    if not match:
        raise VerifyError("데이터 페이지 체크섬 설정을 확인할 수 없습니다.")
    if match.group(1) == b"0":
        return "SHA-256 및 임시 복원·제어 파일 확인 완료. 페이지 체크섬은 비활성 상태입니다."
    pg.command(version, "pg_checksums", ["--check", "-D", data], timeout=3600)
    return "SHA-256 및 임시 복원·제어 파일·페이지 체크섬 확인 완료."


def check_logical(version, stream):
    # Read all data blocks from the same file descriptor that passed the digest
    # check. Without a database connection pg_restore only generates a script.
    result = subprocess.run(
        [pg.PG, "pg_restore", "--format=custom", "--exit-on-error", "--file=/dev/null"],
        stdin=stream,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=3600,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(pg.ROOT / "var"),
            "LC_ALL": "C",
            "SCRIPTON_PG_VERSION": version,
        },
    )
    if result.returncode:
        raise VerifyError("논리 백업을 읽을 수 없습니다. 덤프 형식과 런타임을 확인하세요.")
    return "SHA-256 및 논리 백업 읽기 확인 완료. 실제 DB 복원과 SQL 실행은 별도 확인이 필요합니다."


def verify(folder, record, stage):
    if record["arch"] != os.uname().machine:
        raise VerifyError("백업과 NAS의 아키텍처가 다릅니다.")
    pg.runtime(record["version"])
    archive = folder / record["archive"]
    fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
            or info.st_size != record["size"]
            or info.st_mtime_ns != record["mtime_ns"]
        ):
            raise VerifyError("백업 파일의 권한 또는 완료 기록을 확인하세요.")
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(CHUNK), b""):
            digest.update(block)
        if digest.hexdigest() != record["sha256"]:
            raise VerifyError("백업 SHA-256이 일치하지 않습니다.")
        stream.seek(0)
        if record.get("format") == "logical" and archive.name.endswith(".dump"):
            stage("logical")
            message = check_logical(record["version"], stream)
        elif record.get("format", "physical") == "physical" and archive.name.endswith(".tar.gz"):
            stage("restore")
            with tempfile.TemporaryDirectory(prefix=".verify-", dir=str(folder)) as scratch:
                info_dir = os.stat(scratch, follow_symlinks=False)
                if info_dir.st_uid != os.geteuid() or stat.S_IMODE(info_dir.st_mode) != 0o700:
                    raise VerifyError("임시 복원 폴더의 권한을 확인하세요.")
                data = extract(stream, Path(scratch), record)
                stage("cluster")
                message = check_cluster(record["version"], data)
        else:
            raise VerifyError("백업 파일과 기록의 형식이 다릅니다.")
        if os.fstat(fd).st_ctime_ns != info.st_ctime_ns or not os.path.samestat(
            info, archive.lstat()
        ):
            raise VerifyError("검증 중 백업 파일이 변경되었습니다.")
        return message


def run(folder, basename, published):
    state_path = folder / "verification.json"
    state = read_state(state_path)

    def stage(value):
        state["stage"] = value
        pg.atomic_json(state_path, state)

    try:
        record = published(folder, basename)
        if not record or state["sha256"] != record["sha256"] or state["archive"] != basename:
            raise VerifyError("검증할 백업이 변경되었습니다.")
        message = verify(folder, record, stage)
        state.update(state="complete", message=message, stage="complete")
    except VerifyError as error:
        state.update(state="failed", message=str(error))
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        tarfile.TarError,
        subprocess.SubprocessError,
        pg.MigrationError,
        EOFError,
        RecursionError,
        zlib.error,
    ):
        state.update(
            state="failed", message="백업 검증 실패. 체크섬, 데이터 구조 및 여유 공간을 확인하세요."
        )
    state["checked"] = int(time.time())
    pg.atomic_json(folder / (basename + ".verified.json"), state)
    pg.atomic_json(state_path, state)
