"""Forgejo installation and management settings. Expose only allowlisted fields."""

import os
import re
import sys
from pathlib import Path

# key -> section, INI key, new install, upstream fallback, Korean and English labels
FIELDS = {
    "title": (
        "",
        "APP_NAME",
        "Forgejo",
        "Forgejo: Beyond coding. We forge.",
        "서비스 이름",
        "Service name",
    ),
    "registration": (
        "service",
        "DISABLE_REGISTRATION",
        "true",
        "false",
        "회원가입",
        "Self-registration",
    ),
    "signin": ("service", "REQUIRE_SIGNIN_VIEW", "true", "false", "로그인 필수", "Require sign-in"),
    "privacy": (
        "repository",
        "DEFAULT_PRIVATE",
        "private",
        "last",
        "새 저장소 기본 공개 범위",
        "New repository visibility",
    ),
    "force": (
        "repository",
        "FORCE_PRIVATE",
        "false",
        "false",
        "신규 저장소 비공개 강제",
        "Force new repositories private",
    ),
    "ssh": ("server", "START_SSH_SERVER", "true", "false", "내장 SSH", "Built-in SSH"),
    "lfs": ("server", "LFS_START_SERVER", "true", "false", "Git LFS", "Git LFS"),
    "actions": ("actions", "ENABLED", "false", "true", "Forgejo Actions", "Forgejo Actions"),
}
DEFAULTS = {key: spec[2] for key, spec in FIELDS.items()}
PREFIX = "wizard_policy_"
BOOLEAN = {"true": ("사용", "On"), "false": ("사용 안 함", "Off")}
OPTIONS = {
    "title": {},
    "registration": {"true": ("차단", "Closed"), "false": ("허용", "Open")},
    "privacy": {
        "private": ("비공개", "Private"),
        "public": ("공개", "Public"),
        "last": ("마지막 선택", "Last choice"),
    },
}
TITLE = r"[\w .:()&+/-]{1,80}"


def schema(ko=True):
    return [
        {
            "key": key,
            "label": spec[4 if ko else 5],
            "initial": spec[2],
            "options": {k: v[0 if ko else 1] for k, v in OPTIONS.get(key, BOOLEAN).items()},
        }
        for key, spec in FIELDS.items()
    ]


def validate(values):
    if values.keys() != FIELDS.keys():
        raise ValueError("설정 항목이 누락되었습니다.")
    for field in schema():
        key = field["key"]
        value = values[key]
        if key == "title":
            if not re.fullmatch(TITLE, value) or value != value.strip():
                raise ValueError(
                    "서비스 이름은 1~80자의 문자, 숫자, 공백 또는 .:()&+/-_ 만 사용하세요."
                )
        elif value not in field["options"]:
            raise ValueError(field["label"] + " 설정을 확인하세요.")
    return values


def submitted(form):
    return validate({k: form[PREFIX + k] for k in FIELDS if PREFIX + k in form})


def parse(text):
    """Index lines instead of serializing the entire INI, including unknown keys."""
    section = ""
    entries = {}
    ends = {}
    lines = text.splitlines(keepends=True)
    for index, raw in enumerate(lines):
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            if not re.fullmatch(r"\[[^\[\]]+\]", line):
                raise ValueError("지원하지 않는 설정 섹션입니다.")
            ends[section] = index
            section = line[1:-1].strip().lower()
            if not section or section in ends or section == "default":
                raise ValueError("중복되거나 모호한 설정 섹션입니다.")
            continue
        key, sep, value = line.partition("=")
        if not sep or not key.strip() or value.endswith("\\") or '"""' in value:
            raise ValueError("지원하지 않는 여러 줄 또는 특수 설정입니다.")
        address = (section, key.strip().upper())
        if address in entries:
            raise ValueError("중복 설정 키를 먼저 정리하세요.")
        entries[address] = (index, value.strip())
    ends[section] = len(lines)
    return lines, entries, ends


def read(text):
    _, entries, _ = parse(text)
    values = {}
    for key, (section, option, _, fallback, *_) in FIELDS.items():
        value = entries.get((section, option), (None, fallback))[1]
        values[key] = value if key == "title" else value.lower()
    disabled = entries.get(("server", "DISABLE_SSH"), (None, "false"))[1].lower()
    if disabled not in BOOLEAN or (disabled == "true" and values["ssh"] == "true"):
        raise ValueError("SSH 설정이 일치하지 않습니다.")
    return validate(values)


