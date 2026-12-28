"""Read-only migration estimates and catalog checks for package-managed clusters."""

import hashlib
import json
import os
import re
import time
from pathlib import Path

LIVE = """
WITH file_errors AS MATERIALIZED (
 SELECT name, setting, error FROM pg_file_settings WHERE error IS NOT NULL
)
SELECT json_build_object(
 'data',current_setting('data_directory'),
 'version',current_setting('server_version_num')::int,
 'admin',(SELECT rolsuper FROM pg_roles WHERE rolname=current_user),
 'tablespaces',(SELECT count(*) FROM pg_tablespace WHERE spcname NOT IN ('pg_default','pg_global')),
 'disabled',(SELECT count(*) FROM pg_database WHERE NOT datallowconn AND datname <> 'template0'),
 'slots',(SELECT count(*) FROM pg_replication_slots),
 'subscriptions',(SELECT count(*) FROM pg_subscription),
 'overrides',(SELECT COALESCE(json_agg(json_build_array(f.name,f.setting,s.setting)), '[]'::json)
    FROM file_errors f JOIN pg_settings s ON s.name=f.name
    WHERE f.error='setting could not be applied' AND s.source='command line'
    AND f.name IN ('listen_addresses','unix_socket_directories')),
 'settings_errors',(SELECT count(*) FROM file_errors)
    + (SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL)
    + (SELECT count(*) FROM pg_ident_file_mappings WHERE error IS NOT NULL),
 'pending_restart',(SELECT count(*) FROM pg_settings WHERE pending_restart),
 'databases',(SELECT json_agg(datname ORDER BY datname) FROM pg_database WHERE datallowconn),
 'sessions',(SELECT count(*) FROM pg_stat_activity
    WHERE backend_type='client backend' AND pid <> pg_backend_pid()),
 'clients',(SELECT COALESCE(json_agg(row_to_json(c)), '[]'::json) FROM (
    SELECT datname AS database, usename AS "user", left(application_name,128) AS application, state
    FROM pg_stat_activity WHERE backend_type='client backend' AND pid <> pg_backend_pid()
    ORDER BY backend_start LIMIT 100) c)
);
"""


def inspect_live(pg, version, host, port, secret, source):
    live = pg.query(version, host, port, secret, LIVE)
    if not live["admin"] or Path(live["data"]).resolve() != source.resolve():
        raise pg.MigrationError("관리자 권한과 대상 인스턴스의 데이터 경로를 확인하세요.")
    if live["version"] // 10000 != int(source.parent.name):
        raise pg.MigrationError("실행 중인 서버의 메이저 버전이 일치하지 않습니다.")
    # PostgreSQL reports file settings shadowed by startup flags as errors.
    # Match both the packaged defaults and the exact socket of this instance.
    private = isinstance(host, Path)
    expected = []
    if private:
        expected.append(["listen_addresses", "127.0.0.1, ::1", ""])
        expected.append(["unix_socket_directories", "", str(host)])
    elif live["version"] >= 160000:
        expected.append(["unix_socket_directories", "", str(source.parent.parent / ".issuer")])
    for item in live.pop("overrides"):
        if item in expected:
            expected.remove(item)
            live["settings_errors"] -= 1
    return live


def blockers(live):
    return [
        label
        for key, label in (
            ("tablespaces", "사용자 테이블스페이스"),
            ("disabled", "접속이 차단된 DB"),
            ("slots", "복제 슬롯"),
            ("subscriptions", "논리 복제 구독"),
            ("settings_errors", "설정 파일 오류"),
        )
        if live[key]
    ]


def extension_files(binary, name, version):
    # PGDG installs extension control files under the versioned share directory.
    directory = binary.parents[4] / "usr/share/postgresql" / binary.parent.name / "extension"
    if not re.fullmatch(r"[A-Za-z0-9_.+-]+", name) or not re.fullmatch(
        r"[A-Za-z0-9_.+-]+", version
    ):
        return "warn"
    if not (directory / (name + ".control")).is_file():
        return "block"
    if not (directory / (name + "--" + version + ".sql")).is_file():
        return "warn"
    return "ok"


