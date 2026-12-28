"""Edit a narrow projection of app.ini. Never serialize the rest to the client."""

import datetime
import ipaddress
import json
import os
import re
import secrets
import stat
import urllib.parse

import instance_settings as policy

SERVER = ("ROOT_URL", "DOMAIN", "SSH_DOMAIN", "HTTP_ADDR", "HTTP_PORT")
SERVICE = ("DISABLE_REGISTRATION", "REQUIRE_SIGNIN_VIEW")
EDITABLE = {"server": ("ROOT_URL", "SSH_DOMAIN", "HTTP_ADDR"), "service": SERVICE}


class SettingsError(ValueError):
    """Safe, static validation messages for display to the administrator."""


def parse(text):
    sections = EDITABLE
    values = {}
    seen = set()
    section = ""
    for line in text.splitlines():
        raw = line.strip()
        if not raw or raw.startswith(("#", ";")):
            continue
        if raw.startswith("["):
            match = re.fullmatch(r"\[([^\[\]]+)\]\s*(?:[;#].*)?", raw)
            if not match:
                raise SettingsError("섹션 형식을 확인하세요.")
            section = match[1].strip().lower()
            if section in sections:
                if section in seen:
                    raise SettingsError("중복된 설정 섹션입니다.")
                seen.add(section)
            else:
                raise SettingsError("지원하지 않는 섹션입니다.")
            continue
        key, sep, value = raw.partition("=")
        key = key.strip().upper()
        if key not in sections.get(section, ()) or not sep:
            raise SettingsError("지원하지 않는 설정 또는 잘못된 형식입니다.")
        if key in values:
            raise SettingsError("중복된 설정입니다.")
        match = re.fullmatch(r"([^;#]*?)(\s*[;#].*)?", value)
        values[key] = match[1].strip()
    if "server" not in seen:
        raise SettingsError("서버 설정 섹션이 필요합니다.")
    return values


def host(value):
    if len(value) > 253 or not all(
        re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
        for label in value.split(".")
    ):
        raise SettingsError("호스트 이름을 확인하세요.")
    return value


