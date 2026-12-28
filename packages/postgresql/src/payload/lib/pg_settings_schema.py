"""PostgreSQL setting policy and safe projections for the DSM instance manager."""

import ipaddress
import re
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

import pg_admin


class SettingsError(ValueError):
    """Only static messages and approved setting names may reach the browser."""


class Option(NamedTuple):
    category: str
    description: str
    kind: str = "integer"
    unit: str = ""
    minimum: str = "0"
    maximum: str = "2147483647"
    context: str = "sighup"
    choices: tuple = ()


# Bounds are package policy in PostgreSQL's native units. The live server also
# supplies its exact bounds and supported choices, which may vary by version.
OPTIONS = {
    "listen_addresses": Option(
        "네트워크",
        "수신 IP 목록. 관리 연결용 127.0.0.1을 포함하세요.",
        "string",
        context="postmaster",
    ),
    "max_connections": Option(
        "연결", "동시 연결 수", minimum="10", maximum="1000", context="postmaster"
    ),
    "authentication_timeout": Option(
        "연결", "인증 완료 제한 시간", unit="s", minimum="1", maximum="600"
    ),
    "tcp_keepalives_idle": Option(
        "네트워크", "연결 확인 시작 전 대기 시간", unit="s", context="user"
    ),
    "tcp_keepalives_interval": Option("네트워크", "연결 확인 간격", unit="s", context="user"),
    "tcp_keepalives_count": Option("네트워크", "연결 확인 재시도 횟수", context="user"),
    "shared_buffers": Option(
        "메모리", "서버 공유 버퍼", unit="8kB", minimum="16", context="postmaster"
    ),
    "work_mem": Option(
        "메모리", "정렬 및 해시 작업별 메모리", unit="kB", minimum="64", context="user"
    ),
    "maintenance_work_mem": Option(
        "메모리", "유지보수 작업용 메모리", unit="kB", minimum="1024", context="user"
    ),
    "effective_cache_size": Option(
        "쿼리 최적화",
        "쿼리 계획에 사용할 캐시 크기 추정치",
        unit="8kB",
        minimum="1",
        context="user",
    ),
    "random_page_cost": Option("쿼리 최적화", "임의 페이지 읽기 비용", "real", context="user"),
    "seq_page_cost": Option("쿼리 최적화", "순차 페이지 읽기 비용", "real", context="user"),
    "cpu_tuple_cost": Option("쿼리 최적화", "행 하나를 처리하는 비용", "real", context="user"),
    "max_parallel_workers": Option("병렬 처리", "병렬 작업자 수", maximum="1024", context="user"),
    "max_parallel_workers_per_gather": Option(
        "병렬 처리",
        "쿼리 단계별 병렬 작업자 수",
        maximum="1024",
        context="user",
    ),
    "max_parallel_maintenance_workers": Option(
        "병렬 처리",
        "유지보수 작업별 병렬 작업자 수",
        maximum="1024",
        context="user",
    ),
    "min_wal_size": Option("WAL", "재사용할 WAL 파일의 최소 크기", unit="MB", minimum="2"),
    "max_wal_size": Option("WAL", "체크포인트를 유도하는 WAL 크기", unit="MB", minimum="2"),
    "wal_keep_size": Option("WAL", "복제용으로 유지할 WAL 크기", unit="MB"),
    "wal_compression": Option(
        "WAL", "전체 페이지 이미지 압축 방식", "enum", context="superuser", choices=("off", "pglz")
    ),
    "checkpoint_timeout": Option(
        "체크포인트", "자동 체크포인트 간격", unit="s", minimum="30", maximum="86400"
    ),
    "checkpoint_completion_target": Option(
        "체크포인트", "체크포인트 쓰기 분산 비율", "real", maximum="1"
    ),
    "autovacuum": Option("자동 정리", "자동 정리 실행", "bool"),
    "autovacuum_naptime": Option(
        "자동 정리", "데이터베이스별 자동 정리 점검 간격", unit="s", minimum="1"
    ),
    "autovacuum_vacuum_threshold": Option("자동 정리", "정리 시작에 필요한 변경 행 수"),
    "autovacuum_analyze_threshold": Option("자동 정리", "통계 갱신에 필요한 변경 행 수"),
    "autovacuum_vacuum_scale_factor": Option(
        "자동 정리", "정리 시작 기준 행 비율", "real", maximum="100"
    ),
    "autovacuum_analyze_scale_factor": Option(
        "자동 정리", "통계 갱신 기준 행 비율", "real", maximum="100"
    ),
    "log_min_duration_statement": Option(
        "로그", "느린 SQL을 기록하는 실행 시간 기준", unit="ms", minimum="-1", context="superuser"
    ),
    "log_rotation_age": Option("로그", "로그 파일 교체 주기", unit="min", minimum="1"),
    "log_lock_waits": Option("로그", "장시간 잠금 대기 기록", "bool", context="superuser"),
    "log_checkpoints": Option("로그", "체크포인트 기록", "bool"),
    "log_disconnections": Option("로그", "연결 종료 기록", "bool", context="superuser-backend"),
    "idle_in_transaction_session_timeout": Option(
        "제한 시간",
        "트랜잭션을 연 채 유휴 상태인 연결의 제한 시간",
        unit="ms",
        context="user",
    ),
    "timezone": Option("지역 및 시간", "세션의 기본 시간대", "string", context="user"),
    "datestyle": Option("지역 및 시간", "날짜 출력 형식과 입력 순서", "string", context="user"),
}

