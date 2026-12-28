"""Durable, instance-scoped PostgreSQL migration jobs."""

import contextlib
import fcntl
import json
import os
import re
import secrets
import shlex
import stat
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pg_preflight  # noqa: E402

ROOT = Path("/var/packages/@PKG_ID@")
TARGET = ROOT / "target"
PG = str(TARGET / "bin" / "pg")
DEFAULT_VERSION = "@UPSTREAM_VERSION@"
VERSIONS = re.compile(r"(1[5-9])\.[0-9]+\Z")
INSTANCE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
JOB = re.compile(r"[a-f0-9]{24}\Z")
_JOB_LOCK = None


class MigrationError(Exception):
    pass


def resolve_work(request):
    share = Path(request.get("share", ""))
    if not share.is_absolute() or not share.is_dir():
        raise MigrationError("공유 폴더를 찾을 수 없습니다.")
    share = share.resolve(strict=True)
    if len(share.parts) != 3 or not re.fullmatch(r"volume[0-9]+", share.parent.name):
        raise MigrationError("공유 폴더 경로가 올바르지 않습니다.")
    instance = request.get("instance")
    if not isinstance(instance, str) or not INSTANCE.fullmatch(instance) or len(instance) > 40:
        raise MigrationError("인스턴스 이름이 올바르지 않습니다.")
    root = share / "instances"
    work = root / instance
    marker = work / ".registered"
    if (
        root.is_symlink()
        or work.is_symlink()
        or marker.is_symlink()
        or not work.is_dir()
        or not marker.is_file()
    ):
        raise MigrationError("등록된 인스턴스를 찾을 수 없습니다.")
    return share, work


def data_path(work, version):
    if not isinstance(version, str) or not VERSIONS.fullmatch(version):
        raise MigrationError("PostgreSQL 버전이 올바르지 않습니다.")
    parent = work / version.split(".")[0]
    if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
        raise MigrationError("버전 데이터 경로가 올바르지 않습니다.")
    data = parent / "data"
    if data.is_symlink():
        raise MigrationError("데이터 경로가 심볼릭 링크입니다.")
    return data


def atomic_json(path, value):
    fd, temporary = tempfile.mkstemp(prefix=".state-", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, str(path))
        sync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def sync_directory(path):
    descriptor = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def migration_root(work, create=False):
    directory = work / "manager"
    for path in (directory, directory / "migration"):
        if create:
            path.mkdir(mode=0o700, exist_ok=True)
        if path.is_symlink() or not path.is_dir() or path.stat().st_mode & 0o077:
            raise MigrationError("마이그레이션 상태 폴더의 권한을 확인하세요.")
    return directory / "migration"


def runtime(version):
    match = VERSIONS.fullmatch(version) if isinstance(version, str) else None
    if not match:
        raise MigrationError("런타임 버전이 올바르지 않습니다.")
    root = TARGET if version == DEFAULT_VERSION else TARGET / "runtimes" / version
    binary = root / "usr" / "lib" / "postgresql" / match.group(1) / "bin"
    for program in ("postgres", "pg_ctl", "psql", "initdb", "pg_dumpall"):
        if not os.access(binary / program, os.X_OK):
            raise MigrationError("선택한 PostgreSQL 런타임을 찾을 수 없습니다.")
    return binary


def source_version(work):
    path = work / ".runtime"
    if path.is_symlink():
        raise MigrationError("런타임 설정이 심볼릭 링크입니다.")
    if path.exists():
        fields = path.read_text(encoding="ascii").split()
        if (
            len(fields) != 2
            or fields[0] not in ("pin", "major")
            or not VERSIONS.fullmatch(fields[1])
        ):
            raise MigrationError("현재 런타임 설정을 읽을 수 없습니다.")
        return fields[1]
    raise MigrationError("런타임 설정이 없습니다.")


def instance_info(instance, work):
    try:
        result = subprocess.run(
            [str(ROOT / "scripts" / "instancectl"), "info", instance],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=15,
        )
        info = json.loads(result.stdout.decode("utf-8"))
        if (
            result.returncode
            or info.get("migration_active")
            or os.path.realpath(info["work_dir"]) != os.path.realpath(str(work))
        ):
            raise ValueError("instance info mismatch")
        selected = info["runtime_version"] if info["running"] else info["runtime_selected"]
        if not VERSIONS.fullmatch(selected):
            raise ValueError("runtime version mismatch")
        return info, selected
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise MigrationError("현재 인스턴스의 실제 런타임과 포트를 확인할 수 없습니다.") from error


