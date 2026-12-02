#!/usr/bin/python3 -I
"""DSM administrator interface for Forgejo instance management."""

import contextlib
import fcntl
import glob
import grp
import hashlib
import hmac
import html
import http.cookies
import os
import pwd
import re
import secrets
import subprocess
import sys
import time
import urllib.parse

PACKAGE = "@PKG_ID@"
ROOT = "/var/packages/" + PACKAGE
CONTROL = ROOT + "/scripts/instancectl"
TOKEN_COOKIE = "forgejo_manager_csrf"
MAX_BODY = 16384


class UserError(Exception):
    def __init__(self, message, status="400 Bad Request"):
        super().__init__(message)
        self.status = status


def shared_folder():
    shares = [path for path in glob.glob(ROOT + "/shares/*") if os.path.exists(path)]
    if len(shares) != 1:
        raise UserError("공유 폴더를 확인할 수 없습니다.", "500 Internal Server Error")
    return shares[0]


def response(status, body, headers=()):
    print("Status: " + status)
    print("Content-Type: text/html; charset=utf-8")
    print("Cache-Control: no-store")
    print("X-Content-Type-Options: nosniff")
    print(
        "Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; "
        "form-action 'self'; frame-ancestors 'self'"
    )
    for header in headers:
        print(header)
    print()
    print(body)


