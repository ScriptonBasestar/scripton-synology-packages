"""Forgejo cache/session connection settings. Never return credentials to the UI."""

import json
import os
import pwd
import re
import secrets
import socket
import struct
import sys
import time
from pathlib import Path
from urllib.parse import quote, unquote

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import instance_settings

LOCAL = "127.0.0.1"
ISSUER = "\0scripton-valkey.issuer.v1"
KEYS = {"cache": ("ADAPTER", "HOST", 0), "session": ("PROVIDER", "PROVIDER_CONFIG", 1)}
URI = re.compile(
    r"redis://([A-Za-z0-9_.-]{0,64}):([^@/]+)@127\.0\.0\.1:([0-9]{1,5})/[01]"
    r"\?prefix=fg-(auto|manual)-([0-9a-f]{32})-(cache|session):.*"
)


class LinkError(ValueError):
    """A safe message for the administrator."""


def endpoint(host, port, username, password):
    if host != LOCAL or not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise LinkError("NAS 내부 주소 127.0.0.1과 올바른 Valkey 포트를 지정하세요.")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{0,64}", username) or username == "manager":
        raise LinkError("Valkey 앱 계정 이름을 확인하세요.")
    if not re.fullmatch(r"[ -~]{1,128}", password):
        raise LinkError("Valkey 비밀번호는 인쇄 가능한 ASCII 문자 1~128자로 입력하세요.")
    return str(int(port)), username, password


def connection(scope, mode, namespace, credentials):
    port, user, password = credentials
    prefix = f"fg-{mode}-{namespace}-{scope}:"
    uri = (
        f"redis://{user}:{quote(password, safe='')}@{LOCAL}:{port}/{KEYS[scope][2]}?prefix={prefix}"
    )
    if scope == "cache":
        uri += f"&hset_name={prefix}index"
    return uri


def read_config(text):
    try:
        _, entries, _ = instance_settings.parse(text)
    except ValueError:
        raise LinkError("app.ini의 중복 항목과 설정 형식을 확인하세요.") from None
    result = dict(
        mode="builtin", host=LOCAL, port="6379", username="", cache="false", session="false"
    )
    credentials = None
    namespaces = {}
    for scope, (engine, address, _) in KEYS.items():
        provider = entries.get((scope, engine), (None, "memory"))[1]
        uri = entries.get((scope, address), (None, ""))[1]
        if provider == "memory" and not uri:
            continue
        match = URI.fullmatch(uri)
        if provider != "redis" or not match:
            raise LinkError("직접 구성한 캐시 또는 세션은 변경할 수 없습니다.")
        user, encoded, port, mode, namespace, _ = match.groups()
        parsed = endpoint(LOCAL, port, user, unquote(encoded))
        if (credentials and (parsed != credentials or mode != result["mode"])) or (
            connection(scope, mode, namespace, parsed) != uri
        ):
            raise LinkError("관리 화면에서 만든 연결 설정이 변경되었습니다.")
        credentials = parsed
        result.update(mode=mode, port=port, username=user)
        result[scope] = "true"
        namespaces[scope] = namespace
    return result, credentials, namespaces


def describe(text):
    try:
        return read_config(text)[0]
    except LinkError:
        return {"mode": "custom"}


def issue(name, verify=False):
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(4 if verify else 80)
            client.connect(ISSUER)
            uid = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[
                1
            ]
            if uid != pwd.getpwnam("scripton-valkey").pw_uid:
                raise LinkError("Valkey 발급 서비스 계정을 확인하세요.")
            request = {"instance": name}
            if verify:
                request["verify"] = True
            client.sendall(json.dumps(request).encode() + b"\n")
            with client.makefile("rb") as stream:
                reply = json.loads(stream.readline(1025))
        if not isinstance(reply, dict) or "error" in reply:
            raise ValueError
        if reply["username"] != "forgejo" or not re.fullmatch("[0-9a-f]{64}", reply["password"]):
            raise ValueError
        return endpoint(LOCAL, str(reply["port"]), reply["username"], reply["password"])
    except (OSError, KeyError, ValueError, TypeError):
        raise LinkError(
            "Valkey 자동 연결에 실패했습니다. 패키지 버전과 실행 상태를 확인하세요."
        ) from None


