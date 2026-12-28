#!/usr/bin/python3 -I
"""DSM administrator interface for PostgreSQL instance management."""

import contextlib
import grp
import hashlib
import hmac
import json
import http.cookies
import os
import pwd
import re
import secrets
import subprocess
import sys
import syslog
import time
import urllib.parse

PACKAGE = "@PKG_ID@"
ROOT = "/var/packages/" + PACKAGE
CONTROL = ROOT + "/scripts/instancectl"
TOKEN_COOKIE = "postgresql_manager_csrf"
MAX_BODY = 262144
def diagnostic(event):
    # Only caller-supplied stage names, status codes and numeric IDs go to syslog.
    syslog.syslog(syslog.LOG_NOTICE, "pid=%d %s" % (os.getpid(), event))


syslog.openlog(PACKAGE + "-manager", facility=syslog.LOG_USER)
diagnostic("stage=entry euid=%d web=%d" % (os.geteuid(), "REQUEST_METHOD" in os.environ))
class UserError(Exception):
    def __init__(self, message, status="400 Bad Request"):
        super().__init__(message)
        self.status = status


def authenticated_admin():
    expected_uid = pwd.getpwnam(PACKAGE).pw_uid
    diagnostic("stage=identity expected_uid=%d" % expected_uid)
    if os.geteuid() != expected_uid:
        raise UserError("관리 도구의 실행 계정이 올바르지 않습니다.", "403 Forbidden")
    diagnostic("stage=authenticate")
    auth_env = os.environ.copy()
    syno_token = auth_env.get("HTTP_X_SYNO_TOKEN")
    if syno_token:
        # Supply the DSM helper with its supported query parameter, without putting
        # the session token in browser history, access logs or management forms.
        auth_env["QUERY_STRING"] = urllib.parse.urlencode({"SynoToken": syno_token})
        auth_env["REQUEST_METHOD"] = "GET"
        auth_env.pop("CONTENT_LENGTH", None)
        auth_env.pop("CONTENT_TYPE", None)
    result = subprocess.run(
        ["/usr/syno/synoman/webman/modules/authenticate.cgi"],
        env=auth_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=10,
    )
    diagnostic("stage=authenticate-result exit=%d" % result.returncode)
    if result.returncode != 0:
        raise UserError("DSM 인증을 확인하지 못했습니다. DSM에 로그인한 뒤 다시 여세요.", "403 Forbidden")
    name = result.stdout.decode("utf-8").strip()
    if not name or "\n" in name:
        raise UserError("DSM에 로그인해야 합니다.", "403 Forbidden")
    account = pwd.getpwnam(name)
    admin_group = grp.getgrnam("administrators")
    if admin_group.gr_gid not in os.getgrouplist(name, account.pw_gid):
        raise UserError("DSM 관리자 권한이 필요합니다.", "403 Forbidden")
    return name


def cookie_values():
    cookie = http.cookies.SimpleCookie()
    cookie.load(os.environ.get("HTTP_COOKIE", ""))
    return cookie


def session_value(cookies):
    # DSM's session cookie is required. Do not accept the manager's own cookie
    # as evidence of a DSM session.
    if "id" not in cookies or not cookies["id"].value:
        raise UserError("DSM 세션 쿠키를 확인할 수 없습니다.", "403 Forbidden")
    return cookies["id"].value


def token_secret():
    path = ROOT + "/var/manager-csrf-key"
    try:
        with open(path, "rb") as stream:
            key = stream.read()
    except FileNotFoundError:
        key = None
    if key is not None:
        if len(key) != 32:
            raise UserError("관리 도구 인증 키를 읽을 수 없습니다.", "500 Internal Server Error")
        return key
    temporary = path + "." + secrets.token_hex(16)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(secrets.token_bytes(32))
            stream.flush()
            os.fsync(stream.fileno())
        with contextlib.suppress(FileExistsError):
            os.link(temporary, path)
    finally:
        os.unlink(temporary)
    with open(path, "rb") as stream:
        key = stream.read()
    if len(key) != 32:
        raise UserError("관리 도구 인증 키를 읽을 수 없습니다.", "500 Internal Server Error")
    return key


