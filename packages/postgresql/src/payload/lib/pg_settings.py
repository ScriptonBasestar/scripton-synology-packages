"""Instance-locked, allowlisted PostgreSQL settings transactions for DSM."""

import contextlib
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import tempfile
import time

import pg_admin as admin
import pg_migration as pg
import pg_settings_acl as acl
import pg_settings_schema as schema
import private_dir

CONFIG = "conf.d/90-manager.conf"
HBA = "pg_hba.conf"
IDENT = "pg_ident.conf"
HEADER = "# Owned by Scripton PostgreSQL Manager v1\n"
LIMIT = 65536


class Error(Exception):
    """Only messages safe to return to the administrator."""


def read(path, optional=False, limit=1048576):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if optional:
            return None
        raise
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
            raise Error("설정 파일의 소유자와 링크를 확인하세요.")
        raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise Error("설정 파일이 관리 한도를 초과했습니다.")
        return raw.decode("utf-8")


def write(path, before, after):
    """Compare again at publication. Never follow a destination link."""
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".settings-")
    try:
        with os.fdopen(fd, "wb") as stream:
            if after is not None:
                stream.write(after.encode())
                stream.flush()
                os.fsync(stream.fileno())
        if read(path, True) != before:
            raise Error("다른 작업에서 설정을 변경했습니다. 다시 조회하세요.")
        if after is None:
            path.unlink()
        else:
            os.replace(temporary, path)
        pg.sync_directory(path.parent)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def snapshot(data):
    directory = data / "conf.d"
    if directory.is_symlink() or not directory.is_dir():
        raise Error("conf.d 폴더를 확인하세요.")
    files = {
        key: read(data / key) for key in ("postgresql.conf", "postgresql.auto.conf", HBA, IDENT)
    }
    if not re.search(r"(?m)^\s*include_dir\s*=\s*'conf\.d'\s*(?:#.*)?$", files["postgresql.conf"]):
        raise Error("기존 postgresql.conf의 conf.d 포함 설정을 확인하세요.")
    for path in sorted(directory.glob("*.conf")):
        if not path.name.startswith("."):
            files["conf.d/" + path.name] = read(path)
    files.setdefault(CONFIG, None)
    if files[CONFIG] is not None and not files[CONFIG].startswith(HEADER):
        raise Error("사용자가 만든 90-manager.conf는 덮어쓸 수 없습니다.")
    return files


def projection(files):
    text = (files[CONFIG] or "")[len(HEADER) :]
    values = schema.parse(text)
    return dict(config=schema.render(values), values=values, **acl.parse(files[HBA], files[IDENT]))


def history_file(work, major):
    parent = work / "manager"
    if not parent.exists():
        private_dir.create(parent)
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise Error("관리 폴더의 소유자와 접근 권한을 확인하세요.")
    return parent / ("settings-" + major + ".json")


def history(path):
    raw = read(path, True, 8 * 1024 * 1024)
    if raw is None:
        return {"history": [], "events": []}
    state = json.loads(raw)
    if set(state) != {"history", "events"}:
        raise Error("설정 이력 파일 형식을 확인하세요.")
    for key, rows in state.items():
        if not isinstance(rows, list) or len(rows) > 20:
            raise Error("설정 이력 건수를 확인하세요.")
        for row in rows:
            fields = (
                {"date", "user", "status"}
                if key == "events"
                else {"id", "date", "user", "config", "hba", "ident"}
            )
            if set(row) != fields or not all(isinstance(v, str) for v in row.values()):
                raise Error("설정 이력 항목을 확인하세요.")
            if key == "history":
                row["config"] = schema.render(schema.parse(row["config"]))
                acl.references(row["hba"], row["ident"])
    return state


def runtime(*args):
    result = subprocess.run(
        [pg.ROOT / "scripts/runtimectl", *args],
        capture_output=True,
        timeout=15,
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
        check=True,
    )
    version = result.stdout.decode().strip()
    if not pg.VERSIONS.fullmatch(version):
        raise Error("인스턴스의 PostgreSQL 버전을 확인하세요.")
    return version


