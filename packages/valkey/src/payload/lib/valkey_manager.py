"""Package-private Valkey instance control and authenticated DSM management."""

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import pwd
import re
import secrets
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PACKAGE = "@PKG_ID@"
ROOT = Path("/var/packages") / PACKAGE
TARGET = ROOT / "target"
SERVER = TARGET / "usr/bin/valkey-server"
LIBRARIES = TARGET / "usr/lib/@MULTIARCH@"
LOADER = LIBRARIES / (
    "ld-linux-x86-64.so.2" if "@MULTIARCH@" == "x86_64-linux-gnu" else "ld-linux-aarch64.so.1"
)
VAR = ROOT / "var"
ISSUER = "\0scripton-valkey.issuer.v1"
CONSUMERS = {"scripton-forgejo-lts": "lts", "scripton-forgejo-stable": "stable"}
FORGEJO_USER = "forgejo"
SECRET = re.compile(r"[0-9a-f]{64}")
POLICIES = {
    "noeviction",
    "allkeys-lru",
    "allkeys-lfu",
    "allkeys-random",
    "volatile-lru",
    "volatile-lfu",
    "volatile-ttl",
    "volatile-random",
}
MODES = {"rdb", "aof", "both"}
ID = re.compile(r"[0-9a-f]{32}")
NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
INSTANCE = re.compile(r"(?=.{1,40}\Z)[a-z0-9]+(?:-[a-z0-9]+)*")
STATE_FIELDS = {
    "name",
    "port",
    "username",
    "maxmemory_mb",
    "policy",
    "persistence",
    "revision",
    "generation",
    "identity",
    "manager_secret",
    "password_hash",
    "enabled",
}


class Error(Exception):
    """Messages suitable for a DSM administrator, with no raw command output."""


INSTANCE_ERRORS = (
    Error,
    OSError,
    ValueError,
    KeyError,
    TypeError,
    IndexError,
    subprocess.SubprocessError,
)


