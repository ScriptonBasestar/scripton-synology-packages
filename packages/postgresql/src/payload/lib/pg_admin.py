"""Restricted, instance-bound PostgreSQL management through the bundled psql."""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import stringprep
import subprocess
import sys
import unicodedata
from pathlib import Path

PG = "/var/packages/@PKG_ID@/target/bin/pg"
MONITOR = "scripton_monitor"
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,62}\Z")
_MAX_REQUEST = 65536


class ManagementError(Exception):
    def __init__(self, message, completed=None):
        super().__init__(message)
        self.completed = completed or []


def name(value):
    if (not isinstance(value, str) or not _NAME.fullmatch(value)
            or value.lower().startswith("pg_")
            or value.lower() in ("postgres", MONITOR, "template0", "template1")):
        raise ManagementError("사용할 수 없는 데이터베이스 또는 역할 이름입니다.")
    return value


def identifier(value):
    return '"' + value.replace('"', '""') + '"'


def literal(value):
    if not isinstance(value, str) or "\x00" in value:
        raise ManagementError("입력값에 허용되지 않는 문자가 있습니다.")
    return "'" + value.replace("'", "''") + "'"


def password(value):
    if not isinstance(value, str) or len(value) < 12 or len(value.encode("utf-8")) > 4096:
        raise ManagementError("비밀번호는 12자 이상이어야 합니다.")
    if "\x00" in value:
        raise ManagementError("비밀번호에 허용되지 않는 문자가 있습니다.")
    return value


def saslprep(value):
    mapped = "".join(
        "" if stringprep.in_table_b1(char) else " " if stringprep.in_table_c12(char) else char
        for char in value
    )
    normalized = unicodedata.ucd_3_2_0.normalize("NFKC", mapped)
    prohibited = (
        stringprep.in_table_a1, stringprep.in_table_c12, stringprep.in_table_c21,
        stringprep.in_table_c22, stringprep.in_table_c3, stringprep.in_table_c4,
        stringprep.in_table_c5, stringprep.in_table_c6, stringprep.in_table_c7,
        stringprep.in_table_c8, stringprep.in_table_c9,
    )
    if any(check(char) for char in normalized for check in prohibited):
        return value
    if (any(stringprep.in_table_d1(char) for char in normalized)
            and (any(stringprep.in_table_d2(char) for char in normalized)
                 or not stringprep.in_table_d1(normalized[0])
                 or not stringprep.in_table_d1(normalized[-1]))):
        return value
    return normalized


