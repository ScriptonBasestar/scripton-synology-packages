#!/bin/sh
# DSM executes this script before displaying the uninstall wizard.
[ -n "${SYNOPKG_TEMP_LOGFILE:-}" ] || exit 1
exec /usr/bin/python3 -I - >"${SYNOPKG_TEMP_LOGFILE}" <<'PY'
import configparser
import html
import json
import os
import re
import subprocess
import sys

korean = os.environ.get("SYNOPKG_DSM_LANGUAGE") == "krn"
labels = {
    "title": "제거" if korean else "Remove",
    "keep": "데이터 보관" if korean else "Keep data",
    "backup": "백업 후 데이터 삭제" if korean else "Back up and delete data",
    "purge": "백업 없이 데이터 삭제" if korean else "Delete data without backup",
    "mode": "데이터 처리" if korean else "Data",
    "backup_label": "백업 폴더" if korean else "Backup directory",
    "confirm_label": "공유 폴더/채널 이름 확인" if korean else "Confirm share/channel name",
    "backup_desc": (
        "백업 경로를 입력하세요. 채널의 @CHANNEL_DIR@/backups를 사용하려면 @data/backups, "
        "다른 공유 폴더는 /volume1/backups/forgejo처럼 입력하세요. 패키지 사용자에게 쓰기 권한이 필요합니다."
        if korean else
        "Enter @data/backups to use the data share backups folder or an absolute directory "
        "such as /volume1/backups/forgejo. The package user needs write access."
    ),
    "confirm_desc": (
        "데이터를 삭제하려면 위에 표시된 공유 폴더/채널 이름을 정확히 입력하세요. "
        "백업 없이 삭제하면 복구할 수 없습니다."
        if korean else
        "To delete data, enter the exact share/channel name shown above. "
        "Deletion cannot be undone without a backup."
    ),
    "retained": (
        "채널의 @CHANNEL_DIR@/backups 폴더의 백업은 데이터 삭제 시 보관됩니다. "
        "공유 폴더 자체는 유지됩니다. PostgreSQL 데이터베이스, DSM 역방향 프록시 규칙, "
        "DNS 레코드와 인증서는 별도로 확인하세요."
        if korean else
        "Backups in the @CHANNEL_DIR@/backups folder are retained when data is removed. "
        "The shared folder remains. PostgreSQL databases, DSM reverse proxy rules, "
        "DNS records and certificates require separate attention."
    ),
    "unavailable": (
        "공유 폴더와 인스턴스 목록을 읽을 수 없어 데이터를 보관합니다. 패키지 제거 후에도 데이터는 유지됩니다."
        if korean else
        "The shared folder and instance inventory could not be read. Data will be kept after removal."
    ),
}
items = []
try:
    shares_dir = "/var/packages/@PKG_ID@/shares"
    entries = os.listdir(shares_dir)
    if len(entries) != 1:
        raise ValueError("expected one shared folder")
    name = entries[0]
    sys.path.insert(0, "/var/packages/@PKG_ID@/target/lib")
    from channel_layout import channel_root
    share = str(channel_root())
    if not os.path.isdir(share):
        raise ValueError("shared folder is unavailable")
    if not os.path.isfile(os.path.join(share, "instances", "primary", "custom", "conf", "app.ini")):
        raise ValueError("primary configuration is unavailable")
    instances = ["primary"]
    instance_dir = os.path.join(share, "instances")
    if os.path.lexists(instance_dir):
        if os.path.islink(instance_dir) or not os.path.isdir(instance_dir):
            raise ValueError("instance directory is unavailable")
        for entry in sorted(os.listdir(instance_dir)):
            if entry == "primary":
                continue
            path = os.path.join(instance_dir, entry)
            if os.path.islink(path) or not os.path.isdir(path):
                raise ValueError("instance entry is not a directory")
            marker = os.path.join(path, ".registered")
            if os.path.islink(marker) or not os.path.isfile(marker):
                raise ValueError("instance is not registered")
            if not os.path.isfile(os.path.join(path, "custom", "conf", "app.ini")):
                raise ValueError("registered instance configuration is unavailable")
            instances.append(entry)
    share_name = html.escape(name + "/@CHANNEL_DIR@")
    instance_names = ", ".join(html.escape(item) for item in instances)
    if korean:
        description = "공유 폴더: {}<br>등록된 인스턴스: {}<br>이 폴더의 Forgejo 데이터를 처리합니다.".format(
            share_name, instance_names
        )
    else:
        description = "Shared folder: {}<br>Registered instances: {}<br>Forgejo data in this folder is affected.".format(
            share_name, instance_names
        )
    databases = []
    for instance in instances:
        work = os.path.join(instance_dir, instance)
        parser = configparser.RawConfigParser()
        with open(os.path.join(work, "custom", "conf", "app.ini"), encoding="utf-8") as stream:
            parser.read_string("[DEFAULT]\n" + stream.read())
        if parser.get("database", "DB_TYPE") == "postgres":
            databases.append(html.escape(instance) + " / " + html.escape(parser.get("database", "NAME")))
    if databases:
        description += ("<br>보존되는 PostgreSQL DB: " if korean else "<br>Retained PostgreSQL databases: ")
        description += ", ".join(databases)
    items.append({
        "type": "combobox", "desc": description,
        "subitems": [{"key": "wizard_remove_mode", "desc": labels["mode"],
                      "defaultValue": "keep", "editable": False,
                      "store": [["keep", labels["keep"]], ["backup-purge", labels["backup"]],
                                ["purge", labels["purge"]]],
                      "validator": {"allowBlank": False}}],
    })
    choices = []
    try:
        output = subprocess.run(["/usr/syno/sbin/synoshare", "--enum"], capture_output=True,
                                text=True, timeout=5, check=True).stdout.splitlines()
        for share_item in output[4:]:
            share_item = share_item.strip()
            if not re.fullmatch(r"[\w _-]+", share_item):
                continue
            try:
                path = subprocess.run(["/usr/syno/sbin/synoshare", "--get-real-path", share_item],
                                      capture_output=True, text=True, timeout=5, check=True).stdout.strip()
            except subprocess.CalledProcessError:
                mapping = subprocess.run(["/usr/syno/sbin/synoshare", "--getmap", share_item],
                                         capture_output=True, text=True, timeout=5, check=True).stdout
                found = re.search(r"\[(/volume[0-9]+/[^\]\n]+)\]", mapping)
                path = found.group(1) if found else ""
            if re.fullmatch(r"/volume[0-9]+/[^/]+", path) and os.path.isdir(path):
                choices.append([path, path])
    except (OSError, subprocess.SubprocessError):
        pass
    backup_field = {"key": "wizard_backup_dir", "desc": labels["backup_label"],
                    "editable": True, "store": choices, "validator": {"allowBlank": True}}
    try:
        with open(os.path.join(share, "instances", "primary", "custom", "conf", "backup-destination"),
                  encoding="utf-8") as stream:
            value = stream.read().strip()
        if (value.startswith("/") or value == "@data/backups" or value.startswith("@data/backups/")) and "\n" not in value and "\r" not in value:
            backup_field["defaultValue"] = value
    except OSError:
        pass
    items.append({"type": "combobox", "desc": labels["backup_desc"],
                  "subitems": [backup_field]})
    items.append({"type": "textfield", "desc": labels["confirm_desc"],
                  "subitems": [{"key": "wizard_confirm_share", "desc": labels["confirm_label"],
                                "validator": {"allowBlank": True}}]})
    items.append({"desc": labels["retained"]})
except (OSError, ValueError, ImportError, configparser.Error):
    items = [{"desc": labels["unavailable"]}]

print(json.dumps([{"step_title": "@DISPLAYNAME@ " + labels["title"], "items": items}],
                 ensure_ascii=True))
PY
