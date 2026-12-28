"""On-demand, read-only checks for a registered Forgejo instance."""

import configparser
import http.client
import re
import shutil
import subprocess
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import instance_settings
import lifecycle_backup
import valkey_link


def forgejo(text, status):
    if status == 3:
        return "중지됨"
    if status != 0:
        return "프로세스 상태 확인 실패"
    _, entries, _ = instance_settings.parse(text)
    server = {key: value for (section, key), (_, value) in entries.items() if section == "server"}
    if server.get("PROTOCOL", "http") != "http" or server.get("HTTP_ADDR") not in (
        "0.0.0.0",
        "127.0.0.1",
    ):
        return "실행 중 · 사용자 지정 수신 주소"
    path = urlsplit(server["ROOT_URL"]).path.rstrip("/")
    port = int(server["HTTP_PORT"])
    if not 1 <= port <= 65535 or not re.fullmatch(r"[a-zA-Z0-9_./~%-]*", path):
        return "실행 중 · HTTP 설정 확인 필요"
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=3)) as client:
        client.request("GET", path + "/api/healthz")
        with closing(client.getresponse()) as response:
            return "실행 중 · HTTP 정상" if response.status == 200 else "HTTP 상태 확인 실패"


def git():
    path = "/var/packages/Git/target/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    executable = shutil.which("git", path=path)
    if not executable:
        return "Git Server 설치 및 실행 경로 확인 필요"
    result = subprocess.run(
        [executable, "--version"],
        env={"PATH": path},
        capture_output=True,
        timeout=4,
        check=True,
    )
    version = re.fullmatch(rb"git version ([0-9.]+)(?:[^\n]*)\n?", result.stdout)
    return "실행 가능" + (" · " + version[1].decode("ascii") if version else "")


def database(work):
    parser, kind = lifecycle_backup.read_config(work, work)
    if kind == "sqlite3":
        import sqlite3

        path = Path(parser.get("database", "PATH")).resolve(strict=True)
        if not lifecycle_backup.within(path, work) or not path.is_file():
            raise ValueError
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.Error as error:
            raise ValueError from error
        return "SQLite · 읽기 가능"
    name = parser.get("database", "NAME")
    user = parser.get("database", "USER")
    if not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,63}", field) for field in (name, user)):
        raise ValueError
    env, connection = lifecycle_backup.postgres_connection(
        parser, work, {"PATH": "/usr/bin:/bin", "HOME": str(work)}
    )
    result = subprocess.run(
        [lifecycle_backup.PG, "psql", "-XAt", *connection, "-c", "SELECT 1"],
        env=env,
        capture_output=True,
        timeout=12,
        check=True,
    )
    if result.stdout.strip() != b"1":
        raise ValueError
    return "PostgreSQL · " + name + " · 연결됨"


def check(text, name, work, status):
    results = []
    for label, probe in (
        ("Forgejo", lambda: forgejo(text, status)),
        ("Git", git),
        ("데이터베이스", lambda: database(Path(work).resolve(strict=True))),
        ("Valkey", lambda: valkey_link.diagnose(text, name)),
    ):
        try:
            message = probe()
        except valkey_link.LinkError as error:
            message = str(error)
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            ImportError,
            subprocess.SubprocessError,
            http.client.HTTPException,
            configparser.Error,
        ):
            message = "확인 실패 · 설정과 실행 상태를 확인하세요."
        results.append((label, message))
    return results


def backup_status(state, lines):
    if state != "completed":
        return {
            "running": "백업 진행 중",
            "failed": "백업 실패 · 저장 위치, 여유 공간과 DB 연결을 확인하세요.",
            "interrupted": "백업 중단 · 인스턴스가 중지된 상태에서 다시 시도하세요.",
            "none": "최근 백업 기록 없음 · 기존 백업 폴더를 확인하세요.",
        }[state]
    paths = [Path(line[8:]) for line in lines if line.startswith("backup: ")]
    if len(paths) != 1 or not paths[0].is_absolute():
        return "백업 완료 기록은 있으나 저장 위치를 확인할 수 없습니다."
    path = paths[0]
    try:
        if path.is_symlink() or not path.is_file():
            return "최근 백업 파일을 찾을 수 없습니다. 저장 위치와 권한을 확인하세요."
        size = path.stat().st_size
    except OSError:
        return "최근 백업 파일을 읽을 수 없습니다. 저장 위치와 권한을 확인하세요."
    if not size:
        return "최근 백업 파일이 비어 있습니다. 다시 백업하세요."
    return f"백업 완료 · {path} · {size:,} 바이트 · 실제 복원은 별도 확인이 필요합니다."
