#!/bin/sh
set -eu
exec /usr/bin/python3 -I - "$(dirname "$0")" >"${SYNOPKG_TEMP_LOGFILE}" <<'PY'
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import instance_settings as policy

ko = os.environ.get("SYNOPKG_DSM_LANGUAGE") == "krn"
source = "install_options_krn" if ko else "install_options"
with (Path(sys.argv[1]) / source).open(encoding="utf-8") as stream:
    pages = json.load(stream)


def choice(key, label, default, options):
    return {"type": "combobox", "subitems": [{
        "key": "wizard_valkey_" + key, "desc": label, "defaultValue": default,
        "editable": False, "store": options, "validator": {"allowBlank": False},
    }]}


def manual_field(key, label, default=""):
    return {"key": "wizard_valkey_" + key, "desc": label, "defaultValue": default,
            "validator": {"allowBlank": True}}


enabled = [["true", "사용" if ko else "Enabled"], ["false", "끄기" if ko else "Disabled"]]
pages.insert(3, {
    "step_title": "캐시와 세션" if ko else "Cache and sessions",
    "items": [
        {"desc": (
            "새 설치에만 적용됩니다. 자동 연결은 실행 중인 Scripton Valkey에 Forgejo 전용 인스턴스를 만듭니다. "
            "내장 기능을 선택하면 아래 옵션은 무시됩니다. Valkey를 사용하려면 캐시와 세션 중 하나 이상을 선택하세요."
            if ko else
            "New installations only. Automatic setup creates a dedicated instance on a running Scripton Valkey package. "
            "Built-in mode ignores the options below. Enable cache, sessions or both to use Valkey."
        )},
        choice("mode", "연결 방식" if ko else "Connection", "builtin", [
            ["builtin", "내장 기능" if ko else "Built-in"],
            ["auto", "Valkey 자동 연결" if ko else "Automatic Valkey"],
            ["manual", "Valkey 직접 입력" if ko else "Manual Valkey"],
        ]),
        choice("cache", "Valkey 캐시" if ko else "Valkey cache", "true", enabled),
        choice("session", "Valkey 세션" if ko else "Valkey sessions", "true", enabled),
        {"type": "textfield", "desc": (
            "직접 입력 시에만 사용합니다. NAS 내부의 전용 Valkey에 연결하세요. 비밀번호는 필수입니다."
            if ko else
            "Manual setup only. Connect to a dedicated local Valkey instance. A password is required."
        ), "subitems": [
            manual_field("host", "호스트" if ko else "Host", "127.0.0.1"),
            manual_field("port", "포트" if ko else "Port", "6379"),
            manual_field("username", "사용자 이름 (선택)" if ko else "Username (optional)"),
        ]},
        {"type": "password", "subitems": [
            manual_field("password", "Valkey 비밀번호" if ko else "Valkey password"),
        ]},
        {"desc": "작업 큐 설정은 유지됩니다." if ko else "Queue settings are preserved."},
    ],
})

# File Station lists actual shares through the logged-in DSM session.
shares_api = {"api": "SYNO.FileStation.List", "method": "list_share", "version": 2,
              "baseParams": {"additional": '["real_path"]'}, "root": "shares",
              "fields": ["name", {"name": "real_path", "mapping": "additional.real_path"}]}
for page in pages:
    for item in page["items"]:
        for field in item.get("subitems", []):
            if (field.get("key") == "wizard_db_type"
                    and Path("/var/packages/scripton-postgresql/target/lib/pg_issuer.py").is_file()):
                field["defaultValue"] = "postgres-auto"
            if field.get("key") == "wizard_default_backup":
                field.pop("store", None)
                field["api_store"] = shares_api
                field["displayField"] = "name"
                field["valueField"] = "real_path"
                field["autoSelect"] = False
                field["forceSelection"] = False
                field["emptyText"] = "/volume1/backups/forgejo"
# Report listener collisions as a hint. Installation validates the selected
# ports again after the old service has stopped.
occupied = set()
for socket_table in ("/proc/net/tcp", "/proc/net/tcp6"):
    try:
        for row in Path(socket_table).read_text().splitlines()[1:]:
            fields = row.split()
            if len(fields) > 3 and fields[3] == "0A":
                occupied.add(int(fields[1].rsplit(":", 1)[1], 16))
    except (OSError, ValueError):
        continue
