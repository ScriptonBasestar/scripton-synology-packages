"""Instance-scoped physical backups and online app database snapshots."""
import contextlib
import errno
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
import pg_backup_verify
import pg_migration as pg
import pg_online
import private_dir

ARCHIVE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{10}[.](?:tar[.]gz|dump)")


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
    if not ARCHIVE.fullmatch(basename):
        raise ValueError("백업 파일 이름을 확인하세요.")
    archive = folder / basename
    manifest = folder / (basename + ".json")
    if (archive.is_symlink() or manifest.is_symlink()
            or not archive.is_file() or not manifest.is_file()):
        return None
    if manifest.stat().st_size > 16384:
        raise ValueError("백업 완료 기록의 크기가 올바르지 않습니다.")
    record = json.loads(manifest.read_text())
    info = archive.stat()
    logical = basename.endswith(".dump")
    expected = "logical" if logical else "physical"
    if (record.get("format", "physical") != expected
            or (not logical and "database" in record)):
        raise ValueError("백업 방식 또는 데이터베이스가 일치하지 않습니다.")
    if (record["id"] != folder.name or record["instance"] != folder.parent.name
            or record["archive"] != basename or record["size"] != info.st_size
            or record["mtime_ns"] != info.st_mtime_ns
            or not pg.VERSIONS.fullmatch(record["version"])
            or record.get("kind", "manual") not in ("manual", "scheduled")
            or type(record["created"]) is not int or not 0 < record["created"] <= 253402300799
            or not re.fullmatch("[0-9a-f]{64}", record["sha256"])):
        raise ValueError("백업 파일과 매니페스트가 일치하지 않습니다.")
    if logical and (record.get("database") not in pg_online.DATABASES
                    or record.get("kind") != "scheduled"
                    or int(record["version"].split(".")[0]) < 16):
        raise ValueError("온라인 백업 대상과 서버 버전을 확인하세요.")
    return dict(record, state="complete", path=str(archive), kind=record.get("kind", "manual"),
                format=expected)


def list_archives(folder):
    names = set()
    for entry in folder.iterdir():
        name = entry.name[:-5] if entry.name.endswith(".json") else entry.name
        if ARCHIVE.fullmatch(name):
            names.add(name)
    archives = []
    for name in sorted(names, reverse=True):
        try:
            record = published(folder, name)
            if record is None:
                raise ValueError("백업 파일 또는 완료 기록이 없습니다.")
            item = {key: record[key] for key in (
                "archive", "created", "size", "version", "sha256", "kind", "state", "format"
            )}
            if record["format"] == "logical":
                item["database"] = record["database"]
            result = pg_backup_verify.history(folder, record)
            if result:
                item["verification"] = result
        except (OSError, ValueError, KeyError, TypeError):
            item = {
                "archive": name, "state": "invalid",
                "message": "백업 파일과 완료 기록을 확인하세요.",
            }
        archives.append(item)
    return {"archives": archives}


def last_completed(folder):
    """A failed or running job may have replaced the last successful status."""
    latest = None
    for manifest in folder.glob("*.json"):
        if not ARCHIVE.fullmatch(manifest.name[:-5]):
            continue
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


class WorkerUnavailable(Exception):
    """The OS temporarily refused to create a worker before any data was written."""


def scheduled_result(share, work, archive, database):
    """Reconcile the exact launch even after another target replaced latest.json."""
    folder = share / "backups" / work.name / identity(work)
    for path in (folder.parent.parent, folder.parent, folder):
        directory(path)
    # The worker owns this lock through publication. Once it is free, no
    # concurrent writer can replace latest.json between the archive and status reads.
    fd = os.open(folder / ".job.lock", os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"state": "running"}
        record = published(folder, archive)
        if record and record.get("database", "") == database and record["kind"] == "scheduled":
            return {"state": "complete"}
        failure = folder / (archive + ".failed.json")
        if failure.is_symlink() or not failure.is_file() or failure.stat().st_size > 4096:
            return {"state": "failed"}
        state = json.loads(failure.read_text(encoding="utf-8"))
        storage = (state.get("archive") == archive and state.get("database") == database
                   and state.get("state") == "failed" and state.get("storage") is True)
        return {"state": "failed", "storage": storage}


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