class Instance:
    def __init__(self, work, name, password):
        self.work = work
        self.password = password
        manager = work / "manager"
        migration = manager / "migration"
        if any(p.is_symlink() for p in (manager, migration)) or os.path.lexists(
            migration / "active"
        ):
            raise Error("이전 작업과 관리 경로를 확인하세요.")
        track, selected = read(work / ".runtime").split()
        self.version = runtime("resolve", track, selected)
        self.data = pg.data_path(work, self.version)
        self.major = self.version.split(".")[0]
        if read(self.data / "PG_VERSION").strip() != self.major:
            raise Error("데이터와 런타임의 버전이 다릅니다.")
        self.running = pg.pg_status(self.version, self.data)
        if self.running:
            self.version = runtime("active", self.data)
            if not password or "\x00" in password:
                raise Error("실행 중인 서버의 postgres 관리자 인증이 필요합니다.")
            self.port = int(self.setting("port"))
        os.environ["SCRIPTON_PG_VERSION"] = self.version
        self.log = pg.ROOT / "var" / "postgresql-console.log"
        if name != "primary":
            self.log = self.log.parent / "instances" / name / self.log.name
        self.path = history_file(work, self.major)
        self.state = history(self.path)
        self.files = snapshot(self.data)
        self.current = projection(self.files)
        self.meta = self.metadata()

    def setting(self, key):
        return (
            pg.command(self.version, "postgres", ["-D", self.data, "-C", key], timeout=15)
            .decode()
            .strip()
        )

    def query(self, sql):
        return admin.psql(self.port, self.data, "postgres", self.password, sql, admin=True)

    def metadata(self):
        if self.running:
            return schema.metadata(self.port, self.data, self.password)
        meta = schema.offline()
        meta["files"] = [
            dict(file=k, name="", line=None, applied=None, error=False)
            for k, v in self.files.items()
            if v is not None
        ]
        return meta

    def digest(self):
        parts = [
            read(self.work / ".registered"),
            self.version,
            self.running,
            self.files,
            self.state,
        ]
        return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()

    def view(self, message=""):
        return {
            **self.meta,
            **self.current,
            **self.state,
            "running": self.running,
            "digest": self.digest(),
            "message": message,
        }

    def check_rules(self, hba, ident):
        refs = acl.references(hba, ident)
        if not self.running:
            if hba or ident:
                raise Error("역할 권한 검사를 위해 서버 실행 중에 접속 규칙을 복원하세요.")
            return
        if not refs["roles"]:
            return
        catalog = self.query("""
            SELECT json_build_object(
              'roles', ARRAY(SELECT rolname FROM pg_catalog.pg_roles r WHERE rolcanlogin AND NOT
                (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
                AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member = r.oid)
                AND rolname <> 'scripton_monitor'),
              'databases', ARRAY(SELECT datname FROM pg_database
                                 WHERE datallowconn AND NOT datistemplate),
              'tls', current_setting('ssl') = 'on',
              'ca', current_setting('ssl_ca_file') <> '');
        """)
        if set(refs["roles"]) - set(catalog["roles"]) or set(refs["databases"]) - set(
            catalog["databases"]
        ):
            raise Error("접속 규칙에는 기존 일반 로그인 역할과 DB를 선택하세요.")
        if (refs["tls"] and not catalog["tls"]) or (refs["cert"] and not catalog["ca"]):
            raise Error("서버 TLS와 클라이언트 인증서 CA 설정을 확인하세요.")

    def plan(self, form):
        if form.get("digest") != self.digest():
            raise Error("조회 후 설정이나 실행 상태가 바뀌었습니다. 다시 조회하세요.")
        source = form
        if form.get("restore_id"):
            source = next((r for r in self.state["history"] if r["id"] == form["restore_id"]), None)
            if not source:
                raise Error("해당 복원 지점을 찾을 수 없습니다.")
        if any(len(source[key].encode()) > LIMIT for key in ("config", "hba", "ident")):
            raise Error("파일별 편집 한도는 64 KiB입니다.")
        preserve_rules = (
            not self.running and form.get("restore_id") and (source["hba"] or source["ident"])
        )
        if preserve_rules:
            source = dict(source, hba=self.current["hba"], ident=self.current["ident"])
        values = schema.validate(schema.parse(source["config"]), metadata=self.meta)
        hba, ident, warnings = acl.rewrite(
            self.files[HBA], self.files[IDENT], source["hba"], source["ident"]
        )
        config = schema.render(values)
        updated = {CONFIG: HEADER + config if values else None, HBA: hba, IDENT: ident}
        if any(len((value or "").encode()) > 1048576 for value in updated.values()):
            raise Error("변경 후 파일이 관리 한도를 초과합니다.")
        final = projection({**self.files, **updated})
        if preserve_rules:
            warnings.append("중지 상태에서는 서버 설정만 복원하고 현재 인증 규칙을 유지합니다.")
        changed = {k: v for k, v in updated.items() if self.files[k] != v}
        if not changed:
            raise Error("변경된 설정이 없습니다.")
        if HBA in changed or IDENT in changed:
            self.check_rules(final["hba"], final["ident"])
            for key, filename in (("hba_file", HBA), ("ident_file", IDENT)):
                if self.setting(key) != str(self.data / filename):
                    raise Error("외부 인증 파일을 사용하는 인스턴스입니다.")
        old = self.current["values"]
        keys = [k for k in set(old) | set(values) if old.get(k) != values.get(k)]
        restart = False
        for key in keys:
            row = self.meta["settings"].get(key)
            if not row or not row["editable"]:
                raise Error("현재 런타임에서 지원하지 않는 설정이 있습니다.")
            restart |= row["context"] == "postmaster"
            if row.get("file") == "postgresql.auto.conf":
                warnings.append(key + " 설정은 postgresql.auto.conf에서 재정의됩니다.")
        if "listen_addresses" in keys or HBA in changed:
            warnings.append("접속 주소와 허용 대역, DSM 방화벽 및 TLS 구성을 함께 확인하세요.")
        if set(keys) & {"work_mem", "shared_buffers", "max_connections", "maintenance_work_mem"}:
            warnings.append(
                "동시 연결과 쿼리별 메모리 사용량을 고려해 NAS의 가용 메모리를 확인하세요."
            )
        preview = dict(
            config=config,
            hba=final["hba"],
            ident=final["ident"],
            warnings=warnings,
            restart=restart,
            digest=self.digest(),
        )
        return preview, changed, final

    def start(self):
        pg.start_server(self.version, self.data, self.log)

    def reload(self):
        sql = "SELECT to_json(pg_conf_load_time()::text);"
        before = self.query(sql)
        pg.command(self.version, "pg_ctl", ["reload", "-D", self.data], timeout=15)
        for _ in range(20):
            time.sleep(0.15)
            if self.query(sql) != before:
                return
        raise Error("서버가 설정을 다시 읽었는지 확인할 수 없습니다.")

    def event(self, user, status):
        entry = dict(date=time.strftime("%Y-%m-%d %H:%M:%S"), user=user, status=status)
        self.state["events"] = [entry, *self.state["events"][:19]]
        pg.atomic_json(self.path, self.state)

    def apply(self, form, user):
        preview, changed, final = self.plan(form)
        values = final["values"]
        mode = form.get("mode")
        if mode not in (("restart", "reload") if self.running else ("save",)):
            raise Error("서버 상태에 맞는 적용 방식을 선택하세요.")
        if mode == "reload" and preview["restart"]:
            raise Error("변경 항목에 서버 재시작이 필요합니다.")
        if self.running and self.meta["errors"]:
            raise Error("기존 설정 파일의 오류를 먼저 확인하세요.")
        backup = {key: self.current[key] for key in ("config", "hba", "ident")}
        records = self.state["history"]
        if not records or any(records[0][k] != v for k, v in backup.items()):
            records.insert(
                0,
                dict(
                    backup,
                    id=secrets.token_hex(16),
                    user=user,
                    date=time.strftime("%Y-%m-%d %H:%M:%S"),
                ),
            )
            del records[20:]
        if snapshot(self.data) != self.files:
            raise Error("설정 파일이 변경되었습니다. 다시 조회하세요.")
        pg.atomic_json(self.path, self.state)
        published = []
        stopped = False
        signalled = False
        try:
            for key, value in changed.items():
                published.append(key)
                write(self.data / key, self.files[key], value)
            if not self.setting("port").isdigit():
                raise Error("서버 설정 검사에 실패했습니다.")
            if self.running:
                staged = self.metadata()
                # A changed postmaster GUC can report an error until restart.
                # Check it with postgres -C above, then against the new server below.
                for group in ("files", "hba", "ident"):
                    for row in staged[group]:
                        if not row["error"]:
                            continue
                        if (
                            group == "files"
                            and mode == "restart"
                            and staged["settings"].get(row["name"], {}).get("context")
                            == "postmaster"
                        ):
                            continue
                        raise Error("서버 설정 또는 인증 파일에 오류가 있습니다.")
            if snapshot(self.data) != {**self.files, **changed}:
                raise Error("검사 중 설정이 변경되었습니다.")
            if mode == "restart":
                pg.stop(self.version, self.data)
                stopped = True
                self.start()
            elif mode == "reload":
                signalled = True
                self.reload()
            if self.running:
                self.meta = self.metadata()
                if self.meta["errors"]:
                    raise Error("설정 파일 오류가 감지되었습니다.")
                schema.verify(self.port, self.data, self.password, values, metadata=self.meta)
                for key in self.current["values"].keys() - values.keys():
                    row = self.meta["settings"][key]
                    if row["file"] == CONFIG or row["pending"]:
                        raise Error("설정 해제를 확인하지 못했습니다.")
            self.event(user, mode + " 완료")
        except Exception as failure:
            try:
                if stopped:
                    pg.stop(self.version, self.data)
                for key in reversed(published):
                    path = self.data / key
                    if read(path, True) == changed[key]:
                        write(path, changed[key], self.files[key])
                if self.running and not pg.pg_status(self.version, self.data):
                    self.start()
                elif signalled:
                    self.reload()
                if self.running:
                    self.query("SELECT to_json(true);")
                if snapshot(self.data) != self.files:
                    raise Error("다른 작업에서 수정한 파일은 보존했습니다.")
                self.event(user, "적용 실패 · 이전 설정 복원")
            except Exception as recovery:
                raise Error(
                    "설정 복구를 완료하지 못했습니다. 서버 상태와 변경 이력을 확인하세요."
                ) from recovery
            raise Error(
                "적용 검증에 실패해 이전 설정을 복원했습니다. 설정 출처와 로그를 확인하세요."
            ) from failure
        self.files.update(changed)
        self.current = final
        if not self.running:
            self.meta = self.metadata()
        return self.view(
            "설정을 저장했습니다."
            if not self.running
            else "설정을 적용하고 DB 연결을 확인했습니다."
        )


def handle(form, user):
    shares = [entry.resolve() for entry in (pg.ROOT / "shares").iterdir() if entry.is_dir()]
    if len(shares) != 1:
        raise Error("패키지 전용 공유 폴더를 확인하세요.")
    try:
        fd = pg.lock_package(shares[0])
        try:
            name = form["instance"]
            _, work = pg.resolve_work({"share": str(shares[0]), "instance": name})
            target = Instance(work, name, form.get("admin_password", ""))
            if form["action"] == "settings-read":
                return target.view()
            if form["action"] == "settings-preview":
                return target.plan(form)[0]
            return target.apply(form, user)
        finally:
            os.close(fd)
    except (
        acl.SettingsError,
        schema.SettingsError,
        admin.ManagementError,
        pg.MigrationError,
    ) as error:
        raise Error(str(error)) from error
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        raise Error("설정 파일과 이력, 인스턴스 상태를 확인하세요.") from error