def sync(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def directory(path, create=False):
    if create:
        path.mkdir(mode=0o700)
        fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            if os.fstat(fd).st_uid != os.geteuid():
                raise Error("새 인스턴스 폴더의 소유자를 확인하세요.")
            os.fchmod(fd, 0o700)
            if os.fstat(fd).st_mode & 0o077:
                # DSM may inherit a Windows ACL on newly created directories.
                acl = "/usr/syno/bin/synoacltool"
                if os.path.isfile(acl):
                    subprocess.run(
                        [acl, "-del", f"/proc/self/fd/{fd}/."],
                        pass_fds=(fd,),
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=True,
                    )
                    os.fchmod(fd, 0o700)
        finally:
            os.close(fd)
    entry = path.lstat()
    if not stat.S_ISDIR(entry.st_mode) or entry.st_uid != os.geteuid() or entry.st_mode & 0o077:
        raise Error("인스턴스 폴더의 소유자와 접근 권한을 확인하세요.")
    return path


def private_file(path):
    entry = path.lstat()
    if (
        not stat.S_ISREG(entry.st_mode)
        or entry.st_uid != os.geteuid()
        or entry.st_nlink != 1
        or entry.st_mode & 0o077
    ):
        raise Error("관리 파일의 소유자와 접근 권한을 확인하세요.")
    return path


def read_json(path):
    with private_file(path).open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise Error("관리 파일이 너무 큽니다.")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise Error("관리 파일 형식을 확인하세요.")
    return result


def publish(path, value):
    fd, temp = tempfile.mkstemp(prefix=".state-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True, ensure_ascii=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        sync(path.parent)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp)


def number(value, minimum, maximum):
    if not re.fullmatch(r"[0-9]{1,5}", str(value)) or not minimum <= int(value) <= maximum:
        raise Error("포트와 메모리 설정 범위를 확인하세요.")
    return int(value)


def settings(request):
    policy, mode = request["policy"], request["persistence"]
    if policy not in POLICIES or mode not in MODES:
        raise Error("메모리 정책과 영속성 방식을 확인하세요.")
    return dict(
        policy=policy, persistence=mode, maxmemory_mb=number(request["maxmemory_mb"], 16, 65536)
    )


def credentials(request):
    user, password = request["username"], request["password"]
    if not NAME.fullmatch(user) or user in ("default", "manager"):
        raise Error("앱 계정 이름을 확인하세요.")
    if not re.fullmatch(r"[ -~]{12,128}", password):
        raise Error("비밀번호는 12~128자의 출력 가능한 ASCII 문자로 입력하세요.")
    return dict(username=user, password_hash=hashlib.sha256(password.encode()).hexdigest())


def forgejo_name(owner):
    if (
        not isinstance(owner, dict)
        or set(owner) not in ({"channel", "instance"}, {"channel", "instance", "installation"})
        or owner["channel"] not in CONSUMERS.values()
        or not isinstance(owner["instance"], str)
        or not INSTANCE.fullmatch(owner["instance"])
    ):
        raise Error("Forgejo 인스턴스 정보를 확인하세요.")
    key = owner["channel"] + "/" + owner["instance"]
    if "installation" in owner:
        if not isinstance(owner["installation"], str) or not ID.fullmatch(owner["installation"]):
            raise Error("Forgejo 설치 식별자를 확인하세요.")
        key += "/" + owner["installation"]
    return "forgejo-" + hashlib.sha256(key.encode()).hexdigest()[:32]


def validate(state, name):
    managed = "forgejo" in state
    fields = STATE_FIELDS | ({"forgejo"} if managed else set())
    if managed and isinstance(state["forgejo"], dict) and "installation" in state["forgejo"]:
        fields.add("proof_hash")
        if not SECRET.fullmatch(state.get("proof_hash", "")):
            raise Error("Forgejo 발급 인증 정보를 확인하세요.")
    if set(state) != fields or state["name"] != name or not INSTANCE.fullmatch(name):
        raise Error("인스턴스 등록 정보를 확인하세요.")
    if managed and (name != forgejo_name(state["forgejo"]) or state["username"] != FORGEJO_USER):
        raise Error("Forgejo 전용 인스턴스의 등록 정보를 확인하세요.")
    if (
        not isinstance(state["enabled"], bool)
        or number(state["port"], 1024, 65535) != state["port"]
    ):
        raise Error("인스턴스 실행 설정을 확인하세요.")
    if not managed and (
        not NAME.fullmatch(state["username"]) or state["username"] in ("default", "manager")
    ):
        raise Error("앱 계정 이름을 확인하세요.")
    for key in ("identity", "generation", "revision"):
        if not ID.fullmatch(state[key]):
            raise Error("인스턴스 식별자를 확인하세요.")
    for key in ("password_hash", "manager_secret"):
        if not re.fullmatch(r"[0-9a-f]{64}", state[key]):
            raise Error("인스턴스 인증 정보를 확인하세요.")
    if any(state[key] != value for key, value in settings(state).items()):
        raise Error("저장된 메모리 설정을 확인하세요.")
    return state


def copy_snapshot(source, target):
    digest = hashlib.sha256()
    with private_file(source).open("rb") as reader, target.open("xb") as writer:
        while True:
            block = reader.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
            writer.write(block)
        writer.flush()
        os.fsync(writer.fileno())
    sync(target.parent)
    return digest.hexdigest()


def reply(stream):
    header = stream.readline(1024)
    if not header.endswith(b"\r\n"):
        raise Error("Valkey 응답이 중단되었습니다.")
    kind, value = header[:1], header[1:-2]
    if kind == b"+":
        return value
    if kind == b":":
        return int(value)
    if kind == b"$":
        length = int(value)
        if 0 <= length <= 1048576:
            content = stream.read(length + 2)
            if len(content) == length + 2 and content.endswith(b"\r\n"):
                return content[:-2]
    raise Error("Valkey 명령을 처리할 수 없습니다. 인스턴스 로그를 확인하세요.")


def command(connection, *words):
    data = [word.encode("ascii") for word in words]
    packet = b"*%d\r\n" % len(data)
    for word in data:
        packet += b"$%d\r\n" % len(word) + word + b"\r\n"
    connection.sendall(packet)


def info_fields(raw):
    result = {}
    for line in raw.decode("utf-8").splitlines():
        if line and not line.startswith("#") and ":" in line:
            key, value = line.split(":", 1)
            result[key] = value
    return result


def quote(path):
    return json.dumps(str(path), ensure_ascii=False)


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def process(pid):
    path = Path("/proc") / str(pid)
    try:
        if path.stat().st_uid != os.geteuid() or not (path / "exe").samefile(LOADER):
            return None
        # Linux stat field 22 is the process start time. The name can contain spaces.
        started = (path / "stat").read_text().rsplit(")", 1)[1].split()[19]
        return boot_id() + ":" + started
    except FileNotFoundError:
        return None


class Instance:
    def __init__(self, share, name):
        self.name = name
        self.work = directory(share / "instances" / name)
        self.path = self.work / "instance.json"
        self.state = validate(read_json(self.path), name)
        self.data = directory(directory(self.work / "data") / self.state["generation"])
        self.socket = self.work / "manager.sock"
        self.pid = VAR / (name + ".pid")
        self.log = VAR / (name + ".log")
        self.backups = share / "backups" / name

    def status(self):
        if not os.path.lexists(self.pid):
            if os.path.lexists(self.socket):
                raise Error("기존 관리 소켓의 실행 상태를 확인하세요.")
            return False
        record = read_json(self.pid)
        pid = record["pid"]
        if not isinstance(pid, int) or pid < 2 or record["identity"] != self.state["identity"]:
            raise Error("인스턴스 프로세스 정보를 확인하세요.")
        if not isinstance(record["started"], str) or not record["started"]:
            raise Error("프로세스 시작 시각을 확인하세요.")
        if process(pid) != record["started"]:
            if os.path.lexists(self.socket):
                entry = self.socket.lstat()
                if not stat.S_ISSOCK(entry.st_mode) or entry.st_uid != os.geteuid():
                    raise Error("관리 소켓의 소유자와 유형을 확인하세요.")
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                    conn.settimeout(1)
                    try:
                        conn.connect(str(self.socket))
                    except ConnectionRefusedError:
                        return False
                raise Error("프로세스 정보와 관리 소켓이 일치하지 않습니다.")
            return False
        return True

    @contextlib.contextmanager
    def connection(self, timeout=8):
        if not self.status():
            raise Error("인스턴스가 중지되어 있습니다.")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(timeout)
            conn.connect(str(self.socket))
            with conn.makefile("rb") as stream:
                command(conn, "AUTH", "manager", self.state["manager_secret"])
                if reply(stream) != b"OK":
                    raise Error("인스턴스 관리 인증에 실패했습니다.")
                command(conn, "INFO", "server")
                fields = info_fields(reply(stream))
                if int(fields["process_id"]) != read_json(self.pid)["pid"]:
                    raise Error("관리 소켓의 프로세스가 일치하지 않습니다.")
                yield conn, stream

    def query(self, *words, timeout=8):
        with self.connection(timeout) as (conn, stream):
            command(conn, *words)
            return reply(stream)

    def config(self, data, bootstrap):
        state = self.state
        mode = "rdb" if bootstrap else state["persistence"]
        manager_hash = hashlib.sha256(state["manager_secret"].encode()).hexdigest()
        lines = [
            "bind 127.0.0.1",
            "protected-mode yes",
            "daemonize no",
            "port " + str(0 if bootstrap else state["port"]),
            "unixsocket " + quote(self.socket),
            "unixsocketperm 700",
            "dir " + quote(data),
            "dbfilename dump.rdb",
            "appenddirname appendonlydir",
            "appendonly " + ("no" if mode == "rdb" else "yes"),
            "appendfsync everysec",
            "aof-load-truncated no",
            "save " + ('""' if mode == "aof" else "900 1 300 10 60 10000"),
            "maxmemory " + str(state["maxmemory_mb"]) + "mb",
            "maxmemory-policy " + state["policy"],
            "user default off resetpass",
            "user manager on #"
            + manager_hash
            + " -@all +ping +info +save +shutdown +config|set"
            + " +client|pause +client|unpause",
        ]
        if not bootstrap and "forgejo" in state:
            lines.append(
                "user "
                + state["username"]
                + " reset on #"
                + state["password_hash"]
                + " ~* -@all +ping +hello +auth +select +quit +client|setinfo +client|setname"
                + " +get +set +del +exists +incr +decr +hset +hdel +hkeys +dbsize +multi +discard"
            )
        elif not bootstrap:
            lines.append(
                "user "
                + state["username"]
                + " on #"
                + state["password_hash"]
                + " ~* &* -@all +@read +@write +@connection +@transaction +@pubsub"
                + " -@scripting -@admin -@dangerous"
            )
        return ("\n".join(lines) + "\n").encode()

    def start(self, data=None):
        if self.status():
            if read_json(self.pid).get("bootstrap"):
                raise Error(
                    "복원용 임시 서버가 남아 있습니다. 인스턴스를 중지한 뒤 다시 시작하세요."
                )
            self.query("PING")
            return
        if len(os.fsencode(self.socket)) >= 108:
            raise Error("공유 폴더와 인스턴스 이름이 관리 소켓 경로 한도를 초과합니다.")
        if os.path.lexists(self.log):
            private_file(self.log)
        if os.path.lexists(self.socket):
            # status() accepted only a stale, package-owned socket with no listener.
            self.socket.unlink()
        if data is None:
            publish(self.data / ".active", {"identity": self.state["identity"]})
        config = self.config(data or self.data, data is not None)
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.work)}
        with self.log.open("ab") as log:
            child = subprocess.Popen(
                [
                    str(LOADER),
                    "--inhibit-cache",
                    "--library-path",
                    str(LIBRARIES),
                    str(SERVER),
                    "-",
                ],
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=env,
                cwd=self.work,
                start_new_session=True,
            )
        try:
            child.stdin.write(config)
            child.stdin.close()
            started = process(child.pid)
            if not started:
                raise Error("Valkey 실행 파일과 프로세스를 확인하세요.")
            publish(
                self.pid,
                dict(
                    pid=child.pid,
                    started=started,
                    identity=self.state["identity"],
                    bootstrap=data is not None,
                ),
            )
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    raise Error("Valkey 시작에 실패했습니다. 포트와 인스턴스 로그를 확인하세요.")
                try:
                    if self.query("PING", timeout=1) == b"PONG":
                        return
                except (OSError, Error):
                    time.sleep(0.2)
            raise Error("Valkey 시작을 확인하지 못했습니다.")
        except Exception:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=30)
            raise

    def stop(self):
        if not self.status():
            return
        if read_json(self.pid).get("bootstrap"):
            self.shutdown()
            return
        # A background save can replace dump.rdb even if SHUTDOWN crashes. Require
        # an acknowledged foreground snapshot with writes fenced through exit.
        deadline = time.monotonic() + 150
        try:
            if self.query("CLIENT", "PAUSE", "180000", "WRITE") != b"OK":
                raise Error("종료 전 쓰기를 일시 중지하지 못했습니다.")
            if self.query("SAVE", timeout=90) != b"OK":
                raise Error("종료 전 RDB 저장을 확인하지 못했습니다.")
            self.shutdown()
        except Exception:
            with contextlib.suppress(Error, OSError):
                self.query("CLIENT", "UNPAUSE")
            raise
        if time.monotonic() >= deadline:
            raise Error("저장 확인 시간이 초과되었습니다. 다시 시작해 백업하세요.")
        if not private_file(self.data / "dump.rdb").stat().st_size:
            raise Error("종료 시 저장한 RDB가 비어 있습니다.")
        sync(self.data)
        (self.data / ".active").unlink()
        sync(self.data)

    def shutdown(self):
        with self.connection(90) as (conn, stream):
            command(conn, "SHUTDOWN", "SAVE")
            if stream.readline(1024):
                raise Error("Valkey가 저장 후 종료 요청을 거부했습니다.")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if not self.status():
                return
            time.sleep(0.1)
        raise Error("Valkey 종료를 확인하지 못했습니다.")

    def update(self, fields):
        proposed = dict(self.state, **fields, revision=secrets.token_hex(16))
        if read_json(self.path) != self.state:
            raise Error("설정이 변경되었습니다. 다시 읽으세요.")
        publish(self.path, validate(proposed, self.name))
        self.state = proposed

    def stats(self):
        info = info_fields(self.query("INFO", "all"))
        result = {
            key: int(info[key])
            for key in (
                "used_memory",
                "used_memory_peak",
                "connected_clients",
                "uptime_in_seconds",
                "evicted_keys",
                "keyspace_hits",
                "keyspace_misses",
            )
        }
        total = result["keyspace_hits"] + result["keyspace_misses"]
        result["hit_rate"] = round(100 * result["keyspace_hits"] / total, 1) if total else None
        result["keys"] = sum(
            int(value.split(",", 1)[0].split("=", 1)[1])
            for key, value in info.items()
            if re.fullmatch(r"db[0-9]+", key)
        )
        return result

    def backup_info(self, identifier):
        if not ID.fullmatch(identifier):
            raise Error("백업 식별자를 확인하세요.")
        folder = directory(directory(self.backups) / identifier)
        meta = read_json(folder / "backup.json")
        if (
            meta["identity"] != self.state["identity"]
            or meta["id"] != identifier
            or not re.fullmatch(r"[0-9a-f]{64}", meta["sha256"])
            or not re.fullmatch(r"[0-9-]{10} [0-9:]{8}", meta["date"])
        ):
            raise Error("백업의 소유 인스턴스와 무결성 정보를 확인하세요.")
        return meta

    def view(self):
        result = {
            key: self.state[key]
            for key in (
                "name",
                "port",
                "enabled",
                "maxmemory_mb",
                "policy",
                "persistence",
                "username",
                "revision",
            )
        }
        result["status_unknown"] = False
        try:
            result["running"] = self.status()
            result["failed"] = self.state["enabled"] and not result["running"]
            if result["running"] and read_json(self.pid).get("bootstrap"):
                result["failed"] = True
        except INSTANCE_ERRORS:
            result["status_unknown"] = True
            result["running"] = False
            result["failed"] = True
        if "forgejo" in self.state:
            result["forgejo"] = {
                key: self.state["forgejo"][key]
                for key in ("channel", "instance", "installation")
                if key in self.state["forgejo"]
            }
        result["backups"] = []
        try:
            if self.backups.exists():
                for entry in directory(self.backups).iterdir():
                    if ID.fullmatch(entry.name):
                        meta = self.backup_info(entry.name)
                        result["backups"].append(dict(id=entry.name, date=meta["date"], sha256=meta["sha256"]))
            result["backups"].sort(key=lambda item: item["date"], reverse=True)
        except INSTANCE_ERRORS:
            result["backups"] = []
            result["backup_error"] = True
        return result

    def backup(self):
        if self.status():
            if read_json(self.pid).get("bootstrap"):
                raise Error("복원용 임시 서버를 중지한 뒤 다시 시작하고 백업하세요.")
            if self.query("SAVE", timeout=90) != b"OK":
                raise Error("RDB 스냅샷을 저장할 수 없습니다.")
        elif os.path.lexists(self.data / ".active"):
            raise Error("정상 종료가 확인되지 않았습니다. 서버를 시작해 새 백업을 만드세요.")
        source = self.data / "dump.rdb"
        if not source.is_file():
            raise Error("저장된 스냅샷이 없습니다. 인스턴스를 시작한 후 백업하세요.")
        root = self.backups.parent
        for path in (root, self.backups):
            directory(path, create=not path.exists())
        identifier = secrets.token_hex(16)
        staging = directory(self.backups / (".new-" + identifier), create=True)
        digest = copy_snapshot(source, staging / "dump.rdb")
        publish(
            staging / "backup.json",
            dict(
                id=identifier,
                identity=self.state["identity"],
                sha256=digest,
                date=time.strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        staging.rename(self.backups / identifier)
        sync(self.backups)
        self.update({})

    def prepare_data(self, source, mode, checksum=None):
        # Never switch persistence in place. Retain the old generation for recovery.
        generation = secrets.token_hex(16)
        data = directory(self.work / "data" / generation, create=True)
        if source is not None:
            digest = copy_snapshot(source, data / "dump.rdb")
            if checksum and digest != checksum:
                raise Error("백업 체크섬이 일치하지 않습니다.")
            # AOF must be initialized from an already loaded RDB. Isolate the bootstrap
            # server from TCP clients and let Valkey produce the full AOF itself.
            self.start(data)
            try:
                if mode != "rdb":
                    self.query("CONFIG", "SET", "appendonly", "yes")
                    deadline = time.monotonic() + 90
                    while time.monotonic() < deadline:
                        info = info_fields(self.query("INFO", "persistence"))
                        if (
                            info["aof_enabled"] == "1"
                            and info["aof_rewrite_in_progress"] == "0"
                            and info["aof_rewrite_scheduled"] == "0"
                            and info["aof_last_bgrewrite_status"] == "ok"
                            and info["aof_last_write_status"] == "ok"
                        ):
                            break
                        time.sleep(0.2)
                    else:
                        raise Error("AOF 변환이 완료되지 않았습니다.")
            finally:
                self.stop()
            if mode != "rdb" and not (data / "appendonlydir" / "appendonly.aof.manifest").is_file():
                raise Error("AOF 파일 목록을 확인할 수 없습니다.")
        sync(data.parent)
        return generation

    def modify(self, request):
        action = request["action"]
        if request.get("expected") != self.state["revision"]:
            raise Error("인스턴스가 변경되었습니다. 다시 읽으세요.")
        if self.status():
            raise Error("설정 또는 복원 작업 전에 인스턴스를 중지하세요.")
        if action == "acl":
            self.update(credentials(request))
        elif action == "settings":
            changes = settings(request)
            if changes["persistence"] != self.state["persistence"]:
                if os.path.lexists(self.data / ".active"):
                    raise Error("영속성 변경 전에 인스턴스를 정상 종료하세요.")
                source = self.data / "dump.rdb"
                if not source.exists():
                    if any(self.data.iterdir()):
                        raise Error("영속성 전환에 필요한 RDB 스냅샷을 확인하세요.")
                    source = None
                changes["generation"] = self.prepare_data(source, changes["persistence"])
            self.update(changes)
        elif action == "restore":
            meta = self.backup_info(request["backup_id"])
            source = self.backups / meta["id"] / "dump.rdb"
            generation = self.prepare_data(source, self.state["persistence"], meta["sha256"])
            self.update({"generation": generation})
        else:
            raise Error("지원하지 않는 관리 요청입니다.")


def instances(share, failures=None):
    root = directory(share / "instances")
    result = {}
    for path in sorted(root.iterdir()):
        if path.name == "@eaDir" or path.name.startswith(".new-"):
            continue
        if not INSTANCE.fullmatch(path.name):
            raise Error("인스턴스 폴더의 이름을 확인하세요.")
        try:
            result[path.name] = Instance(share, path.name)
        except INSTANCE_ERRORS:
            if failures is None or path.name == "primary":
                raise
            failures.append(path.name)
    if "primary" not in result:
        raise Error("기본 인스턴스가 없습니다.")
    return result


def reserved_ports(items, exclude=None):
    return {
        item.state["port"]
        for item in items.values()
        if item is not exclude
        and ("forgejo" not in item.state or item.state["enabled"] or item.status())
    }


def forgejo_password(secret, name):
    return hmac.digest(
        bytes.fromhex(secret), ("forgejo/valkey/v2/" + name).encode(), "sha256"
    ).hex()


def create(share, request, existing, primary=False, forgejo=None, proof_hash=None):
    name = request["instance"]
    if not INSTANCE.fullmatch(name) or name in existing or (name == "primary") != primary:
        raise Error("사용할 수 있는 인스턴스 이름을 입력하세요.")
    port = number(request["port"], 1024, 65535)
    if port in reserved_ports(existing):
        raise Error("다른 인스턴스에 예약된 포트입니다.")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", port))
    manager_secret = secrets.token_hex(32)
    if forgejo is not None:
        request = dict(
            request, username=FORGEJO_USER, password=forgejo_password(manager_secret, name)
        )
    state = dict(
        name=name,
        port=port,
        enabled=primary,
        identity=secrets.token_hex(16),
        revision=secrets.token_hex(16),
        generation=secrets.token_hex(16),
        manager_secret=manager_secret,
        **credentials(request),
        **settings(request),
    )
    if forgejo is not None:
        state["forgejo"] = forgejo
        state["proof_hash"] = proof_hash
    root = directory(share / "instances", create=primary)
    stage = directory(root / (".new-" + state["identity"]), create=True)
    directory(stage / "data", create=True)
    directory(stage / "data" / state["generation"], create=True)
    sync(stage / "data")
    publish(stage / "instance.json", state)
    if os.path.lexists(root / name):
        raise Error("같은 이름의 인스턴스 폴더가 있습니다.")
    stage.rename(root / name)
    sync(root)
    return Instance(share, name)


def install(share):
    env = os.environ
    mode = env.get("wizard_install_mode", "auto")
    if env.get("SYNOPKG_PKG_STATUS") == "UPGRADE":
        mode = "reuse"
    if mode not in ("auto", "fresh", "reuse"):
        raise Error("설치 방식을 확인하세요.")
    if os.path.lexists(share / "instances"):
        if mode == "fresh":
            raise Error("기존 인스턴스가 있는 공유 폴더입니다.")
        instances(share)
        return
    if mode == "reuse" or env.get("SYNOPKG_PKG_STATUS") != "INSTALL":
        raise Error("재사용할 기본 인스턴스가 없습니다.")
    if any(entry.name not in ("@eaDir", "#recycle", ".valkey.lock") for entry in share.iterdir()):
        raise Error("다른 데이터가 있는 공유 폴더입니다.")
    password = env.get("wizard_valkey_password", "")
    if password != env.get("wizard_valkey_password_confirm"):
        raise Error("비밀번호 확인 값이 일치하지 않습니다.")
    request = dict(
        instance="primary",
        username=env.get("wizard_valkey_username", "app"),
        password=password,
        port=env.get("wizard_valkey_port", "@PORT_VALKEY@"),
        maxmemory_mb=env.get("wizard_valkey_maxmemory_mb", "128"),
        policy=env.get("wizard_valkey_policy", "noeviction"),
        persistence=env.get("wizard_valkey_persistence", "rdb"),
    )
    credentials(request)
    settings(request)
    number(request["port"], 1024, 65535)
    create(share, request, {}, primary=True)


def manage(share, request):
    action = request["action"]
    failures = []
    items = instances(share, failures)
    if action == "list":
        return {"instances": [item.view() for item in items.values()], "failures": failures}
    if failures and action == "create":
        raise Error("기존 인스턴스의 설정을 먼저 확인하세요.")
    if action == "create":
        return create(share, request, items).view()
    item = items.get(request["instance"])
    if item is None:
        raise Error("등록된 인스턴스를 선택하세요.")
    if action == "stats":
        return item.stats()
    if "forgejo" in item.state:
        if action == "backup":
            item.backup()
        elif action == "start" and item.state["enabled"]:
            item.start()
        elif action == "stop":
            if request.get("expected") != item.state["revision"]:
                raise Error("인스턴스가 변경되었습니다. 다시 읽으세요.")
            disable(item)
        else:
            raise Error("Forgejo에서 자동 연결을 선택해 전용 인스턴스를 시작하세요.")
        return item.view()
    if action == "start":
        item.start()
        item.update({"enabled": True})
    elif action == "stop":
        item.stop()
        item.update({"enabled": False})
    elif action == "backup":
        item.backup()
    else:
        item.modify(request)
    return item.view()


def disable(item):
    item.stop()
    if item.state["enabled"]:
        item.update({"enabled": False})


def issuer_request(channel, request):
    flags = set(request) & {"verify", "release"}
    legacy = "legacy_password" in request
    required = {"instance", "legacy_password"} if legacy else {"instance", "installation", "proof"}
    if (
        set(request) != required | flags
        or len(flags) > 1
        or any(request[key] is not True for key in flags)
    ):
        raise Error("Forgejo 발급 요청을 확인하세요.")
    owner = {"channel": channel, "instance": request["instance"]}
    if not legacy:
        owner["installation"] = request["installation"]
    secret = request["legacy_password" if legacy else "proof"]
    if not isinstance(secret, str) or not SECRET.fullmatch(secret):
        raise Error("Forgejo 발급 인증 정보를 확인하세요.")
    return owner, secret, legacy


def available_port(items, item):
    used = reserved_ports(items, exclude=item)
    candidates = list(range(16379, 16479))
    if item is not None and item.state["port"] in candidates:
        candidates.remove(item.state["port"])
        candidates.insert(0, item.state["port"])
    for port in candidates:
        if port in used:
            continue
        with socket.socket(socket.AF_INET) as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise Error("Forgejo 전용 Valkey 포트를 할당할 수 없습니다.")


def provision(share, channel, request):
    owner, secret, legacy = issuer_request(channel, request)
    name = forgejo_name(owner)
    if read_json(share / ".valkey-package-state") != {"boot": boot_id()}:
        raise Error("패키지 센터에서 Valkey를 먼저 시작하세요.")
    failures = []
    items = instances(share, failures)
    if name in failures:
        raise Error("Forgejo 전용 인스턴스의 등록 정보를 확인하세요.")
    item = items.get(name)
    digest = hashlib.sha256(secret.encode()).hexdigest()
    if item is not None:
        key = "password_hash" if legacy else "proof_hash"
        if item.state.get("forgejo") != owner or not hmac.compare_digest(item.state[key], digest):
            raise Error("Forgejo 전용 인스턴스의 소유자 또는 인증 정보가 일치하지 않습니다.")
    if request.get("release"):
        if item is not None:
            disable(item)
        return {"ok": True}
    if item is None and legacy:
        raise Error("기존 Forgejo 전용 인스턴스를 찾을 수 없습니다.")
    if request.get("verify") and (item is None or not item.state["enabled"] or not item.status()):
        raise Error("Forgejo 전용 Valkey 인스턴스가 실행되지 않았습니다.")
    pending = item is None or not item.state["enabled"]
    if pending:
        if failures:
            raise Error("기존 인스턴스 설정을 확인한 후 자동 연결을 다시 시도하세요.")
        for other in items.values():
            binding = other.state.get("forgejo")
            if (
                other is not item
                and binding
                and binding["channel"] == channel
                and binding["instance"] == owner["instance"]
                and (other.state["enabled"] or other.status())
            ):
                raise Error("같은 이름의 이전 설치가 사용 중입니다. Valkey Manager에서 중지하세요.")
        if item is None or not item.status():
            if len(os.fsencode(share / "instances" / name / "manager.sock")) >= 108:
                raise Error("Forgejo 전용 관리 소켓 경로가 너무 깁니다.")
            port = available_port(items, item)
            if item is None:
                item = create(
                    share,
                    dict(
                        instance=name,
                        port=port,
                        policy="noeviction",
                        persistence="rdb",
                        maxmemory_mb=128,
                    ),
                    items,
                    forgejo=owner,
                    proof_hash=digest,
                )
            elif item.state["port"] != port:
                item.update({"port": port})
    password = secret if legacy else forgejo_password(item.state["manager_secret"], name)
    if not hmac.compare_digest(
        item.state["password_hash"], hashlib.sha256(password.encode()).hexdigest()
    ):
        raise Error("Forgejo 전용 계정의 인증 정보가 일치하지 않습니다.")
    port = item.state["port"]
    try:
        if not request.get("verify"):
            item.start()
        client = socket.create_connection(("127.0.0.1", port), timeout=5)
        with client as conn, conn.makefile("rb") as stream:
            command(conn, "AUTH", FORGEJO_USER, password)
            if reply(stream) != b"OK":
                raise Error("Forgejo 전용 계정 인증에 실패했습니다.")
            command(conn, "PING")
            if reply(stream) != b"PONG":
                raise Error("Forgejo 전용 Valkey 연결을 확인하세요.")
        if pending:
            item.update({"enabled": True})
    except Exception:
        if pending:
            item.stop()
        raise
    return {"port": port, "username": FORGEJO_USER, "password": password}


def peer(conn):
    return struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]


def receive(conn):
    with conn.makefile("rb") as stream:
        line = stream.readline(1025)
    if len(line) > 1024 or not line.endswith(b"\n"):
        raise Error("Valkey 발급 요청 형식을 확인하세요.")
    request = json.loads(line)
    if not isinstance(request, dict):
        raise Error("Valkey 발급 요청 형식을 확인하세요.")
    return request


def send(conn, response):
    conn.sendall(json.dumps(response).encode() + b"\n")


def serve(share, listener):
    while True:
        conn, _ = listener.accept()
        with conn:
            conn.settimeout(4)
            try:
                uid = peer(conn)
                if uid == os.geteuid():
                    action = receive(conn)
                    if action == {"action": "stop"}:
                        listener.close()
                        send(conn, {"ok": True})
                        return
                    send(conn, {"ok": action == {"action": "ping"}})
                    continue
                account = pwd.getpwuid(uid).pw_name
                if account not in CONSUMERS or pwd.getpwnam(account).pw_uid != uid:
                    continue
                request = receive(conn)
                with locked(share):
                    response = provision(share, CONSUMERS[account], request)
                send(conn, response)
            except (
                Error,
                OSError,
                ValueError,
                KeyError,
                TypeError,
                IndexError,
                subprocess.SubprocessError,
            ) as error:
                with contextlib.suppress(OSError):
                    send(
                        conn,
                        {
                            "error": str(error)
                            if isinstance(error, Error)
                            else "Valkey 발급에 실패했습니다. 패키지와 인스턴스 상태를 확인하세요."
                        },
                    )


def control(action):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(10)
        try:
            conn.connect(ISSUER)
        except ConnectionRefusedError:
            return False
        if peer(conn) != os.geteuid():
            raise Error("Valkey 발급 서비스의 실행 계정을 확인하세요.")
        send(conn, {"action": action})
        if receive(conn) != {"ok": True}:
            raise Error("Valkey 발급 서비스가 응답하지 않습니다.")
        return True


def start_issuer():
    if control("ping"):
        return
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(ISSUER)
        listener.listen(8)
        fd = listener.fileno()
        child = subprocess.Popen(
            [sys.executable, "-I", __file__, "serve", str(fd)],
            cwd="/",
            pass_fds=(fd,),
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "HOME": "/"},
        )
    if child.poll() is not None or not control("ping"):
        raise Error("Valkey 발급 서비스를 시작할 수 없습니다.")