def write_archive(work, folder, basename, kind="manual", database=""):
    partial = folder / (basename + ".partial")
    archive = folder / basename
    try:
        version, data = backup_source(work)
        with partial.open("xb") as stream:
            if database:
                pg_online.snapshot(work, version, data, database, stream)
            else:
                pg.validate_source_paths(data)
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
        info = partial.stat()
        record = {
            "id": identity(work), "instance": work.name, "archive": basename,
            "version": version, "arch": os.uname().machine, "created": int(time.time()),
            "sha256": digest.hexdigest(), "size": info.st_size, "mtime_ns": info.st_mtime_ns,
            "kind": kind, "format": "logical" if database else "physical",
        }
        if database:
            record["database"] = database
        if record["id"] != folder.name or os.path.lexists(archive):
            raise ValueError("백업 대상이 변경되었습니다.")
        pg.atomic_json(folder / (basename + ".json"), record)
        partial.rename(archive)
        pg.sync_directory(folder)
        state = dict(record, state="complete", path=str(archive))
    except Exception as error:
        storage = isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT)
        state = {
            "state": "failed", "archive": basename, "storage": storage,
            "message": "백업 공간 또는 할당량이 부족합니다." if storage else str(error),
        }
    finally:
        with contextlib.suppress(FileNotFoundError):
            partial.unlink()
    if kind == "scheduled" and state["state"] == "failed":
        # A subsequent manual or scheduled job can replace latest.json before
        # the next tick. Keep its failure classification with the exact attempt.
        pg.atomic_json(folder / (basename + ".failed.json"), {
            "archive": basename, "database": database, "state": "failed",
            "storage": state["storage"],
        })
    pg.atomic_json(folder / "latest.json", state)


def handle(action, share, instance, archive=None, *, on_launch=None):
    if action not in ("status", "start", "scheduled", "online", "list", "verify", "verification"):
        raise ValueError("지원하지 않는 백업 작업입니다.")
    if (action in ("verify", "online")) != (archive is not None):
        raise ValueError("백업 파일 또는 데이터베이스를 선택하세요.")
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
        if action in ("status", "list", "verify", "verification"):
            folder = base
            for part in (base, base / instance, base / instance / identifier):
                if not os.path.lexists(part):
                    if action == "list":
                        return {"archives": []}
                    if action == "verification":
                        return {"state": "none"}
                    if action == "verify":
                        raise ValueError("백업 파일을 찾을 수 없습니다.")
                    return None
                folder = directory(part)
            if action == "list":
                return list_archives(folder)
            if action == "verification":
                return pg_backup_verify.status(folder)
            if action == "verify":
                record = published(folder, archive)
                if record is None:
                    raise ValueError("완료된 백업을 선택하세요.")
                return pg_backup_verify.launch(folder, record, lock)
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
        if os.path.lexists(work / "manager/migration/active"):
            raise ValueError("이관을 완료한 뒤 백업하세요.")
        running = pg.pg_status(version, data)
        database = ""
        if action == "online":
            if not running or archive not in pg_online.targets(work):
                raise ValueError("실행 중인 인스턴스에서 자동 발급한 앱 DB를 선택하세요.")
            database = archive
        elif running:
            raise ValueError("이관을 완료하고 인스턴스를 중지한 뒤 백업하세요.")
        parent = directory(directory(base, True) / instance, True)
        folder = directory(parent / identifier, True)
        with (folder / ".job.lock").open("ab") as job:
            try:
                fcntl.flock(job, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"state": "running"}
            suffix = ".dump" if database else ".tar.gz"
            basename = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(5) + suffix
            kind = "scheduled" if action in ("scheduled", "online") else "manual"
            state = {"state": "running", "archive": basename, "kind": kind}
            if database:
                state.update(format="logical", database=database)
            pg.atomic_json(folder / "latest.json", state)
            # Record the exact job before spawning. A crash cannot lose its identity
            # or cause a second launch for a completed archive.
            if on_launch is not None:
                on_launch(basename)
            try:
                subprocess.Popen(
                    [sys.executable, "-I", __file__, "worker", str(work), str(folder), basename,
                     kind, database],
                    pass_fds=(lock, job.fileno()), stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                )
            except OSError as error:
                if on_launch is not None and error.errno == errno.EAGAIN:
                    raise WorkerUnavailable() from error
                raise
        return state
    finally:
        os.close(lock)


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1] == "worker":
        write_archive(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], *sys.argv[5:])
    elif sys.argv[1] == "verify-worker":
        pg_backup_verify.run(Path(sys.argv[2]), sys.argv[3], published)
    else:
        try:
            print(json.dumps({"result": handle(*sys.argv[1:])}))
        except (OSError, ValueError, KeyError, TypeError, pg.MigrationError) as error:
            print(json.dumps({"error": str(error)}))
