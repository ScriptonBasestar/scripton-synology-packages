"""Optional physical and Forgejo logical backup windows."""

import datetime
import fcntl
import json
import os
import re
import stat
import sys
import syslog
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pg_backup as backup
import pg_migration as pg
import pg_online

DEFAULT = {
    "frequency": "off", "hour": 3, "keep": 7, "days": 30, "last": "", "note": "",
    "mode": "offline", "database": "",
}
FREQUENCIES = ("off", "daily", "weekly", "monthly")


def policy(data):
    frequency = data["frequency"]
    if frequency not in FREQUENCIES:
        raise ValueError("예약 주기를 확인하세요.")
    mode = data.get("mode", "offline")
    database = data.get("database", "")
    if ((mode == "offline" and database != "")
            or (mode == "online" and database not in pg_online.DATABASES)
            or mode not in ("online", "offline")):
        raise ValueError("예약 백업 방식과 Forgejo DB를 확인하세요.")
    result = dict(DEFAULT, frequency=frequency, mode=mode, database=database)
    for key, low, high in (("hour", 0, 23), ("keep", 1, 365), ("days", 1, 3650)):
        if not re.fullmatch("[0-9]{1,4}", str(data[key])) or not low <= int(data[key]) <= high:
            raise ValueError("예약 시각과 보존 범위를 확인하세요.")
        result[key] = int(data[key])
    return result


def run(action, share, name, form=None):
    share, work = pg.resolve_work({"share": str(share), "instance": name})
    fd = os.open(share / ".postgresql-instances.lock", os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as package:
        fcntl.flock(package, fcntl.LOCK_SH | fcntl.LOCK_NB)
        share, work = pg.resolve_work({"share": str(share), "instance": name})
        identifier = backup.identity(work)
        if action == "tick" and not (work / "manager" / "backup-policy.json").exists():
            return
        manager = backup.directory(work / "manager", create=True)
        path = manager / "backup-policy.json"
        fd = os.open(manager / ".schedule.lock", os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "r+b") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = dict(DEFAULT, id=identifier)
            if os.path.lexists(path):
                info = path.lstat()
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077
                    or info.st_size > 4096
                ):
                    raise ValueError("예약 파일 권한을 확인하세요.")
                record = json.loads(path.read_text(encoding="utf-8"))
                if record["id"] != identifier:
                    raise ValueError("예약 대상이 변경되었습니다.")
                state.update(policy(record), last=record["last"], note=record["note"])
            if action == "tick":
                dispatch(share, work, path, state)
                return state
            try:
                targets = pg_online.targets(work)
            except ValueError:
                # Keep the offline policy and its disable control usable when
                # issuance metadata is damaged. Online requests still fail closed.
                targets = []
            if action == "set":
                if form["id"] != identifier:
                    raise ValueError("인스턴스가 변경되었습니다. 다시 읽으세요.")
                state.update(policy(form), last=state["last"], note=state["note"])
                if state["mode"] == "online" and state["database"] not in targets:
                    raise ValueError("자동 발급이 완료된 Forgejo DB를 선택하세요.")
                pg.atomic_json(path, state)
            return dict(state, targets=targets)


def dispatch(share, work, path, state):
    now = datetime.datetime.now()
    frequency = state["frequency"]
    today = now.date().isoformat()
    if (
        frequency == "off"
        or now.hour != state["hour"]
        or state["last"] == today
        or (frequency == "weekly" and now.weekday() != 0)
        or (frequency == "monthly" and now.day != 1)
    ):
        return
    # Reserve the date before launching: an interrupted tick cannot double-submit.
    state.update(last=today, note="요청 확인 중 · 백업 목록에서 완료 여부를 확인하세요.")
    pg.atomic_json(path, state)
    try:
        version, data = backup.backup_source(work)
        running = pg.pg_status(version, data)
        if state["mode"] == "offline" and running:
            state["note"] = "건너뜀 · 실행 중인 서버는 자동 중지하지 않습니다."
        elif state["mode"] == "online" and not running:
            state["note"] = "건너뜀 · 온라인 백업 대상 인스턴스가 중지되어 있습니다."
        else:
            if state["mode"] == "online":
                result = backup.handle("online", str(share), work.name, state["database"])
            else:
                result = backup.handle("scheduled", str(share), work.name)
            state["note"] = (
                "예약 백업 요청 접수 · 완료 여부는 백업 목록에서 확인하세요."
                if result and result.get("archive")
                else "건너뜀 · 다른 백업 작업 진행 중"
            )
    except (OSError, ValueError, pg.MigrationError, KeyError, TypeError):
        state["note"] = "예약 요청 실패 · 이관 상태와 백업 경로를 확인하세요."
    pg.atomic_json(path, state)


def tick():
    links = list((pg.ROOT / "shares").iterdir())
    if len(links) != 1 or not links[0].is_symlink():
        raise ValueError("invalid package share")
    share = links[0].resolve(strict=True)
    if (share / ".postgresql-package-state").read_text().strip() != Path(
        "/proc/sys/kernel/random/boot_id"
    ).read_text().strip():
        return
    root = share / "instances"
    if root.is_symlink():
        raise ValueError("unexpected instances link")
    for work in root.iterdir():
        if not pg.INSTANCE.fullmatch(work.name) or not (work / ".registered").is_file():
            continue
        try:
            run("tick", share, work.name)
        except (OSError, ValueError, pg.MigrationError, KeyError, TypeError):
            syslog.syslog(
                syslog.LOG_WARNING, "PostgreSQL backup schedule unavailable: " + work.name
            )


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["tick"]:
        tick()
    else:
        try:
            print(json.dumps({"result": run(*sys.argv[1:], form=json.load(sys.stdin))}))
        except (OSError, ValueError, pg.MigrationError, KeyError, TypeError):
            print(json.dumps({"error": "예약 대상과 입력 범위, 관리 폴더 권한을 확인하세요."}))
