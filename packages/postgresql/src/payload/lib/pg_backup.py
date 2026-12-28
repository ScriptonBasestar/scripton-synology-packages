"""Offline, instance-scoped physical backups of package-managed PostgreSQL clusters."""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tarfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pg_migration as pg
import private_dir


def directory(path, create=False):
    if create and not path.exists():
        with contextlib.suppress(FileExistsError):
            private_dir.create(path)
    info = path.lstat()
    if (path.is_symlink() or not path.is_dir()
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError("백업 폴더의 소유자와 0700 권한을 확인하세요.")
    return path


def identity(work):
    value = (work / ".registered").read_text(encoding="ascii").strip()
    if not re.fullmatch("[0-9a-f]{32}", value):
        raise ValueError("인스턴스 식별자를 확인할 수 없습니다.")
    return value


def published(folder, basename):
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{10}[.]tar[.]gz", basename):
        raise ValueError("백업 파일 이름을 확인하세요.")
    archive = folder / basename
    manifest = folder / (basename + ".json")
    if (archive.is_symlink() or manifest.is_symlink()
            or not archive.is_file() or not manifest.is_file()):
        return None
    record = json.loads(manifest.read_text())
    stat = archive.stat()
    if (record["id"] != folder.name or record["instance"] != folder.parent.name
            or record["archive"] != basename or record["size"] != stat.st_size
            or record["mtime_ns"] != stat.st_mtime_ns
            or type(record["created"]) is not int or not 0 < record["created"] <= 253402300799
            or not re.fullmatch("[0-9a-f]{64}", record["sha256"])):
        raise ValueError("백업 파일과 매니페스트가 일치하지 않습니다.")
    return dict(record, state="complete", path=str(archive))


def last_completed(folder):
    """A failed or running job may have replaced the last successful status."""
    latest = None
    for manifest in folder.glob("*.tar.gz.json"):
        try:
            record = published(folder, manifest.name[:-5])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if record and (latest is None or record["created"] > latest):
            latest = record["created"]
    return latest


def job_status(folder):
    state = folder / "latest.json"
    if not state.exists():
        return None
    with (folder / ".job.lock").open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"state": "running"}
        result = json.loads(state.read_text())
        if result["state"] in ("running", "complete"):
            # Only the atomic rename after the durable manifest publishes a backup.
            current = published(folder, result["archive"]) or {
                "state": "failed", "message": "백업 파일이나 완료 기록이 없습니다."
            }
            if result != current:
                pg.atomic_json(state, current)
            return current
        return result


def local_file(member):
    if not (member.isdir() or member.isfile() or member.islnk()):
        raise ValueError(
            "외부 링크나 특수 파일을 포함한 클러스터는 이 방식으로 백업할 수 없습니다."
        )
    return member


def backup_source(work):
    version = pg.source_version(work)
    data = pg.data_path(work, version)
    marker = data / "PG_VERSION"
    if (marker.is_symlink() or not marker.is_file()
            or marker.read_text(encoding="ascii").strip() != version.split(".")[0]):
        raise ValueError("PostgreSQL 데이터 버전과 런타임 설정이 일치하지 않습니다.")
    return version, data


def write_archive(work, folder, basename):
    partial = folder / (basename + ".partial")
    archive = folder / basename
    try:
        version, data = backup_source(work)
        pg.validate_source_paths(data)
        with partial.open("xb") as stream:
            with tarfile.open(fileobj=stream, mode="w:gz", compresslevel=1) as output:
                output.add(data, arcname=version.split(".")[0] + "/data", filter=local_file)
                for name in (".runtime", ".registered", ".disabled", ".last-start.json",
                             "manager/monitor.json", "manager/issuance"):
                    if os.path.lexists(work / name):
                        output.add(work / name, arcname=name, filter=local_file)
            stream.flush()
            os.fsync(stream.fileno())
        digest = hashlib.sha256()
        with partial.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        stat = partial.stat()
        record = {
            "id": identity(work), "instance": work.name, "archive": basename,
            "version": version, "arch": os.uname().machine, "created": int(time.time()),
            "sha256": digest.hexdigest(), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
        }
        if record["id"] != folder.name or os.path.lexists(archive):
            raise ValueError("백업 대상이 변경되었습니다.")
        pg.atomic_json(folder / (basename + ".json"), record)
        partial.rename(archive)
        pg.sync_directory(folder)
        state = dict(record, state="complete", path=str(archive))
    except Exception as error:
        state = {"state": "failed", "message": str(error)}
    finally:
        with contextlib.suppress(FileNotFoundError):
            partial.unlink()
    pg.atomic_json(folder / "latest.json", state)


def handle(action, share, instance):
    request = {"share": share, "instance": instance}
    share, work = pg.resolve_work(request)
    base = share / "backups"
    identifier = identity(work)
    lock = os.open(
        share / ".postgresql-instances.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("다른 인스턴스 관리 작업이 진행 중입니다.") from error
        _, work = pg.resolve_work(request)
        if identity(work) != identifier:
            raise ValueError("인스턴스가 변경되었습니다. 목록을 새로 고치세요.")
        if action == "status":
            folder = base
            for part in (base, base / instance, base / instance / identifier):
                if not part.exists():
                    return None
                folder = directory(part)
            result = job_status(folder)
            if result and result["state"] == "complete":
                return result
            completed = last_completed(folder)
            if completed is not None:
                return dict(result or {}, last_completed=completed)
            return result
        if (work / "manager").is_symlink():
            raise ValueError("관리자 설정 폴더가 심볼릭 링크입니다.")
        version, data = backup_source(work)
        if os.path.lexists(work / "manager/migration/active") or pg.pg_status(version, data):
            raise ValueError("이관을 완료하고 인스턴스를 중지한 뒤 백업하세요.")
        parent = directory(directory(base, True) / instance, True)
        folder = directory(parent / identifier, True)
        with (folder / ".job.lock").open("ab") as job:
            try:
                fcntl.flock(job, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"state": "running"}
            basename = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(5) + ".tar.gz"
            state = {"state": "running", "archive": basename}
            pg.atomic_json(folder / "latest.json", state)
            subprocess.Popen(
                [sys.executable, "-I", __file__, "worker", str(work), str(folder), basename],
                pass_fds=(lock, job.fileno()), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
        return state
    finally:
        os.close(lock)


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1] == "worker":
        write_archive(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
    else:
        try:
            print(json.dumps({"result": handle(*sys.argv[1:])}))
        except (OSError, ValueError, KeyError, TypeError, pg.MigrationError) as error:
            print(json.dumps({"error": str(error)}))