def authenticated_admin():
    if os.geteuid() != pwd.getpwnam(PACKAGE).pw_uid:
        raise UserError("관리 도구의 실행 계정이 올바르지 않습니다.", "403 Forbidden")
    result = subprocess.run(
        ["/usr/syno/synoman/webman/modules/authenticate.cgi"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=10,
    )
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
    path = shared_folder() + "/custom/conf/manager-csrf-key"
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


def make_token(user, session):
    payload = str(int(time.time())) + "." + secrets.token_hex(24)
    data = (user + "\0" + session + "\0" + payload).encode("utf-8")
    digest = hmac.new(token_secret(), data, hashlib.sha256).hexdigest()
    return payload + "." + digest


def check_token(token, user, session):
    parts = token.split(".")
    if len(parts) != 3 or not parts[0].isdigit():
        return False
    issued = int(parts[0])
    if issued > time.time() or time.time() - issued > 900:
        return False
    payload = ".".join(parts[:2])
    data = (user + "\0" + session + "\0" + payload).encode("utf-8")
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


def check_origin():
    scheme = "https" if os.environ.get("HTTPS", "").lower() in ("on", "1") else "http"
    origin = scheme + "://" + os.environ.get("HTTP_HOST", "")
    if not os.environ.get("HTTP_HOST") or os.environ.get("HTTP_ORIGIN") != origin:
        raise UserError("요청 출처를 확인할 수 없습니다.", "403 Forbidden")


def run_control(args, environment=None, pass_fds=()):
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": ROOT + "/var"}
    if environment:
        env.update(environment)
    result = subprocess.run(
        [CONTROL, *args],
        env=env,
        capture_output=True,
        timeout=120,
        check=False,
        pass_fds=pass_fds,
    )
    if result.returncode:
        action = args[0]
        diagnostics = result.stderr.decode("utf-8", "replace")
        known = {
            "cannot connect to PostgreSQL with the supplied settings": (
                "PostgreSQL 접속 정보를 확인하세요."
            ),
            "PostgreSQL database is not empty": "빈 PostgreSQL 데이터베이스가 필요합니다.",
            "install scripton-postgresql-18 before selecting PostgreSQL": (
                "PostgreSQL 18 패키지를 먼저 설치하세요."
            ),
            "PostgreSQL password is required": "PostgreSQL 비밀번호를 입력하세요.",
            "PostgreSQL port must be between": "PostgreSQL 포트는 1에서 65535 사이여야 합니다.",
            "invalid PostgreSQL host": "PostgreSQL 호스트를 확인하세요.",
            "PostgreSQL database and user must start": (
                "PostgreSQL DB와 사용자 이름의 형식을 확인하세요."
            ),
            "HTTP and SSH ports must differ": "HTTP와 SSH 포트는 달라야 합니다.",
            "HTTP and SSH ports must be between": "HTTP와 SSH 포트는 1에서 65535 사이여야 합니다.",
            "is already configured by": "다른 인스턴스에서 이미 사용하는 포트입니다.",
            "instance directory already exists": (
                "이미 사용 중이거나 이전 실패로 보존된 인스턴스 이름입니다."
            ),
            "administrator password must be at least": "관리자 비밀번호는 10자 이상이어야 합니다.",
            "invalid administrator email": "관리자 이메일을 확인하세요.",
            "administrator username": "관리자 이름과 필수 입력값을 확인하세요.",
        }
        detail = next((value for key, value in known.items() if "error: " + key in diagnostics), "")
        if (
            not detail
            and "error: port " in diagnostics
            and " is already configured by " in diagnostics
        ):
            detail = known["is already configured by"]
        if not detail:
            detail = "패키지 상태와 입력값을 확인하세요."
        if action == "create":
            detail += " 실패한 생성 작업의 파일과 DB는 보존됩니다."
        raise UserError(
            "인스턴스 " + action + " 명령이 실패했습니다. " + detail,
            "500 Internal Server Error",
        )
    return result.stdout.decode("utf-8", "replace")


def config_path(name):
    names = run_control(["list"]).splitlines()
    if name not in names:
        raise UserError("인스턴스를 찾을 수 없습니다.")
    share = shared_folder()
    relative = (
        "custom/conf/app.ini" if name == "primary" else "instances/" + name + "/custom/conf/app.ini"
    )
    return share, os.path.join(share, relative)


def server_values(config):
    result = {}
    section = ""
    for line in config.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip().lower()
        elif section == "server" and "=" in stripped and not stripped.startswith((";", "#")):
            key, value = stripped.split("=", 1)
            key = key.strip().upper()
            if key in result:
                raise UserError("중복된 서버 설정이 있습니다.")
            result[key] = value.strip()
    return result


def update_server(config, changes):
    lines = config.splitlines(keepends=True)
    output = []
    found = set()
    in_server = False
    seen_server = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_server:
                output.extend(
                    key + " = " + value + "\n" for key, value in changes.items() if key not in found
                )
            in_server = stripped[1:-1].strip().lower() == "server"
            if in_server:
                if seen_server:
                    raise UserError("중복된 서버 섹션이 있습니다.")
                seen_server = True
        if in_server and "=" in stripped and not stripped.startswith((";", "#")):
            key = stripped.split("=", 1)[0].strip().upper()
            if key in changes:
                if key in found:
                    raise UserError("중복된 서버 설정이 있습니다.")
                output.append(key + " = " + changes[key] + "\n")
                found.add(key)
                continue
        output.append(line)
    if not seen_server:
        raise UserError("서버 설정 섹션이 없습니다.")
    if in_server:
        if output and not output[-1].endswith("\n"):
            output[-1] += "\n"
        output.extend(
            key + " = " + value + "\n" for key, value in changes.items() if key not in found
        )
    return "".join(output)


def validated_settings(form):
    url = form.get("root_url", "")
    parsed = urllib.parse.urlsplit(url)
    try:
        port = parsed.port
    except ValueError as error:
        raise UserError("유효한 외부 포트를 입력하세요.") from error
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or not re.fullmatch(r"[A-Za-z0-9.-]+", parsed.hostname)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or any(ord(c) < 33 or ord(c) == 127 for c in url)
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise UserError("유효한 외부 URL을 입력하세요.")
    if form.get("bind") not in ("127.0.0.1", "0.0.0.0"):
        raise UserError("접속 방식을 확인하세요.")
    return {
        "ROOT_URL": url if url.endswith("/") else url + "/",
        "DOMAIN": parsed.hostname,
        "HTTP_ADDR": form["bind"],
    }


def atomic_config(path, data):
    temporary = path + ".manager-" + secrets.token_hex(8)
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def apply_settings(form):
    name = form.get("instance", "")
    changes = validated_settings(form)
    share, path = config_path(name)
    lock_fd = os.open(os.path.join(share, ".forgejo-instances.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        if lock_fd != 9:
            os.dup2(lock_fd, 9)
            os.close(lock_fd)
            lock_fd = 9
        with open(path, encoding="utf-8", newline="") as stream:
            original = stream.read()
        if not hmac.compare_digest(
            hashlib.sha256(original.encode()).hexdigest(), form.get("config_hash", "")
        ):
            raise UserError("설정이 변경됐습니다. 다시 확인하세요.")
        updated = update_server(original, changes)
        env = {"INSTANCE_LOCK_HELD": "1"}
        status = subprocess.run(
            [CONTROL, "status", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": ROOT + "/var", **env},
            pass_fds=(lock_fd,),
            check=False,
            timeout=30,
        )
        if status.returncode not in (0, 3):
            raise UserError("인스턴스 상태를 확인할 수 없습니다.", "500 Internal Server Error")
        running = status.returncode == 0
        if running:
            run_control(["volatile-stop", name], env, (lock_fd,))
        try:
            atomic_config(path, updated)
            if running:
                run_control(["volatile-start", name], env, (lock_fd,))
        except (OSError, RuntimeError, UserError, subprocess.SubprocessError) as error:
            try:
                if running:
                    run_control(["volatile-stop", name], env, (lock_fd,))
                atomic_config(path, original)
                if running:
                    run_control(["volatile-start", name], env, (lock_fd,))
            except (OSError, RuntimeError, UserError, subprocess.SubprocessError) as rollback_error:
                raise UserError(
                    "설정 복원 또는 기존 인스턴스 재시작에 실패했습니다.",
                    "500 Internal Server Error",
                ) from rollback_error
            raise UserError(
                "새 설정을 적용하지 못해 이전 설정을 복원했습니다.", "500 Internal Server Error"
            ) from error
    finally:
        os.close(lock_fd)


def page(token, message="", preview=None):
    safe = html.escape
    result = run_control(["list"])
    rows = []
    for name in result.splitlines():
        if not name:
            continue
        status = subprocess.run(
            [CONTROL, "status", name],
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": ROOT + "/var"},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
        state = {0: "실행 중", 3: "중지됨"}.get(status.returncode, "상태 확인 실패")
        rows.append(
            "<li><strong>"
            + safe(name)
            + "</strong> · "
            + safe(state)
            + '<form method="post"><input type="hidden" name="token" value="'
            + safe(token)
            + '">'
            + '<input type="hidden" name="instance" value="'
            + safe(name)
            + '">'
            + '<button name="action" value="start">시작</button> '
            '<button name="action" value="stop">중지</button></form></li>'
        )
    body = """<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Forgejo 인스턴스</title><style>
body{font:16px system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem;color:#172033}
fieldset{border:1px solid #cbd5e1;border-radius:.5rem;margin:1rem 0;padding:1rem}
label{display:block;margin:.7rem 0}
input,select{display:block;padding:.5rem;max-width:100%;width:24rem}
button{padding:.5rem .9rem}li{padding:.5rem}li form{display:inline;margin-left:1rem}
</style><h1>Forgejo 인스턴스</h1>"""
    if message:
        body += '<p role="status">' + safe(message) + "</p>"
    body += "<ul>" + "".join(rows) + "</ul>"
    if preview:
        name, changes, config_hash, port, previous = preview
        body += "<fieldset><legend>변경 내용 확인</legend><p>인스턴스 " + safe(name) + "</p><ul>"
        body += "".join(
            "<li>"
            + safe(key)
            + ": "
            + safe(previous.get(key, "(기본값)"))
            + " → "
            + safe(value)
            + "</li>"
            for key, value in changes.items()
        )
        body += (
            '</ul><form method="post"><input type="hidden" name="token" value="'
            + safe(token)
            + '">'
        )
        body += '<input type="hidden" name="instance" value="' + safe(name) + '">'
        body += (
            '<input type="hidden" name="root_url" value="'
            + safe(changes["ROOT_URL"], quote=True)
            + '">'
        )
        body += (
            '<input type="hidden" name="bind" value="'
            + safe(changes["HTTP_ADDR"], quote=True)
            + '">'
        )
        body += '<input type="hidden" name="config_hash" value="' + safe(config_hash) + '">'
        body += '<button name="action" value="apply">설정 적용</button></form></fieldset>'
        target = "127.0.0.1" if changes["HTTP_ADDR"] == "127.0.0.1" else "<NAS 주소>"
        body += (
            "<p>DSM 리버스 프록시 대상은 HTTP "
            + safe(target)
            + ":"
            + safe(port)
            + "입니다. 원본에는 외부 URL의 호스트와 포트를 지정하세요.</p>"
        )
        if changes["HTTP_ADDR"] == "0.0.0.0":
            body += "<p>0.0.0.0은 NAS의 모든 IPv4 네트워크 인터페이스에서 접속을 받습니다.</p>"
        body += (
            "<p>Nginx 예시</p><pre>"
            + safe(
                "location / {\n    proxy_pass http://"
                + target
                + ":"
                + port
                + ";\n    proxy_set_header Host $host;\n"
                "    proxy_http_version 1.1;\n"
                "    proxy_set_header Upgrade $http_upgrade;\n"
                '    proxy_set_header Connection "upgrade";\n'
                "    proxy_set_header X-Real-IP $remote_addr;\n"
                "    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
                "    proxy_set_header X-Forwarded-Proto $scheme;\n}"
            )
            + "</pre>"
        )
        body += (
            "<p>Caddy 예시</p><pre>"
            + safe(
                urllib.parse.urlsplit(changes["ROOT_URL"]).netloc
                + " {\n    reverse_proxy "
                + target
                + ":"
                + port
                + "\n}"
            )
            + "</pre>"
        )
    options = "".join(
        '<option value="' + safe(name, quote=True) + '">' + safe(name) + "</option>"
        for name in result.splitlines()
        if name
    )
    body += (
        '''<form method="post"><fieldset><legend>외부 주소와 프록시</legend>
<input type="hidden" name="token" value="'''
        + safe(token)
        + """">
<input type="hidden" name="action" value="preview">
<label>인스턴스 <select name="instance">"""
        + options
        + """</select></label>
<label>외부 URL <input type="url" name="root_url" required></label>
<label>접속 방식 <select name="bind"><option value="127.0.0.1">같은 NAS의 프록시</option>
<option value="0.0.0.0">외부 프록시 또는 직접 접속</option></select></label>
<p>프록시 대상은 선택한 인스턴스의 HTTP 포트입니다.
같은 NAS의 프록시는 127.0.0.1을 사용하고, 외부 프록시는 NAS 주소를 사용하세요.</p>
<button>변경 내용 확인</button></fieldset></form>"""
    )
    body += (
        '''<form method="post"><fieldset><legend>인스턴스 추가</legend>
<input type="hidden" name="token" value="'''
        + safe(token)
        + """">
<input type="hidden" name="action" value="create">
<label>이름 <input name="instance" required pattern="[a-z][a-z0-9-]*"></label>
<label>HTTP 포트 <input name="http_port" type="number" min="1" max="65535" required></label>
<label>SSH 포트 <input name="ssh_port" type="number" min="1" max="65535" required></label>
<label>외부 URL <input name="root_url" type="url" required></label>
<label>접속 방식 <select name="bind"><option value="127.0.0.1">같은 NAS의 프록시</option>
<option value="0.0.0.0">외부 프록시 또는 직접 접속</option></select></label>
<label>데이터베이스 <select name="db_type"><option value="sqlite3">SQLite</option>
<option value="postgres">PostgreSQL</option></select></label>
<label>PostgreSQL 호스트 <input name="db_host" value="127.0.0.1"></label>
<label>PostgreSQL 포트 <input name="db_port" value="5433"></label>
<label>PostgreSQL DB 이름 <input name="db_name"></label>
<label>PostgreSQL 사용자 <input name="db_user"></label>
<label>PostgreSQL 비밀번호 <input name="db_password" type="password"></label>
<label>관리자 이름 <input name="admin_user" required></label>
<label>관리자 이메일 <input name="admin_email" type="email" required></label>
<label>관리자 비밀번호 <input name="admin_password" type="password" minlength="10" required></label>
<button>추가</button></fieldset></form></html>"""
    )
    return body


def main():
    user = authenticated_admin()
    cookies = cookie_values()
    session = session_value(cookies)
    method = os.environ.get("REQUEST_METHOD", "")
    message = ""
    preview = None
    if method == "POST":
        check_origin()
        form = read_form()
        token = form.get("token", "")
        if (
            TOKEN_COOKIE not in cookies
            or not hmac.compare_digest(token, cookies[TOKEN_COOKIE].value)
            or not check_token(token, user, session)
        ):
            raise UserError("요청 인증이 만료됐습니다. 화면을 새로고침하세요.", "403 Forbidden")
        action = form.get("action", "")
        name = form.get("instance", "")
        if action in ("start", "stop"):
            run_control([action, name])
            message = "요청을 완료했습니다."
        elif action == "create":
            changes = validated_settings(form)
            fields = {
                "INSTANCE_HTTP_PORT": "http_port",
                "INSTANCE_SSH_PORT": "ssh_port",
                "INSTANCE_ROOT_URL": "root_url",
                "INSTANCE_BIND": "bind",
                "wizard_db_type": "db_type",
                "wizard_db_host": "db_host",
                "wizard_db_port": "db_port",
                "wizard_db_name": "db_name",
                "wizard_db_user": "db_user",
                "wizard_db_password": "db_password",
                "wizard_admin_username": "admin_user",
                "wizard_admin_email": "admin_email",
                "wizard_admin_password": "admin_password",
            }
            environment = {key: form.get(value, "") for key, value in fields.items()}
            environment["INSTANCE_ROOT_URL"] = changes["ROOT_URL"]
            run_control(["create", name], environment)
            message = "인스턴스를 추가했습니다."
        elif action == "preview":
            changes = validated_settings(form)
            _, path = config_path(name)
            with open(path, encoding="utf-8", newline="") as stream:
                current = stream.read()
            update_server(current, changes)
            previous = server_values(current)
            port = previous.get("HTTP_PORT", "")
            if not port.isdecimal() or not 1 <= int(port) <= 65535:
                raise UserError("인스턴스 HTTP 포트를 확인할 수 없습니다.")
            preview = (name, changes, hashlib.sha256(current.encode()).hexdigest(), port, previous)
        elif action == "apply":
            apply_settings(form)
            message = "설정을 적용했습니다."
        else:
            raise UserError("지원하지 않는 요청입니다.")
    elif method != "GET":
        raise UserError("지원하지 않는 요청 방식입니다.")
    token = make_token(user, session)
    cookie = (
        TOKEN_COOKIE
        + "="
        + token
        + "; Path=/webman/3rdparty/"
        + PACKAGE
        + "/; HttpOnly; SameSite=Strict"
    )
    if os.environ.get("HTTPS", "").lower() in ("on", "1"):
        cookie += "; Secure"
    response("200 OK", page(token, message, preview), ["Set-Cookie: " + cookie])


try:
    main()
except UserError as error:
    response(
        error.status,
        "<h1>요청을 처리할 수 없습니다</h1><p>" + html.escape(str(error)) + "</p>",
    )
except (KeyError, ValueError, http.cookies.CookieError):
    response("400 Bad Request", "<h1>입력을 확인하세요</h1><p>입력 형식이 올바르지 않습니다.</p>")
except (OSError, RuntimeError, subprocess.SubprocessError):
    response(
        "500 Internal Server Error",
        "<h1>요청을 처리할 수 없습니다</h1><p>패키지 상태와 로그를 확인하세요.</p>",
    )