def recent_backup(share, work):
    import pg_backup

    try:
        folder = share / "backups" / work.name / pg_backup.identity(work)
        for directory in (folder.parent.parent, folder.parent, folder):
            if not directory.exists():
                return "warn", "완료된 인스턴스 백업이 없습니다. 별도 백업을 준비하세요."
            pg_backup.directory(directory)
        latest = None
        for manifest in folder.glob("*.tar.gz.json"):
            record = pg_backup.published(folder, manifest.name[:-5])
            if record and (not latest or record["created"] > latest["created"]):
                latest = record
        if latest:
            timestamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(latest["created"]))
            return (
                "ok",
                f"최근 완료 {timestamp} · 파일 및 기록 일치. 체크섬과 복원은 별도 확인하세요.",
            )
    except (OSError, KeyError, TypeError, ValueError):
        return "warn", "기존 백업 파일과 기록을 확인할 수 없습니다."
    return "warn", "완료된 인스턴스 백업이 없습니다. 별도 백업을 준비하세요."


def inspect(pg, share, work, info, source_version, target, secret, method):
    checks = []
    report = dict(
        checks=checks,
        source_version=source_version,
        target_version=target,
        running=info["running"],
        clients=[],
        extensions=[],
        disk=None,
    )

    def add(label, level, message):
        checks.append(dict(label=label, level=level, message=message))

    source = pg.data_path(work, source_version)
    binary = pg.runtime(target)
    if method == "copy" and not os.access(binary / "pg_upgrade", os.X_OK):
        add("이관 도구", "block", "대상 런타임에 pg_upgrade 실행 파일이 없습니다.")
    else:
        add("이관 도구", "ok", f"{source_version} → {target} · 대상 실행 파일 확인")
    try:
        marker = source / "PG_VERSION"
        if marker.is_symlink() or marker.read_text(encoding="ascii").strip() != source.parent.name:
            raise pg.MigrationError("데이터 버전과 런타임이 일치하지 않습니다.")
        if os.path.lexists(pg.data_path(work, target)):
            raise pg.MigrationError("대상 데이터 디렉터리가 이미 있습니다.")
        pg.validate_source_paths(source)
        add("데이터 경로", "ok", "원본 버전과 설정 경로 확인")
        disk = pg.space_requirements(source, work)
        report["disk"] = disk
        add(
            "디스크",
            "block" if disk["shortfall"] else "ok",
            (
                "원본 {used:,} · 예상 필요 {required:,} · 여유 {free:,} · 부족 {shortfall:,} 바이트"
            ).format(**disk),
        )
    except (OSError, ValueError, pg.MigrationError) as error:
        add(
            "데이터 경로",
            "block",
            str(error)
            if isinstance(error, pg.MigrationError)
            else "데이터 경로와 읽기 권한을 확인하세요.",
        )
        return report
    try:
        port = pg.command(target, "postgres", ["-D", source, "-C", "port"], timeout=8)
        if port.strip() != str(info["port"]).encode("ascii"):
            raise pg.MigrationError("수신 포트가 일치하지 않습니다.")
        add("대상 설정", "ok", "대상 서버가 설정을 읽고 동일한 포트를 반환했습니다.")
    except pg.MigrationError:
        add(
            "대상 설정", "block", "대상 버전에서 설정을 읽을 수 없습니다. 설정과 포트를 확인하세요."
        )
    add("백업", *recent_backup(share, work))
    if not info["running"]:
        add("실행 상태", "warn", "중지 상태입니다. DB·확장·권한 검사는 이관 중 수행합니다.")
    else:
        live = inspect_live(pg, target, "127.0.0.1", info["port"], secret, source)
        problems = blockers(live)
        add(
            "원본 설정과 복제",
            "block" if problems else "ok",
            " · ".join(problems) if problems else "설정 오류와 자동 이관 제한 항목 없음",
        )
        if live["pending_restart"]:
            add("재시작 대기", "warn", f"재시작 대기 설정 {live['pending_restart']}개")
        try:
            grants = pg.checked_grants(work, target, "127.0.0.1", info["port"], secret)
            add("앱 DB 발급", "ok", f"현재 발급된 DB {len(grants)}개 확인")
        except pg.MigrationError as error:
            add("앱 DB 발급", "block", str(error))
        report["clients"] = live["clients"]
        add(
            "접속 영향",
            "warn" if live["sessions"] else "ok",
            f"클라이언트 연결 {live['sessions']}개 · 최대 100개 표시. "
            "이관 전에 앱 쓰기를 중지하세요.",
        )
        deadline = time.monotonic() + 15
        for database in live["databases"]:
            if time.monotonic() >= deadline:
                add("확장 검사", "warn", "조회 시간 제한으로 일부 DB는 이관 중 검사합니다.")
                break
            installed = pg.query(
                target,
                "127.0.0.1",
                info["port"],
                secret,
                "SELECT COALESCE(json_agg(json_build_array(extname,extversion) ORDER BY extname),"
                "'[]'::json) FROM pg_extension;",
                database=database,
            )
            for name, version in installed:
                level = extension_files(binary, name, version)
                report["extensions"].append(
                    dict(database=database, name=name, version=version, level=level)
                )
                if level != "ok":
                    reason = "제어 파일 누락" if level == "block" else "설치 스크립트 확인 필요"
                    add("확장", level, f"{database} · {name} {version} · {reason}")
        add(
            "확장 파일",
            "warn" if any(e["level"] != "ok" for e in report["extensions"]) else "ok",
            f"설치된 확장 {len(report['extensions'])}건 확인. "
            "라이브러리 호환성은 이관 중 검사합니다.",
        )
    add(
        "최종 검증",
        "warn",
        "실제 이관 시 원본 정지 후 백업과 대상 서버를 검증합니다."
        + (" pg_upgrade --check도 실행합니다." if method == "copy" else ""),
    )
    return report


