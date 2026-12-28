"""Online logical snapshots of databases provisioned to local app packages."""

import os
import selectors
import subprocess
import time

import pg_admin as admin
import pg_issuer as issuer
import pg_migration as pg

DATABASES = frozenset(issuer.CONSUMERS.values())


def targets(work):
    try:
        return list(issuer.issued_grants(work))
    except (OSError, KeyError, ValueError, TypeError, issuer.Refused) as error:
        raise ValueError("앱 DB 발급 기록을 확인하세요.") from error


def dump(command, env, stream):
    """Own the file writes so the caller receives the actual filesystem errno."""
    deadline = time.monotonic() + 3600
    with subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(process.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not ready.select(remaining):
                        raise subprocess.TimeoutExpired(command, 3600)
                    chunk = os.read(process.stdout.fileno(), 1024 * 1024)
                    if not chunk:
                        break
                    if stream.write(chunk) != len(chunk):
                        raise OSError("Short write during backup")
            if process.wait(timeout=max(0, deadline - time.monotonic())):
                raise subprocess.CalledProcessError(process.returncode, command)
        except BaseException:
            process.kill()
            raise


def snapshot(work, version, data, database, stream):
    """Check the grant on the postgres DB, then dump as the app owner only."""
    try:
        info, running = pg.instance_info(work.name, work)
        if not info["running"] or running != version or int(version.split(".")[0]) < 16:
            raise ValueError("실행 중인 PostgreSQL 16 이상 인스턴스를 선택하세요.")
        directory = issuer.private(work / ".issuer")
        port = info["port"]
        socket = directory / f".s.PGSQL.{port}"
        if socket.is_symlink() or not socket.is_socket() or socket.stat().st_uid != os.geteuid():
            raise ValueError("발급 서비스의 비공개 소켓을 확인하세요.")
        grant = issuer.issued_grants(work).get(database)
        if not grant:
            raise ValueError("자동 발급이 완료된 앱 DB를 선택하세요.")
        os.environ["SCRIPTON_PG_VERSION"] = version
        lookup = issuer.grant_lookup(database, grant["claim"]["request"])

        def check_identity():
            current = admin.psql(port, data, "postgres", "", lookup, peer_dir=directory)
            if current != grant["complete"] or issuer.issued_grants(work).get(database) != grant:
                raise ValueError("발급된 DB 또는 소유 역할이 변경되었습니다.")

        check_identity()
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": "/",
            "LC_ALL": "C",
            "PGCONNECT_TIMEOUT": "5",
            "PGREQUIREPEER": issuer.OWNER,
            "SCRIPTON_PG_VERSION": version,
        }
        dump(
            [
                pg.PG, "pg_dump", "--no-password", "--format=custom",
                "--lock-wait-timeout=30s", "--host=" + str(directory),
                "--port=" + str(port), "--username=" + database, "--dbname=" + database,
            ],
            env, stream,
        )
        check_identity()
    except (KeyError, TypeError, issuer.Refused, admin.ManagementError,
            subprocess.SubprocessError, pg.MigrationError) as error:
        raise ValueError(
            "온라인 백업 실패. 발급 상태와 DB 접속 및 디스크 공간을 확인하세요."
        ) from error