MANAGER_FILE = "conf.d/90-manager.conf"
_MEMORY = {"B": 1, "kB": 1024, "8kB": 8192, "MB": 1024**2, "GB": 1024**3}
_TIME = {"ms": 1, "s": 1000, "min": 60000, "h": 3600000, "d": 86400000}
_NETWORKS = tuple(
    ipaddress.ip_network(net)
    for net in (
        "127.0.0.0/8",
        "::1/128",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "fc00::/7",
    )
)
_LINE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9_]*)[ \t]*=[ \t]*(?:'([^'\\\r\n]*)'|([^'\\#\r\n]+?))"
    r"[ \t]*(?:#.*)?"
)


def _addresses(value):
    addresses = []
    for part in value.split(","):
        token = part.strip()
        if "%" in token:
            raise SettingsError("수신 주소에는 IP만 입력하세요.")
        try:
            address = ipaddress.ip_address(token)
        except ValueError as error:
            raise SettingsError("수신 주소에는 IP만 입력하세요.") from error
        if not any(address in subnet for subnet in _NETWORKS):
            raise SettingsError("수신 주소에는 루프백 또는 사설 IP만 입력하세요.")
        addresses.append(str(address))
    if "127.0.0.1" not in addresses or len(addresses) != len(set(addresses)):
        raise SettingsError("관리 연결용 127.0.0.1을 포함하고 중복 주소를 제거하세요.")
    return ", ".join(addresses)


def _number(option, value):
    """Return the native value and its canonical user-facing representation."""
    if option.kind == "real":
        if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,10})?", value):
            raise SettingsError("소수 형식을 확인하세요.")
        number = Decimal(value)
        canonical = format(number.normalize(), "f")
    else:
        match = re.fullmatch(r"(-?[0-9]{1,12})[ \t]*([a-zA-Z]*)", value)
        if not match:
            raise SettingsError("정수와 단위를 확인하세요.")
        number = int(match[1])
        suffix = "kB" if match[2] == "KB" else match[2]
        canonical = str(number) + suffix
        if suffix:
            units = _MEMORY if option.unit in _MEMORY else _TIME
            if option.unit not in units or suffix not in units:
                raise SettingsError("지원하는 설정 단위를 확인하세요.")
            number, remainder = divmod(number * units[suffix], units[option.unit])
            if remainder:
                raise SettingsError("기본 단위의 정수 배수로 입력하세요.")
    if not Decimal(option.minimum) <= number <= Decimal(option.maximum):
        raise SettingsError("설정값이 허용 범위를 벗어났습니다.")
    return number, canonical