def make_token(user, session, origin):
    payload = str(int(time.time())) + "." + secrets.token_hex(24)
    data = (user + "\0" + session + "\0" + origin + "\0" + payload).encode("utf-8")
    digest = hmac.new(token_secret(), data, hashlib.sha256).hexdigest()
    return payload + "." + digest


def check_token(token, user, session, origin):
    parts = token.split(".")
    if len(parts) != 3 or not parts[0].isdigit():
        return False
    issued = int(parts[0])
    if issued > time.time() or time.time() - issued > 900:
        return False
    payload = ".".join(parts[:2])
    data = (user + "\0" + session + "\0" + origin + "\0" + payload).encode("utf-8")
    expected = hmac.new(token_secret(), data, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts[2])


def read_form():
    length = int(os.environ.get("CONTENT_LENGTH", "0"))
    if length <= 0 or length > MAX_BODY:
        raise UserError("요청 크기가 올바르지 않습니다.")
    if os.environ.get("CONTENT_TYPE", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
        raise UserError("요청 형식이 올바르지 않습니다.")
    data = sys.stdin.buffer.read(length).decode("utf-8")
    values = urllib.parse.parse_qs(
        data, keep_blank_values=True, strict_parsing=True, max_num_fields=32
    )
    if any(len(value) != 1 for value in values.values()):
        raise UserError("중복된 입력 항목이 있습니다.")
    return {key: value[0] for key, value in values.items()}


def canonical_origin(value):
    # Browsers send a serialized origin, without path, credentials or query.
    try:
        parsed = urllib.parse.urlsplit(value)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path or parsed.query or parsed.fragment
                or not value.isascii() or len(value) > 512):
            raise ValueError("invalid origin")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return parsed.scheme + "://" + parsed.hostname.lower() + ":" + str(port)
    except ValueError as error:
        raise UserError(
            "요청 출처가 올바르지 않습니다. DSM에 로그인한 주소에서 관리 화면을 여세요.",
            "403 Forbidden",
        ) from error


def request_origin():
    # When present, Fetch Metadata rejects same-site foreign hosts. Browsers
    # omit it on some HTTP origins, so authenticated custom headers remain
    # required in both cases. The custom header forces cross-origin fetches
    # through CORS preflight; this
    # CGI grants no CORS access. Bind the page origin to the session CSRF HMAC,
    # then compare the browser-generated POST Origin against that binding.
    fetch_site = os.environ.get("HTTP_SEC_FETCH_SITE", "")
    if fetch_site not in ("", "same-origin") or os.environ.get("HTTP_X_POSTGRESQL_VIEW") != "manager":
        raise UserError("같은 DSM 주소에서 관리자 화면을 다시 여세요.", "403 Forbidden")
    page_origin = canonical_origin(os.environ.get("HTTP_X_POSTGRESQL_ORIGIN", ""))
    if os.environ.get("REQUEST_METHOD") == "POST":
        origin_header = os.environ.get("HTTP_ORIGIN", "")
        if not origin_header:
            raise UserError("브라우저가 요청 출처를 보내지 않았습니다. DSM 주소에서 다시 여세요.",
                            "403 Forbidden")
        if origin_header == "null":
            raise UserError("브라우저가 요청 출처를 null로 보냈습니다. DSM 주소에서 다시 여세요.",
                            "403 Forbidden")
        actual_origin = canonical_origin(origin_header)
        if page_origin != actual_origin:
            raise UserError("요청 출처가 DSM 주소와 일치하지 않습니다.", "403 Forbidden")
    return page_origin


def control(*args, extra=None):
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": ROOT + "/var"}
    env["PG_MANAGER_REQUEST"] = "1"
    result = subprocess.run([CONTROL, *args], env={**env, **(extra or {})},
                            capture_output=True, text=True, timeout=180)
    if result.returncode:
        if "instance operation is busy" in result.stderr:
            raise UserError("백업 또는 다른 관리 작업이 끝난 뒤 다시 시도하세요.")
        raise UserError("인스턴스 작업에 실패했습니다. 이름, 포트 및 패키지 로그를 확인하세요.")
    return result.stdout


