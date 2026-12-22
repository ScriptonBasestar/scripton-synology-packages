"""Offline, instance-scoped physical backups of package-managed PostgreSQL clusters."""
import contextlib
import fcntl
import json
import os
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


def job_status(folder):
    state = folder / "latest.json"
    if not state.exists():
        return None
    result = json.loads(state.read_text())
    if result["state"] == "running":
        with (folder / ".job.lock").open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return result
        result.update(state="failed", message="백업이 중단됐습니다. 새 백업을 시작하세요.")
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
                for name in (".runtime", ".registered", ".disabled", "manager/monitor.json"):
                    if os.path.lexists(work / name):
                        output.add(work / name, arcname=name, filter=local_file)
            stream.flush()
            os.fsync(stream.fileno())
        partial.rename(archive)
        pg.sync_directory(folder)
        state = {"state": "complete", "path": str(archive)}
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
    if action == "status":
        if not base.exists() or not (directory(base) / instance).exists():
            return None
        return job_status(directory(base / instance))
    lock = os.open(
        share / ".postgresql-instances.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("다른 인스턴스 관리 작업이 진행 중입니다.") from error
        _, work = pg.resolve_work(request)
        if (work / "manager").is_symlink():
            raise ValueError("관리자 설정 폴더가 심볼릭 링크입니다.")
        version, data = backup_source(work)
        if os.path.lexists(work / "manager/migration/active") or pg.pg_status(version, data):
            raise ValueError("이관을 완료하고 인스턴스를 중지한 뒤 백업하세요.")
        folder = directory(directory(base, True) / instance, True)
        with (folder / ".job.lock").open("ab") as job:
            try:
                fcntl.flock(job, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"state": "running"}
            basename = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(5) + ".tar.gz"
            state = {"state": "running"}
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
        except (OSError, ValueError, pg.MigrationError) as error:
            print(json.dumps({"error": str(error)}))