def update(text, values, *, initial=False):
    validate(values)
    lines, entries, ends = parse(text)
    old = {} if initial else read(text)
    changes = {}
    for key, value in values.items():
        if old.get(key) == value:
            continue
        changes[FIELDS[key][:2]] = value
        if key == "ssh":
            changes["server", "DISABLE_SSH"] = "false" if value == "true" else "true"
        if key == "registration":
            changes["service", "SHOW_REGISTRATION_BUTTON"] = "false" if value == "true" else "true"
    additions = {}
    newline = "\r\n" if "\r\n" in text else "\n"
    for (section, key), value in changes.items():
        address = (section, key)
        line = f"{key} = {value}{newline}"
        if address in entries:
            lines[entries[address][0]] = line
        else:
            additions.setdefault(section, []).append(line)
    for section in sorted(additions, key=lambda s: ends.get(s, len(lines) + 1), reverse=True):
        if section not in ends:
            lines.extend([newline + "[" + section + "]" + newline, *additions[section]])
        else:
            pos = ends[section]
            if pos and not lines[pos - 1].endswith("\n"):
                lines[pos - 1] += newline
            lines[pos:pos] = additions[section]
    result = "".join(lines)
    if read(result) != values:
        raise ValueError("설정 저장 결과가 요청과 다릅니다.")
    return result


def summary(text, ko):
    """Only public settings, ports and the database backend may reach the wizard."""
    values = read(text)
    _, entries, _ = parse(text)
    result = []
    for field in schema(ko):
        value = values[field["key"]]
        result.append(field["label"] + " · " + field["options"].get(value, value))
    for key in ("HTTP_PORT", "SSH_LISTEN_PORT"):
        port = entries.get(("server", key), (None, ""))[1]
        if re.fullmatch("[0-9]{1,5}", port):
            result.append(key + " · " + port)
    backend = entries.get(("database", "DB_TYPE"), (None, ""))[1]
    if backend in ("postgres", "sqlite3"):
        result.append("DB · " + backend)
    return result


def existing_shares(ko):
    """Inspect only this package's fixed primary layout, without following links."""
    import pwd
    import stat

    package = "@PKG_ID@"
    channel = "@CHANNEL_DIR@"
    try:
        uid = pwd.getpwnam(package).pw_uid
        volumes = list(Path("/").iterdir())
    except (KeyError, OSError):
        return {}
    previews = {}
    for volume in volumes:
        if not re.fullmatch(r"volume[0-9]+", volume.name) or volume.is_symlink():
            continue
        try:
            shares = list(volume.iterdir())
        except OSError:
            continue
        for share in shares:
            if not re.fullmatch(r"[\w -]+", share.name):
                continue
            try:
                if not stat.S_ISDIR(share.lstat().st_mode):
                    continue
                folder = share
                for part in (channel, "instances", "primary", "custom", "conf"):
                    folder = folder / part
                    info = folder.lstat()
                    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid:
                        raise ValueError("unexpected instance directory")
                config = folder / "app.ini"
                fd = os.open(config, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(fd)
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_uid != uid
                        or info.st_nlink != 1
                        or info.st_size > 1048576
                    ):
                        continue
                    items = summary(stream.read(1048577).decode(), ko)
                previews[share.name] = items if share.name not in previews else []
            except (ValueError, OSError):
                continue
    return previews


if __name__ == "__main__":
    try:
        request = submitted(os.environ)
        if sys.argv[1:] == ["validate"]:
            sys.exit(0)
        if len(sys.argv) != 3 or sys.argv[1] != "initialize":
            raise ValueError("invalid settings operation")
        # postinst only calls this for its private, unpublished app.ini.new.
        path = Path(sys.argv[2])
        if path.name != "app.ini.new" or path.is_symlink():
            raise ValueError("invalid staging file")
        result = update(path.read_text(encoding="utf-8"), request, initial=True)
        path.write_text(result, encoding="utf-8")
    except (OSError, ValueError) as exc:
        sys.exit("Forgejo settings: " + str(exc))
