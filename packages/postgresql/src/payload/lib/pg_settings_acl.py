"""Bounded PostgreSQL authentication changes for one cluster.

The service's private issuer files include the original cluster files. Only a
trailing block in each original file belongs to the settings manager.
"""

import ipaddress
import re
from typing import NamedTuple


class SettingsError(ValueError):
    """Static messages safe to return to an authenticated DSM administrator."""


_BEGIN = "# BEGIN Scripton Manager"
_END = "# END Scripton Manager"
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,62}")
_RESERVED = {
    "postgres",
    "template0",
    "template1",
    "all",
    "sameuser",
    "samerole",
    "samegroup",
    "replication",
    "include",
    "include_dir",
    "include_if_exists",
}
_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "fc00::/7",
    )
)
_TYPES = {"host", "hostssl", "hostnossl", "hostgssenc", "hostnogssenc"}
_METHODS = {"scram-sha-256", "cert", "reject", "peer", "md5", "trust"}


class Rule(NamedTuple):
    kind: str
    database: str
    role: str
    network: object
    method: str
    mapping: str


def _name(value):
    if (
        not _NAME.fullmatch(value)
        or value.lower() in _RESERVED
        or value.lower().startswith(("pg_", "scripton_"))
    ):
        raise SettingsError("관리용 이름과 예약어를 제외한 DB, 역할 또는 매핑 이름을 입력하세요.")
    return value


def _split(text):
    """Locate a single complete block without rewriting unrelated lines."""
    if "\x00" in text or "\r" in text.replace("\r\n", ""):
        raise SettingsError("인증 파일에 지원하지 않는 문자가 있습니다.")
    if any(line.rstrip("\r\n").endswith("\\") for line in text.splitlines(keepends=True)):
        raise SettingsError("줄 연결을 사용한 인증 파일은 관리 화면에서 변경할 수 없습니다.")
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.strip() == _BEGIN]
    ends = [i for i, line in enumerate(lines) if line.strip() == _END]
    if not starts and not ends:
        return text, ""
    if (
        len(starts) != 1
        or len(ends) != 1
        or starts[0] >= ends[0]
        or any(line.strip() for line in lines[ends[0] + 1 :])
    ):
        raise SettingsError("관리 규칙의 시작과 끝 또는 파일 내 위치를 확인하세요.")
    start, end = starts[0], ends[0]
    if lines[start].strip() != lines[start].rstrip("\r\n") or (
        lines[end].strip() != lines[end].rstrip("\r\n")
    ):
        raise SettingsError("관리 규칙의 구분선이 변경되었습니다.")
    return "".join(lines[:start]), "".join(lines[start + 1 : end])


def _fields(text):
    if not isinstance(text, str) or len(text) > 8192 or "\r" in text.replace("\r\n", ""):
        raise SettingsError("인증 규칙의 길이와 줄바꿈을 확인하세요.")
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    for number, line in enumerate(lines, 1):
        if number > 128 or len(line) > 512:
            raise SettingsError("인증 파일은 최대 128줄, 한 줄은 최대 512자입니다.")
        if line.strip() in (_BEGIN, _END) or "\\" in line or "\x00" in line:
            raise SettingsError("인증 규칙에 구분선이나 줄 연결 문자를 넣을 수 없습니다.")
        if "#" in line:
            raise SettingsError("관리하는 인증 규칙에는 주석을 저장할 수 없습니다.")
        rule = line.strip(" \t\r")
        if not re.fullmatch(r"[\x20-\x7e\t]*", rule):
            raise SettingsError("인증 규칙의 이름과 구분 문자를 확인하세요.")
        fields = rule.split()
        if fields:
            yield fields


def _rules(text):
    rules = []
    for fields in _fields(text):
        if len(fields) not in (5, 6) or fields[0] not in ("host", "hostssl"):
            raise SettingsError("접속 유형, DB, 역할, CIDR, 인증 방식 순으로 입력하세요.")
        kind, database, role, address, method = fields[:5]
        if not re.fullmatch(r"[0-9a-fA-F:.]+/[0-9]{1,3}", address):
            raise SettingsError("접속 대역을 CIDR로 입력하세요.")
        try:
            network = ipaddress.ip_network(address, strict=True)
        except ValueError as error:
            raise SettingsError("CIDR의 네트워크 주소와 접두사 길이를 확인하세요.") from error
        if not any(network.version == net.version and network.subnet_of(net) for net in _NETWORKS):
            raise SettingsError("사설 IPv4 또는 사설 IPv6 대역만 지정할 수 있습니다.")
        mapping = ""
        if (
            method == "cert"
            and kind == "hostssl"
            and len(fields) == 6
            and fields[5].startswith("map=")
        ):
            mapping = _name(fields[5][4:])
        elif method != "scram-sha-256" or len(fields) != 5:
            raise SettingsError("SCRAM 또는 TLS 클라이언트 인증서와 사용자 매핑을 사용하세요.")
        rule = Rule(kind, _name(database), _name(role), network, method, mapping)
        for prior in rules:
            if (
                prior.database == database
                and prior.role == role
                and prior.network.version == network.version
                and prior.network.overlaps(network)
            ):
                raise SettingsError("동일한 DB와 역할의 접속 대역이 중복되거나 겹칩니다.")
        rules.append(rule)
    return rules


def _mappings(text):
    mappings = {}
    for fields in _fields(text):
        if len(fields) != 3:
            raise SettingsError("매핑 이름, 인증 사용자, DB 역할 순으로 입력하세요.")
        name, user, role = map(_name, fields)
        if name in mappings:
            raise SettingsError("매핑 이름은 한 번만 사용할 수 있습니다.")
        mappings[name] = (user, role)
    return mappings


