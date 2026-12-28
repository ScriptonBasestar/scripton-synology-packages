"""Independent physical and app backup schedules for a single cluster."""

import datetime
import errno
import fcntl
import json
import os
import re
import stat
import sys
import syslog
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pg_backup as backup
import pg_migration as pg
import pg_online

DEFAULT = {
    "frequency": "off", "hour": 3, "keep": 7, "days": 30, "last": "", "note": "",
    "mode": "offline", "database": "", "state": "idle", "archive": "",
    "attempts": 0, "retry_at": 0,
}
MAX_ATTEMPTS = 3
RETRY_SECONDS = 300
PHYSICAL = "physical"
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
        raise ValueError("예약 백업 방식과 앱 DB를 확인하세요.")
    result = dict(DEFAULT, frequency=frequency, mode=mode, database=database)
    for key, low, high in (("hour", 0, 23), ("keep", 1, 365), ("days", 1, 3650)):
        if not re.fullmatch("[0-9]{1,4}", str(data[key])) or not low <= int(data[key]) <= high:
            raise ValueError("예약 시각과 보존 범위를 확인하세요.")
        result[key] = int(data[key])
    return result


def target(state):
    return state["database"] or PHYSICAL


def load_record(path, identifier):
    record = {"id": identifier, "selected": PHYSICAL, "policies": {}}
    if not os.path.lexists(path):
        return record
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or info.st_size > 16384):
        raise ValueError("예약 파일 권한을 확인하세요.")
    stored = json.loads(path.read_text(encoding="utf-8"))
    if stored["id"] != identifier:
        raise ValueError("예약 대상이 변경되었습니다.")
    if "policies" not in stored:
        # The original single policy remains active and retains its last run.
        selected = target(policy(stored))
        entries = {selected: stored}
    else:
        selected = stored["selected"]
        entries = stored["policies"]
        if not isinstance(entries, dict) or selected not in entries:
            raise ValueError("예약 대상을 확인하세요.")
    for name, previous in entries.items():
        state = policy(previous)
        for field in ("last", "note", "state", "archive", "attempts", "retry_at"):
            if field in previous:
                state[field] = previous[field]
        if (target(state) != name or not isinstance(state["note"], str)
                or not isinstance(state["last"], str)
                or state["state"] not in ("idle", "running", "complete", "failed", "skipped")
                or type(state["attempts"]) is not int or not 0 <= state["attempts"] <= MAX_ATTEMPTS
                or type(state["retry_at"]) is not int or state["retry_at"] < 0
                or (state["retry_at"] and state["attempts"] >= MAX_ATTEMPTS)
                or not isinstance(state["archive"], str)
                or (state["archive"] and not backup.ARCHIVE.fullmatch(state["archive"]))
                or (state["state"] == "running" and not state["archive"])):
            raise ValueError("예약 기록을 확인하세요.")
        if state["state"] == "failed" and state["retry_at"]:
            if previous.get("transient") is True:
                state["transient"] = True
            else:
                # Earlier records did not classify failures. Never replay an ambiguous attempt.
                state.update(retry_at=0, note="원인 미확인 · 자동 재시도 중단")
        record["policies"][name] = state
    record["selected"] = selected
    return record


def result(record, targets):
    policies = dict(record["policies"])
    policies.setdefault(PHYSICAL, dict(DEFAULT))
    for name in targets:
        policies.setdefault(name, dict(DEFAULT, mode="online", database=name))
    # Retain the selected policy at the top level for existing API callers.
    return dict(policies[record["selected"]], id=record["id"], targets=targets,
                policies=list(policies.values()))