def checksum(path):
    if path.is_symlink() or not path.is_file() or not path.stat().st_size:
        raise ValueError("invalid migration backup")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_backup(pg, job, state):
    try:
        for filename, digest in state["backup_sha256"].items():
            if filename not in ("backup.sql", "restore.sql") or checksum(job / filename) != digest:
                raise ValueError
        if set(state["backup_sha256"]) != {"backup.sql", "restore.sql"}:
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise pg.MigrationError("이관 백업의 파일 또는 SHA-256 검증에 실패했습니다.") from error


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


# Compare stable names and definitions, never cluster-local OIDs or statistics.
# Sort ACLs because dump/restore may apply grants in a different order.
OBJECTS = """
WITH schemas AS (
    SELECT oid, nspname, nspowner, nspacl FROM pg_namespace
    WHERE nspname !~ '^pg_' AND nspname <> 'information_schema'
), relations AS (
    SELECT c.*, s.nspname FROM pg_class c JOIN schemas s ON c.relnamespace=s.oid
    WHERE c.relkind IN ('r','p','v','m','f','S','i','I')
), objects AS (
    SELECT 'schema' AS kind, jsonb_build_array(nspname,pg_get_userbyid(nspowner),
        ARRAY(SELECT a::text FROM unnest(nspacl) a ORDER BY a::text COLLATE "C")) AS item
    FROM schemas
    UNION ALL
    SELECT 'relation', jsonb_build_array(nspname,relname,relkind,relpersistence,
        pg_get_userbyid(relowner),relrowsecurity,relforcerowsecurity,
        ARRAY(SELECT jsonb_build_array(pg_get_userbyid(grantor),
            CASE WHEN grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(grantee)::text END,
            grantee=0,privilege_type,is_grantable)
            FROM aclexplode(relacl)
            WHERE NOT (__SOURCE_MAJOR__ < 17 AND grantee=relowner AND privilege_type='MAINTAIN')
            ORDER BY 1))
    FROM relations
    UNION ALL
    SELECT 'column', jsonb_build_array(r.nspname,r.relname,a.attname,
        format_type(a.atttypid,a.atttypmod),a.attnotnull,a.attidentity,a.attgenerated,
        pg_get_expr(d.adbin,d.adrelid),
        ARRAY(SELECT v::text FROM unnest(a.attacl) v ORDER BY v::text COLLATE "C"))
    FROM relations r JOIN pg_attribute a ON a.attrelid=r.oid
    LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
    WHERE a.attnum>0 AND NOT a.attisdropped AND r.relkind NOT IN ('i','I')
    UNION ALL
    SELECT 'index', jsonb_build_array(r.nspname,r.relname,pg_get_indexdef(i.indexrelid),
        i.indisvalid,i.indisunique,i.indisprimary)
    FROM relations r JOIN pg_index i ON i.indexrelid=r.oid
    UNION ALL
    SELECT 'constraint', jsonb_build_array(r.nspname,r.relname,c.conname,c.contype,
        c.convalidated,pg_get_constraintdef(c.oid))
    FROM relations r JOIN pg_constraint c ON c.conrelid=r.oid
    WHERE __SOURCE_MAJOR__ >= 18 OR c.contype <> 'n'
    UNION ALL
    SELECT 'trigger', jsonb_build_array(r.nspname,r.relname,t.tgname,t.tgenabled,
        pg_get_triggerdef(t.oid))
    FROM relations r JOIN pg_trigger t ON t.tgrelid=r.oid WHERE NOT t.tgisinternal
    UNION ALL
    SELECT 'sequence', jsonb_build_array(schemaname,sequencename,data_type,start_value,
        min_value,max_value,increment_by,cycle,cache_size,last_value)
    FROM pg_sequences WHERE schemaname IN (SELECT nspname FROM schemas)
    UNION ALL
    SELECT 'database', jsonb_build_array(datname,
        ARRAY(SELECT a::text FROM unnest(datacl) a ORDER BY a::text COLLATE "C"))
    FROM pg_database WHERE datname=current_database()
    UNION ALL
    SELECT 'routine', jsonb_build_array(s.nspname,p.proname,
        pg_get_function_identity_arguments(p.oid),pg_get_userbyid(p.proowner),p.prosecdef,
        ARRAY(SELECT a::text FROM unnest(p.proacl) a ORDER BY a::text COLLATE "C"))
    FROM pg_proc p JOIN schemas s ON p.pronamespace=s.oid
)
SELECT COALESCE(json_agg(json_build_array(kind,item)
    ORDER BY kind COLLATE "C", item::text COLLATE "C"),'[]'::json) FROM objects;
"""