def _validate(hba, ident):
    rules = _rules(hba)
    mappings = _mappings(ident)
    used = set()
    for rule in rules:
        if rule.mapping:
            if rule.mapping not in mappings or mappings[rule.mapping][1] != rule.role:
                raise SettingsError("인증서 규칙에 연결된 매핑과 DB 역할을 확인하세요.")
            used.add(rule.mapping)
    if used != set(mappings):
        raise SettingsError("사용자 매핑마다 같은 역할을 사용하는 인증서 규칙이 필요합니다.")
    return rules, mappings


def references(hba, ident):
    """Return the catalog and TLS prerequisites for the proposed editable text."""
    rules, mappings = _validate(hba, ident)
    return {
        "databases": sorted({rule.database for rule in rules}),
        "roles": sorted({rule.role for rule in rules}),
        "tls": any(rule.kind == "hostssl" for rule in rules),
        "cert": bool(mappings),
    }


def _preview(text, hba):
    """Show ordering and known authentication methods, never arbitrary options."""
    result = []
    for number, line in enumerate(text.splitlines(), 1):
        fields = line.partition("#")[0].split()
        if not fields:
            continue
        kind = fields[0] if hba and fields[0] in _TYPES | {"local"} else "기존 규칙"
        method = next((field for field in fields[1:] if field in _METHODS), "")
        result.append(f"{number}행 · {kind}" + (f" · {method}" if hba and method else ""))
    return result


def parse(hba, ident):
    base_hba, managed_hba = _split(hba)
    base_ident, managed_ident = _split(ident)
    _validate(managed_hba, managed_ident)
    return {
        "hba": managed_hba,
        "ident": managed_ident,
        "existing_hba": _preview(base_hba, True),
        "existing_ident": _preview(base_ident, False),
    }


def _check_existing(hba, ident, rules, mappings):
    warnings = []
    if not rules:
        return warnings
    for line in hba.splitlines():
        fields = line.partition("#")[0].split()
        if not fields:
            continue
        if mappings and any("map=" + name in line for name in mappings):
            raise SettingsError("기존 접속 규칙에서 사용하는 매핑은 변경할 수 없습니다.")
        if fields[0] == "local":
            if mappings and any(char in line for char in ('"', "\\", "@")):
                raise SettingsError("기존 로컬 인증에서 사용하는 매핑을 확인할 수 없습니다.")
            continue
        if (
            fields[0] not in _TYPES
            or len(fields) < 5
            or any(char in line for char in ('"', "\\", "@", "+", ","))
        ):
            raise SettingsError("기존 접속 규칙의 우선순위를 확인할 수 없습니다.")
        kind, database, role, address = fields[:4]
        if database == "replication":
            continue
        if database in ("sameuser", "samerole", "samegroup") or database.startswith("/"):
            raise SettingsError("기존 DB 선택 조건의 우선순위를 확인할 수 없습니다.")
        if role.startswith("/"):
            raise SettingsError("기존 역할 선택 조건의 우선순위를 확인할 수 없습니다.")
        for rule in rules:
            if database not in ("all", rule.database) or role not in ("all", rule.role):
                continue
            if kind == "hostnossl" and rule.kind == "hostssl":
                continue
            if address == "all":
                covers = True
            else:
                if "/" not in address:
                    raise SettingsError("기존 접속 대역의 우선순위를 확인할 수 없습니다.")
                try:
                    network = ipaddress.ip_network(address, strict=False)
                except ValueError as error:
                    raise SettingsError(
                        "기존 접속 대역의 우선순위를 확인할 수 없습니다."
                    ) from error
                if network.version != rule.network.version or not network.overlaps(rule.network):
                    continue
                covers = rule.network.subnet_of(network)
            if covers and kind in ("host", rule.kind):
                raise SettingsError("앞선 접속 규칙에 가려지는 규칙이 있습니다.")
            if "기존 접속 규칙과 일부 대역이 겹칩니다." not in warnings:
                warnings.append("기존 접속 규칙과 일부 대역이 겹칩니다.")
    if mappings:
        for line in ident.splitlines():
            fields = line.partition("#")[0].split()
            if fields and (
                fields[0] in mappings
                or fields[0].startswith("include")
                or any(char in line for char in ('"', "\\"))
            ):
                raise SettingsError("기존 사용자 매핑과 충돌하거나 외부 매핑을 확인할 수 없습니다.")
    if any(rule.kind == "host" for rule in rules):
        warnings.append("host 규칙은 암호화되지 않은 연결도 허용합니다.")
    return warnings


def _append(base, editable):
    if not editable.strip():
        return base
    newline = "\r\n" if "\r\n" in base else "\n"
    if base and not base.endswith("\n"):
        base += newline
    body = editable.replace("\r\n", "\n").rstrip("\n").replace("\n", newline)
    return base + newline.join((_BEGIN, body, _END, ""))


def rewrite(hba, ident, new_hba, new_ident):
    """Return both complete files only after validating the combined proposal."""
    previous = parse(hba, ident)
    if new_hba == previous["hba"] and new_ident == previous["ident"]:
        return hba, ident, []
    base_hba, _ = _split(hba)
    base_ident, _ = _split(ident)
    rules, mappings = _validate(new_hba, new_ident)
    warnings = _check_existing(base_hba, base_ident, rules, mappings)
    return _append(base_hba, new_hba), _append(base_ident, new_ident), warnings
