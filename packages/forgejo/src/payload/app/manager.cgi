#!/usr/bin/python3 -I
"""DSM administrator interface for Forgejo instance management."""

import contextlib
import fcntl
import grp
import hashlib
import hmac
import html
import http.cookies
import ipaddress
import json
import os
import pwd
import re
import secrets
import socket
import subprocess
import sys
import syslog
import time
import urllib.parse
from string import Template

PACKAGE = "@PKG_ID@"
ROOT = "/var/packages/" + PACKAGE
CONTROL = ROOT + "/scripts/instancectl"
TOKEN_COOKIE = "forgejo_manager_csrf"
MAX_BODY = 16384
RESERVED_NAMES = (
    "api", "metrics", "v2", "assets", "attachments", "avatar", "avatars",
    "repo-avatars", "captcha", "login", "org", "repo", "user", "admin",
    "explore", "issues", "pulls", "milestones", "notifications", "report_abuse",
    "favicon.ico", "manifest.json", "robots.txt", "sitemap.xml", "ssh_info",
    "swagger.v1.json", "ghost", "gitea-actions", "forgejo-actions", "actor",
)
RESERVED_SUFFIXES = ("keys", "gpg", "rss", "atom", "png")


def case_insensitive_pattern(value):
    return "".join(
        "[" + char.lower() + char.upper() + "]"
        if char.isalpha()
        else "[.]" if char == "." else char
        for char in value
    )


ADMIN_NAME_PATTERN = (
    "(?!(?:" + "|".join(map(case_insensitive_pattern, RESERVED_NAMES)) + ")$)"
    "(?!.*[.](?:" + "|".join(map(case_insensitive_pattern, RESERVED_SUFFIXES)) + ")$)"
    r"(?!.*[._\-]{2})[A-Za-z0-9](?:[A-Za-z0-9._\-]{0,38}[A-Za-z0-9])?"
)
def diagnostic(event):
    # Only caller-supplied stage names, status codes and numeric IDs go to syslog.
    syslog.syslog(syslog.LOG_NOTICE, "pid=%d %s" % (os.getpid(), event))


syslog.openlog(PACKAGE + "-manager", facility=syslog.LOG_USER)
diagnostic("stage=entry euid=%d web=%d" % (os.geteuid(), "REQUEST_METHOD" in os.environ))
sys.path.insert(0, ROOT + "/target/lib")
import channel_layout  # noqa: E402
import domain_connection  # noqa: E402
import admin_accounts  # noqa: E402
import instance_settings as policy  # noqa: E402
import settings_store as store  # noqa: E402
import settings_ui  # noqa: E402
import valkey_link  # noqa: E402
import valkey_ui  # noqa: E402
import ops_status  # noqa: E402


class UserError(Exception):
    def __init__(self, message, status="400 Bad Request"):
        super().__init__(message)
        self.status = status


def shared_folder():
    try:
        return str(channel_layout.channel_root())
    except (OSError, ValueError):
        raise UserError("공유 폴더를 확인할 수 없습니다.", "500 Internal Server Error") from None


def response(status, body, headers=()):
    diagnostic("stage=response status=" + status.split()[0])
    # DSM replaces HTTP error bodies. For the same-origin JS client, send a
    # successfully delivered error view; the rejected operation never runs.
    if status[0] in "45" and os.environ.get("HTTP_X_FORGEJO_VIEW") == "manager":
        print("Status: 200 OK")
        print("X-Forgejo-Error: " + status.split()[0])
    else:
        print("Status: " + status)
    print("Content-Type: text/html; charset=utf-8")
    print("Cache-Control: no-store")
    print("X-Forgejo-Manager: 1")
    print("X-Content-Type-Options: nosniff")
    print(
        "Content-Security-Policy: default-src 'none'; style-src 'self'; "
        "form-action 'self'; frame-ancestors 'self'"
    )
    for header in headers:
        print(header)
    print()
    print(body)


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
    path = shared_folder() + "/instances/primary/custom/conf/manager-csrf-key"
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
    if fetch_site not in ("", "same-origin") or os.environ.get("HTTP_X_FORGEJO_VIEW") != "manager":
        raise UserError("같은 DSM 주소에서 관리자 화면을 다시 여세요.", "403 Forbidden")
    page_origin = canonical_origin(os.environ.get("HTTP_X_FORGEJO_ORIGIN", ""))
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