ROLE_GRANTS = """
SELECT json_build_object(
    'roles',(SELECT json_agg(json_build_array(rolname,rolsuper,rolinherit,rolcreaterole,
        rolcreatedb,rolcanlogin,rolreplication,rolbypassrls,rolconnlimit,rolvaliduntil)
        ORDER BY rolname COLLATE "C") FROM pg_roles WHERE rolname !~ '^pg_'),
    'members',(SELECT json_agg(json_build_array(r.rolname,u.rolname,m.admin_option,
        COALESCE((to_jsonb(m)->>'inherit_option')::boolean,u.rolinherit),
        COALESCE((to_jsonb(m)->>'set_option')::boolean,true))
        ORDER BY r.rolname COLLATE "C",u.rolname COLLATE "C",m.admin_option)
        FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.roleid JOIN pg_roles u ON u.oid=m.member
        WHERE u.rolname !~ '^pg_')
);
"""


def object_inventory(query, version, sock, port, secret, databases, source_major):
    # Both inventories use the target client. Normalize by the original server:
    # PG17 introduced MAINTAIN, PG18 represents NOT NULL in pg_constraint too.
    sql = OBJECTS.replace("__SOURCE_MAJOR__", str(int(source_major)))
    roles = query(version, sock, port, secret, ROLE_GRANTS)
    objects = {}
    for name, _owner in databases:
        rows = query(version, sock, port, secret, sql, database=name)
        objects[name] = fingerprint(rows)
    return {"grants": fingerprint(roles), "databases": objects}