def command(version, program, arguments, secret=None, input_data=None, stdout=None, timeout=None):
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(ROOT / "var"),
        "LANG": "C",
        "LC_ALL": "C",
        "SCRIPTON_PG_VERSION": version,
        "PGCONNECT_TIMEOUT": "5",
        "PGSSLMODE": "disable",
    }
    if secret is not None:
        env["PGPASSWORD"] = secret
    if program == "psql":
        env["PGOPTIONS"] = "-c log_statement=none -c log_min_error_statement=panic"
    try:
        result = subprocess.run(
            [PG, program, *map(str, arguments)],
            input=input_data,
            stdout=stdout if stdout is not None else subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=timeout,
            check=False,
            pass_fds=(
                (_JOB_LOCK,)
                if _JOB_LOCK is not None and program in ("psql", "pg_dumpall", "initdb")
                else ()
            ),
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise MigrationError("PostgreSQL 관리 명령을 실행할 수 없습니다.") from error
    if result.returncode:
        raise MigrationError(program + " 작업에 실패했습니다. 원본 데이터를 확인하세요.")
    return result.stdout


def pg_status(version, data):
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(ROOT / "var"),
        "SCRIPTON_PG_VERSION": version,
        "LANG": "C",
        "LC_ALL": "C",
    }
    result = subprocess.run(
        [PG, "pg_ctl", "status", "-D", str(data)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode not in (0, 3):
        raise MigrationError("인스턴스 실행 상태를 확인할 수 없습니다.")
    return result.returncode == 0


def stop(version, data):
    if pg_status(version, data):
        # pg_ctl status alone can match a reused PID after an unclean reboot.
        pid_file = data / "postmaster.pid"
        if pid_file.is_symlink():
            raise MigrationError("서버 PID 파일을 확인하세요.")
        lines = pid_file.read_text(encoding="ascii").splitlines()
        if len(lines) < 2 or not re.fullmatch("[1-9][0-9]*", lines[0]):
            raise MigrationError("서버 PID 파일을 확인하세요.")
        process = Path("/proc") / lines[0]
        if (Path(lines[1]).resolve() != data.resolve()
                or not os.path.samefile(process / "cwd", data)
                or not os.path.samefile(process / "exe", runtime(version) / "postgres")):
            raise MigrationError("실행 중인 서버의 데이터 경로 또는 런타임이 일치하지 않습니다.")
        command(
            version, "pg_ctl", ["stop", "-D", data, "-m", "fast", "-w", "-t", "90"], timeout=110
        )


def record_start(work, version):
    if not VERSIONS.fullmatch(version):
        raise MigrationError("기동한 버전을 확인하세요.")
    atomic_json(work / ".last-start.json", {"version": version})


def start_server(version, data, log, options=None):
    args = ["start", "-D", data, "-l", log, "-w", "-t", "90"]
    service = options is None
    if service:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pg_issuer
        try:
            options = pg_issuer.options(data, version)
        except pg_issuer.Refused as error:
            raise MigrationError(str(error)) from error
    if options:
        args.extend(["-o", options])
    command(version, "pg_ctl", args, timeout=110)
    if service:
        record_start(data.parent.parent, version)


def socket_options(directory, port, data):
    # pg_ctl parses -o with a shell. Quote every path; no user input becomes shell syntax.
    return " ".join(
        "-c " + shlex.quote(key + "=" + str(value))
        for key, value in (
            ("data_directory", data),
            ("listen_addresses", ""),
            ("unix_socket_directories", directory),
            ("port", port),
            ("archive_mode", "off"),
        )
    )


def query(version, sock, port, secret, statement, database="postgres"):
    if "=" in database or database.startswith(("postgresql://", "postgres://")):
        raise MigrationError("연결 문자열로 해석될 수 있는 DB 이름은 자동 이전할 수 없습니다.")
    result = command(
        version,
        "psql",
        [
            "-X",
            "-w",
            "-q",
            "-A",
            "-t",
            "-v",
            "ON_ERROR_STOP=1",
            "-h",
            sock,
            "-p",
            port,
            "-U",
            "postgres",
            "-d",
            database,
        ],
        secret=secret,
        input_data=(
            "BEGIN READ ONLY; SET LOCAL search_path=pg_catalog;\n" + statement + "\nCOMMIT;\n"
        ).encode("utf-8"),
        timeout=30,
    )
    try:
        return json.loads(result.decode("utf-8").strip())
    except (ValueError, UnicodeError) as error:
        raise MigrationError("PostgreSQL 상태를 읽을 수 없습니다.") from error


def init_options(version, source, metadata, target_version):
    provider = metadata.get("provider")
    if metadata.get("encoding") != "UTF8" or provider not in ("c", "b"):
        raise MigrationError(
            "이 클러스터의 인코딩 또는 로케일 제공자는 자동 이전을 지원하지 않습니다."
        )
    args = ["--encoding=UTF8"]
    if provider == "c":
        args += [
            "--locale-provider=libc",
            "--lc-collate=" + metadata["collate"],
            "--lc-ctype=" + metadata["ctype"],
        ]
    else:
        locale = metadata.get("locale")
        if locale not in ("C", "C.UTF-8"):
            raise MigrationError("이 builtin 로케일은 자동 이전을 지원하지 않습니다.")
        args += ["--locale=C", "--locale-provider=builtin", "--builtin-locale=" + locale]
    output = command(version, "pg_controldata", [source], timeout=30).decode("utf-8", "replace")
    match = re.search(r"^Data page checksum version:\s*([01])\s*$", output, re.MULTILINE)
    if not match:
        raise MigrationError("원본 체크섬 설정을 확인할 수 없습니다.")
    if match.group(1) == "1":
        args.append("--data-checksums")
    elif int(target_version.split(".")[0]) >= 18:
        args.append("--no-data-checksums")
    return args


def validate_source_paths(source):
    if (source / "pg_wal").is_symlink():
        raise MigrationError("외부 WAL 경로는 자동 이전할 수 없습니다.")
    paths = [
        source / "postgresql.conf",
        source / "postgresql.auto.conf",
        source / "pg_hba.conf",
        source / "pg_ident.conf",
    ]
    conf = source / "conf.d"
    if conf.exists():
        if conf.is_symlink() or not conf.is_dir():
            raise MigrationError("설정 폴더를 확인할 수 없습니다.")
        paths.extend(conf.iterdir())
    for path in paths:
        if path.is_symlink() or not path.is_file():
            raise MigrationError("심볼릭 링크 또는 외부 설정 파일은 자동 이전할 수 없습니다.")
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                match = re.match(r"(?i)([a-z_]+)\s*(?:=|\s)\s*(.*)", line)
                if not match:
                    continue
                key, value = match.group(1).lower(), match.group(2).strip()
                if key in (
                    "data_directory",
                    "config_file",
                    "hba_file",
                    "ident_file",
                    "external_pid_file",
                    "restore_command",
                    "archive_command",
                    "archive_library",
                ):
                    raise MigrationError("외부 경로 또는 WAL 명령 설정은 자동 이전할 수 없습니다.")
                if key in ("include", "include_if_exists", "include_dir") and not (
                    path.name == "postgresql.conf"
                    and key == "include_dir"
                    and re.fullmatch(r"['\"]conf[.]d['\"]\s*(?:#.*)?", value)
                ):
                    raise MigrationError("외부 설정 포함은 자동 이전할 수 없습니다.")


def space_requirements(source, destination):
    def fail(error):
        raise error

    size = 0
    for root, directories, files in os.walk(str(source), followlinks=False, onerror=fail):
        for entry in directories:
            if (Path(root) / entry).is_symlink():
                raise MigrationError("데이터 폴더의 심볼릭 링크는 자동 이전할 수 없습니다.")
        for entry in files:
            path = Path(root) / entry
            if path.is_symlink():
                raise MigrationError("데이터 폴더의 심볼릭 링크는 자동 이전할 수 없습니다.")
            size += path.stat().st_size
    required = 3 * size + 256 * 1024 * 1024
    free = shutil.disk_usage(destination).free
    return dict(used=size, required=required, free=free, shortfall=max(0, required - free))


def check_free_space(source, job):
    if space_requirements(source, job)["shortfall"]:
        raise MigrationError("백업과 복원을 위한 여유 공간이 부족합니다.")


def write_config(source, target):
    for filename in ("postgresql.conf", "postgresql.auto.conf", "pg_hba.conf", "pg_ident.conf"):
        src = source / filename
        dst = target / filename
        if src.is_symlink() or not src.is_file():
            raise MigrationError("원본 설정 파일을 안전하게 복사할 수 없습니다.")
        shutil.copyfile(str(src), str(dst))
        os.chmod(str(dst), 0o600)
    src = source / "conf.d"
    dst = target / "conf.d"
    if src.exists():
        if src.is_symlink() or not src.is_dir():
            raise MigrationError("원본 설정 디렉터리가 올바르지 않습니다.")
        dst.mkdir(mode=0o700)
        for entry in src.iterdir():
            if entry.is_symlink() or not entry.is_file():
                raise MigrationError(
                    "설정 폴더의 하위 폴더나 심볼릭 링크는 자동 이전할 수 없습니다."
                )
            shutil.copyfile(str(entry), str(dst / entry.name))
            os.chmod(str(dst / entry.name), 0o600)


def filter_dump(source, destination):
    removed = 0
    globals_section = True
    with source.open("r", encoding="utf-8") as incoming:
        fd = os.open(str(destination), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            for line in incoming:
                if line.startswith("\\connect "):
                    globals_section = False
                if globals_section and line.strip() in (
                    'CREATE ROLE "postgres";',
                    "CREATE ROLE postgres;",
                ):
                    removed += 1
                    continue
                if line.lstrip().upper().startswith("CREATE SUBSCRIPTION "):
                    raise MigrationError("논리 복제 구독은 자동 이전할 수 없습니다.")
                output.write(line)
            output.flush()
            os.fsync(output.fileno())
    if removed != 1:
        raise MigrationError("관리자 역할의 덤프 형식이 예상과 다릅니다.")


def publish_runtime(work, version, policy="pin"):
    path = work / ".runtime"
    if path.is_symlink():
        raise MigrationError("런타임 설정이 심볼릭 링크입니다.")
    fd, temporary = tempfile.mkstemp(prefix=".runtime-", dir=str(work))
    try:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            stream.write(policy + " " + version + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, str(path))
        sync_directory(work)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


INVENTORY = """
SELECT json_build_object(
  'databases', (SELECT json_agg(json_build_array(datname,pg_get_userbyid(datdba)) ORDER BY datname)
                FROM pg_database WHERE datname <> 'template0'),
  'roles', (SELECT json_agg(rolname ORDER BY rolname)
            FROM pg_roles WHERE rolname !~ '^pg_')
);
"""


def database_inventory(version, sock, port, secret, source_runtime):
    result = query(version, sock, port, secret, INVENTORY)
    extensions = {}
    for database, _owner in result["databases"]:
        extensions[database] = query(
            version,
            sock,
            port,
            secret,
            "SELECT COALESCE(json_agg(json_build_array(extname,extversion) ORDER BY extname),"
            "'[]'::json) FROM pg_extension;",
            database=database,
        )
    result["extensions"] = extensions
    result["objects"] = pg_preflight.object_inventory(
        query, version, sock, port, secret, result["databases"], int(source_runtime.split(".")[0])
    )
    return result


def checked_grants(work, version, socket, port, secret, original=None):
    """Check exact source identities, or rebind only verified claims on the new cluster."""
    import pg_issuer as issuer

    try:
        grants = issuer.issued_grants(work)
        folder = work / "manager" / "issuance"
        for package, name in issuer.CONSUMERS.items():
            if name not in grants and os.path.lexists(folder / (package + ".json")):
                raise MigrationError("완료되지 않은 앱 DB 발급 작업을 먼저 확인하세요.")
        if original is not None and grants != original:
            raise MigrationError("이관 중 앱 DB 발급 기록이 변경되었습니다.")
        updated = {}
        for name, record in grants.items():
            lookup = issuer.grant_lookup(name, record["claim"]["request"])
            current = query(version, socket, port, secret, lookup)
            if (current["valid"] is not True
                    or not all(issuer.valid_oid(current[key]) for key in ("role", "db"))
                    or (original is None and current != record["complete"])):
                raise MigrationError("앱 DB와 소유 역할의 발급 정보를 확인하세요.")
            updated[name] = dict(record, complete=current)
        return updated
    except (OSError, ValueError, TypeError, KeyError, issuer.Refused) as error:
        raise MigrationError("앱 DB 발급 기록을 확인하세요.") from error


def reconcile_grants(work, job, state, *, target, write=False):
    """Replay an interrupted batch only if every receipt matches one journal endpoint."""
    import pg_issuer as issuer

    try:
        current = issuer.issued_grants(work)
        journal = job / "issuance.json"
        if "issuance_sha256" not in state:
            # Older jobs cannot establish the binding of a newly created cluster.
            if current:
                raise MigrationError("발급 기록이 있는 이전 작업은 원본 복구 후 다시 이관하세요.")
            return
        if pg_preflight.checksum(journal) != state["issuance_sha256"]:
            raise MigrationError("앱 DB 발급 기록의 이관 검증에 실패했습니다.")
        records = json.loads(journal.read_text(encoding="utf-8"))
        before, after = records["source"], records["target"]
        if current.keys() != before.keys() or current.keys() != after.keys():
            raise MigrationError("이관 중 앱 DB 발급 대상이 변경되었습니다.")
        desired = after if target else before
        for name, record in current.items():
            if (record not in (before[name], after[name])
                    or before[name]["claim"] != after[name]["claim"]
                    or (not write and record != desired[name])):
                raise MigrationError("이관 중 앱 DB 발급 기록이 변경되었습니다.")
        if write:
            for name, record in current.items():
                if record != desired[name]:
                    package = record["claim"]["consumer"]
                    atomic_json(work / "manager" / "issuance" / (package + ".json"), desired[name])
    except (OSError, ValueError, TypeError, KeyError, issuer.Refused) as error:
        raise MigrationError("앱 DB 발급 기록을 복구할 수 없습니다.") from error


def worker(request, share, work, directory, state):
    global _JOB_LOCK
    source = data_path(work, state["source_version"])
    job = directory / state["id"]
    target = job / "target-data"
    source_runtime = state["source_version"]
    target_runtime = state["target_version"]
    secret = request["admin_password"]
    port = state["port"]

    def stage(phase):
        state["phase"] = phase
        atomic_json(job / "status.json", state)

    def socket_dir():
        path = Path(tempfile.mkdtemp(prefix="pgmig-", dir="/tmp"))
        os.chmod(str(path), 0o700)
        return path

    os.umask(0o077)
    source_sock = socket_dir()
    target_sock = socket_dir()
    source_controlled = False
    lock = None
    was_running = False
    try:
        lock = os.open(str(share / ".postgresql-instances.lock"), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _JOB_LOCK = lock
        except BlockingIOError as error:
            os.close(lock)
            lock = None
            raise MigrationError("다른 인스턴스 관리 작업이 진행 중입니다.") from error
        try:
            state["worker_pid"] = os.getpid()
            stage("validating")
            if source.is_symlink() or not (source / "PG_VERSION").is_file():
                raise MigrationError("원본 PostgreSQL 데이터 폴더를 확인하세요.")
            source_major = (source / "PG_VERSION").read_text(encoding="ascii").strip()
            if source_major != source_runtime.split(".")[0]:
                raise MigrationError("원본 런타임과 데이터 버전이 일치하지 않습니다.")
            if not int(source_major) < int(target_runtime.split(".")[0]):
                raise MigrationError("상위 메이저 버전만 마이그레이션할 수 있습니다.")
            if os.path.lexists(data_path(work, target_runtime)):
                raise MigrationError("대상 데이터 디렉터리가 이미 있습니다.")
            old_bin, new_bin = runtime(source_runtime), runtime(target_runtime)
            if request["method"] == "copy" and not os.access(new_bin / "pg_upgrade", os.X_OK):
                raise MigrationError("대상 런타임에 pg_upgrade 실행 파일이 없습니다.")
            version_output = (
                command(source_runtime, "postgres", ["-D", source, "-C", "port"], timeout=30)
                .decode("ascii")
                .strip()
            )
            if version_output != str(port):
                raise MigrationError("인스턴스의 실제 포트가 변경됐습니다.")
            validate_source_paths(source)
            check_free_space(source, job)
            target_port = command(
                target_runtime, "postgres", ["-D", source, "-C", "port"], timeout=15
            )
            if target_port.strip() != str(port).encode("ascii"):
                raise MigrationError("대상 서버의 설정 또는 포트를 확인하세요.")
            was_running = pg_status(source_runtime, source)
            state["was_running"] = was_running
            runtime_file = work / ".runtime"
            current_policy = (
                runtime_file.read_text(encoding="ascii")
            )
            if current_policy != state["original_runtime"]:
                raise MigrationError("마이그레이션 요청 후 런타임 설정이 변경됐습니다.")
            if was_running:
                active = subprocess.run(
                    [str(ROOT / "scripts" / "runtimectl"), "active", str(source)],
                    capture_output=True, check=False, timeout=15,
                )
                if active.returncode or active.stdout.decode("ascii").strip() != source_runtime:
                    raise MigrationError("실행 중인 PostgreSQL 런타임이 변경됐습니다.")
                stage("authenticate-source")
                live = pg_preflight.inspect_live(
                    sys.modules[__name__], target_runtime, "127.0.0.1", port, secret, source
                )
                problems = pg_preflight.blockers(live)
                if problems:
                    raise MigrationError("이관 제한 항목을 먼저 확인하세요. " + " · ".join(problems))
                checked_grants(work, target_runtime, "127.0.0.1", port, secret)
            stage("stopping-source")
            stop(source_runtime, source)
            source_controlled = True
            stage("backup")
            start_server(
                source_runtime,
                source,
                job / "source.log",
                socket_options(source_sock, port, source),
            )
            live = pg_preflight.inspect_live(
                sys.modules[__name__], target_runtime, source_sock, port, secret, source
            )
            problems = pg_preflight.blockers(live)
            if problems:
                raise MigrationError("이관 제한 항목을 먼저 확인하세요. " + " · ".join(problems))
            info = query(
                target_runtime,
                source_sock,
                port,
                secret,
                """
SELECT json_build_object('encoding',pg_encoding_to_char(encoding),
 'collate',datcollate,'ctype',datctype,'provider',datlocprovider,
 'locale',to_json(pg_database)->>'datlocale')
FROM pg_database WHERE datname='template0';
""",
            )
            options = init_options(source_runtime, source, info, target_runtime)
            grants = checked_grants(work, target_runtime, source_sock, port, secret)
            expected_inventory = database_inventory(target_runtime, source_sock, port, secret, source_runtime)
            for installed in expected_inventory["extensions"].values():
                for name, version in installed:
                    if pg_preflight.extension_files(new_bin, name, version) == "block":
                        raise MigrationError("대상 런타임에 설치된 확장의 제어 파일이 없습니다.")
            raw = job / "backup.sql"
            command(
                target_runtime,
                "pg_dumpall",
                [
                    "--host",
                    source_sock,
                    "--port",
                    port,
                    "--username",
                    "postgres",
                    "--no-password",
                    "--quote-all-identifiers",
                    "--no-tablespaces",
                    "--file",
                    raw,
                ],
                secret=secret,
                timeout=None,
            )
            os.chmod(str(raw), 0o600)
            with raw.open("rb") as stream:
                os.fsync(stream.fileno())
            state["backup_sha256"] = {"backup.sql": pg_preflight.checksum(raw)}
            dump = job / "restore.sql"
            filter_dump(raw, dump)
            state["backup_sha256"]["restore.sql"] = pg_preflight.checksum(dump)
            sync_directory(job)
            pg_preflight.verify_backup(sys.modules[__name__], job, state)
            stage("initialize-target")
            sys.path.insert(0, str(TARGET / "lib"))
            from private_dir import create as create_private_directory

            create_private_directory(target)
            command(
                target_runtime,
                "initdb",
                [
                    "-D",
                    target,
                    "-U",
                    "postgres",
                    "--pwfile=/dev/stdin",
                    "--auth=scram-sha-256",
                    *options,
                ],
                input_data=(secret + "\n").encode("utf-8"),
                timeout=300,
            )
            write_config(source, target)
            if request["method"] == "logical":
                stage("restore")
                start_server(
                    target_runtime,
                    target,
                    job / "target.log",
                    socket_options(target_sock, port, target),
                )
                command(
                    target_runtime,
                    "psql",
                    [
                        "-X",
                        "-w",
                        "-v",
                        "ON_ERROR_STOP=1",
                        "-h",
                        target_sock,
                        "-p",
                        port,
                        "-U",
                        "postgres",
                        "-d",
                        "postgres",
                        "-f",
                        dump,
                    ],
                    secret=secret,
                    stdout=subprocess.DEVNULL,
                    timeout=None,
                )
                stop(target_runtime, target)
                stop(source_runtime, source)
            else:
                stop(source_runtime, source)
                sys.path.insert(0, str(TARGET / "lib"))
                from pg_upgrade_copy import upgrade_copy

                upgrade_copy(
                    old_bin,
                    new_bin,
                    source,
                    target,
                    job,
                    port,
                    stage,
                    admin_password=secret,
                    lock_fd=lock,
                )
            stage("verify-target")
            start_server(
                target_runtime,
                target,
                job / "target.log",
                socket_options(target_sock, port, target),
            )
            target_info = query(
                target_runtime,
                target_sock,
                port,
                secret,
                "SELECT json_build_object('version',current_setting('server_version_num'));",
            )
            if int(target_info["version"]) // 10000 != int(target_runtime.split(".")[0]):
                raise MigrationError("복원된 서버 버전을 확인할 수 없습니다.")
            restored_inventory = database_inventory(target_runtime, target_sock, port, secret, source_runtime)
            if restored_inventory != expected_inventory:
                raise MigrationError("복원된 DB·역할·확장·객체 또는 권한이 원본과 다릅니다.")
            state["verified_catalog"] = pg_preflight.fingerprint(restored_inventory)
            updated = checked_grants(
                work, target_runtime, target_sock, port, secret, original=grants
            )
            journal = job / "issuance.json"
            atomic_json(journal, {"source": grants, "target": updated})
            state["issuance_sha256"] = pg_preflight.checksum(journal)
            stop(target_runtime, target)
            state["state"] = "ready"
            state["message"] = (
                "검증 완료. 원본은 정지 상태이며 관리자의 전환 또는 복구 선택을 기다립니다."
            )
            stage("ready")
        finally:
            pass
    except Exception as error:
        state["state"] = "failed"
        state["message"] = (
            str(error) if isinstance(error, MigrationError) else "마이그레이션이 중단됐습니다."
        )
        try:
            if target.is_dir():
                if (target / "PG_VERSION").is_file():
                    stop(target_runtime, target)
                elif (target / "postmaster.pid").exists():
                    raise MigrationError("대상 서버의 상태를 확인할 수 없습니다.")
            if source_controlled and source.is_dir():
                stop(source_runtime, source)
                if was_running:
                    start_server(source_runtime, source, job / "source.log")
            state["message"] += " 원본 데이터를 보존했습니다."
        except (OSError, MigrationError, subprocess.SubprocessError):
            state["message"] += " 자동 복원이 완료되지 않았습니다. 원본 데이터를 확인하세요."
        atomic_json(job / "status.json", state)
    finally:
        if lock is not None:
            os.close(lock)
            _JOB_LOCK = None
        for path in (source_sock, target_sock):
            with contextlib.suppress(OSError):
                path.rmdir()


def active_job(directory, identifier=None):
    marker = directory / "active"
    if marker.is_symlink() or not marker.is_file():
        raise MigrationError("진행 중인 마이그레이션 작업이 없습니다.")
    active = marker.read_text(encoding="ascii").strip()
    if not JOB.fullmatch(active) or (identifier is not None and identifier != active):
        raise MigrationError("작업 식별자가 현재 작업과 일치하지 않습니다.")
    job = directory / active
    state_file = job / "status.json"
    if job.is_symlink() or state_file.is_symlink() or not job.is_dir():
        raise MigrationError("작업 상태 경로가 올바르지 않습니다.")
    with state_file.open(encoding="utf-8") as stream:
        state = json.load(stream)
    if state.get("id") != active:
        raise MigrationError("작업 상태가 올바르지 않습니다.")
    old, new = state["source_version"], state["target_version"]
    if (not VERSIONS.fullmatch(old) or not VERSIONS.fullmatch(new)
            or int(old.split(".")[0]) >= int(new.split(".")[0])):
        raise MigrationError("이관 원본과 대상 버전을 확인하세요.")
    return job, state


def lock_package(share):
    descriptor = os.open(
        str(share / ".postgresql-instances.lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        os.close(descriptor)
        raise MigrationError("다른 인스턴스 관리 작업이 진행 중입니다.") from error
    return descriptor


def stop_migration(work):
    # Called only by package-stop, with the instance lock held by the parent.
    job, state = active_job(migration_root(work))
    old, new = state["source_version"], state["target_version"]
    source, saved = data_path(work, old), job / "source-data"
    if source.exists() == saved.exists():
        raise MigrationError("이관 원본 위치를 확인할 수 없습니다.")
    paths = [(old, source if source.exists() else saved), (new, job / "target-data")]
    if saved.exists() or state.get("phase") in ("target-starting", "completed"):
        paths.append((new, data_path(work, new)))
    for version, path in paths:
        if path.is_symlink():
            raise MigrationError("이관 데이터 링크를 확인하세요.")
        if not path.exists():
            continue
        marker = path / "PG_VERSION"
        pid = path / "postmaster.pid"
        if marker.is_symlink() or pid.is_symlink() or not path.is_dir():
            raise MigrationError("잘못된 이관 데이터 경로입니다.")
        if not marker.is_file() and path == job / "target-data" and not pid.exists():
            continue
        if marker.read_text(encoding="ascii").strip() != version.split(".")[0]:
            raise MigrationError("이관 데이터 버전이 일치하지 않습니다.")
        stop(version, path)


def restore_original(work, job, state):
    if state.get("phase") in ("queued", "validating", "authenticate-source"):
        old = state["source_version"]
        source = data_path(work, old)
        marker = source / "PG_VERSION"
        if (marker.is_symlink() or marker.read_text(encoding="ascii").strip() != old.split(".")[0]
                or source_version(work) != old):
            raise MigrationError("복구할 원본의 버전을 확인하세요.")
        if state["was_running"] and not pg_status(old, source):
            start_server(old, source, job / "source.log")
        if pg_status(old, source) != state["was_running"]:
            raise MigrationError("원본 서버 실행 상태를 확인하세요.")
        return
    if state.get("phase") in ("target-starting", "completed"):
        raise MigrationError("대상 서버가 시작됐을 수 있어 자동으로 원본을 복원할 수 없습니다.")
    old_version = state["source_version"]
    new_version = state["target_version"]
    source = data_path(work, old_version)
    published = data_path(work, new_version)
    saved = job / "source-data"
    target = job / "target-data"
    failed = job / "failed-target-data"
    if saved.is_symlink() or target.is_symlink() or failed.is_symlink():
        raise MigrationError("이관 데이터 링크를 확인하세요.")
    if source.exists() == saved.exists():
        raise MigrationError("이관 원본 위치를 확인할 수 없습니다.")
    original_data = saved if saved.exists() else source
    marker = original_data / "PG_VERSION"
    if (original_data.is_symlink() or marker.is_symlink() or not marker.is_file()
            or marker.read_text(encoding="ascii").strip() != old_version.split(".")[0]):
        raise MigrationError("복구할 원본 데이터와 버전을 확인하세요.")
    if published.exists() and (not saved.exists() or os.path.lexists(target)
                               or os.path.lexists(failed)):
        raise MigrationError("이관 대상과 보관 경로가 충돌합니다.")
    original = state.get("original_runtime")
    parts = original.split() if isinstance(original, str) else []
    if (len(parts) != 2 or parts[0] not in ("pin", "major")
            or not VERSIONS.fullmatch(parts[1])
            or parts[1].split(".")[0] != old_version.split(".")[0]):
        raise MigrationError("기존 런타임 설정을 복원할 수 없습니다.")
    runtime_file = work / ".runtime"
    if runtime_file.is_symlink() or runtime_file.read_text(encoding="ascii").split() not in (
            parts, [state["target_policy"], new_version]):
        raise MigrationError("이관 중 런타임 설정이 변경되었습니다.")
    if target.is_dir():
        if (target / "PG_VERSION").is_file():
            if pg_status(new_version, target):
                stop(new_version, target)
        elif (target / "postmaster.pid").exists():
            raise MigrationError("대상 서버의 상태를 확인할 수 없습니다.")
    if published.exists():
        marker = published / "PG_VERSION"
        if (marker.is_symlink() or not marker.is_file()
                or marker.read_text(encoding="ascii").strip() != new_version.split(".")[0]):
            raise MigrationError("대상 데이터 버전이 일치하지 않습니다.")
        if pg_status(new_version, published):
            raise MigrationError("대상 서버가 실행 중입니다. 자동 복원을 중단했습니다.")
    if state.get("phase") == "grant-switch":
        reconcile_grants(work, job, state, target=False, write=True)
    if saved.exists():
        if published.exists():
            os.rename(str(published), str(failed))
            sync_directory(published.parent)
            sync_directory(job)
        os.rename(str(saved), str(source))
        sync_directory(source.parent)
        sync_directory(job)
    publish_runtime(work, parts[1], parts[0])
    if pg_status(old_version, source):
        stop(old_version, source)
    if state.get("was_running"):
        start_server(old_version, source, job / "source.log")


def recover(share, work, identifier):
    directory = migration_root(work)
    lock = lock_package(share)
    try:
        job, state = active_job(directory, identifier)
        if state.get("phase") in ("target-starting", "completed"):
            raise MigrationError("대상 서버가 시작됐을 수 있어 원본 복구를 중단했습니다.")
        if state.get("phase") == "recovered":
            state["state"] = "recovered"
            atomic_json(job / "status.json", state)
            os.replace(str(directory / "active"), str(directory / "last"))
            sync_directory(directory)
            return {"job": state}
        state["recovery_requested"] = True
        state["worker_pid"] = os.getpid()
        atomic_json(job / "status.json", state)
        restore_original(work, job, state)
        state.update(
            state="recovered",
            phase="recovered",
            message="원본 설정과 이전 실행 상태를 복원했습니다.",
        )
        atomic_json(job / "status.json", state)
        os.replace(str(directory / "active"), str(directory / "last"))
        sync_directory(directory)
        return {"job": state}
    finally:
        os.close(lock)


def finalize_cutover(work, job, directory, state, secret):
    version = state["target_version"]
    source = data_path(work, version)
    saved = job / "source-data"
    if (
        source.is_symlink()
        or saved.is_symlink()
        or not source.is_dir()
        or not saved.is_dir()
        or not (source / "PG_VERSION").is_file()
        or not (saved / "PG_VERSION").is_file()
    ):
        raise MigrationError("전환된 대상과 보관된 원본을 확인할 수 없습니다.")
    if (source / "PG_VERSION").read_text(encoding="ascii").strip() != version.split(".")[0] or (
        saved / "PG_VERSION"
    ).read_text(encoding="ascii").strip() != state["source_version"].split(".")[0]:
        raise MigrationError("전환된 대상 또는 원본 버전이 일치하지 않습니다.")
    runtime_file = work / ".runtime"
    expected = state["target_policy"] + " " + version
    if runtime_file.is_symlink() or runtime_file.read_text(encoding="ascii").strip() != expected:
        raise MigrationError("대상 런타임 설정이 일치하지 않습니다.")
    if "issuance_sha256" in state:
        reconcile_grants(work, job, state, target=True)
    actual_port = command(version, "postgres", ["-D", source, "-C", "port"], timeout=30)
    if actual_port.decode("ascii").strip() != str(state["port"]):
        raise MigrationError("대상 서버 포트가 일치하지 않습니다.")
    running = pg_status(version, source)
    if not running and state.get("was_running"):
        state["phase"] = "target-starting"
        atomic_json(job / "status.json", state)
        start_server(version, source, job / "target.log")
        running = True
    if not running:
        private = Path(tempfile.mkdtemp(prefix="pgmig-", dir="/tmp"))
        os.chmod(str(private), 0o700)
        try:
            start_server(version, source, job / "target.log",
                         socket_options(private, state["port"], source))
            identity = query(version, private, state["port"], secret,
                             "SELECT json_build_object('data',current_setting('data_directory'),"
                             "'version',current_setting('server_version_num'));")
        finally:
            stop(version, source)
            with contextlib.suppress(OSError):
                private.rmdir()
        if (os.path.realpath(identity["data"]) != os.path.realpath(str(source))
                or int(identity["version"]) // 10000 != int(version.split(".")[0])):
            raise MigrationError("대상 서버가 일치하지 않습니다.")
    if running:
        identity = query(
            version,
            "127.0.0.1",
            state["port"],
            secret,
            "SELECT json_build_object('data',current_setting('data_directory'),"
            "'version',current_setting('server_version_num'));",
        )
        if os.path.realpath(identity["data"]) != os.path.realpath(str(source)) or int(
            identity["version"]
        ) // 10000 != int(version.split(".")[0]):
            raise MigrationError("실행 중인 대상 서버가 일치하지 않습니다.")
        record_start(work, version)
    state.update(
        state="completed",
        phase="completed",
        message="이전이 완료됐습니다. 원본과 백업을 보관했습니다.",
    )
    atomic_json(job / "status.json", state)
    os.replace(str(directory / "active"), str(directory / "last"))
    sync_directory(directory)


def cutover(request, share, work):
    directory = migration_root(work)
    lock = lock_package(share)
    target_exposed = False
    mutating = False
    try:
        identifier = request.get("job_id")
        if not isinstance(identifier, str) or not JOB.fullmatch(identifier):
            raise MigrationError("작업 식별자를 확인하세요.")
        job, state = active_job(directory, identifier)
        if state.get("state") != "cutover-running":
            raise MigrationError("검증이 완료된 작업만 전환할 수 있습니다.")
        state["worker_pid"] = os.getpid()
        atomic_json(job / "status.json", state)
        secret = request.get("admin_password")
        if not isinstance(secret, str) or not secret or "\x00" in secret:
            raise MigrationError("PostgreSQL 관리자 비밀번호를 확인하세요.")
        old = state["source_version"]
        new = state["target_version"]
        source = data_path(work, old)
        published = data_path(work, new)
        saved = job / "source-data"
        target = job / "target-data"
        if state.get("phase") in ("target-starting", "completed"):
            finalize_cutover(work, job, directory, state, secret)
            return {"job": state}
        if state.get("phase") != "ready":
            raise MigrationError("검증이 완료된 작업만 전환할 수 있습니다.")
        if state.get("recovery_requested"):
            raise MigrationError("원본 복구를 요청한 작업은 전환할 수 없습니다.")
        reconcile_grants(work, job, state, target=False)
        if "backup_sha256" in state:
            pg_preflight.verify_backup(sys.modules[__name__], job, state)
        if (not source.is_dir() or not target.is_dir() or saved.exists()
                or published.exists()):
            raise MigrationError("전환 대상 데이터 경로를 확인할 수 없습니다.")
        if pg_status(old, source) and state.get("verification_socket"):
            # A killed preflight may leave its private server behind. Never
            # stop a server accepting client connections during a retry.
            pid = source / "postmaster.pid"
            if pid.is_symlink():
                raise MigrationError("전환 검증 서버를 확인하세요.")
            lines = pid.read_text().splitlines()
            if (len(lines) >= 6 and Path(lines[1]).resolve() == source.resolve()
                    and lines[4] == state["verification_socket"] and not lines[5]):
                stop(old, source)
        if pg_status(old, source) or pg_status(new, target):
            raise MigrationError("원본과 대상 인스턴스가 정지되어 있어야 합니다.")
        source_sock = Path(tempfile.mkdtemp(prefix="pgmig-", dir="/tmp"))
        os.chmod(str(source_sock), 0o700)
        state["verification_socket"] = str(source_sock)
        atomic_json(job / "status.json", state)
        try:
            start_server(
                old, source, job / "source.log", socket_options(source_sock, state["port"], source)
            )
            identity = query(
                new,
                source_sock,
                state["port"],
                secret,
                "SELECT json_build_object('data',current_setting('data_directory'));",
            )
            if os.path.realpath(identity["data"]) != os.path.realpath(str(source)):
                raise MigrationError("원본 인스턴스를 확인할 수 없습니다.")
            stop(old, source)
        finally:
            stop(old, source)
            with contextlib.suppress(OSError):
                source_sock.rmdir()
        state["phase"] = "cutover-source"
        atomic_json(job / "status.json", state)
        mutating = True
        published.parent.mkdir(mode=0o700, exist_ok=True)
        sync_directory(work)
        os.rename(str(source), str(saved))
        sync_directory(source.parent)
        sync_directory(job)
        state["phase"] = "cutover-target"
        atomic_json(job / "status.json", state)
        os.rename(str(target), str(published))
        sync_directory(published.parent)
        sync_directory(job)
        state["phase"] = "runtime-switch"
        atomic_json(job / "status.json", state)
        publish_runtime(work, new, state["target_policy"])
        if "issuance_sha256" in state:
            state["phase"] = "grant-switch"
            atomic_json(job / "status.json", state)
            reconcile_grants(work, job, state, target=True, write=True)
        if state.get("was_running"):
            state["phase"] = "target-starting"
            atomic_json(job / "status.json", state)
            target_exposed = True
            start_server(new, published, job / "target.log")
        state.update(
            state="completed",
            phase="completed",
            message="이전이 완료됐습니다. 원본 데이터와 논리 백업을 보관했습니다.",
        )
        atomic_json(job / "status.json", state)
        os.replace(str(directory / "active"), str(directory / "last"))
        sync_directory(directory)
        return {"job": state}
    except (OSError, ValueError, KeyError, MigrationError, subprocess.SubprocessError) as error:
        if "state" in locals() and mutating:
            state["state"] = "failed"
            if target_exposed:
                state["message"] = "대상 서버가 시작됐을 수 있어 자동 복원하지 않았습니다."
            else:
                state["message"] = "전환이 중단됐습니다. 원본 복원을 선택하세요."
            atomic_json(job / "status.json", state)
        if isinstance(error, MigrationError):
            raise
        raise MigrationError("전환이 중단됐습니다. 작업 상태를 확인하세요.") from error
    finally:
        os.close(lock)


def start(request, share, work):
    info, source = instance_info(request.get("instance"), work)
    target = request.get("target_version")
    runtime(source)
    runtime(target)
    if int(source.split(".")[0]) >= int(target.split(".")[0]):
        raise MigrationError("상위 메이저 버전만 선택할 수 있습니다.")
    port = request.get("port")
    if (
        isinstance(port, bool)
        or not isinstance(port, int)
        or not 1024 <= port <= 65535
        or port != info["port"]
    ):
        raise MigrationError("인스턴스 포트가 올바르지 않습니다.")
    secret = request.get("admin_password")
    if (
        not isinstance(secret, str)
        or not secret
        or "\n" in secret
        or "\r" in secret
        or "\x00" in secret
    ):
        raise MigrationError("PostgreSQL 관리자 비밀번호를 확인하세요.")
    method = request.get("method", "logical")
    if method not in ("logical", "copy"):
        raise MigrationError("이전 방식을 확인하세요.")
    policy = request.get("target_policy", "pin")
    if policy not in ("pin", "major"):
        raise MigrationError("대상 런타임 정책을 확인하세요.")
    if request.get("action") == "preflight":
        lock = os.open(str(share / ".postgresql-instances.lock"), os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            current, selected = instance_info(request.get("instance"), work)
            if selected != source or current != info:
                raise MigrationError("인스턴스 상태가 변경되어 다시 확인해야 합니다.")
            return pg_preflight.inspect(
                sys.modules[__name__], share, work, info, source, target, secret, method
            )
        except BlockingIOError as error:
            raise MigrationError("다른 인스턴스 작업이 진행 중입니다.") from error
        finally:
            os.close(lock)
    directory = migration_root(work, create=True)
    identifier = secrets.token_hex(12)
    job = directory / identifier
    job.mkdir(mode=0o700)
    active = directory / "active"
    runtime_file = work / ".runtime"
    if runtime_file.is_symlink():
        raise MigrationError("런타임 설정이 심볼릭 링크입니다.")
    original_runtime = runtime_file.read_text(encoding="ascii")
    state = {
        "id": identifier,
        "state": "running",
        "phase": "queued",
        "source_version": source,
        "target_version": target,
        "port": port,
        "method": method,
        "target_policy": policy,
        "started_at": int(time.time()),
        "original_runtime": original_runtime,
        "was_running": bool(info["running"]),
    }
    atomic_json(job / "status.json", state)
    claim = job / "claim"
    descriptor = os.open(str(claim), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as stream:
        stream.write(identifier + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.link(str(claim), str(active), follow_symlinks=False)
    except FileExistsError as error:
        claim.unlink()
        (job / "status.json").unlink()
        job.rmdir()
        raise MigrationError("처리 중이거나 복구가 필요한 이전 작업이 있습니다.") from error
    claim.unlink()
    sync_directory(directory)
    payload = dict(request)
    payload.update(share=str(share), work_dir=str(work), job_id=identifier)
    try:
        child = subprocess.Popen(
            [sys.executable, "-I", str(Path(__file__).resolve()), "worker", identifier],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        state["worker_pid"] = child.pid
        state["worker_boot"] = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        atomic_json(job / "status.json", state)
        child.stdin.write(json.dumps(payload).encode("utf-8"))
        child.stdin.close()
    except (OSError, BrokenPipeError) as error:
        state.update(state="failed", phase="launch", message="작업을 시작하지 못했습니다.")
        atomic_json(job / "status.json", state)
        os.replace(str(active), str(directory / "last"))
        sync_directory(directory)
        raise MigrationError("마이그레이션 작업을 시작하지 못했습니다.") from error
    return {"job_id": identifier}


def worker_alive(state):
    pid = state.get("worker_pid")
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        boot = state.get("worker_boot")
        if boot and boot != Path("/proc/sys/kernel/random/boot_id").read_text().strip():
            return False
        with open("/proc/" + str(pid) + "/cmdline", "rb") as stream:
            cmdline = stream.read(16384).split(b"\0")
        if boot and state["id"].encode("ascii") not in cmdline:
            return False
        return any(part.endswith(b"/pg_migration.py") for part in cmdline)
    except OSError:
        return False


def allowed_actions(state):
    if (state.get("state") in ("running", "cutover-running", "recover-running")
            and worker_alive(state)):
        return []
    phase = state.get("phase")
    if phase in ("target-starting", "completed"):
        return ["cutover"]
    if state.get("recovery_requested"):
        return ["recover"]
    if phase == "ready":
        return ["cutover", "recover"]
    return ["recover"]


def status_marker(directory):
    # Completion atomically renames active to last. Only a missing marker
    # permits fallback, never a malformed record, symlink or permission error.
    for name in ("active", "last"):
        try:
            fd = os.open(str(directory / name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            continue
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise MigrationError("작업 상태 파일이 올바르지 않습니다.")
            identifier = os.read(fd, 64).decode("ascii").strip()
            if not JOB.fullmatch(identifier) or os.read(fd, 1):
                raise MigrationError("작업 식별자가 올바르지 않습니다.")
            return identifier, name == "active"
        finally:
            os.close(fd)
    return None, False


def status(work):
    try:
        directory = migration_root(work)
    except (OSError, MigrationError):
        if not (work / "manager" / "migration").exists():
            return {"job": None, "active": False}
        raise
    for _ in range(3):
        identifier, is_active = status_marker(directory)
        if identifier is None:
            return {"job": None, "active": False}
        job = directory / identifier
        status_file = job / "status.json"
        if job.is_symlink() or status_file.is_symlink():
            raise MigrationError("작업 상태 경로가 올바르지 않습니다.")
        with status_file.open(encoding="utf-8") as stream:
            state = json.load(stream)
            if not isinstance(state, dict) or state.get("id") != identifier:
                raise MigrationError("작업 상태가 올바르지 않습니다.")
            if state.get("state") in ("running", "cutover-running", "recover-running"):
                state["worker_alive"] = worker_alive(state)
                if not state["worker_alive"]:
                    state["state"] = "interrupted"
                    state["message"] = "작업이 중단됐습니다. 상태를 확인하고 복구하세요."
            state["actions"] = (
                allowed_actions(state) if is_active and not state.get("worker_alive") else []
            )
            # A worker publishes a new JSON inode before retiring the marker.
            # Keep the original open so it cannot be recycled during the check.
            if not os.path.samestat(os.fstat(stream.fileno()), status_file.lstat()):
                continue
            if status_marker(directory) == (identifier, is_active):
                return {"job": state, "active": is_active}
    raise MigrationError("이관 작업이 변경됐습니다. 상태를 다시 조회하세요.")


def launch_operation(request, share, work):
    directory = migration_root(work)
    identifier = request.get("job_id")
    if not isinstance(identifier, str) or not JOB.fullmatch(identifier):
        raise MigrationError("작업 식별자를 확인하세요.")
    lock = lock_package(share)
    try:
        job, state = active_job(directory, identifier)
        action = request["action"]
        if action not in allowed_actions(state):
            raise MigrationError("현재 이관 상태에서는 요청한 작업을 실행할 수 없습니다.")
        mode = action + "-worker"
        payload = dict(request)
        payload["share"] = str(share)
        try:
            child = subprocess.Popen(
                [sys.executable, "-I", str(Path(__file__).resolve()), mode, identifier],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
            state["state"] = action + "-running"
            state["worker_boot"] = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            if action == "recover":
                state["recovery_requested"] = True
            state["worker_pid"] = child.pid
            atomic_json(job / "status.json", state)
            child.stdin.write(json.dumps(payload).encode("utf-8"))
            # The child reads until EOF before attempting this lock.
            os.close(lock)
            lock = None
            child.stdin.close()
        except (OSError, BrokenPipeError) as error:
            state["state"] = (
                "ready" if action == "cutover" and state.get("phase") == "ready" else "failed"
            )
            state["message"] = "작업을 시작하지 못했습니다."
            atomic_json(job / "status.json", state)
            raise MigrationError("작업을 시작하지 못했습니다.") from error
        return {"job_id": identifier}
    finally:
        if lock is not None:
            os.close(lock)


def main(request):
    if not isinstance(request, dict):
        raise MigrationError("요청 형식이 올바르지 않습니다.")
    share, work = resolve_work(request)
    action = request.get("action")
    if action in ("start", "preflight"):
        return start(request, share, work)
    if action == "status":
        return status(work)
    if action in ("cutover", "recover"):
        return launch_operation(request, share, work)
    raise MigrationError("지원하지 않는 마이그레이션 요청입니다.")


if __name__ == "__main__":
    try:
        if len(sys.argv) == 4 and sys.argv[1] == "record-start":
            record_start(Path(sys.argv[2]), sys.argv[3])
            raise SystemExit(0)
        if len(sys.argv) == 3 and sys.argv[1] == "package-stop":
            stop_migration(Path(sys.argv[2]))
            raise SystemExit(0)
        payload = json.load(sys.stdin)
        if len(sys.argv) == 3 and sys.argv[2] != payload.get("job_id"):
            raise MigrationError("작업 식별자가 일치하지 않습니다.")
        if len(sys.argv) == 3 and sys.argv[1] == "worker":
            share, work = resolve_work(payload)
            directory = migration_root(work)
            identifier = payload.get("job_id", "")
            if not JOB.fullmatch(identifier):
                raise MigrationError("작업 식별자가 올바르지 않습니다.")
            with (directory / identifier / "status.json").open(encoding="utf-8") as stream:
                state = json.load(stream)
            worker(payload, share, work, directory, state)
        elif len(sys.argv) == 3 and sys.argv[1] == "cutover-worker":
            share, work = resolve_work(payload)
            try:
                cutover(payload, share, work)
            except MigrationError as error:
                directory = migration_root(work)
                job, state = active_job(directory, payload.get("job_id"))
                state["state"] = "ready" if state.get("phase") == "ready" else "failed"
                state["message"] = str(error)
                atomic_json(job / "status.json", state)
        elif len(sys.argv) == 3 and sys.argv[1] == "recover-worker":
            share, work = resolve_work(payload)
            try:
                recover(share, work, payload.get("job_id"))
            except MigrationError as error:
                directory = migration_root(work)
                job, state = active_job(directory, payload.get("job_id"))
                state["state"] = "failed"
                state["message"] = str(error)
                atomic_json(job / "status.json", state)
        else:
            result = main(payload)
            print(json.dumps({"ok": True, "result": result}, ensure_ascii=False))
    except (OSError, ValueError, TypeError, KeyError, MigrationError) as error:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": str(error)
                    if isinstance(error, MigrationError)
                    else "마이그레이션 요청을 처리하지 못했습니다.",
                },
                ensure_ascii=False,
            )
        )
        raise SystemExit(1) from error