default_ports = [int("@PORT_HTTP@"), int("@PORT_SSH@")]
busy_ports = [port for port in default_ports if port in occupied]
if busy_ports:
    pages[1]["items"].append({"desc": (
        "현재 사용 중인 기본 포트: " if ko else "Default ports currently in use: "
    ) + ", ".join(map(str, busy_ports)) + (
        ". 기존 설치를 재사용할 때는 기존 포트를 유지합니다." if ko else
        ". Reused installations keep their existing ports."
    )})
# DSM 7.2.2 introduced the custom Vue wizard renderer. Keep the legacy
# editable field on older systems or if DSM does not supply a build number.
version = os.environ.get("SYNOPKG_DSM_VERSION_BUILD", "")
if not version:
    try:
        match = re.search(r'^buildnumber="?(\d+)"?$', Path("/etc.defaults/VERSION").read_text(), re.M)
        version = match.group(1) if match else ""
    except OSError:
        pass
fields = policy.schema(ko)
existing = policy.existing_shares(ko)
builds = re.findall(r"\d+", version)
if builds and int(builds[-1]) >= 72806:
    for page in pages:
        page["items"] = [
            item for item in page["items"]
            if not any(field.get("key") == "wizard_default_backup"
                       for field in item.get("subitems", []))
        ]
    # The modern port editor shares the same field names as the legacy page.
    port_source = (Path(sys.argv[1]) / "install_ports.js").read_text(encoding="utf-8")
    port_options = {"http": "@PORT_HTTP@", "ssh": "@PORT_SSH@",
                    "korean": ko, "occupied": sorted(occupied)}
    port_page = next(index for index, page in enumerate(pages)
                     if any(field.get("key") == "wizard_http_port"
                            for item in page.get("items", [])
                            for field in item.get("subitems", [])))
    pages[port_page] = {
        "custom_render_fn": port_source.replace("__PORT_OPTIONS__", json.dumps(port_options)),
        "custom_render_name": "forgejo_install_ports"
    }
    source = (Path(sys.argv[1]) / "backup_browser.js").read_text(encoding="utf-8")
    options = {"key": "wizard_default_backup", "initial": "@data/backups", "korean": ko}
    pages.insert(1, {"custom_render_fn": source.replace("__BACKUP_OPTIONS__", json.dumps(options)),
                     "custom_render_name": "forgejo_backup_browser"})
    admin_page = next(index for index, page in enumerate(pages)
                      if any(field.get("key") == "wizard_admin_password"
                             for item in page.get("items", [])
                             for field in item.get("subitems", [])))
    generator = (Path(sys.argv[1]) / "install_password.js").read_text(encoding="utf-8")
    location = (Path(sys.argv[1]) / "install_location.js").read_text(encoding="utf-8")
    options = {"ko": ko, "page": pages.pop(admin_page), "defaultShare": "@PKG_ID@",
               "fields": fields, "existing": existing}
    # One form owns the install mode and its conditional account requirements.
    pages[0] = {
        "custom_render_fn": generator.replace("__LOCATION_MIXIN__", location).replace(
            "__ADMIN_OPTIONS__", json.dumps(options)),
        "custom_render_name": "forgejo_install_admin"
    }
else:
    import html
    hint = "새 설치에만 적용합니다. 기존 설정은 유지됩니다." if ko else "New installations only. Existing settings are preserved."
    items = [{"desc": hint}]
    for field in fields:
        option = {"key": policy.PREFIX + field["key"], "desc": field["label"],
                  "defaultValue": field["initial"], "validator": {"allowBlank": False}}
        choices = field["options"]
        if choices:
            option.update({"editable": False, "store": list(choices.items())})
        items.append({"type": "combobox" if choices else "textfield", "subitems": [option]})
    for name, summary in existing.items():
        if summary:
            items.append({"desc": html.escape(name + " — " + " / ".join(summary))})
    pages.append({"step_title": "서비스와 접근 정책" if ko else "Service and access", "items": items})
print(json.dumps(pages, ensure_ascii=True))
PY