def lifecycle(share, action):
    if action == "install":
        install(share)
        return 0
    if action == "check-stopped" and not os.path.lexists(share / "instances"):
        return 0
    failures = []
    items = list(instances(share, failures).values())
    marker = share / ".valkey-package-state"
    if action == "check-stopped":
        if failures or control("ping") or any(item.status() for item in items):
            raise Error("실행 중인 인스턴스가 있습니다. 패키지를 먼저 중지하세요.")
    elif action == "package-status":
        if (
            not os.path.lexists(marker)
            or read_json(marker) != {"boot": boot_id()}
            or not control("ping")
        ):
            return 3
        # Package readiness tracks the issuer. The manager reports each server separately.
    elif action == "package-start":
        started = []
        try:
            for item in items:
                if not item.state["enabled"]:
                    continue
                try:
                    was_running = item.status()
                    item.start()
                    if not was_running:
                        started.append(item)
                except INSTANCE_ERRORS:
                    failures.append(item.name)
            if failures:
                print("인스턴스 시작 실패 · " + ", ".join(failures), file=sys.stderr)
            start_issuer()
            publish(marker, {"boot": boot_id()})
        except Exception:
            with contextlib.suppress(Error, OSError):
                control("stop")
            for item in reversed(started):
                try:
                    item.stop()
                except INSTANCE_ERRORS:
                    print("종료 실패 · " + item.name, file=sys.stderr)
            raise
    elif action == "package-stop":
        control("stop")
        for item in items:
            try:
                item.stop()
            except INSTANCE_ERRORS:
                failures.append(item.name)
        if failures:
            raise Error("종료 실패 · " + ", ".join(failures))
        if os.path.lexists(marker):
            private_file(marker).unlink()
            sync(share)
    else:
        raise Error("지원하지 않는 패키지 명령입니다.")
    return 0