def validate(values):
    if set(values) != set(SERVER + SERVICE) or not all(isinstance(v, str) for v in values.values()):
        raise SettingsError("설정 항목을 확인하세요.")
    url = values["ROOT_URL"]
    if len(url) > 2048:
        raise SettingsError("외부 URL은 2,048자 이내로 입력하세요.")
    if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9:/._~-]*)?", url):
        raise SettingsError("외부 URL을 확인하세요.")
    parsed = urllib.parse.urlsplit(url)
    host(parsed.hostname)
    if parsed.port == 0:
        raise SettingsError("외부 포트를 확인하세요.")
    host(values["DOMAIN"])
    if values["SSH_DOMAIN"]:
        host(values["SSH_DOMAIN"])
    try:
        ipaddress.IPv4Address(values["HTTP_ADDR"])
    except ipaddress.AddressValueError as error:
        raise SettingsError("HTTP 수신 주소를 확인하세요.") from error
    port = values["HTTP_PORT"]
    if not re.fullmatch("[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise SettingsError("HTTP 포트를 확인하세요.")
    if any(values[k] not in ("true", "false") for k in SERVICE):
        raise SettingsError("서비스 설정에는 true 또는 false를 입력하세요.")
    return values


def current(text):
    _, entries, _ = policy.parse(text)
    values = {key: entries.get(("server", key), (None, ""))[1] for key in SERVER}
    service = policy.read(text)
    values.update(
        DISABLE_REGISTRATION=service["registration"], REQUIRE_SIGNIN_VIEW=service["signin"]
    )
    return validate(values)


def direct_url(values, old_http, new_http):
    root_url = values.get("ROOT_URL", "")
    try:
        parsed = urllib.parse.urlsplit(root_url)
        host = parsed.hostname or ""
        try:
            address = ipaddress.ip_address(host)
            local = address.is_private or address.is_loopback or address.is_link_local
        except ValueError:
            local = host.lower().endswith((".local", ".internal", ".localhost", ".home.arpa"))
            local = local or host.lower() == "localhost"
        if (
            local
            and parsed.scheme == "http"
            and parsed.port == old_http
            and values.get("HTTP_ADDR") == "0.0.0.0"
            and parsed.username is None
            and parsed.password is None
        ):
            netloc = ("[" + host + "]" if ":" in host else host) + ":" + str(new_http)
            return urllib.parse.urlunsplit(parsed._replace(netloc=netloc))
    except ValueError as error:
        raise SettingsError("현재 ROOT_URL의 포트를 확인할 수 없습니다.") from error
    return None


def restore_values(snapshot, old):
    direct = direct_url(snapshot, int(snapshot["HTTP_PORT"]), old["HTTP_PORT"])
    return dict(snapshot, HTTP_PORT=old["HTTP_PORT"], ROOT_URL=direct or snapshot["ROOT_URL"])


def propose(form, old, history):
    mode = form["mode"]
    if mode == "restore":
        for identifier, _, snapshot in history:
            if identifier == form["restore_id"]:
                return restore_values(snapshot, old)
        raise SettingsError("백업을 찾을 수 없습니다.")
    if mode == "advanced":
        data = parse(form["ini"])
    elif mode == "basic":
        data = {k: form[k.lower()] for k in SERVICE}
        data.update(
            ROOT_URL=form["root_url"],
            SSH_DOMAIN=form["ssh_domain"],
            HTTP_ADDR=old["HTTP_ADDR"] if form["bind"] == "keep" else form["bind"],
        )
    else:
        raise SettingsError("편집 모드를 확인하세요.")
    for field, key in (("registration", SERVICE[0]), ("signin", SERVICE[1])):
        if not data.get(key):
            data[key] = policy.FIELDS[field][3]
    if not {"ROOT_URL", "HTTP_ADDR", "SSH_DOMAIN"} <= data.keys():
        raise SettingsError("외부 URL, SSH 도메인과 HTTP 수신 주소를 확인하세요.")
    url = data["ROOT_URL"]
    if data.get("HTTP_ADDR") not in (old["HTTP_ADDR"], "0.0.0.0", "127.0.0.1"):
        raise SettingsError("기존 주소 또는 지원하는 HTTP 수신 주소를 선택하세요.")
    domain = old["DOMAIN"] if url == old["ROOT_URL"] else urllib.parse.urlsplit(url).hostname or ""
    result = {k: data.get(k, "") for k in SERVER + SERVICE}
    result.update(
        ROOT_URL=url if url == old["ROOT_URL"] or url.endswith("/") else url + "/",
        DOMAIN=domain,
        HTTP_PORT=old["HTTP_PORT"],
        SSH_DOMAIN=data["SSH_DOMAIN"]
        or (urllib.parse.urlsplit(url).hostname if old["SSH_DOMAIN"] else ""),
    )
    return validate(result)


def rewrite(text, proposed):
    """Use the installation policy to update dependent keys, including the signup button."""
    before = current(text)
    service = policy.read(text)
    service.update(registration=proposed[SERVICE[0]], signin=proposed[SERVICE[1]])
    updated = policy.update(text, service)
    lines, entries, ends = policy.parse(updated)
    additions = []
    newline = "\r\n" if "\r\n" in text else "\n"
    for key in SERVER:
        if key == "HTTP_PORT" or proposed[key] == before[key]:
            continue
        address = ("server", key)
        value = proposed[key]
        line = f"{key} = {value}{newline}" if value else ""
        if address in entries:
            lines[entries[address][0]] = line
        elif line:
            additions.append(line)
    if additions:
        pos = ends["server"]
        if not lines[pos - 1].endswith("\n"):
            lines[pos - 1] += newline
        lines[pos:pos] = additions
    updated = "".join(lines)
    if current(updated) != proposed:
        raise SettingsError("설정 변경을 검증하지 못했습니다.")
    return updated


def history(path):
    try:
        fd = os.open(path + ".manager-history", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return []
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 131072:
            raise SettingsError("설정 이력 파일을 확인하세요.")
        try:
            records = json.load(stream)
        except (ValueError, RecursionError) as error:
            raise SettingsError("설정 이력 파일을 읽을 수 없습니다.") from error
    if not isinstance(records, list) or len(records) > 20:
        raise SettingsError("설정 이력이 올바르지 않습니다.")
    for record in records:
        if not isinstance(record, list) or len(record) != 3:
            raise SettingsError("설정 이력 항목이 올바르지 않습니다.")
        identifier, date, values = record
        if (
            not isinstance(identifier, str)
            or not isinstance(date, str)
            or not isinstance(values, dict)
        ):
            raise SettingsError("설정 이력 항목의 형식이 올바르지 않습니다.")
        if not re.fullmatch("[0-9a-f]{32}", identifier) or not re.fullmatch(
            r"[0-9-]{10} [0-9:]{8}", date
        ):
            raise SettingsError("설정 이력이 올바르지 않습니다.")
        validate(values)
    return records


def prepare_backup(records, values):
    """Finish parsing and serialization before the instance can be stopped."""
    if records and records[0][2] == values:
        return None
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    data = json.dumps([[secrets.token_hex(16), timestamp, values], *records[:19]])
    if len(data.encode()) > 131072:
        raise SettingsError("설정 이력 파일의 크기를 확인하세요.")
    return data