def _canonical(name, value):
    if not isinstance(value, str) or len(value) > 256 or not value.isascii():
        raise SettingsError("설정값 형식을 확인하세요.")
    value = value.strip(" \t")
    option = OPTIONS[name]
    if option.kind in ("integer", "real"):
        return _number(option, value)[1]
    if option.kind == "bool":
        if value.lower() in ("on", "true", "1"):
            return "on"
        if value.lower() in ("off", "false", "0"):
            return "off"
    elif option.kind == "enum":
        if name == "wal_compression" and value.lower() == "on":
            return "pglz"
        if value.lower() in option.choices:
            return value.lower()
    elif name == "listen_addresses":
        return _addresses(value)
    elif name == "timezone" and re.fullmatch(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*", value):
        return value
    elif name == "datestyle" and re.fullmatch(r"ISO,[ \t]*(?:MDY|DMY|YMD)", value.upper()):
        return "ISO, " + value[-3:].upper()
    raise SettingsError("설정값 형식을 확인하세요.")


def validate(values, metadata=None):
    if not isinstance(values, dict) or not all(name in OPTIONS for name in values):
        raise SettingsError("관리 화면에서 편집할 수 있는 항목만 입력하세요.")
    result = {}
    for name, value in values.items():
        try:
            result[name] = _canonical(name, value)
        except SettingsError as error:
            raise SettingsError(name + " · " + str(error)) from error
        if metadata is not None:
            field = metadata["settings"].get(name)
            if not field or not field["editable"]:
                raise SettingsError(name + " · 현재 버전에서 편집할 수 없습니다.")
            option = OPTIONS[name]
            if option.kind == "enum" and result[name] not in field["enum"]:
                raise SettingsError(name + " · 현재 버전에서 지원하는 값을 선택하세요.")
            if option.kind in ("integer", "real"):
                value = _number(option, result[name])[0]
                if not Decimal(field["min"]) <= value <= Decimal(field["max"]):
                    raise SettingsError(name + " · 현재 버전의 허용 범위를 확인하세요.")
    return result


def parse(text):
    """Accept only the manager's restricted, single-line configuration syntax."""
    if not isinstance(text, str) or len(text) > 32768 or "\x00" in text:
        raise SettingsError("설정 파일 크기 또는 형식을 확인하세요.")
    values = {}
    for line_number, line in enumerate(text.split("\n"), 1):
        line = line.strip(" \t\r")
        if not line or line.startswith("#"):
            continue
        match = _LINE.fullmatch(line)
        if not match or match[1].lower() in values:
            raise SettingsError(f"{line_number}행의 구문 또는 중복 항목을 확인하세요.")
        values[match[1].lower()] = match[2] if match[2] is not None else match[3]
    return validate(values)


def render(values):
    return "".join(f"{name} = '{value}'\n" for name, value in sorted(validate(values).items()))


def offline():
    settings = {}
    for name, option in OPTIONS.items():
        numeric = option.kind in ("integer", "real")
        settings[name] = {
            "type": option.kind,
            "unit": option.unit,
            "min": option.minimum if numeric else None,
            "max": option.maximum if numeric else None,
            "enum": list(option.choices),
            "description": option.description,
            "category": option.category,
            "context": option.context,
            "value": None,
            "source": None,
            "file": None,
            "line": None,
            "pending": False,
            "editable": True,
            "default": None,
        }
    return {
        "settings": settings,
        "files": [],
        "hba": [],
        "ident": [],
        "roles": [],
        "databases": [],
        "errors": False,
        "ssl": False,
    }


_METADATA = """
SET search_path = pg_catalog;
SELECT json_build_object(
  'settings', (SELECT json_agg(json_build_object(
      'name', lower(name), 'type', vartype, 'unit', unit, 'min', min_val, 'max', max_val,
      'enum', enumvals, 'description', short_desc, 'category', category, 'context', context,
      'value', CASE WHEN lower(name) IN ({names}) THEN setting END,
      'default', CASE WHEN lower(name) IN ({names}) THEN boot_val END,
      'source', source, 'file', sourcefile, 'line', sourceline, 'pending', pending_restart
    ) ORDER BY name) FROM pg_catalog.pg_settings WHERE strpos(name, '.') = 0),
  'files', (SELECT coalesce(json_agg(json_build_object(
      'name', lower(name), 'file', sourcefile, 'line', sourceline,
      'applied', applied, 'error', CASE
        -- The issuer replaces only the package's empty socket default at startup.
        WHEN name = 'unix_socket_directories' AND setting = ''
          AND error = 'setting could not be applied'
          AND sourcefile = {defaults}
          AND current_setting('server_version_num')::int >= 160000
          AND EXISTS (SELECT 1 FROM pg_catalog.pg_settings AS live
                      WHERE live.name = 'unix_socket_directories'
                        AND live.source = 'command line' AND live.setting = {issuer})
        THEN false ELSE error IS NOT NULL END
    ) ORDER BY seqno), '[]'::json) FROM pg_catalog.pg_file_settings),
  'hba', (SELECT coalesce(json_agg(json_build_object(
      'type', type, 'database', database, 'user_name', user_name, 'address', address,
      'netmask', netmask, 'auth_method', auth_method, 'file', to_jsonb(r)->>'file_name',
      'line', line_number, 'error', error IS NOT NULL
    ) ORDER BY coalesce((to_jsonb(r)->>'rule_number')::integer, line_number)), '[]'::json)
    FROM pg_catalog.pg_hba_file_rules AS r),
  'ident', (SELECT coalesce(json_agg(json_build_object(
      'map_name', map_name, 'sys_name', sys_name, 'pg_username', pg_username,
      'file', to_jsonb(m)->>'file_name', 'line', line_number, 'error', error IS NOT NULL
    ) ORDER BY coalesce((to_jsonb(m)->>'map_number')::integer, line_number)), '[]'::json)
    FROM pg_catalog.pg_ident_file_mappings AS m),
  'roles', (SELECT coalesce(json_agg(rolname ORDER BY rolname), '[]'::json)
    FROM pg_catalog.pg_roles),
  'databases', (SELECT coalesce(json_agg(datname ORDER BY datname), '[]'::json)
    FROM pg_catalog.pg_database WHERE datallowconn),
  'ssl', current_setting('ssl') = 'on'
);
"""


def _file_label(value, roots):
    if not value:
        return None
    path = Path(value)
    for root in roots:
        if path.parent == root.parent.parent / ".issuer" and re.fullmatch(
            r"1[6-9]-pg_(?:hba|ident)\.conf", path.name
        ):
            return path.name
        try:
            relative = str(path.relative_to(root))
        except ValueError:
            continue
        if relative == "postgresql.auto.conf" or re.fullmatch(
            r"(?:conf\.d/)?[A-Za-z0-9_-]+\.conf", relative
        ):
            return relative
    return "외부 파일"


def _visible(name, value):
    if value is None or name not in OPTIONS:
        return None
    # Do not echo arbitrary strings from an externally edited file or an error message.
    try:
        return _canonical(name, value)
    except SettingsError:
        return None


def _live_metadata(port, data, admin_password):
    names = ", ".join(pg_admin.literal(name) for name in OPTIONS)
    result = pg_admin.psql(
        port,
        data,
        "postgres",
        admin_password,
        _METADATA.format(
            names=names,
            defaults=pg_admin.literal(str(data.resolve(strict=True) / "conf.d/00-scripton.conf")),
            issuer=pg_admin.literal(str(data.resolve(strict=True).parent.parent / ".issuer")),
        ),
        admin=True,
    )
    roots = (data, data.resolve(strict=True))
    settings = {}
    for row in result["settings"]:
        name = row.pop("name")
        row["file"] = _file_label(row["file"], roots)
        row["enum"] = row["enum"] or []
        row["editable"] = (
            name in OPTIONS
            and row["type"] == OPTIONS[name].kind
            and (row["unit"] or "") == OPTIONS[name].unit
        )
        if row["editable"]:
            option = OPTIONS[name]
            row["description"] = option.description
            row["category"] = option.category
            if option.choices:
                row["enum"] = [choice for choice in option.choices if choice in row["enum"]]
            if option.kind in ("integer", "real"):
                row["min"] = str(max(Decimal(row["min"]), Decimal(option.minimum)))
                row["max"] = str(min(Decimal(row["max"]), Decimal(option.maximum)))
        for key in ("value", "default"):
            row[key] = _visible(name, row[key])
        if name in ("statement_timeout", "lock_timeout"):
            row["source"] = "관리 연결 전용"
        settings[name] = row
    result["settings"] = settings
    for group in ("files", "hba", "ident"):
        for row in result[group]:
            row["file"] = _file_label(row["file"], roots)
            if group == "files" and row["name"] not in settings:
                row["name"] = None
    result["errors"] = any(
        row["error"] for group in ("files", "hba", "ident") for row in result[group]
    )
    return result


def metadata(port, data, admin_password):
    return _live_metadata(port, data, admin_password)


def verify(port, data, admin_password, values, metadata=None):
    """Check the effective source and native value after a reload or restart."""
    state = metadata if metadata is not None else _live_metadata(port, data, admin_password)
    if state["errors"]:
        raise SettingsError("PostgreSQL에서 설정 파일 오류를 보고했습니다.")
    for name, expected in validate(values).items():
        row = state["settings"].get(name)
        if not row or row["pending"] or row["file"] != MANAGER_FILE or row["value"] is None:
            raise SettingsError(name + " · 적용된 설정과 출처를 확인하세요.")
        actual = row["value"]
        option = OPTIONS[name]
        if option.kind in ("integer", "real"):
            matches = _number(option, actual)[0] == _number(option, expected)[0]
        elif name == "timezone":
            matches = actual.lower() == expected.lower()
        else:
            matches = actual == expected
        if not matches:
            raise SettingsError(name + " · 적용된 설정값이 요청과 다릅니다.")