def scram_verifier(secret):
    salt = secrets.token_bytes(16)
    iterations = 4096
    salted = hashlib.pbkdf2_hmac("sha256", saslprep(secret).encode("utf-8"), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    salt_b64 = base64.b64encode(salt).decode("ascii")
    stored_b64 = base64.b64encode(stored_key).decode("ascii")
    server_b64 = base64.b64encode(server_key).decode("ascii")
    return f"SCRAM-SHA-256${iterations}:{salt_b64}${stored_b64}:{server_b64}"


def endpoint(request):
    port = request.get("port")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ManagementError("인스턴스 포트가 올바르지 않습니다.")
    work = request.get("work_dir")
    if not isinstance(work, str) or not os.path.isabs(work):
        raise ManagementError("인스턴스 경로가 올바르지 않습니다.")
    work = Path(work)
    if ".." in work.parts or not work.is_dir():
        raise ManagementError("인스턴스 경로가 올바르지 않습니다.")
    runtime = work / ".runtime"
    if runtime.is_symlink() or not runtime.is_file():
        raise ManagementError("PostgreSQL 런타임 설정을 확인할 수 없습니다.")
    parts = runtime.read_text(encoding="ascii").split()
    if (len(parts) != 2 or parts[0] not in ("pin", "major")
            or not re.fullmatch(r"1[5-9]\.[0-9]+", parts[1])):
        raise ManagementError("PostgreSQL 런타임 설정이 올바르지 않습니다.")
    major = work / parts[1].split(".")[0]
    data = major / "data"
    if major.is_symlink() or data.is_symlink() or not data.is_dir():
        raise ManagementError("PostgreSQL 데이터 디렉터리를 확인할 수 없습니다.")
    marker = data / "PG_VERSION"
    if (marker.is_symlink() or not marker.is_file()
            or marker.read_text(encoding="ascii").strip() != major.name):
        raise ManagementError("PostgreSQL 데이터 버전과 런타임 설정이 일치하지 않습니다.")
    return port, work, data


def psql(port, data, user, secret, sql, admin=False, *, peer_dir=None):
    expected = str(data)
    resolved = str(data.resolve(strict=True))
    preamble = (
        "SET standard_conforming_strings = on;\n"
        + ("SET log_statement = 'none'; SET log_min_error_statement = 'panic';\n" if admin else "")
        + "DO $guard$ BEGIN IF current_setting('data_directory') NOT IN ("
        + literal(expected) + "," + literal(resolved)
        + ") THEN RAISE EXCEPTION 'wrong database instance'; END IF; END $guard$;\n"
    )
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": "/",
        "PGPASSWORD": secret,
        "PGCONNECT_TIMEOUT": "5",
        "PGSSLMODE": "disable",
        "PGOPTIONS": "-c statement_timeout=10000 -c lock_timeout=5000",
    }
    host = "127.0.0.1"
    if peer_dir is not None:
        host = str(peer_dir)
        env.pop("PGPASSWORD")
        env["PGREQUIREPEER"] = "@PKG_ID@"
    if os.environ.get("SCRIPTON_PG_VERSION"):
        env["SCRIPTON_PG_VERSION"] = os.environ["SCRIPTON_PG_VERSION"]
    try:
        result = subprocess.run(
            [PG, "psql", "-X", "-w", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1",
             "--host=" + host, "--port=" + str(port), "--username=" + user,
             "--dbname=postgres"],
            input=(preamble + sql + "\n").encode("utf-8"), capture_output=True, env=env,
            timeout=30, check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ManagementError("PostgreSQL 관리 명령을 실행할 수 없습니다.") from error
    if result.returncode:
        raise ManagementError("DB 인증 또는 인스턴스 확인에 실패했거나 요청을 처리할 수 없습니다.")
    try:
        output = result.stdout.decode("utf-8").strip()
        return json.loads(output) if output else None
    except (UnicodeError, ValueError) as error:
        raise ManagementError("PostgreSQL 응답을 읽을 수 없습니다.") from error


def credentials_path(work):
    parent = work / "manager"
    if parent.is_symlink():
        raise ManagementError("관리자 자격 폴더가 심볼릭 링크입니다.")
    path = parent / "monitor.json"
    if path.is_symlink():
        raise ManagementError("모니터 자격 파일이 심볼릭 링크입니다.")
    return path


def read_monitor(work):
    path = credentials_path(work)
    try:
        if path.stat().st_mode & 0o077:
            raise ManagementError("모니터 자격 파일의 접근 권한을 확인하세요.")
        with path.open(encoding="utf-8") as stream:
            record = json.load(stream)
        if record.get("username") != MONITOR or not isinstance(record.get("password"), str):
            raise ValueError("invalid monitor credentials")
        return record["password"]
    except (OSError, ValueError, AttributeError) as error:
        raise ManagementError("모니터 계정을 사용하려면 관리자 인증으로 활성화하세요.") from error


def monitor_state(port, data, admin_secret):
    return psql(port, data, "postgres", admin_secret, """
SELECT COALESCE((SELECT json_build_object(
  'login', rolcanlogin, 'superuser', rolsuper, 'createdb', rolcreatedb,
  'createrole', rolcreaterole, 'replication', rolreplication, 'bypassrls', rolbypassrls,
  'monitor', pg_has_role(oid, 'pg_monitor', 'member'),
  'extra_memberships', EXISTS (
    SELECT 1 FROM pg_roles inherited
    WHERE inherited.rolname NOT IN ('scripton_monitor', 'pg_monitor', 'pg_read_all_settings',
                                      'pg_read_all_stats', 'pg_stat_scan_tables')
      AND pg_has_role(pg_roles.oid, inherited.oid, 'member')
  ))
FROM pg_roles WHERE rolname = 'scripton_monitor'), 'null'::json);
""", admin=True)


def enable_monitor(port, work, data, admin_secret):
    path = credentials_path(work)
    role = monitor_state(port, data, admin_secret)
    if path.exists():
        secret = read_monitor(work)
        if role is not None:
            if (not role["login"] or not role["monitor"] or any(role[key] for key in
                    ("superuser", "createdb", "createrole", "replication", "bypassrls",
                     "extra_memberships"))):
                raise ManagementError("기존 모니터 역할의 권한이 예상과 달라 변경하지 않았습니다.")
            psql(port, data, MONITOR, secret, "SELECT 'true'::json;")
            return
    else:
        if role is not None:
            raise ManagementError("같은 이름의 기존 역할이 있어 자동으로 변경하지 않았습니다.")
        parent = path.parent
        parent.mkdir(mode=0o700, exist_ok=True)
        if parent.is_symlink() or not parent.is_dir() or parent.stat().st_mode & 0o077:
            raise ManagementError("모니터 자격 폴더의 접근 권한을 확인하세요.")
        secret = secrets.token_urlsafe(48)
        descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump({"username": MONITOR, "password": secret}, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        directory = os.open(str(parent), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    try:
        verifier = scram_verifier(secret)
        psql(port, data, "postgres", admin_secret,
             "BEGIN; CREATE ROLE " + identifier(MONITOR)
             + " LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD "
             + literal(verifier) + "; GRANT pg_monitor TO " + identifier(MONITOR) + "; COMMIT;",
             admin=True)
        psql(port, data, MONITOR, secret, "SELECT 'true'::json;")
    except ManagementError as error:
        raise ManagementError("모니터 초기화가 중단됐습니다. 다시 시도하거나 역할을 확인하세요.",
                              ["monitor_credentials"]) from error


INVENTORY = """
WITH clients AS (
 SELECT datid, usesysid, NULLIF(left(application_name, 128), '') AS app
 FROM pg_stat_activity
 WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()
)
SELECT json_build_object(
 'databases', COALESCE((SELECT json_agg(row_to_json(d)) FROM (
  SELECT d.datname AS name, pg_get_userbyid(d.datdba) AS owner,
   pg_database_size(d.oid) AS bytes, d.datallowconn AS allow_connections,
   (SELECT count(*) FROM clients c WHERE c.datid=d.oid) AS connections,
   ARRAY(SELECT DISTINCT c.app FROM clients c WHERE c.datid=d.oid AND c.app IS NOT NULL
         ORDER BY c.app LIMIT 20) AS applications,
   (NOT d.datistemplate AND d.datname <> 'postgres' AND d.datallowconn
    AND NOT EXISTS (SELECT FROM clients c WHERE c.datid=d.oid)) AS idle_candidate
  FROM pg_database d ORDER BY d.datname LIMIT 200) d), '[]'::json),
 'roles', COALESCE((SELECT json_agg(row_to_json(r)) FROM (
  SELECT rolname AS name, rolcanlogin AS can_login, rolsuper AS superuser,
   ARRAY(SELECT d.datname FROM pg_database d WHERE d.datdba=pg_roles.oid
         ORDER BY d.datname LIMIT 200) AS owned_databases,
   (SELECT count(*) FROM clients c WHERE c.usesysid=pg_roles.oid) AS connections,
   (rolcanlogin AND NOT rolsuper AND rolname <> 'scripton_monitor'
    AND NOT EXISTS (SELECT FROM clients c WHERE c.usesysid=pg_roles.oid)) AS idle_candidate,
   ARRAY(SELECT parent.rolname FROM pg_auth_members m JOIN pg_roles parent ON parent.oid=m.roleid
         WHERE m.member=pg_roles.oid ORDER BY parent.rolname LIMIT 100) AS member_of
  FROM pg_roles ORDER BY rolname LIMIT 500) r), '[]'::json),
 'sessions', COALESCE((SELECT json_agg(row_to_json(s)) FROM (
  SELECT pid, datname AS database, usename AS username, left(application_name, 128) AS application,
   state, wait_event_type, wait_event,
   backend_type, backend_start AS started_at
  FROM pg_stat_activity ORDER BY backend_start DESC LIMIT 200) s), '[]'::json),
 'session_count', (SELECT count(*) FROM pg_stat_activity)
);
"""


def protected_role(port, data, admin_secret, role):
    result = psql(port, data, "postgres", admin_secret, """
SELECT COALESCE((SELECT json_build_object(
 'superuser', r.rolsuper, 'createdb', r.rolcreatedb, 'createrole', r.rolcreaterole,
 'replication', r.rolreplication, 'bypassrls', r.rolbypassrls,
 'member', EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member = r.oid))
 FROM pg_roles r WHERE r.rolname = """ + literal(role) + """), 'null'::json);
""", admin=True)
    if result is None:
        raise ManagementError("역할을 찾을 수 없습니다.")
    if any(result.values()):
        raise ManagementError("권한이 있는 역할은 이 화면에서 변경할 수 없습니다.")


def create_role(port, data, admin_secret, role, secret):
    role = name(role)
    secret = password(secret)
    verifier = scram_verifier(secret)
    psql(port, data, "postgres", admin_secret,
         "CREATE ROLE " + identifier(role) + " LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
         "NOREPLICATION NOBYPASSRLS PASSWORD " + literal(verifier) + ";", admin=True)
    return {"role": role}


def private_database_sql(database, owner, activate=False):
    db, role = identifier(database), identifier(owner)
    login = f"ALTER ROLE {role} LOGIN;" if activate else ""
    return f"""
CREATE DATABASE {db} OWNER {role} ENCODING 'UTF8' TEMPLATE template0 ALLOW_CONNECTIONS false;
BEGIN;
REVOKE ALL ON DATABASE {db} FROM PUBLIC;
ALTER DATABASE {db} ALLOW_CONNECTIONS true;
{login}
COMMIT;
"""


def app_sql(database, role, verifier=None, request_id=None):
    db, user = name(database), name(role)
    quoted = identifier(user)
    comment = ""
    if request_id is not None:
        comment = f"COMMENT ON ROLE {quoted} IS {literal('scripton:' + request_id)};"
    credential = (f"ALTER ROLE {quoted} PASSWORD {literal(verifier)};"
                  if verifier is not None else f"\\password {quoted}")
    return f"""
SET search_path = pg_catalog;
SET password_encryption = 'scram-sha-256';
BEGIN;
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_database WHERE datname = {literal(db)}) THEN
        RAISE EXCEPTION 'Database already exists';
    END IF;
END $$;
CREATE ROLE {quoted} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
{credential}
{comment}
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_authid
                   WHERE rolname = {literal(user)} AND rolpassword IS NOT NULL) THEN
        RAISE EXCEPTION 'No application password was set';
    END IF;
END $$;
COMMIT;
""" + private_database_sql(db, user, activate=True)


def create_database(port, data, admin_secret, database, owner):
    database = name(database)
    if owner != "postgres":
        owner = name(owner)
    psql(port, data, "postgres", admin_secret,
         private_database_sql(database, owner),
         admin=True)
    return {"database": database, "owner": owner}


def create_app(port, data, admin_secret, app):
    if not isinstance(app, dict):
        raise ManagementError("DB와 역할 정보를 입력하세요.")
    role = name(app.get("role"))
    database = name(app.get("database"))
    secret = password(app.get("password"))
    existing = psql(port, data, "postgres", admin_secret,
        "SELECT json_build_object('role', EXISTS(SELECT 1 FROM pg_roles WHERE rolname="
        + literal(role) + "), 'database', EXISTS(SELECT 1 FROM pg_database WHERE datname="
        + literal(database) + "));", admin=True)
    if existing["role"] or existing["database"]:
        raise ManagementError("같은 이름의 역할 또는 데이터베이스가 이미 있습니다.")
    try:
        psql(port, data, "postgres", admin_secret,
             app_sql(database, role, scram_verifier(secret)), admin=True)
    except ManagementError as error:
        raise ManagementError(
            "앱 생성 결과를 확인할 수 없습니다. 재시도 전에 역할과 DB 상태를 확인하세요."
        ) from error
    return {"role": role, "database": database}


def main(request):
    if not isinstance(request, dict):
        raise ManagementError("요청 형식이 올바르지 않습니다.")
    port, work, data = endpoint(request)
    action = request.get("action")
    if action == "inventory":
        return psql(port, data, MONITOR, read_monitor(work), INVENTORY)
    admin_secret = request.get("admin_password")
    if not isinstance(admin_secret, str) or not admin_secret or "\x00" in admin_secret:
        raise ManagementError("PostgreSQL 관리자 비밀번호를 입력하세요.")
    if action in ("bootstrap", "enable-monitor"):
        enable_monitor(port, work, data, admin_secret)
        if action == "bootstrap" and request.get("app"):
            try:
                app = create_app(port, data, admin_secret, request["app"])
            except ManagementError as error:
                raise ManagementError(str(error), ["monitor", *error.completed]) from error
            return {"monitor": "enabled", "app": app}
        return {"monitor": "enabled"}
    if action == "create":
        return create_app(port, data, admin_secret, request.get("app"))
    if action == "create-role":
        return create_role(port, data, admin_secret, request.get("role"), request.get("password"))
    if action == "create-database":
        return create_database(
            port, data, admin_secret, request.get("database"), request.get("owner")
        )
    if action == "change-admin-password":
        verifier = scram_verifier(password(request.get("password")))
        psql(port, data, "postgres", admin_secret,
             'ALTER ROLE "postgres" PASSWORD ' + literal(verifier) + ";", admin=True)
        return {"role": "postgres"}
    if action in ("reset-password", "disable-login"):
        role = name(request.get("role"))
        protected_role(port, data, admin_secret, role)
        if action == "reset-password":
            verifier = scram_verifier(password(request.get("password")))
            statement = "ALTER ROLE " + identifier(role) + " PASSWORD " + literal(verifier)
        else:
            statement = "ALTER ROLE " + identifier(role) + " NOLOGIN"
        psql(port, data, "postgres", admin_secret, statement + ";", admin=True)
        return {"role": role}
    raise ManagementError("지원하지 않는 관리 요청입니다.")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--app-sql":
        try:
            print(app_sql(sys.argv[2], sys.argv[2]))
        except ManagementError as error:
            sys.exit(str(error))
        raise SystemExit(0)
    try:
        raw = sys.stdin.buffer.read(_MAX_REQUEST + 1)
        if len(raw) > _MAX_REQUEST:
            raise ManagementError("요청 크기가 너무 큽니다.")
        payload = json.loads(raw)
        result = {"ok": True, "result": main(payload)}
    except (ManagementError, OSError, ValueError, TypeError, KeyError) as error:
        result = {"ok": False, "error": str(error) if isinstance(error, ManagementError)
                  else "PostgreSQL 관리 요청을 처리하지 못했습니다."}
        if isinstance(error, ManagementError) and error.completed:
            result["completed"] = error.completed
    print(json.dumps(result, ensure_ascii=False))
    if not result["ok"]:
        raise SystemExit(1)