def instance_info(name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name):
        raise UserError("인스턴스 이름을 확인하세요.")
    return json.loads(control("info", name))


def migration(form, name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name):
        raise UserError("인스턴스 이름을 확인하세요.")
    shares = [os.path.realpath(entry.path) for entry in os.scandir(ROOT + "/shares")
              if entry.is_dir()]
    if len(shares) != 1:
        raise UserError("패키지 전용 공유 폴더를 확인하세요.")
    action = form["action"][len("migration-"):]
    payload = {"action": action, "instance": name, "share": shares[0]}
    if action in ("start", "preflight"):
        info = instance_info(name)
        if action == "start" and form.get("ack") != "yes":
            raise UserError("서비스 중단과 백업 경로를 확인하세요.")
        payload.update(source_version=info["runtime_version"], port=info["port"],
                       target_version=form["version"], method=form["method"],
                       admin_password=form["admin_password"], target_policy=form.get("track", "major"))
    if action in ("recover", "cutover"):
        if form.get("ack") != "yes":
            raise UserError("작업 대상과 서비스 전환을 확인하세요.")
        payload.update(admin_password=form.get("admin_password", ""), job_id=form.get("job_id", ""))
    run = subprocess.run([sys.executable, "-I", ROOT + "/target/lib/pg_migration.py"],
                         input=json.dumps(payload), text=True, capture_output=True, timeout=45,
                         env={"PATH": "/usr/bin:/bin", "HOME": ROOT + "/var"})
    reply = json.loads(run.stdout)
    if not reply.get("ok"):
        raise UserError(reply.get("error", "이관 상태를 확인하세요."))
    return reply["result"]


def execute(form, user):
    action = form["action"]
    name = form.get("instance", "")
    if action in ("settings-read", "settings-preview", "settings-apply"):
        sys.path.insert(0, ROOT + "/target/lib")
        import pg_settings
        try:
            return pg_settings.handle(form, user)
        except pg_settings.Error as error:
            raise UserError(str(error)) from error
    if action in ("backup-start", "backup-status", "backup-list", "backup-verify",
                  "backup-verification", "schedule-get", "schedule-set"):
        shares = [os.path.realpath(entry.path) for entry in os.scandir(ROOT + "/shares") if entry.is_dir()]
        if len(shares) != 1:
            raise UserError("패키지 전용 공유 폴더를 확인하세요.")
        group, operation = action.split("-")
        module = "pg_schedule.py" if group == "schedule" else "pg_backup.py"
        args = [sys.executable, "-I", ROOT + "/target/lib/" + module, operation, shares[0], name]
        if operation == "verify":
            args.append(form["archive"])
        fields = {key: form.get(key, "") for key in ("frequency", "hour", "keep", "days", "id", "mode", "database")}
        run = subprocess.run(args, input=json.dumps(fields), capture_output=True, text=True,
                             timeout=20, check=True, env={"PATH": "/usr/bin:/bin", "HOME": ROOT + "/var"})
        answer = json.loads(run.stdout)
        if "error" in answer:
            raise UserError(answer["error"])
        return answer["result"]
    if action in ("migration-preflight", "migration-start", "migration-status", "migration-cutover", "migration-recover"):
        return migration(form, name)
    if action == "apply-minor":
        instance_info(name)
        if form.get("ack") != "yes":
            raise UserError("마이너 업데이트를 적용할 서비스 중단 시간을 확인하세요.")
        control("apply-minor", name, extra={"PG_RUNTIME_VERSION": form["version"],
                                            "PG_RUNTIME_TRACK": form["track"]})
        return None
    if action == "set-policy":
        instance_info(name)
        control("set-policy", name, extra={"PG_RUNTIME_TRACK": form["track"]})
        return None
    if action == "create-instance":
        control("create", name, extra={"PG_INSTANCE_PORT": form["port"],
                "PG_ADMIN_PASSWORD": form["admin_password"],
                "PG_RUNTIME_VERSION": form.get("version", "@PG_NEW_MAJOR@"),
                "PG_RUNTIME_TRACK": form.get("track", "major")})
        return None
    info = instance_info(name)
    if action == "retire-instance":
        if name == "primary" or form.get("ack") != name:
            raise UserError("삭제할 인스턴스 이름을 확인하세요.")
        if info.get("running") or info.get("migration_active"):
            raise UserError("인스턴스를 중지하고 버전 변경 작업을 완료하세요.")
        return {"retained_path": control("retire", name).strip()}
    if action in ("start", "stop"):
        control(action, name)
        return instance_info(name)
    if action not in ("inventory", "enable-monitor", "create", "create-role", "create-database", "change-admin-password", "reset-password", "disable-login"):
        raise UserError("지원하지 않는 작업입니다.")
    request = {"action": action, "port": info["port"], "work_dir": info["work_dir"]}
    if action != "inventory":
        request["admin_password"] = form["admin_password"]
    if action == "create":
        request["app"] = {k: form.get(k, "") for k in ("database", "role", "password")}
    elif action == "change-admin-password":
        request["password"] = form["password"]
    elif action == "create-database":
        request.update(database=form["database"], owner=form["owner"])
    elif action in ("create-role", "reset-password", "disable-login"):
        request["role"] = form["role"]
        if action in ("create-role", "reset-password"):
            request["password"] = form["password"]
    result = subprocess.run([sys.executable, "-I", ROOT + "/target/lib/pg_admin.py"],
                            input=json.dumps(request), text=True, capture_output=True,
                            env={"PATH": "/usr/bin:/bin", "HOME": ROOT + "/var",
                                 "SCRIPTON_PG_VERSION": info["runtime_version"]},
                            timeout=45)
    reply = json.loads(result.stdout)
    if not reply["ok"]:
        raise UserError(reply["error"])
    return reply["result"]