def package_share():
    try:
        entries = list((ROOT / "shares").iterdir())
    except FileNotFoundError as error:
        raise Error(
            "Valkey의 공유 폴더 연결 경로(shares)가 없습니다. "
            "DSM 제어판에서 선택한 공유 폴더를 확인하고 기존 데이터를 보존하세요."
        ) from error
    shares = [path.resolve(strict=True) for path in entries if path.is_dir()]
    if len(shares) != 1 or not re.fullmatch(r"/volume[0-9]+/[^/]+", str(shares[0])):
        raise Error("전용 공유 폴더 연결을 확인하세요.")
    return shares[0]


@contextlib.contextmanager
def locked(share):
    fd = os.open(share / ".valkey.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def run(action):
    if os.geteuid() != pwd.getpwnam(PACKAGE).pw_uid:
        raise Error("패키지 실행 계정을 확인하세요.")
    share = package_share()
    if action == "serve":
        with socket.socket(fileno=int(sys.argv[2])) as listener:
            serve(share, listener)
        return 0
    with locked(share):
        if action == "request":
            raw = sys.stdin.buffer.read(65537)
            if len(raw) > 65536:
                raise Error("관리 요청이 너무 큽니다.")
            request = json.loads(raw)
            if request["action"] not in ("stats", "list", "stop"):
                marker = share / ".valkey-package-state"
                if not os.path.lexists(marker) or read_json(marker) != {"boot": boot_id()}:
                    raise Error("패키지 센터에서 Valkey를 먼저 시작하세요.")
            print(json.dumps({"ok": True, "result": manage(share, request)}))
            return 0
        return lifecycle(share, action)


if __name__ == "__main__":
    os.umask(0o077)
    action = sys.argv[1] if len(sys.argv) == 2 else ""
    if len(sys.argv) == 3 and sys.argv[1] == "serve":
        action = "serve"
    try:
        sys.exit(run(action))
    except (
        Error,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        subprocess.SubprocessError,
    ) as error:
        if isinstance(error, Error):
            message = str(error)
        elif isinstance(error, BlockingIOError):
            message = "다른 인스턴스 관리 작업이 진행 중입니다."
        else:
            message = "설정과 공유 폴더 권한, 포트 및 인스턴스 로그를 확인하세요."
        if action == "request":
            print(json.dumps({"ok": False, "error": message}))
        else:
            print(message, file=sys.stderr)
        sys.exit(1)