def run(action, share, name, form=None):
    share, work = pg.resolve_work({"share": str(share), "instance": name})
    fd = os.open(share / ".postgresql-instances.lock", os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as package:
        fcntl.flock(package, fcntl.LOCK_SH | fcntl.LOCK_NB)
        share, work = pg.resolve_work({"share": str(share), "instance": name})
        identifier = backup.identity(work)
        if action == "tick" and not os.path.lexists(work / "manager" / "backup-policy.json"):
            return
        manager = backup.directory(work / "manager", create=True)
        path = manager / "backup-policy.json"
        fd = os.open(manager / ".schedule.lock", os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "r+b") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            record = load_record(path, identifier)
            if action == "tick":
                for state in record["policies"].values():
                    dispatch(share, work, path, record, state)
                return
            try:
                targets = pg_online.targets(work)
            except ValueError:
                # An invalid grant must not prevent disabling a previously saved policy.
                targets = []
            if action == "set":
                if form["id"] != identifier:
                    raise ValueError("인스턴스가 변경되었습니다. 다시 읽으세요.")
                state = policy(form)
                key = target(state)
                if key != PHYSICAL and key not in targets and state["frequency"] != "off":
                    raise ValueError("자동 발급이 완료된 앱 DB를 선택하세요.")
                previous = record["policies"].get(key, DEFAULT)
                for field in ("last", "note", "state", "archive", "attempts"):
                    state[field] = previous[field]
                if previous["retry_at"]:
                    state["note"] = "정책 변경으로 대기 중인 백업 요청을 취소했습니다."
                    if previous["state"] == "idle":
                        state["state"] = "skipped"
                record["policies"][key] = state
                record["selected"] = key
                pg.atomic_json(path, record)
            elif action != "get":
                raise ValueError("예약 작업을 확인하세요.")
            return result(record, targets)


def due(state, now):
    frequency = state["frequency"]
    return (frequency != "off" and now.hour == state["hour"]
            and (frequency != "weekly" or now.weekday() == 0)
            and (frequency != "monthly" or now.day == 1))


def failed(work, state, now, storage=False, transient=False):
    retry = (transient and not storage and state["attempts"] < MAX_ATTEMPTS and due(state, now)
             and state["last"] == now.date().isoformat())
    reason = ("백업 공간 또는 할당량 부족" if storage
              else "백업 실패 · 발급 상태와 경로를 확인하세요.")
    if transient:
        reason = "백업 작업자 일시 부족"
    state.update(state="failed", transient=retry,
                 retry_at=int(time.time()) + RETRY_SECONDS if retry else 0,
                 note=reason + (" · 5분 뒤 재시도 예정" if retry else " · 자동 재시도 종료"))
    syslog.syslog(syslog.LOG_ERR, "PostgreSQL scheduled backup failed: "
                  + work.name + "/" + target(state) + " attempt=" + str(state["attempts"]))


def dispatch(share, work, path, record, state):
    now = datetime.datetime.now()
    today = now.date().isoformat()
    if state["state"] == "running":
        try:
            outcome = backup.scheduled_result(share, work, state["archive"], state["database"])
        except (OSError, ValueError, KeyError, TypeError):
            outcome = {"state": "failed"}
        if outcome["state"] == "running":
            return
        if outcome["state"] == "complete":
            state.update(state="complete", note="백업 완료 · " + state["archive"], retry_at=0)
        else:
            failed(work, state, now, outcome.get("storage", False))
        pg.atomic_json(path, record)
    if not due(state, now):
        if state["retry_at"]:
            if state["state"] == "idle":
                state.update(state="skipped", note="건너뜀 · 다른 백업 중 예약 시간 종료")
            else:
                state.update(note="백업 실패 · 예약 시간 종료")
            state["retry_at"] = 0
            pg.atomic_json(path, record)
        return
    if state["last"] == today:
        if not state["retry_at"] or state["retry_at"] > time.time():
            return
    else:
        state.update(attempts=0, archive="", retry_at=0, state="idle")

    def launched(archive):
        state.update(last=today, state="running", archive=archive, retry_at=0,
                     attempts=state["attempts"] + 1, note="예약 백업 진행 중 · " + archive)
        pg.atomic_json(path, record)

    try:
        version, data = backup.backup_source(work)
        running = pg.pg_status(version, data)
        if state["mode"] == "offline" and running:
            state.update(last=today, state="skipped", retry_at=0,
                         note="건너뜀 · 실행 중인 서버는 자동 중지하지 않습니다.")
        elif state["mode"] == "online" and not running:
            state.update(last=today, state="skipped", retry_at=0,
                         note="건너뜀 · 온라인 백업 대상 인스턴스가 중지되어 있습니다.")
        else:
            action = "online" if state["database"] else "scheduled"
            job = backup.handle(action, str(share), work.name, state["database"] or None,
                                on_launch=launched)
            if job.get("archive"):
                return
            # The instance has one writer. A busy slot does not consume an attempt.
            state.update(last=today, state="idle", retry_at=int(time.time()) + 60,
                         note="다른 백업 완료 대기 중")
    except backup.WorkerUnavailable:
        failed(work, state, now, transient=True)
    except (OSError, ValueError, pg.MigrationError, KeyError, TypeError) as error:
        if state["state"] != "running":
            state.update(last=today, attempts=state["attempts"] + 1)
        storage = isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT)
        failed(work, state, now, storage)
    pg.atomic_json(path, record)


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