def handle():
    user = authenticated_admin()
    origin = request_origin()
    cookies = cookie_values()
    session = session_value(cookies)
    token = cookies[TOKEN_COOKIE].value if TOKEN_COOKIE in cookies else ""
    if os.environ.get("REQUEST_METHOD") == "GET":
        headers = []
        if not check_token(token, user, session, origin) or time.time() - int(token.split(".")[0]) >= 600:
            token = make_token(user, session, origin)
            secure = "; Secure" if origin.startswith("https:") else ""
            headers.append(f"Set-Cookie: {TOKEN_COOKIE}={token}; Path=/webman/3rdparty/{PACKAGE}/; HttpOnly; SameSite=Strict{secure}")
        instances = []
        for name in control("list").splitlines():
            try:
                instances.append(dict(instance_info(name), name=name))
            except UserError:
                instances.append({"name": name, "unavailable": True})
        return {"token": token, "instances": instances, "runtimes": json.loads(control("runtimes"))}, headers
    if os.environ.get("REQUEST_METHOD") != "POST":
        raise UserError("지원하지 않는 요청입니다.")
    form = read_form()
    if not hmac.compare_digest(form.get("token", ""), token) or not check_token(token, user, session, origin):
        raise UserError("요청 인증이 만료됐습니다. 새로고침하세요.", "403 Forbidden")
    return execute(form, user), []


try:
    data, headers = handle()
    reply = {"ok": True, "result": data}
    status = "200 OK"
except UserError as error:
    headers, reply, status = [], {"ok": False, "error": str(error)}, error.status
except Exception as error:
    diagnostic("stage=failure type=" + type(error).__name__)
    headers, reply, status = [], {"ok": False, "error": "패키지 상태와 로그를 확인하세요."}, "500 Internal Server Error"
print("Status: " + ("200 OK" if os.environ.get("HTTP_X_POSTGRESQL_VIEW") == "manager" else status))
print("Content-Type: application/json; charset=utf-8")
print("Cache-Control: no-store")
print("X-Content-Type-Options: nosniff")
for header in headers:
    print(header)
print()
print(json.dumps(reply, ensure_ascii=True))