def check_manual(credentials, scopes):
    port, user, password = credentials

    def expect(expected, *words):
        parts = [word.encode("ascii") for word in words]
        conn.sendall(
            b"*%d\r\n" % len(parts)
            + b"".join(b"$%d\r\n" % len(part) + part + b"\r\n" for part in parts)
        )
        if stream.readline(512) != expected:
            raise LinkError("Valkey 인증과 논리 DB 접근 권한을 확인하세요.")

    try:
        client = socket.create_connection((LOCAL, int(port)), timeout=4)
        with client as conn, conn.makefile("rb") as stream:
            auth = (user, password) if user else (password,)
            expect(b"+OK\r\n", "AUTH", *auth)
            expect(b"+PONG\r\n", "PING")
            for scope in scopes:
                expect(b"+OK\r\n", "SELECT", str(KEYS[scope][2]))
    except OSError:
        raise LinkError("Valkey 연결에 실패했습니다. 포트와 실행 상태를 확인하세요.") from None


def configure(text, instance_name, fields):
    current, previous, namespaces = read_config(text)
    mode = fields["mode"]
    if mode not in ("builtin", "auto", "manual") or any(
        fields[k] not in ("true", "false") for k in KEYS
    ):
        raise LinkError("Valkey 연결 설정을 확인하세요.")
    scopes = [k for k in KEYS if mode != "builtin" and fields[k] == "true"]
    if mode != "builtin" and not scopes:
        raise LinkError("캐시 또는 세션을 하나 이상 선택하세요.")
    credentials = None
    if mode == "auto":
        credentials = issue(instance_name)
    elif mode == "manual":
        password = fields["password"]
        if (
            not password
            and current["mode"] == "manual"
            and all(fields[k] == current[k] for k in ("host", "port", "username"))
        ):
            password = previous[2]
        credentials = endpoint(fields["host"], fields["port"], fields["username"], password)
        check_manual(credentials, scopes)
    if credentials != previous or mode != current["mode"]:
        namespaces.clear()

    lines, entries, ends = instance_settings.parse(text)
    newline = "\r\n" if "\r\n" in text else "\n"
    for scope in sorted(KEYS, key=lambda k: ends.get(k, len(lines) + 1), reverse=True):
        engine, address, _ = KEYS[scope]
        if scope in scopes:
            namespace = namespaces.get(scope) or secrets.token_hex(16)
            values = ("redis", connection(scope, mode, namespace, credentials))
        elif current[scope] == "true":
            values = ("memory", "")
        else:
            continue
        extra = []
        for key, value in ((engine, values[0]), (address, values[1])):
            line = f"{key} = {value}{newline}"
            if (scope, key) in entries:
                lines[entries[scope, key][0]] = line
            else:
                extra.append(line)
        if extra:
            pos = ends.get(scope, len(lines))
            if pos and not lines[pos - 1].endswith("\n"):
                lines[pos - 1] += newline
            if scope not in ends:
                extra.insert(0, f"{newline}[{scope}]{newline}")
            lines[pos:pos] = extra
    updated = "".join(lines)
    actual, saved, _ = read_config(updated)
    if (
        actual["mode"] != mode
        or saved != credentials
        or any((actual[k] == "true") != (k in scopes) for k in KEYS)
    ):
        raise LinkError("Valkey 설정을 다시 확인할 수 없습니다.")
    return updated


def wait_for_auto(text, name):
    # Hand-written and built-in providers retain Forgejo's own startup behaviour.
    if describe(text)["mode"] != "auto":
        return
    _, expected, _ = read_config(text)
    deadline = time.monotonic() + 30
    while True:
        try:
            actual = issue(name, verify=True)
        except LinkError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)
            continue
        if actual != expected:
            raise LinkError("발급 정보가 달라졌습니다. Manager에서 Valkey를 다시 연결하세요.")
        return


if __name__ == "__main__":
    try:
        if sys.argv[3:] == ["--wait"]:
            wait_for_auto(Path(sys.argv[1]).read_text(encoding="utf-8"), sys.argv[2])
            sys.exit(0)
        fields = {
            k: os.environ.get("wizard_valkey_" + k, "false" if k in KEYS else "")
            for k in ("mode", "host", "port", "username", "password", *KEYS)
        }
        if sys.argv[1:] != ["--prepare", "primary"] or sys.stdout.isatty():
            sys.exit("잘못된 Valkey 설치 요청입니다.")
        print(configure("", "primary", fields))
    except LinkError as error:
        sys.exit(str(error))
    except (OSError, ValueError, KeyError):
        sys.exit("Valkey 설정을 적용할 수 없습니다.")