def run_control(args, environment=None, pass_fds=()):
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": ROOT + "/var",
           "INSTANCE_LOCK_NOWAIT": "1"}
    if environment:
        env.update(environment)
    result = subprocess.run(
        [CONTROL, *args],
        env=env,
        capture_output=True,
        # Only the detached create worker may outlive a CGI request.
        timeout=None if args[0] == "create" else 120,
        check=False,
        pass_fds=pass_fds,
    )
    if result.returncode:
        action = args[0]
        diagnostics = result.stderr.decode("utf-8", "replace")
        known = {
            "instance state is busy": "다른 인스턴스 작업이 진행 중입니다. 완료 후 다시 시도하세요.",
            "cannot select a compatible PostgreSQL client": "DB 연결과 호환되는 PostgreSQL 런타임을 확인하세요.",
            "cannot verify PostgreSQL readiness": (
                "PostgreSQL 실행 상태와 주소·포트·인증 정보, 원격 서버의 TLS 인증서를 확인하세요."
            ),
            "use a dedicated application database": "관리용 DB 대신 새 전용 DB를 선택하세요.",
            "use a dedicated non-superuser": "슈퍼유저 대신 전용 앱 계정을 입력하세요.",
            "Forgejo requires a UTF8": "UTF8 인코딩으로 만든 DB를 선택하세요.",
            "PostgreSQL is read-only": "쓰기 가능한 기본 PostgreSQL 서버를 선택하세요.",
            "set public as the current schema": (
                "기본 스키마를 public으로 설정하고 앱 역할의 USAGE·CREATE 권한을 확인하세요."
            ),
            "unexpected PostgreSQL readiness result": "DB 사전 점검 결과를 확인할 수 없습니다.",
            "database migration failed": "DB 마이그레이션에 실패했습니다.",
            "cannot create administrator": "DB 마이그레이션 후 관리자 계정 생성에 실패했습니다.",
            "cannot install domain connection settings": "도메인 설정을 저장하지 못했습니다.",
            "PostgreSQL database is not empty": "빈 PostgreSQL 데이터베이스가 필요합니다.",
            "install scripton-postgresql before selecting PostgreSQL": (
                "PostgreSQL 패키지(scripton-postgresql)를 먼저 설치하세요."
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
            "administrator username": "관리자 이름과 예약 이름 목록을 확인하세요. 예: siteadmin.",
        }
        detail = next((value for key, value in known.items() if "error: " + key in diagnostics), "")
        reserved_port = re.search(r"error: port ([0-9]{1,5}) is already configured by ", diagnostics)
        unavailable_port = re.search(
            r"error: (HTTP|SSH) 포트 ([0-9]{1,5})를 사용할 수 없습니다", diagnostics
        )
        if not detail and reserved_port:
            detail = "포트 " + reserved_port.group(1) + "은 다른 인스턴스에서 예약되어 있습니다."
        if not detail and unavailable_port:
            detail = (unavailable_port.group(1) + " 포트 " + unavailable_port.group(2)
                      + "를 사용할 수 없습니다. 다른 포트를 선택하세요.")
        if not detail:
            detail = "패키지 상태와 입력값을 확인하세요."
        if action == "create":
            if "error: instance creation failed before data was created" in diagnostics:
                detail += " 빈 작업 폴더를 정리했습니다. 입력값을 수정한 뒤 같은 이름으로 다시 시도하세요."
            elif "error: instance creation failed; retained" in diagnostics:
                detail += (
                    " 작업 폴더를 보존했습니다. DB가 일부 변경됐을 수 있습니다. "
                    "기존 폴더와 DB를 점검하고 새로 설치할 때는 다른 이름과 빈 DB를 사용하세요."
                )
        raise UserError(
            "인스턴스 " + action + " 명령이 실패했습니다. " + detail,
            "500 Internal Server Error",
        )
    return result.stdout.decode("utf-8", "replace")


CREATE_STATE = ROOT + "/var/instance-create.json"


def publish_creation(state, name, message):
    # Never persist the form, credentials, command output or DSM session.
    temporary = CREATE_STATE + "." + secrets.token_hex(12)
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump([state, name, message], stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, CREATE_STATE)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def creation_status():
    with open(CREATE_STATE + ".lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            running = True
        else:
            running = False
        try:
            with open(CREATE_STATE, encoding="utf-8") as stream:
                state, name, message = json.load(stream)
        except FileNotFoundError:
            if running:
                return "running", "인스턴스 생성 준비 중입니다."
            return "none", ""
        if running:
            return "running", name + " 생성 중입니다. DB 준비에 몇 분이 걸릴 수 있습니다."
        if state not in ("completed", "failed"):
            return "interrupted", name + " 생성 중단. 다시 제출하기 전에 목록과 DB를 확인하세요."
        return state, name + " · " + message


def creation_notice():
    state, message = creation_status()
    if state == "none":
        return ""
    return '<p role="status" data-create-state="' + state + '">' + html.escape(message) + '</p>'


def start_creation(name, environment):
    if (len(name) > 40 or name == "primary"
            or not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", name)):
        raise UserError("인스턴스 이름을 확인하세요.")
    # A single current job mirrors the package-wide mutation lock. The child
    # inherits this open file description; closing the CGI copy does not unlock it.
    with open(CREATE_STATE + ".lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise UserError("이미 생성 중입니다. 목록에서 진행 상황을 확인하세요.") from error
        publish_creation("running", name, "")
        if os.fork():
            return
        try:
            os.setsid()
            with open(os.devnull, "r+b") as null:
                for fd in (0, 1, 2):
                    os.dup2(null.fileno(), fd)
            os.environ.clear()
            diagnostic("stage=create-start")
            try:
                run_control(["create", name], environment, (lock.fileno(),))
            except UserError as error:
                publish_creation("failed", name, str(error))
                diagnostic("stage=create-failed")
            else:
                publish_creation("completed", name, "생성 완료. 목록에서 시작을 누르세요.")
                diagnostic("stage=create-completed")
        finally:
            # An unexpected exit leaves a running record without a lock, so a
            # subsequent status request reports interruption, never success.
            os._exit(0)


def config_path(name):
    names = run_control(["list"]).splitlines()
    if name not in names:
        raise UserError("인스턴스를 찾을 수 없습니다.")
    share = shared_folder()
    return share, instance_config(share, name)


def instance_config(share, name):
    if name != "primary" and not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise UserError("인스턴스 이름이 올바르지 않습니다.")
    relative = "instances/" + name + "/custom/conf/app.ini"
    return os.path.join(share, relative)


def work_path(config):
    return os.path.dirname(os.path.dirname(os.path.dirname(config)))


def acquire_manager_lock(descriptor):
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        raise UserError("다른 인스턴스 작업이 진행 중입니다. 완료 후 다시 시도하세요.",
                        "409 Conflict") from error


@contextlib.contextmanager
def instance_lock(share):
    descriptor = os.open(
        os.path.join(share, ".forgejo-instances.lock"), os.O_CREAT | os.O_RDWR, 0o600
    )
    try:
        acquire_manager_lock(descriptor)
        yield descriptor
    finally:
        os.close(descriptor)


def domain_action(action, name, form):
    share, path = config_path(name)
    work = work_path(path)
    with instance_lock(share):
        with open(path, encoding="utf-8", newline="") as stream:
            digest = hashlib.sha256(stream.read().encode()).hexdigest()
        if action == "domain-configure":
            public = domain_connection.normalize_host(form.get("public_host", ""))
            ddns = domain_connection.normalize_host(form.get("ddns_host", ""))
            domain_connection.ensure_unique(share, work, public)
            domain_connection.init_pending(work, public, ddns)
            return "도메인 설정을 저장했습니다. DNS와 프록시를 확인하세요."
        state = domain_connection.load_state(work)
        if state.get("mode") != "ddns":
            raise UserError("먼저 공개 도메인과 DDNS 이름을 저장하세요.")
        public = state["public_host"]
        ddns = state["ddns_host"]
        if action == "domain-dns":
            status, detail = domain_connection.dns_status(public, ddns)
            domain_connection.record_dns(work, status, detail)
            return "DNS " + status + " — " + detail
        if action == "domain-challenge":
            status, detail = domain_connection.dns_status(public, ddns)
            domain_connection.record_dns(work, status, detail)
            if status != "matched":
                raise UserError("DNS " + status + " — " + detail)
            domain_connection.ensure_unique(share, work, public)
            domain_connection.issue_challenge(work, public, digest)
            return "외부 연결 확인 주소를 만들었습니다. 모바일 데이터에서 열어 코드를 입력하세요."
        if action == "domain-confirm":
            if not domain_connection.confirm_challenge(work, public, digest, form.get("code", "")):
                raise UserError("확인 코드가 틀렸거나 만료됐습니다. 새 확인 주소를 만드세요.")
            return "외부 연결을 사용자가 확인했습니다. 설정 변경을 검토하고 적용하세요."
        raise UserError("지원하지 않는 요청입니다.")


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


def private_proxy_host(parsed):
    try:
        host = domain_connection.normalize_host(parsed.hostname)
        if parsed.scheme != "https" or host != parsed.hostname:
            raise ValueError
        addresses = {
            ipaddress.ip_address(info[4][0])
            for info in socket.getaddrinfo(host + ".", None, type=socket.SOCK_STREAM)
        }
    except (ValueError, OSError) as error:
        raise UserError("HTTPS 도메인과 NAS의 사설 DNS 응답을 확인하세요.") from error
    networks = tuple(ipaddress.ip_network(cidr) for cidr in (
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"
    ))
    if not addresses or not all(any(ip in net for net in networks) for ip in addresses):
        raise UserError("프록시 도메인의 모든 주소가 사설망 주소여야 합니다.")
    return host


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
    changes = {
        "ROOT_URL": url if url.endswith("/") else url + "/",
        "DOMAIN": parsed.hostname,
        "HTTP_ADDR": form["bind"],
    }
    if form.get("private_proxy") == "1":
        if form["bind"] != "0.0.0.0":
            raise UserError("사설 DNS 연결에는 다른 장비의 프록시를 선택하세요.")
        changes["DOMAIN"] = private_proxy_host(parsed)
    if form.get("sync_ssh") == "1":
        changes["SSH_DOMAIN"] = parsed.hostname
    return changes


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


def settings_plan(name, path, original, form):
    digest = hashlib.sha256(original.encode()).hexdigest()
    if not hmac.compare_digest(digest, form.get("config_hash", "")):
        raise UserError("설정이 변경됐습니다. 다시 확인하세요.", "409 Conflict")
    previous = store.current(original)
    records = store.history(path)
    proposed = store.propose(form, previous, records)
    updated = store.rewrite(original, proposed)
    if updated == original:
        raise UserError("변경할 설정이 없습니다.")
    private = form.get("private_proxy") == "1"
    if private:
        if proposed["HTTP_ADDR"] != "0.0.0.0":
            raise UserError("사설 DNS 연결에는 다른 장비의 프록시를 선택하세요.")
        private_proxy_host(urllib.parse.urlsplit(proposed["ROOT_URL"]))
    restore_id = form["restore_id"] if form["mode"] == "restore" else ""
    data = json.dumps(["settings", name, digest, updated, private, restore_id]).encode()
    proof = hmac.new(token_secret(), data, hashlib.sha256).hexdigest()
    return updated, previous, records, (proposed, restore_id, proof, private)


def settings_controls(name, token, path, original, preview):
    active = preview and preview[0] == name
    section = '<details class="instance-settings"' + (" open" if active else "")
    section += '><summary>app.ini 설정 편집 및 변경 이력</summary>'
    try:
        digest = hashlib.sha256(original.encode()).hexdigest()
        if active and preview[1] != digest:
            raise store.SettingsError("설정이 변경됐습니다. 다시 확인하세요.")
        section += settings_ui.render(
            token, name, digest, store.current(original), store.history(path),
            preview[2] if active else None,
        )
    except (OSError, ValueError) as error:
        detail = (str(error) if isinstance(error, store.SettingsError)
                  else "설정 또는 이력 파일을 확인하세요.")
        section += '<p role="alert">' + html.escape(detail) + '</p>'
    return section + "</details>"


def apply_settings(form):
    name = form.get("instance", "")
    share, path = config_path(name)
    lock_fd = os.open(os.path.join(share, ".forgejo-instances.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        acquire_manager_lock(lock_fd)
        if lock_fd != 9:
            os.dup2(lock_fd, 9)
            os.close(lock_fd)
            lock_fd = 9
        if name != "primary":
            marker = os.path.join(work_path(path), ".registered")
            if os.path.islink(marker) or not os.path.isfile(marker):
                raise UserError("인스턴스를 찾을 수 없습니다.")
        with open(path, encoding="utf-8", newline="") as stream:
            original = stream.read()
        if not hmac.compare_digest(
            hashlib.sha256(original.encode()).hexdigest(), form.get("config_hash", "")
        ):
            raise UserError("설정이 변경됐습니다. 다시 확인하세요.")
        digest = hashlib.sha256(original.encode()).hexdigest()
        work = work_path(path)
        domain = domain_connection.load_state(work)
        if form["action"] == "settings-apply":
            updated, previous, records, plan = settings_plan(name, path, original, form)
            changes, _, proof, _ = plan
            if not hmac.compare_digest(proof, form.get("settings_proof", "")):
                raise UserError("미리본 설정과 다릅니다. 다시 확인하세요.")
        else:
            changes = validated_settings(form)
            updated = update_server(original, changes)
            previous = store.current(original)
            records = store.history(path)
        backup_data = store.prepare_backup(records, previous)
        hostname = urllib.parse.urlsplit(changes["ROOT_URL"]).hostname
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            if "." in hostname:
                domain_connection.ensure_unique(share, work, hostname)
                old_root = server_values(original).get("ROOT_URL", "")
                old_host = urllib.parse.urlsplit(old_root).hostname or ""
                local_suffix = hostname.endswith(
                    (".local", ".internal", ".localhost", ".home.arpa")
                )
                if (
                    domain.get("mode") != "ddns"
                    and form.get("private_proxy") != "1"
                    and not local_suffix
                    and hostname.lower() != old_host.lower()
                ):
                    raise UserError(
                        "새 공개 도메인은 인스턴스의 도메인 연결에서 확인한 뒤 적용하세요."
                    ) from None
        network_changed = any(
            changes[key] != previous[key] for key in ("ROOT_URL", "HTTP_ADDR", "DOMAIN")
        )
        verify_domain = domain.get("mode") == "ddns" and (
            network_changed or form["action"] == "apply"
        )
        if verify_domain:
            public = domain["public_host"]
            if (
                changes["ROOT_URL"] != "https://" + public + "/"
                or changes["HTTP_ADDR"] != "127.0.0.1"
            ):
                raise UserError("준비 중인 도메인과 로컬 프록시 주소로만 적용할 수 있습니다.")
            domain_connection.ensure_unique(share, work, public)
            if not domain_connection.is_confirmed(work, public, digest):
                raise UserError("현재 설정에서 외부 연결을 먼저 확인하세요.")
            dns_status, detail = domain_connection.dns_status(public, domain["ddns_host"])
            domain_connection.record_dns(work, dns_status, detail)
            if dns_status != "matched":
                raise UserError("DNS " + dns_status + " — " + detail)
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
        written = False
        if running:
            run_control(["volatile-stop", name], env, (lock_fd,))
        try:
            with open(path, encoding="utf-8", newline="") as stream:
                if stream.read() != original:
                    raise UserError("외부에서 설정이 변경되어 저장하지 않았습니다.")
            if backup_data is not None:
                atomic_config(path + ".manager-history", backup_data)
            atomic_config(path, updated)
            written = True
            if running:
                run_control(["volatile-start", name], env, (lock_fd,))
            if verify_domain:
                domain_connection.mark_applied(
                    work, public, digest, hashlib.sha256(updated.encode()).hexdigest()
                )
        except (OSError, RuntimeError, UserError, ValueError, subprocess.SubprocessError) as error:
            try:
                if running:
                    run_control(["volatile-stop", name], env, (lock_fd,))
                if written:
                    with open(path, encoding="utf-8", newline="") as stream:
                        if stream.read() != updated:
                            raise UserError("외부 변경이 있어 자동 복원을 중단했습니다.")
                    atomic_config(path, original)
                if running:
                    run_control(["volatile-start", name], env, (lock_fd,))
            except (OSError, RuntimeError, UserError, subprocess.SubprocessError) as rollback_error:
                raise UserError(
                    "설정 복원 또는 기존 인스턴스 재시작에 실패했습니다.",
                    "500 Internal Server Error",
                ) from rollback_error
            if not written and isinstance(error, UserError):
                raise error
            raise UserError(
                "새 설정을 적용하지 못해 이전 설정을 복원했습니다.", "500 Internal Server Error"
            ) from error
    finally:
        os.close(lock_fd)


def admin_controls(name, token, config, work):
    safe = html.escape
    try:
        admins = admin_accounts.list_admins(ROOT, config, work)
    except (admin_accounts.AdminError, UnicodeError) as error:
        return ('<fieldset><legend>' + safe(name) + ' 관리자 계정</legend><p>'
                + safe(str(error)) + '</p></fieldset>')
    if not admins:
        return ('<fieldset><legend>' + safe(name) + ' 관리자 계정</legend>'
                '<p>이 인스턴스에 관리자 계정이 없습니다.</p></fieldset>')
    options = ''.join(
        '<option value="' + safe(item["name"], quote=True) + '">'
        + safe(item["name"]) + ' · ' + safe(item["email"])
        + (' (비활성)' if not item["active"] else '') + '</option>'
        for item in admins
    )
    return (
        '<fieldset><legend>' + safe(name) + ' 관리자 계정</legend>'
        '<form method="post"><input type="hidden" name="token" value="'
        + safe(token, quote=True) + '"><input type="hidden" name="instance" value="'
        + safe(name, quote=True) + '"><input type="hidden" name="action" value="admin-password">'
        '<label>관리자 계정 <select name="admin_account">' + options + '</select></label>'
        '<label>임시 비밀번호 <input name="new_password" type="password" minlength="10" '
        'autocomplete="new-password" required></label>'
        '<label>임시 비밀번호 확인 <input name="confirm_password" type="password" minlength="10" '
        'autocomplete="new-password" required></label>'
        '<p>변경 후 해당 관리자는 Forgejo 로그인 시 비밀번호를 다시 설정해야 합니다. '
        '명령 실행 중 임시 비밀번호가 NAS의 로컬 프로세스 목록에 잠시 보일 수 있습니다.</p>'
        '<button>임시 비밀번호 설정</button></form></fieldset>'
    )


def render_preview(preview, token):
    safe = html.escape
    body = ""
    name, changes, config_hash, port, previous, private_proxy = preview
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
    if private_proxy:
        body += '<input type="hidden" name="private_proxy" value="1">'
    if "SSH_DOMAIN" in changes:
        body += '<input type="hidden" name="sync_ssh" value="1">'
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
    return body


def port_change_plan(original, form):
    values = server_values(original)
    ports = []
    for key in ("http_port", "ssh_port"):
        value = form.get(key, "")
        if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
            raise UserError("HTTP와 SSH 포트는 1~65535 사이의 정수여야 합니다.")
        ports.append(int(value))
    if ports[0] == ports[1]:
        raise UserError("HTTP와 SSH에는 서로 다른 포트를 선택하세요.")
    try:
        old_http = int(values["HTTP_PORT"])
        old_ssh = int(values["SSH_LISTEN_PORT"])
        if not 1 <= old_http <= 65535 or not 1 <= old_ssh <= 65535:
            raise ValueError("invalid configured port")
    except (KeyError, ValueError) as error:
        raise UserError("현재 인스턴스의 수신 포트를 확인할 수 없습니다.") from error
    changes = {"HTTP_PORT": str(ports[0]), "SSH_LISTEN_PORT": str(ports[1])}
    if values.get("SSH_PORT", "").isdigit() and int(values["SSH_PORT"]) == old_ssh:
        changes["SSH_PORT"] = str(ports[1])
    try:
        direct = store.direct_url(values, old_http, ports[0])
    except store.SettingsError as error:
        raise UserError(str(error)) from error
    if direct is not None:
        changes["ROOT_URL"] = direct
    return changes, old_http, old_ssh


def reserve_port_check(share, name, ports):
    root = os.path.join(share, "instances")
    configs = [("primary", instance_config(share, "primary"))]
    if os.path.islink(root):
        raise UserError("인스턴스 폴더가 심볼릭 링크입니다.")
    if os.path.exists(root):
        if not os.path.isdir(root):
            raise UserError("인스턴스 폴더를 확인할 수 없습니다.")
        for entry in os.scandir(root):
            if entry.name == "primary":
                continue
            marker = os.path.join(entry.path, ".registered")
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                continue
            if os.path.islink(marker) or not os.path.isfile(marker):
                continue
            configs.append((entry.name, instance_config(share, entry.name)))
    for other, config in configs:
        if other == name:
            continue
        try:
            with open(config, encoding="utf-8", newline="") as stream:
                values = server_values(stream.read())
            used = [int(values[key]) for key in ("HTTP_PORT", "SSH_LISTEN_PORT")]
            if any(not 1 <= value <= 65535 for value in used):
                raise ValueError("invalid port")
        except (OSError, KeyError, ValueError) as error:
            raise UserError("다른 인스턴스의 포트 설정을 확인할 수 없습니다.") from error
        for port in ports:
            if port in used:
                raise UserError("포트 " + str(port) + "은 다른 인스턴스에서 예약되어 있습니다.")


def probe_ports(ports):
    with contextlib.ExitStack() as stack:
        for port in ports:
            sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("0.0.0.0", port))
                sock.listen(1)
            except OSError as error:
                raise UserError("포트 " + str(port) + "를 사용할 수 없습니다. 다른 포트를 선택하세요.") from error


def policy_inputs(values):
    fields = []
    for field in policy.schema():
        key = field["key"]
        name = policy.PREFIX + key
        value = values[key]
        if field["options"]:
            choices = "".join(
                '<option value="' + option + '"' + (" selected" if option == value else "")
                + ">" + label + "</option>" for option, label in field["options"].items()
            )
            control = '<select name="' + name + '">' + choices + '</select>'
        else:
            control = ('<input required maxlength="80" name="' + name
                       + '" value="' + html.escape(value, quote=True) + '">')
        fields.append("<label>" + field["label"] + " " + control + "</label>")
    return ('<div class="fields">' + "".join(fields) + '</div>'
            '<p>회원가입을 차단하면 관리자가 계정을 만듭니다. 비공개 강제는 신규 저장소에만 적용되며 기본 공개 범위보다 우선합니다.</p>')


def policy_request(form):
    try:
        return policy.submitted(form)
    except ValueError as error:
        raise UserError(str(error)) from error


def policy_plan(name, original, form):
    if hashlib.sha256(original.encode()).hexdigest() != form.get("config_hash"):
        raise UserError("외부에서 설정이 변경됐습니다. 화면을 새로고침한 뒤 다시 검토하세요.", "409 Conflict")
    values = policy_request(form)
    try:
        updated = policy.update(original, values)
    except ValueError as error:
        raise UserError(str(error)) from error
    if original == updated:
        raise UserError("변경할 설정이 없습니다.")
    data = ("policy\0" + name + "\0" + form["config_hash"] + "\0" + updated).encode()
    proof = hmac.new(token_secret(), data, hashlib.sha256).hexdigest()
    return updated, values, proof


def policy_controls(name, token, config, preview):
    active = preview and preview[0] == name
    section = ('<details class="instance-policy"' + (" open" if active else "")
               + '><summary>서비스와 접근 정책</summary>')
    try:
        current = policy.read(config)
    except ValueError:
        return section + "<p>지원하지 않는 app.ini 형식입니다. 설정 파일을 확인하세요.</p></details>"
    digest = hashlib.sha256(config.encode()).hexdigest()
    if active and preview[1] != digest:
        raise UserError("미리보기 중 설정이 변경됐습니다. 새로고침하세요.", "409 Conflict")
    def hidden(key, value):
        return '<input type="hidden" name="' + key + '" value="' + html.escape(value, quote=True) + '">'
    header = ('<form method="post">' + hidden("token", token) + hidden("instance", name)
              + hidden("config_hash", digest))
    section += ('<p>현재 app.ini에 저장된 값입니다. 외부 변경은 새로고침으로 확인하고, 실행 중인 서비스에는 재시작 후 반영됩니다.</p>'
                + header + hidden("action", "policy-preview") + policy_inputs(current)
                + '<button>변경 미리보기</button></form>')
    if active:
        _, _, desired, proof = preview
        section += header + hidden("action", "policy-apply") + hidden("proof", proof)
        changes = []
        for field in policy.schema():
            key, options = field["key"], field["options"]
            section += hidden(policy.PREFIX + key, desired[key])
            if current[key] != desired[key]:
                before = options.get(current[key], current[key])
                after = options.get(desired[key], desired[key])
                changes.append("<li>" + field["label"] + " · " + html.escape(before)
                               + " → " + html.escape(after) + "</li>")
        section += ('<h3>적용할 변경</h3><ul>' + "".join(changes) + '</ul>'
                    '<p>직전 설정 한 개를 보관합니다. 실행 중이면 잠시 중단 후 재시작합니다. 중지 상태는 유지합니다.</p>'
                    '<button>미리본 변경 적용</button></form>')
    return section + "</details>"


def release_old_link(original, updated, name):
    try:
        valkey_link.release_previous(original, updated, name)
    except (valkey_link.LinkError, OSError):
        return " 이전 전용 서버를 해제하지 못했습니다. Valkey Manager에서 확인하고 직접 중지하세요."
    return ""


def apply_instance_change(form, *, service=False):
    name = form.get("instance", "")
    share, path = config_path(name)
    lock_fd = os.open(os.path.join(share, ".forgejo-instances.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        acquire_manager_lock(lock_fd)
        if lock_fd != 9:
            os.dup2(lock_fd, 9)
            os.close(lock_fd)
            lock_fd = 9
        if name != "primary":
            marker = os.path.join(work_path(path), ".registered")
            if os.path.islink(marker) or not os.path.isfile(marker):
                raise UserError("인스턴스를 찾을 수 없습니다.")
        with open(path, encoding="utf-8", newline="") as stream:
            original = stream.read()
        retained_ports = set()
        backup_data = None
        valkey = form["action"] == "valkey-apply"
        if service:
            updated, desired, proof = policy_plan(name, original, form)
            if not hmac.compare_digest(proof.encode(), form.get("proof", "").encode()):
                raise UserError("설정 미리보기를 다시 확인하세요.")
            ports = []
            previous = policy.read(original)
            if any(previous[key] != desired[key] for key in ("registration", "signin")):
                backup_data = store.prepare_backup(store.history(path), store.current(original))
            if desired["ssh"] == "true" and previous["ssh"] == "false":
                ssh = server_values(original).get("SSH_LISTEN_PORT", "")
                if not ssh.isdecimal() or not 1 <= int(ssh) <= 65535:
                    raise UserError("SSH 수신 포트를 확인하세요.")
                ports = [int(ssh)]
                reserve_port_check(share, name, ports)
        elif valkey:
            if not hmac.compare_digest(hashlib.sha256(original.encode()).hexdigest(),
                                       form.get("config_hash", "")):
                raise UserError("설정이 변경됐습니다. Valkey 연결을 다시 확인하세요.",
                                "409 Conflict")
            if valkey_link.describe(original)["mode"] == "custom":
                raise UserError("직접 구성한 저장소 설정은 관리 화면에서 변경할 수 없습니다.")
            ports = []
        else:
            if not hmac.compare_digest(hashlib.sha256(original.encode()).hexdigest(),
                                       form.get("config_hash", "")):
                raise UserError("설정이 변경됐습니다. 포트 변경을 다시 검토하세요.")
            changes, old_http, old_ssh = port_change_plan(original, form)
            ports = [int(changes["HTTP_PORT"]), int(changes["SSH_LISTEN_PORT"])]
            if ports == [old_http, old_ssh]:
                return
            retained_ports = {old_http, old_ssh}
            reserve_port_check(share, name, ports)
            updated = update_server(original, changes)
            if updated == original:
                return
        env = {"INSTANCE_LOCK_HELD": "1"}
        status = subprocess.run(
            [CONTROL, "status", name],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": ROOT + "/var", **env},
            pass_fds=(lock_fd,), check=False, timeout=30,
        )
        if status.returncode not in (0, 3):
            raise UserError("인스턴스 상태를 확인할 수 없습니다.", "500 Internal Server Error")
        running = status.returncode == 0
        probe_ports([port for port in ports if not running or port not in retained_ports])
        if valkey:
            updated = valkey_link.configure(original, name, valkey_ui.fields(form))
            if updated == original:
                if valkey_link.describe(original)["mode"] == "auto":
                    return ""
                raise UserError("현재 연결 설정과 같습니다.")
        written = False
        stopped = False
        try:
            if service or valkey:
                atomic_config(path + ".manager-previous", original)
            if running:
                run_control(["volatile-stop", name], env, (lock_fd,))
                stopped = True
            probe_ports(ports)
            with open(path, encoding="utf-8", newline="") as stream:
                if stream.read() != original:
                    raise UserError("외부에서 설정이 변경되어 저장하지 않았습니다.")
            if service and backup_data is not None:
                atomic_config(path + ".manager-history", backup_data)
            atomic_config(path, updated)
            written = True
            if running:
                run_control(["volatile-start", name], env, (lock_fd,))
        except (OSError, UserError, subprocess.SubprocessError) as error:
            try:
                if stopped:
                    run_control(["volatile-stop", name], env, (lock_fd,))
                if written:
                    with open(path, encoding="utf-8", newline="") as stream:
                        if stream.read() != updated:
                            raise UserError("외부 변경이 있어 자동 복원을 중단했습니다.")
                    atomic_config(path, original)
                if stopped:
                    run_control(["volatile-start", name], env, (lock_fd,))
            except (OSError, UserError, subprocess.SubprocessError) as rollback_error:
                raise UserError("설정 또는 이전 인스턴스 실행 상태를 복원하지 못했습니다.",
                                "500 Internal Server Error") from rollback_error
            if valkey:
                with open(path, encoding="utf-8", newline="") as stream:
                    if stream.read() != original:
                        raise UserError("설정이 변경되어 Valkey 연결을 유지했습니다. 현재 설정을 확인하세요.")
                warning = release_old_link(updated, original, name)
                if warning:
                    raise UserError("기존 설정을 유지했습니다." + warning) from error
            if not written and isinstance(error, UserError):
                raise error
            raise UserError("변경에 실패해 기존 설정을 복원했습니다. " + str(error),
                            "500 Internal Server Error") from error
        if valkey:
            return release_old_link(original, updated, name)
    finally:
        os.close(lock_fd)


def render_port_controls(name, token, values, port_preview):
    safe = html.escape
    active = port_preview if port_preview and port_preview[0] == name else None
    http_port = active[1]["HTTP_PORT"] if active else values.get("HTTP_PORT", "")
    ssh_port = active[1]["SSH_LISTEN_PORT"] if active else values.get("SSH_LISTEN_PORT", "")
    opened = " open" if active else ""
    common = ('<input type="hidden" name="token" value="' + safe(token, quote=True)
              + '"><input type="hidden" name="instance" value="' + safe(name, quote=True) + '">')
    body = (
        '<details class="instance-ports-settings"' + opened + '><summary>HTTP·SSH 포트</summary>'
        '<fieldset><form method="post">' + common
        + '<input type="hidden" name="action" value="port-preview">'
        '<div class="fields"><label>HTTP 수신 포트 <input name="http_port" type="number" '
        'min="1" max="65535" required value="' + safe(http_port, quote=True) + '"></label>'
        '<label>SSH 수신 포트 <input name="ssh_port" type="number" min="1" max="65535" '
        'required value="' + safe(ssh_port, quote=True) + '"></label></div>'
        '<button>변경 내용 확인</button></form></fieldset>'
    )
    if active:
        _, changes, digest, previous = active
        body += '<fieldset><legend>포트 변경 확인</legend><ul>'
        for key, value in changes.items():
            body += ('<li>' + safe(key) + ': ' + safe(previous.get(key, "(기본값)"))
                     + ' → ' + safe(value) + '</li>')
        if "ROOT_URL" not in changes:
            body += ("<li>유지할 접속 URL: " + safe(previous.get("ROOT_URL", "(기본값)"))
                     + " · 접속 주소도 바뀌면 ‘외부 주소와 프록시’에서 수정하세요.</li>")
        if "SSH_PORT" not in changes:
            body += "<li>유지할 공개 SSH 포트: " + safe(previous.get("SSH_PORT", "(기본값)")) + "</li>"
        body += (
            '</ul><p>적용하면 실행 중인 인스턴스는 재시작하고 중지된 인스턴스는 중지 상태를 유지합니다.</p>'
            '<p>DSM 방화벽과 역방향 프록시의 대상 포트를 확인하세요. '
            'DDNS 연결은 포트를 바꾼 뒤 다시 확인해야 합니다.</p>'
            '<form method="post">' + common
            + '<input type="hidden" name="action" value="port-apply">'
            '<input type="hidden" name="http_port" value="' + safe(http_port, quote=True) + '">'
            '<input type="hidden" name="ssh_port" value="' + safe(ssh_port, quote=True) + '">'
            '<input type="hidden" name="config_hash" value="' + safe(digest, quote=True) + '">'
            '<button>포트 적용</button></form></fieldset>'
        )
    return body + '</details>'


def listening_ports():
    ports = set()
    complete = True
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(path, encoding="ascii") as stream:
                next(stream)
                for line in stream:
                    fields = line.split()
                    if len(fields) < 4:
                        raise ValueError("malformed socket data")
                    if fields[3] == "0A":
                        port = int(fields[1].rsplit(":", 1)[1], 16)
                        if not 1 <= port <= 65535:
                            raise ValueError("invalid socket port")
                        ports.add(port)
        except (OSError, UnicodeError, ValueError, IndexError, StopIteration):
            complete = False
    return ports, complete


def port_inventory(reservations):
    listening, complete = listening_ports()
    reserved = {port for _, _, port in reservations}
    all_ports = sorted(listening | reserved)
    data_ports = ",".join(str(port) for port in all_ports)
    lines = [
        "<li>" + html.escape(name) + " · " + html.escape(kind) + " "
        + str(port) + "</li>"
        for name, kind, port in reservations
    ]
    if not lines:
        lines.append("<li>확인된 예약 포트가 없습니다.</li>")
    listening_text = ", ".join(str(port) for port in sorted(listening)) or "없음"
    warning = ("" if complete else
               "<p>일부 수신 포트를 읽지 못했습니다. 생성 시 다시 확인합니다.</p>")
    return (
        '<details id="port-inventory" data-ports="' + data_ports
        + '" data-complete="' + ("yes" if complete else "no") + '">'
        '<summary>사용 중인 TCP 포트 보기</summary>'
        '<p>Forgejo가 예약한 포트는 중지된 인스턴스도 포함합니다.</p><ul>'
        + "".join(lines) + "</ul><p>현재 수신 중인 TCP 포트: "
        + listening_text + "</p>" + warning + "</details>"
    )


def page(token, message="", preview=None, focus=None, lifecycle_result=None, port_preview=None,
         policy_preview=None, settings_preview=None):
    safe = html.escape
    # Sample before listing so a just-completed job cannot leave a stale list.
    creation = creation_notice()
    result = run_control(["list"])
    share = shared_folder()
    rows = []
    reservations = []
    names = [name for name in result.splitlines() if name]
    states = {
        name: domain_connection.load_state(work_path(instance_config(share, name)))
        for name in names
    }
    shared_ddns = next(
        (state.get("ddns_host", "") for state in states.values()
         if state.get("mode") == "ddns" and state.get("ddns_host")),
        "",
    )
    with open(ROOT + "/target/share/manager-domain.tmpl", encoding="utf-8") as stream:
        domain_template = Template(stream.read())
    with open(ROOT + "/target/app/instance-card.html", encoding="utf-8") as stream:
        card_template = Template(stream.read())
    for name in names:
        try:
            status_code = subprocess.run(
                [CONTROL, "status", name],
                env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": ROOT + "/var"},
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                check=False,
            ).returncode
        except (OSError, subprocess.SubprocessError):
            status_code = -1
        state = {0: "실행 중", 3: "중지됨"}.get(status_code, "상태 확인 실패")
        config = instance_config(share, name)
        domain = states[name]
        with open(config, encoding="utf-8", newline="") as stream:
            config_text = stream.read()
        server = server_values(config_text)
        port = server.get("HTTP_PORT", "")
        ssh_port = server.get("SSH_PORT", "")
        ssh_listen_port = server.get("SSH_LISTEN_PORT", "")
        if not port.isdecimal() or not 1 <= int(port) <= 65535:
            raise UserError("인스턴스 HTTP 포트를 확인할 수 없습니다.")
        domain_form = domain_template.substitute(
            token=safe(token, quote=True),
            instance=safe(name, quote=True),
            port=safe(port, quote=True),
            public_host=safe(domain.get("public_host", ""), quote=True),
            ddns_host=safe(domain.get("ddns_host", "") or shared_ddns, quote=True),
        )
        reservations.append((name, "HTTP", int(port)))
        if not ssh_port.isdecimal() or not 1 <= int(ssh_port) <= 65535:
            ssh_port = "확인 필요"
        if ssh_listen_port.isdecimal() and 1 <= int(ssh_listen_port) <= 65535:
            reservations.append((name, "SSH 수신", int(ssh_listen_port)))
        root_url = server.get("ROOT_URL", "")
        try:
            parsed_url = urllib.parse.urlsplit(root_url)
            valid_url = (parsed_url.scheme in ("http", "https") and parsed_url.hostname
                         and parsed_url.username is None and parsed_url.password is None
                         and parsed_url.port != 0 and not parsed_url.fragment)
        except ValueError:
            valid_url = False
        address = (
            '<a href="' + safe(root_url, quote=True)
            + '" target="_blank" rel="noopener noreferrer">' + safe(root_url) + "</a>"
            if valid_url else safe(root_url or "주소 확인 필요")
        )
        badge = {0: "bg-success-lt", 3: "bg-secondary-lt"}.get(status_code, "bg-warning-lt")
        actions = (
            '<form method="post" class="d-flex gap-2">'
            '<input type="hidden" name="token" value="' + safe(token, quote=True) + '">'
            '<input type="hidden" name="instance" value="' + safe(name, quote=True) + '">'
            '<button class="btn btn-primary btn-sm" name="action" value="start"'
            + ("" if status_code == 3 else " disabled") + '>시작</button>'
            '<button class="btn btn-outline-secondary btn-sm" name="action" value="stop"'
            + ("" if status_code == 0 else " disabled") + '>중지</button></form>'
        )
        meta = (
            '<span class="text-secondary">HTTP ' + safe(port) + ' · SSH ' + safe(ssh_port) +
            '</span> <span class="instance-address">' + address + '</span>'
        )
        row = (
            '<details class="instance-diagnostics"><summary>서비스 상태 및 연결 검사</summary>'
            '<form method="post"><input type="hidden" name="token" value="'
            + safe(token, quote=True) + '"><input type="hidden" name="instance" value="'
            + safe(name, quote=True) + '"><input type="hidden" name="action" value="diagnose">'
            '<button type="submit" class="btn btn-outline-primary">연결 검사</button></form>'
            '<div class="diagnostic-results" role="status" aria-live="polite">'
            'Forgejo, Git, 데이터베이스와 Valkey의 현재 상태를 확인합니다.</div></details>'
        ) + domain_form
        if domain.get("mode") == "ddns":
            public = domain_connection.normalize_host(domain["public_host"])
            ddns = domain_connection.normalize_host(domain["ddns_host"])
            digest = hashlib.sha256(config_text.encode()).hexdigest()
            item = "<fieldset><legend>" + safe(name) + " 도메인 연결</legend>"
            item += "<p>CNAME " + safe(public) + " → " + safe(ddns) + "</p>"
            dns = domain.get("dns", {})
            if isinstance(dns, dict) and isinstance(dns.get("checked_at"), (int, float)):
                checked = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(dns["checked_at"]))
                item += "<p>최근 DNS 확인 " + safe(checked) + " · "
                item += safe(str(dns.get("status", ""))) + " · "
                item += safe(str(dns.get("message", ""))) + "</p>"
            else:
                item += "<p>DNS 상태: 확인 전</p>"
            item += "<p>DSM 역방향 프록시 원본 <code>https://" + safe(public) + ":443</code><br>"
            item += "대상 <code>http://127.0.0.1:" + safe(port) + "</code></p>"
            item += "<p>DSM 인증서에 공개 도메인을 연결하고, 외부 접근에 필요한 443 포트를 "
            item += "NAS로 연결하세요. 인증서 발급 방식에 따라 80 포트도 필요할 수 있습니다.</p>"
            item += "<p>브라우저에서 인증서 경고가 보이면 인증서와 도메인 연결을 확인하세요. "
            item += "다른 서비스나 다른 인스턴스가 열리면 프록시의 대상 포트를 확인하세요.</p>"
            item += (
                '<form method="post"><input type="hidden" name="token" value="' + safe(token) + '">'
            )
            item += '<input type="hidden" name="instance" value="' + safe(name) + '">'
            item += '<button name="action" value="domain-dns">DNS 확인</button> '
            item += (
                '<button name="action" value="domain-challenge">외부 확인 주소 생성</button></form>'
            )
            challenge = domain.get("challenge", {})
            confirmation = domain.get("confirmed", {})
            matching_confirmation = (
                isinstance(confirmation, dict)
                and confirmation.get("host") == public
                and confirmation.get("config_hash") == digest
            )
            if matching_confirmation and confirmation.get("applied_at"):
                item += "<p>상태: 적용됨</p>"
            elif matching_confirmation:
                item += "<p>상태: 외부 연결 확인됨, 적용 전</p>"
            elif isinstance(confirmation, dict) and confirmation:
                item += "<p>상태: 설정이 변경되어 재확인이 필요합니다.</p>"
            elif isinstance(challenge, dict) and challenge:
                expires = challenge.get("expires_at", 0)
                if challenge.get("config_hash") != digest:
                    item += "<p>상태: 설정이 변경되어 새 확인 주소가 필요합니다.</p>"
                elif not isinstance(expires, (int, float)) or expires <= time.time():
                    item += "<p>상태: 확인 주소가 만료되었습니다. 새 주소를 만드세요.</p>"
                else:
                    item += "<p>상태: 외부 확인 대기 중</p>"
                    item += (
                        "<p>확인 주소 만료 시각 "
                        + safe(time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(expires)))
                        + "</p>"
                    )
            else:
                item += "<p>상태: 외부 연결을 확인하지 않았습니다.</p>"
            filename = challenge.get("filename", "") if isinstance(challenge, dict) else ""
            if (
                re.fullmatch(r"scripton-check-[a-f0-9]{48}\.txt", filename)
                and challenge.get("config_hash") == digest
                and isinstance(challenge.get("expires_at"), (int, float))
                and challenge["expires_at"] > time.time()
            ):
                url = "https://" + public + "/assets/" + filename
                item += "<p>모바일 데이터 등 외부 네트워크에서 다음 주소를 열고 "
                item += "표시된 코드를 입력하세요. "
                item += (
                    '<a href="'
                    + safe(url, quote=True)
                    + '" rel="noreferrer">'
                    + safe(url)
                    + "</a></p>"
                )
                item += (
                    '<form method="post"><input type="hidden" name="token" value="'
                    + safe(token)
                    + '">'
                )
                item += '<input type="hidden" name="instance" value="' + safe(name) + '">'
                item += '<label>외부에서 확인한 코드 <input name="code" required></label>'
                item += (
                    '<button name="action" value="domain-confirm">외부 연결 확인</button></form>'
                )
            if matching_confirmation and not confirmation.get("applied_at"):
                item += "<p>외부 연결을 사용자가 확인했습니다.</p>"
                item += (
                    '<form method="post"><input type="hidden" name="token" value="'
                    + safe(token)
                    + '">'
                )
                item += '<input type="hidden" name="instance" value="' + safe(name) + '">'
                item += (
                    '<input type="hidden" name="root_url" value="https://' + safe(public) + '/">'
                )
                item += '<input type="hidden" name="bind" value="127.0.0.1">'
                item += '<button name="action" value="preview">도메인 적용 검토</button></form>'
            verification_open = " open" if focus == (name, "domain") else ""
            row += ('<details class="instance-verification"' + verification_open + '>'
                    '<summary>도메인 연결 상태와 확인</summary>' + item + '</fieldset></details>')
        active_preview = preview if preview and preview[0] == name else None
        current_url = active_preview[1]["ROOT_URL"] if active_preview else root_url
        bind = active_preview[1]["HTTP_ADDR"] if active_preview else server.get("HTTP_ADDR", "0.0.0.0")
        unknown_bind = ('<option value="" selected disabled>현재 수신 주소: '
                        + safe(bind) + ' · 변경할 방식을 선택하세요</option>'
                        if bind not in ("127.0.0.1", "0.0.0.0") else "")
        loopback_selected = " selected" if bind == "127.0.0.1" else ""
        external_selected = " selected" if bind == "0.0.0.0" else ""
        opened = " open" if active_preview else ""
        private_checked = " checked" if active_preview and active_preview[5] else ""
        ssh_checked = " checked" if active_preview and "SSH_DOMAIN" in active_preview[1] else ""
        private_option = ""
        if domain.get("mode") != "ddns":
            private_option = (
                '<label><input type="checkbox" name="private_proxy" value="1"' + private_checked
                + '> 사설 DNS 및 다른 장비의 HTTPS 프록시로 연결</label>'
                '<p>NAS에서 도메인이 사설 IP로만 조회되어야 합니다. NAS 방화벽에서 '
                'HTTP 포트 접근을 프록시로 제한하세요. 공개 DDNS 확인은 사용하지 않습니다.</p>'
            )
        row += (
            '<details class="instance-proxy"' + opened + '><summary>외부 주소와 프록시</summary>'
            '<fieldset><form method="post"><input type="hidden" name="token" value="'
            + safe(token, quote=True) + '"><input type="hidden" name="action" value="preview">'
            '<input type="hidden" name="instance" value="' + safe(name, quote=True) + '">'
            '<label>외부 URL <input type="url" name="root_url" required value="'
            + safe(current_url, quote=True) + '"></label>'
            '<label>접속 방식 <select name="bind" required>' + unknown_bind +
            '<option value="127.0.0.1"' + loopback_selected + '>같은 NAS의 프록시</option>'
            '<option value="0.0.0.0"' + external_selected + '>외부 프록시 또는 직접 접속</option>'
            '</select></label>' + private_option
            + '<label><input type="checkbox" name="sync_ssh" value="1"' + ssh_checked
            + '> SSH 복제 주소도 같은 도메인으로 변경</label><p>현재 SSH 도메인 '
            + safe(server.get("SSH_DOMAIN") or server.get("DOMAIN", "")) + '</p>'
            '<p>프록시 대상은 이 인스턴스의 HTTP 포트 '
            + safe(port) + '입니다. 새 공개 도메인은 먼저 도메인 연결에서 확인하세요.</p>'
            '<button>변경 내용 확인</button></form></fieldset>'
        )
        if active_preview:
            row += render_preview(active_preview, token)
        row += '</details>'
        row += render_port_controls(name, token, server, port_preview)
        row += (
            '<details class="instance-backup"><summary>백업</summary><fieldset>'
            '<p>인스턴스를 중지하고 외부 DB 쓰기를 멈춘 뒤 백업하세요. 저장소, LFS, 설정과 '
            '연결된 DB를 함께 저장합니다. 복원 시 이전 로그인 세션과 캐시는 초기화하세요.</p>'
            '<p>복구할 때는 같은 백업의 파일과 DB를 함께 사용하고 별도 환경에서 로그인과 '
            '저장소 읽기를 확인하세요. 백업에는 비밀값이 포함됩니다.</p>'
            '<p class="backup-status" role="status">백업 상태 확인 중…</p>'
            '<form method="post"><input type="hidden" name="token" value="'
            + safe(token, quote=True) + '"><input type="hidden" name="instance" value="'
            + safe(name, quote=True) + '"><input type="hidden" name="action" value="backup">'
            '<button type="submit" class="btn btn-outline-primary"'
            + ("" if status_code == 3 else " disabled")
            + '>백업하기</button></form></fieldset></details>'
        )
        if name != "primary":
            row += (
                '<details class="instance-remove"><summary>인스턴스 제거</summary><fieldset>'
                '<p>중지된 인스턴스를 목록에서 제거하고 데이터는 공유 폴더에 보존합니다.</p>'
                '<form method="post"><input type="hidden" name="token" value="'
                + safe(token, quote=True) + '"><input type="hidden" name="instance" value="'
                + safe(name, quote=True) + '"><input type="hidden" name="action" value="archive">'
                '<label>확인을 위해 인스턴스 이름을 입력하세요 <input name="confirm_name" required></label>'
                '<button type="submit" class="btn btn-outline-danger"'
                + ("" if status_code == 3 else " disabled")
                + '>인스턴스 제거</button></form></fieldset></details>'
            )
        row += settings_controls(name, token, config, config_text, settings_preview)
        row += valkey_ui.render(
            token, name, hashlib.sha256(config_text.encode()).hexdigest(), config_text
        )
        row += policy_controls(name, token, config_text, policy_preview)
        row += '<details class="instance-admin"><summary>관리자 계정</summary>'
        row += admin_controls(name, token, config, work_path(config))
        row += '</details>'
        rows.append(card_template.substitute(
            instance=safe(name, quote=True),
            name=safe(name),
            status='<span class="badge ' + badge + '">' + safe(state) + '</span>',
            meta=meta, actions=actions, sections=row,
        ))
    body = "<!doctype html><html lang=\"ko\"><body>"
    if message:
        result_attr = (' data-lifecycle-result="' + lifecycle_result + '"') if lifecycle_result else ""
        body += '<p role="status"' + result_attr + '>' + safe(message) + "</p>"
    body += (
        '<div class="d-flex flex-wrap justify-content-end gap-2 mb-3" aria-label="인스턴스 상세 보기">'
        '<button type="button" class="btn btn-outline-secondary btn-sm" data-expand-all="open">'
        '모두 펼치기</button>'
        '<button type="button" class="btn btn-outline-secondary btn-sm" data-expand-all="close">'
        '모두 접기</button></div>'
    )
    body += creation
    body += '<div class="instances">' + "".join(rows) + "</div>"
    body += (
        '''<details class="create-instance"><summary class="btn btn-primary">인스턴스 추가</summary>
<form method="post"><fieldset><legend>인스턴스 추가</legend>
<input type="hidden" name="token" value="'''
        + safe(token)
        + """">
<input type="hidden" name="action" value="create">
""" + port_inventory(reservations) + """
<div class="fields"><label>이름 <input name="instance" required pattern="[a-z][a-z0-9-]*"></label>
<label>HTTP 포트 <input name="http_port" type="number" min="1" max="65535" aria-describedby="port-warning" required></label>
<label>SSH 포트 <input name="ssh_port" type="number" min="1" max="65535" aria-describedby="port-warning" required></label>
</div><p id="port-warning" aria-live="polite" hidden></p><h2>네트워크</h2><div class="fields network"><label>접속 방식 <select name="access_mode"><option value="lan">로컬 네트워크</option>
<option value="ddns">공개 도메인과 DDNS</option></select></label>
<label>공개 도메인 (DDNS 선택 시) <input name="public_host"></label>
<label>NAS의 DDNS 호스트 (DDNS 선택 시) <input name="ddns_host"></label>
</div><h2>데이터베이스</h2><div class="fields database"><label>종류 <select name="db_type"><option value="sqlite3">SQLite</option>
<option value="postgres">PostgreSQL</option></select></label>
<label>PostgreSQL 호스트 <input name="db_host" value="127.0.0.1"></label>
<label>PostgreSQL 포트 <input name="db_port" value="5433"></label>
<label>PostgreSQL DB 이름 <input name="db_name"></label>
<label>PostgreSQL 사용자 <input name="db_user"></label>
<label>PostgreSQL 비밀번호 <input name="db_password" type="password"></label>
</div><h2>서비스와 접근 정책</h2>""" + policy_inputs(policy.DEFAULTS) + """<h2>관리자 계정</h2><div class="fields"><label>관리자 이름 <input name="admin_user" required placeholder="siteadmin"
 aria-describedby="admin-name-help" pattern='""" + safe(ADMIN_NAME_PATTERN, quote=True) + """'></label>

<label>관리자 이메일 <input name="admin_email" type="email" required></label>
<label>관리자 임시 비밀번호 (첫 로그인 시 변경) <input name="admin_password" type="password" minlength="10" required></label>
</div><details id="admin-name-help"><summary>관리자 이름 규칙과 예약어</summary><p>admin은 Forgejo의 /admin 사이트 관리 경로에 예약되어 있습니다.
대소문자에 관계없이 사용할 수 없는 이름은 """ + safe(", ".join(RESERVED_NAMES)) + """입니다.
""" + safe(", ".join("." + suffix for suffix in RESERVED_SUFFIXES)) + """로 끝나는 이름도 사용할 수 없습니다.
영문과 숫자로 시작하고 끝나는 40자 이내 이름을 입력하세요. '.', '_', '-'는 연속해서 쓸 수 없습니다.
입력한 계정에 관리자 권한이 부여됩니다.</p></details>
<p>새 인스턴스는 중지 상태로 추가됩니다. 사용할 준비가 되면 목록에서 시작하세요.</p>
<button class="btn btn-primary" type="submit">인스턴스 추가</button>
<span class="create-progress" role="status" hidden></span></fieldset></form></details></body></html>"""
    )
    return body


def show_auth_diagnostic():
    # DSM can replace HTTP error bodies. A completed diagnostic is a successful
    # GET even when the independent authentication check rejects the session.
    try:
        authenticated_admin()
        session_value(cookie_values())
    except UserError as error:
        message = str(error)
    except (KeyError, ValueError, OSError, subprocess.SubprocessError, http.cookies.CookieError):
        message = "DSM 인증 도구 실행 또는 계정 조회 중 오류가 발생했습니다."
    else:
        message = "패키지 실행 계정, DSM 관리자 인증, 세션 쿠키를 확인했습니다."
    response("200 OK", "<meta charset=utf-8><h1>Forgejo 관리자 인증 진단</h1><p>"
             + html.escape(message) + "</p>")


def main():
    if os.environ.get("REQUEST_METHOD") == "GET" and os.environ.get("QUERY_STRING") == "diagnose=1":
        show_auth_diagnostic()
        return
    user = authenticated_admin()
    diagnostic("stage=authorized")
    cookies = cookie_values()
    session = session_value(cookies)
    method = os.environ.get("REQUEST_METHOD", "")
    message = ""
    lifecycle_result = None
    preview = None
    port_preview = None
    policy_preview = None
    settings_preview = None
    focus = None
    origin = request_origin()
    if method == "GET" and os.environ.get("HTTP_X_FORGEJO_CREATE_STATUS") == "1":
        response("200 OK", creation_notice())
        return
    if method == "POST":
        form = read_form()
        token = form.get("token", "")
        if (
            TOKEN_COOKIE not in cookies
            or not hmac.compare_digest(token, cookies[TOKEN_COOKIE].value)
            or not check_token(token, user, session, origin)
        ):
            raise UserError("요청 인증이 만료됐습니다. 화면을 새로고침하세요.", "403 Forbidden")
        action = form.get("action", "")
        if action == "backup-status":
            name = form.get("instance", "")
            result = run_control(["backup-status", name]).splitlines()
            state = result[0] if result else "none"
            if state not in ("running", "completed", "failed", "interrupted", "none"):
                raise UserError("백업 상태를 확인할 수 없습니다.")
            message = ops_status.backup_status(state, result[1:])
            response("200 OK", '<p data-backup-state="' + state + '">' + html.escape(message) + '</p>')
            return
        if action == "check-write":
            # Same authentication, origin and double-submit checks as a write.
            # Do not rotate the form cookie or enter any instance operation.
            response("200 OK", "", ["X-Forgejo-Write-Check: ok"])
            return
        name = form.get("instance", "")
        if action == "diagnose":
            _, path = config_path(name)
            with open(path, encoding="utf-8", newline="") as stream:
                text = stream.read()
            try:
                status = subprocess.run(
                    [CONTROL, "status", name],
                    env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": ROOT + "/var"},
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
                ).returncode
            except (OSError, subprocess.SubprocessError):
                status = -1
            checks = ops_status.check(text, name, work_path(path), status)
            rows = "".join("<dt>" + html.escape(label) + "</dt><dd>" + html.escape(value) + "</dd>"
                           for label, value in checks)
            response("200 OK", '<dl data-service-checks>' + rows + '</dl>')
            return
        if action in ("start", "stop"):
            failure = ""
            try:
                run_control([action, name])
            except UserError as error:
                failure = str(error)
            except (OSError, subprocess.SubprocessError):
                failure = "명령을 완료하지 못했습니다."
            try:
                status = subprocess.run(
                    [CONTROL, "status", name],
                    env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": ROOT + "/var"},
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=30, check=False,
                ).returncode
            except (OSError, subprocess.SubprocessError):
                status = -1
            current = {0: "실행 중", 3: "중지됨"}.get(status, "상태 확인 실패")
            requested = 0 if action == "start" else 3
            if failure or status != requested:
                lifecycle_result = "error"
                message = name + " 인스턴스 요청 실패. 현재 상태: " + current
                if failure:
                    message += ". " + failure
            else:
                lifecycle_result = "success"
                message = name + " 인스턴스 " + ("시작" if action == "start" else "중지") + " 완료. 현재 상태: " + current
        elif action == "backup":
            run_control(["backup", name])
            response("200 OK", '<p data-backup-started="1">백업을 시작했습니다.</p>')
            return
        elif action == "archive":
            if name == "primary" or not hmac.compare_digest(
                name.encode(), form.get("confirm_name", "").encode()
            ):
                raise UserError("제거할 인스턴스 이름을 정확히 입력하세요.")
            share, path = config_path(name)
            with instance_lock(share) as descriptor:
                with open(path, encoding="utf-8", newline="") as stream:
                    original = stream.read()
                if descriptor != 9:
                    os.dup2(descriptor, 9)
                try:
                    preserved = run_control(
                        ["archive", name], {"INSTANCE_LOCK_HELD": "1"}, (9,)
                    ).strip()
                finally:
                    if descriptor != 9:
                        os.close(9)
                warning = release_old_link(original, "", name)
            if preserved.startswith("archived: "):
                preserved = preserved[len("archived: "):]
            message = name + " 인스턴스를 목록에서 제거했습니다. 보존 위치: " + preserved + warning
            lifecycle_result = "warning" if warning else "success"
        elif action in ("domain-configure", "domain-dns", "domain-challenge", "domain-confirm"):
            try:
                message = domain_action(action, name, form)
                focus = (name, "domain")
            except ValueError as error:
                allowed = {
                    "다른 인스턴스에서 이미 이 도메인을 사용합니다.",
                    "도메인 이름이 올바르지 않습니다.",
                    "서비스 도메인과 DDNS 이름은 달라야 합니다.",
                }
                detail = str(error) if str(error) in allowed else "도메인 설정을 확인하세요."
                raise UserError(detail) from error
        elif action == "create":
            mode = form.get("access_mode", "lan")
            if mode not in ("lan", "ddns"):
                raise UserError("접속 방식을 확인하세요.")
            fields = {
                "INSTANCE_HTTP_PORT": "http_port",
                "INSTANCE_SSH_PORT": "ssh_port",
                "wizard_public_host": "public_host",
                "wizard_ddns_host": "ddns_host",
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
            environment.update({policy.PREFIX + k: v for k, v in policy_request(form).items()})
            environment["wizard_access_mode"] = mode
            environment["INSTANCE_BIND"] = "127.0.0.1" if mode == "ddns" else "0.0.0.0"
            start_creation(name, environment)
            response("202 Accepted", creation_notice())
            return
        elif action == "admin-password":
            account = form.get("admin_account", "")
            password = form.get("new_password", "")
            if len(password) < 10:
                raise UserError("임시 비밀번호는 10자 이상이어야 합니다.")
            if not hmac.compare_digest(password.encode(), form.get("confirm_password", "").encode()):
                raise UserError("입력한 비밀번호가 서로 다릅니다.")
            share, config = config_path(name)
            with instance_lock(share):
                # The manager lock prevents concurrent instance removal.
                if name != "primary":
                    marker = os.path.join(work_path(config), ".registered")
                    if os.path.islink(marker) or not os.path.isfile(marker):
                        raise UserError("인스턴스를 찾을 수 없습니다.")
                try:
                    admin_accounts.change_password(ROOT, config, work_path(config), account, password)
                except admin_accounts.AdminError as error:
                    raise UserError(str(error)) from error
            message = "임시 비밀번호를 설정했습니다. 해당 계정으로 로그인하여 변경하세요."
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
            preview = (name, changes, hashlib.sha256(current.encode()).hexdigest(), port, previous,
                       form.get("private_proxy") == "1")
        elif action == "settings-preview":
            _, path = config_path(name)
            with open(path, encoding="utf-8", newline="") as stream:
                current = stream.read()
            _, _, _, plan = settings_plan(name, path, current, form)
            settings_preview = (name, form["config_hash"], plan)
        elif action == "policy-preview":
            _, path = config_path(name)
            with open(path, encoding="utf-8", newline="") as stream:
                current = stream.read()
            _, desired, proof = policy_plan(name, current, form)
            policy_preview = (name, form["config_hash"], desired, proof)
        elif action == "policy-apply":
            apply_instance_change(form, service=True)
            message = name + " 인스턴스의 서비스 설정을 적용했습니다."
        elif action == "port-preview":
            _, path = config_path(name)
            with open(path, encoding="utf-8", newline="") as stream:
                current = stream.read()
            changes, old_http, old_ssh = port_change_plan(current, form)
            if (int(changes["HTTP_PORT"]), int(changes["SSH_LISTEN_PORT"])) == (old_http, old_ssh):
                raise UserError("현재 포트와 같습니다. 변경할 HTTP 또는 SSH 수신 포트를 입력하세요.")
            previous = server_values(current)
            port_preview = (name, changes, hashlib.sha256(current.encode()).hexdigest(), previous)
        elif action == "port-apply":
            apply_instance_change(form)
            message = "포트를 변경했습니다. 방화벽과 프록시 설정을 확인하세요."
        elif action == "valkey-apply":
            warning = apply_instance_change(form)
            message = name + " 인스턴스의 캐시 및 세션 설정을 적용했습니다." + warning
            lifecycle_result = "warning" if warning else "success"
        elif action in ("apply", "settings-apply"):
            apply_settings(form)
            message = name + " 인스턴스의 설정을 적용했습니다."
            if action == "settings-apply":
                lifecycle_result = "success"
        else:
            raise UserError("지원하지 않는 요청입니다.")
    elif method != "GET":
        raise UserError("지원하지 않는 요청 방식입니다.")
    token = make_token(user, session, origin)
    cookie = (
        TOKEN_COOKIE
        + "="
        + token
        + "; Path=/webman/3rdparty/"
        + PACKAGE
        + "/; HttpOnly; SameSite=Strict"
    )
    if origin.startswith("https://"):
        cookie += "; Secure"
    response("200 OK", page(token, message, preview, focus,
                            lifecycle_result=lifecycle_result, port_preview=port_preview,
                            policy_preview=policy_preview, settings_preview=settings_preview),
             ["Set-Cookie: " + cookie])


try:
    main()
except UserError as error:
    response(
        error.status,
        "<h1>요청을 처리할 수 없습니다</h1><p>" + html.escape(str(error)) + "</p>",
    )
except (store.SettingsError, valkey_link.LinkError) as error:
    response("400 Bad Request", "<h1>설정을 확인하세요</h1><p>" + html.escape(str(error)) + "</p>")
except (KeyError, ValueError, http.cookies.CookieError):
    response("400 Bad Request", "<h1>입력을 확인하세요</h1><p>입력 형식이 올바르지 않습니다.</p>")
except (OSError, RuntimeError, subprocess.SubprocessError) as error:
    diagnostic("stage=failure type=" + type(error).__name__)
    response(
        "500 Internal Server Error",
        "<h1>요청을 처리할 수 없습니다</h1><p>패키지 상태와 로그를 확인하세요.</p>",
    )
