"""Exercise a built SPK in an isolated Linux namespace using disposable clusters."""

import base64
import errno
import http.client
import json
import os
import pwd
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from contextvars import ContextVar
from pathlib import Path
from unittest.mock import patch

ROOT = Path("/var/packages/scripton-postgresql")
TARGET = ROOT / "target"
CONTROL = ROOT / "scripts/instancectl"
LIB = TARGET / "lib"
ADMIN = secrets.token_hex(24)
APP = secrets.token_hex(24)
# Each Podman network namespace runs one sequential matrix. Never recycle a
# listener within it, even after stop: old TCP connections may still be closing.
PORT_PAIRS = iter(range(15433, 16370 - 1, 2))  # stay below the Valkey fixture
RESERVED_PORTS: set[int] = set()
PRIMARY_PORT = ContextVar("primary_port")
ROUTES = [(15, 16), (16, 17), (17, 18), (18, 19), (15, 19), (16, 19), (17, 19)]


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def run(*args, extra=None, stdin=None, fail=None):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(ROOT / "var"), "LC_ALL": "C.UTF-8"}
    result = subprocess.run(
        args, input=stdin, capture_output=True, text=True, timeout=120, env={**env, **(extra or {})}
    )
    if (not fail and result.returncode) or (
        fail and (not result.returncode or fail not in result.stderr)
    ):
        diagnostic = result.stderr[-1200:].replace(ADMIN, "[redacted]").replace(APP, "[redacted]")
        for key, value in (extra or {}).items():
            if value and key.endswith("_password"):
                diagnostic = diagnostic.replace(value, "[redacted]")
        raise RuntimeError(f"{args[0]} returned {result.returncode}: {diagnostic}")
    return result.stdout.strip()


def install():
    require(os.geteuid() != 0 and pwd.getpwuid(os.geteuid()).pw_name == ROOT.name, "package UID")
    os.umask(0o077)
    ROOT.mkdir()
    (ROOT / "shares").mkdir()
    (ROOT / "var").mkdir()
    TARGET.mkdir()
    with tarfile.open("/package.spk") as outer:
        for member in outer:
            if member.name.startswith("scripts/"):
                outer.extract(member, ROOT, filter="data")
        with tarfile.open(fileobj=outer.extractfile("package.tgz"), mode="r:gz") as payload:
            payload.extractall(TARGET, filter="data")
    return json.loads(run(ROOT / "scripts/runtimectl", "catalog"))


def sql(version, statement, *, user="ci_app", database="ci_app", port=None, fail=None):
    if port is None:
        port = PRIMARY_PORT.get()
    return run(
        TARGET / "bin/pg",
        "psql",
        "-XAtqw",
        "-v",
        "ON_ERROR_STOP=1",
        "-v",
        "VERBOSITY=verbose",
        "-h",
        "127.0.0.1",
        "-p",
        str(port),
        "-U",
        user,
        "-d",
        database,
        stdin=statement,
        fail=fail,
        extra={"SCRIPTON_PG_VERSION": version, "PGPASSWORD": APP if user == "ci_app" else ADMIN},
    )


def create(version, instance="primary"):
    port = PRIMARY_PORT.get() + {"primary": 0, "sibling": 1}[instance]
    env = {
        "PG_RUNTIME_TRACK": "pin",
        "PG_RUNTIME_VERSION": version,
        "PG_INSTANCE_PORT": str(port),
        "PG_ADMIN_PASSWORD": ADMIN,
        "PG_APP_ROLE": "ci_app",
        "PG_APP_DATABASE": "ci_app",
        "PG_APP_PASSWORD": APP,
    }
    if instance == "primary":
        run(CONTROL, "init-primary", extra=env)
    else:
        run(CONTROL, "create", instance, extra=env)
    run(CONTROL, "start", instance)
    actual = sql(version, "SELECT inet_server_port();", port=port)
    require(actual == str(port), f"{instance}: expected PostgreSQL port {port}, got {actual}")


def seed(version):
    sql(
        version,
        """
        CREATE SCHEMA project;
        CREATE TABLE project.parent (id integer PRIMARY KEY);
        CREATE TABLE project.child (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            parent_id integer REFERENCES project.parent(id), value text NOT NULL
        );
        CREATE UNIQUE INDEX child_value ON project.child(value);
        CREATE FUNCTION project.normalize() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN NEW.value := trim(NEW.value); RETURN NEW; END $$;
        CREATE TRIGGER normalize BEFORE INSERT ON project.child
            FOR EACH ROW EXECUTE FUNCTION project.normalize();
        INSERT INTO project.parent VALUES (1);
        INSERT INTO project.child(parent_id, value) VALUES (1, ' 한글 🐘 ');
        REVOKE ALL ON project.child FROM PUBLIC;
    """,
    )
    sql(
        version,
        "CREATE ROLE ci_reader NOLOGIN; GRANT USAGE ON SCHEMA project TO ci_reader; "
        "GRANT SELECT ON project.child TO ci_reader;",
        user="postgres",
    )


def verify(version):
    require(
        json.loads(run(CONTROL, "info", "primary"))["runtime_version"] == version,
        "wrong active runtime",
    )
    require(sql(version, "SELECT id, value FROM project.child;") == "1|한글 🐘", "row changed")
    require(
        sql(
            version,
            "SELECT has_table_privilege('ci_reader','project.child','SELECT'), "
            "has_table_privilege('ci_reader','project.child','UPDATE');",
        )
        == "t|f",
        "ACL",
    )
    require(
        sql(
            version,
            "BEGIN; INSERT INTO project.child(parent_id,value) VALUES (1,' test ') "
            "RETURNING id,value; ROLLBACK;",
        )
        == "2|test",
        "identity or trigger",
    )
    sql(version, "INSERT INTO project.child(parent_id,value) VALUES (2,'invalid');", fail="23503")
    sql(version, "INSERT INTO project.child(parent_id,value) VALUES (1,'한글 🐘');", fail="23505")
    sql(version, "SET ROLE ci_reader; DELETE FROM project.child;", user="postgres", fail="42501")


def migrate(share, action, **fields):
    request = {"share": str(share), "instance": "primary", "action": action, **fields}
    reply = json.loads(
        run("/usr/bin/python3", "-I", LIB / "pg_migration.py", stdin=json.dumps(request))
    )
    require(reply.get("ok"), f"{action}: {reply.get('error')}")
    return reply["result"]


def wait_for(query, expected):
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        state = query()
        if state["state"] not in ("running", "cutover-running", "recover-running"):
            require(state["state"] == expected, f"expected {expected}: {state}")
            return state
        time.sleep(0.25)
    raise TimeoutError(f"waiting for {expected}")


def provision_apps(work):
    import pg_issuer

    grants = {}
    for package in ("scripton-forgejo-lts", "scripton-forgejo-stable"):
        request = {
            "action": "issue",
            "instance": "primary",
            "id": (work / ".registered").read_text().strip(),
            "secret": secrets.token_hex(32),
        }
        pg_issuer.provision(request, package)
        grants[package] = request
    return grants


def simulate_interruption(work, job, state, checkpoint):
    """Reproduce durable cutover checkpoints using a real, stopped migration fixture."""
    import pg_migration as pg

    old, new = state["source_version"], state["target_version"]
    src, dst = pg.data_path(work, old), pg.data_path(work, new)
    dst.parent.mkdir(mode=0o700, exist_ok=True)
    src.rename(job / "source-data")
    (job / "target-data").rename(dst)
    pg.publish_runtime(work, new, state["target_policy"])
    journal = json.loads((job / "issuance.json").read_text())
    entries = list(journal["target"].values())
    require(len(entries) == 2, "two issuance receipts required")
    for entry in entries[:1] if checkpoint == "grant-switch" else entries:
        package = entry["claim"]["consumer"]
        pg.atomic_json(work / "manager/issuance" / (package + ".json"), entry)
    # The worker is absent. No live process is stopped or signalled.
    state.update(phase=checkpoint, state="cutover-running", worker_pid=0)
    pg.atomic_json(job / "status.json", state)
    if checkpoint == "target-starting":
        pg.start_server(new, dst, job / "target.log")
        sql(
            new,
            "CREATE TABLE project.after_cutover (v text); "
            "INSERT INTO project.after_cutover VALUES ('new');",
        )


def migration_case(share, source, target, method, *, recover=False, checkpoint=None):
    create(source)
    seed(source)
    work = share / "instances/primary"
    grants = provision_apps(work) if source.startswith("18.") else {}
    fields = dict(
        source_version=source,
        target_version=target,
        port=PRIMARY_PORT.get(),
        method=method,
        admin_password=ADMIN,
        target_policy="pin",
    )
    if recover:
        # An occupied destination must fail the read-only check without touching the source.
        destination = share / "instances/primary" / target.split(".")[0] / "data"
        destination.mkdir(parents=True)
        blocked = migrate(share, "preflight", **fields)
        require(any(c["level"] == "block" for c in blocked["checks"]), "occupied target accepted")
        destination.rmdir()
        destination.parent.rmdir()
    checks = migrate(share, "preflight", **fields)["checks"]
    require(not any(c["level"] == "block" for c in checks), f"preflight: {checks}")
    require(sql(source, "SELECT count(*) FROM project.child;") == "1", "preflight stopped source")
    job = migrate(share, "start", **fields)["job_id"]

    def status():
        result = migrate(share, "status")
        state = result["job"]
        if result["active"] and state["state"] in ("recovered", "completed"):
            # The terminal record is durable before active is renamed to last.
            return {"state": "running"}
        return state

    state = wait_for(status, "ready")
    require(state["id"] == job and {"cutover", "recover"} <= set(state["actions"]), "ready actions")
    if checkpoint:
        simulate_interruption(work, work / "manager/migration" / job, state, checkpoint)
        interrupted = wait_for(status, "interrupted")
        expected = "recover" if checkpoint == "grant-switch" else "cutover"
        require(interrupted["actions"] == [expected], "unsafe action after interrupted cutover")
        recover = expected == "recover"
    elif recover:
        # The source is stopped, but even a valid job ID must not bypass backup verification.
        dump = share / "instances/primary/manager/migration" / job / "backup.sql"
        with dump.open("ab") as stream:
            stream.write(b"\n-- altered by CI\n")
        migrate(share, "cutover", job_id=job, admin_password=ADMIN)
        rejected = wait_for(status, "ready")
        require(
            "recover" in rejected["actions"] and "SHA-256" in rejected["message"],
            "cutover did not report the tampered backup",
        )
        require(
            not (share / "instances/primary" / target.split(".")[0] / "data").exists(),
            "cutover published a target with a damaged backup",
        )
    action = "recover" if recover else "cutover"
    migrate(share, action, job_id=job, admin_password=ADMIN)
    wait_for(status, "recovered" if recover else "completed")
    require(not migrate(share, "status")["active"], "migration still active")
    verify(source if recover else target)
    if grants:
        import pg_issuer

        for package, request in grants.items():
            # Replaying the same claim requires the recorded and actual OIDs to match.
            pg_issuer.provision(request, package)
        if checkpoint == "grant-switch":
            require(
                (work / "manager/migration" / job / "failed-target-data").is_dir(),
                "target lost during rollback",
            )
        elif checkpoint == "target-starting":
            require(
                sql(target, "SELECT v FROM project.after_cutover;") == "new",
                "post-cutover writes were lost",
            )
    if not recover:
        preserved = share / "instances/primary/manager/migration" / job / "source-data/PG_VERSION"
        require(preserved.read_text().strip() == source.split(".")[0], "original missing")


def backup(share, action, *args):
    reply = json.loads(
        run("/usr/bin/python3", "-I", LIB / "pg_backup.py", action, share, "primary", *args)
    )
    require("error" not in reply, f"{action}: {reply.get('error')}")
    return reply["result"]


def online_snapshot(share, version):
    import pg_issuer

    work = share / "instances/primary"
    secret = secrets.token_hex(32)
    pg_issuer.provision(
        {
            "action": "issue",
            "instance": "primary",
            "id": (work / ".registered").read_text().strip(),
            "secret": secret,
        },
        "scripton-forgejo-lts",
    )

    def client(statement):
        return run(
            TARGET / "bin/pg",
            "psql",
            "-XAtqw",
            "-v",
            "ON_ERROR_STOP=1",
            "-h",
            "127.0.0.1",
            "-p",
            str(PRIMARY_PORT.get()),
            "-U",
            "forgejo_lts",
            "-d",
            "forgejo_lts",
            stdin=statement,
            extra={"SCRIPTON_PG_VERSION": version, "PGPASSWORD": secret},
        )

    client("CREATE TABLE ci_marker(v text); INSERT INTO ci_marker VALUES ('snapshot');")

    def schedule(action, fields):
        response = json.loads(
            run(
                "/usr/bin/python3",
                "-I",
                LIB / "pg_schedule.py",
                action,
                share,
                "primary",
                stdin=json.dumps(fields),
            )
        )
        require("result" in response, "schedule rejected")
        return response["result"]

    state = schedule("get", {})
    require("forgejo_lts" in state["targets"], "missing issued target")
    saved = schedule(
        "set",
        dict(
            id=state["id"],
            mode="online",
            database="forgejo_lts",
            frequency="daily",
            hour=time.localtime().tm_hour,
            keep=7,
            days=30,
        ),
    )
    (share / ".postgresql-package-state").write_text(
        Path("/proc/sys/kernel/random/boot_id").read_text()
    )
    run("/usr/bin/python3", "-I", LIB / "pg_schedule.py", "tick")
    observed = schedule("get", {})
    # A real clock can cross the hour between saving the policy and scanning it.
    if not observed["last"] and saved["hour"] != time.localtime().tm_hour:
        schedule("set", dict(saved, hour=time.localtime().tm_hour))
        run("/usr/bin/python3", "-I", LIB / "pg_schedule.py", "tick")
        observed = schedule("get", {})
    require(observed["last"], "schedule did not run")
    record = wait_for(lambda: backup(share, "status"), "complete")
    require(record["format"] == "logical" and record["database"] == "forgejo_lts", "wrong backup")
    client("UPDATE ci_marker SET v='live';")
    require(client("SELECT v FROM ci_marker;") == "live", "service unavailable")
    backup(share, "verify", record["archive"])
    wait_for(lambda: backup(share, "verification"), "complete")
    return Path(record["path"])


def restore_drill(version, record, dump):
    # Only generated fixtures inside the isolated CI container may be booted.
    import pg_backup_verify

    with tempfile.TemporaryDirectory(dir="/volume1", prefix="check-") as tmp:
        root = Path(tmp)
        with Path(record["path"]).open("rb") as stream:
            data = pg_backup_verify.extract(stream, root, record)
        for name in ("postgresql.conf", "postgresql.auto.conf", "pg_ident.conf"):
            (data / name).write_text("")
        (data / "pg_hba.conf").write_text("local all postgres scram-sha-256\n")

        def pg(tool, *args, stdin=None):
            return run(
                TARGET / "bin/pg",
                tool,
                *args,
                stdin=stdin,
                extra={
                    "SCRIPTON_PG_VERSION": version,
                    "PGPASSWORD": ADMIN,
                    "PGHOST": tmp,
                    "PGPORT": str(PRIMARY_PORT.get()),
                    "PGUSER": "postgres",
                },
            )

        def query(database, stmt):
            return pg("psql", "-XAtqw", "-v", "ON_ERROR_STOP=1", "-d", database, stdin=stmt)

        pg(
            "pg_ctl",
            "-D",
            data,
            "-l",
            root / "server.log",
            "-o",
            f"-c listen_addresses='' -k {tmp} -p {PRIMARY_PORT.get()}",
            "-w",
            "start",
        )
        try:
            require(
                query("ci_app", "SELECT id,value FROM project.child;") == "1|한글 🐘",
                "physical row mismatch",
            )
            require(
                query("forgejo_lts", "SELECT v FROM ci_marker;") == "live",
                "physical snapshot stale",
            )
            query("postgres", "CREATE DATABASE ci_restored;")
            pg(
                "pg_restore",
                "--exit-on-error",
                "--no-owner",
                "--no-privileges",
                "-d",
                "ci_restored",
                dump,
            )
            require(
                query("ci_restored", "SELECT v FROM ci_marker;") == "snapshot",
                "logical row mismatch",
            )
        finally:
            pg("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")


def storage_faults():
    import pg_migration as pg

    with tempfile.TemporaryDirectory(dir="/faults") as folder:
        directory = Path(folder)
        state = directory / "status.json"
        pg.atomic_json(state, {"step": 0})
        for step, expected in enumerate((errno.ENOSPC, errno.EACCES), 1):
            before = state.read_bytes()
            if expected == errno.EACCES:
                directory.chmod(0o500)
            try:
                pg.atomic_json(state, {"payload": "x" * (2**21 if expected == errno.ENOSPC else 1)})
            except OSError as exc:
                require(exc.errno == expected, f"unexpected storage error {exc.errno}")
            else:
                raise AssertionError(f"missing storage failure {expected}")
            finally:
                directory.chmod(0o700)
            require(list(directory.iterdir()) == [state], "temporary state leaked")
            require(state.read_bytes() == before, "failed write changed state")
            pg.atomic_json(state, {"step": step})
            require(json.loads(state.read_bytes()) == {"step": step}, "retry failed")
    print("State preserved and retry succeeded after ENOSPC and EACCES", flush=True)


def settings_fault(work, version):
    import pg_settings as settings

    instance = settings.Instance(work, "primary", ADMIN)
    query = "SELECT current_setting('log_min_duration_statement', false);"
    require(not instance.meta["errors"], "package socket override blocked settings")
    conflict = instance.data / "conf.d/99-user.conf"
    with conflict.open("x") as stream:
        stream.write("unix_socket_directories = '/tmp'\n")
    try:
        require(instance.metadata()["errors"], "custom socket conflict hidden")
    finally:
        conflict.unlink()
    before = sql(version, query)
    form = dict(
        instance.current,
        digest=instance.digest(),
        mode="reload",
        config="log_min_duration_statement = 4321",
    )
    reload_config = instance.reload
    observed = []

    def fail_after_reload():
        reload_config()
        observed.append(sql(version, query))
        if len(observed) == 1:
            raise RuntimeError("injected post-reload failure")

    with patch.object(instance, "reload", fail_after_reload):
        try:
            instance.apply(form, "ci")
        except settings.Error as exc:
            require(str(exc.__cause__) == "injected post-reload failure", "unexpected failure")
        else:
            raise AssertionError("failed reload accepted")
    require(len(observed) == 2 and observed[0] != before and observed[1] == before, "live rollback")
    require(settings.snapshot(instance.data) == instance.files, "settings rollback")
    print("Restored live setting and files after post-reload failure", flush=True)


def minor_and_backup(share, older, newer):
    create(older)
    seed(older)
    sibling_port = PRIMARY_PORT.get() + 1
    create(newer, "sibling")
    run(CONTROL, "stop", "primary")
    run(CONTROL, "stop", "sibling")
    import pg_settings as settings

    primary = share / "instances/primary"
    data = primary / older.split(".")[0] / "data"
    (data / "conf.d/80-local.conf").write_text("# retained local configuration\n")
    before = settings.snapshot(data)
    run(ROOT / "scripts/preupgrade")
    run(ROOT / "scripts/postinst", extra={"SYNOPKG_PKG_STATUS": "UPGRADE"})
    run(ROOT / "scripts/postupgrade")
    require(settings.snapshot(data) == before, "upgrade changed configuration")
    run(CONTROL, "start", "primary")
    require(
        sql(older, "SELECT id, value FROM project.child;") == "1|한글 🐘", "primary row changed"
    )
    require(json.loads(run(CONTROL, "info", "primary"))["runtime_version"] == older, "pin changed")
    broken = share / "instances/sibling" / newer.split(".")[0] / "data/conf.d/99-fault.conf"
    broken.write_text("invalid_ci_setting = 1\n")
    try:
        run(CONTROL, "start", "sibling", fail="instance sibling did not start")
        require(
            sql(older, "SELECT id, value FROM project.child;") == "1|한글 🐘", "primary row changed"
        )
    finally:
        broken.unlink()
    run(CONTROL, "start", "sibling")
    require(sql(newer, "SELECT 1;", port=sibling_port) == "1", "sibling recovery")
    run(CONTROL, "stop", "sibling")
    print("Upgrade preserved configuration and data, sibling failure isolated", flush=True)
    settings_fault(primary, older)
    run(CONTROL, "set-policy", "primary", extra={"PG_RUNTIME_TRACK": "major"})
    require(json.loads(run(CONTROL, "info", "primary"))["runtime_planned"] == newer, "tracking")
    run(
        CONTROL,
        "apply-minor",
        "primary",
        extra={"PG_RUNTIME_TRACK": "major", "PG_RUNTIME_VERSION": newer},
    )
    verify(newer)
    run(
        CONTROL,
        "apply-minor",
        "primary",
        extra={"PG_RUNTIME_TRACK": "pin", "PG_RUNTIME_VERSION": older},
        fail="cannot downgrade",
    )
    dump = online_snapshot(share, newer)
    run(CONTROL, "stop", "primary")
    backup(share, "start")
    record = wait_for(lambda: backup(share, "status"), "complete")
    archives = backup(share, "list")["archives"]
    require(any(item["archive"] == record["archive"] for item in archives), "backup missing")
    backup(share, "verify", record["archive"])
    wait_for(lambda: backup(share, "verification"), "complete")
    restore_drill(newer, record, dump)
    # Retain the size and timestamp so the checker must detect changed content by hash.
    archive = Path(record["path"])
    original = archive.stat()
    with archive.open("r+b") as stream:
        first = stream.read(1)
        stream.seek(0)
        stream.write(bytes([first[0] ^ 1]))
    os.utime(archive, ns=(original.st_atime_ns, original.st_mtime_ns))
    backup(share, "verify", record["archive"])
    failure = wait_for(lambda: backup(share, "verification"), "failed")
    require("SHA-256" in failure["message"], "content corruption not detected by checksum")
    run(CONTROL, "start", "primary")
    require(sql(newer, "SELECT count(*) FROM project.child;") == "1", "restore touched source")


def miniflux_restore(share, version):
    import pg_backup_verify
    import pg_issuer

    with Path("/miniflux.toml").open("rb") as manifest:
        declared = tomllib.load(manifest)["lifecycle"]["backup"]
    require(sorted(declared) == ["configuration", "database"], "Miniflux backup scope changed")
    app = Path("/var/packages/scripton-miniflux")
    target = app / "target"
    target.mkdir(parents=True)
    (app / "var").mkdir()
    (app / "shares").mkdir()
    service = Path("/volume1/miniflux")
    service.mkdir()
    (app / "shares/ci").symlink_to(service)
    with tarfile.open("/miniflux.spk") as outer:
        for member in outer:
            if member.name.startswith("scripts/"):
                outer.extract(member, app, filter="data")
        with tarfile.open(fileobj=outer.extractfile("package.tgz"), mode="r:gz") as payload:
            payload.extractall(target, filter="data")

    create(version)
    work = share / "instances/primary"
    secret = secrets.token_hex(32)
    claim = dict(
        action="issue",
        instance="primary",
        id=(work / ".registered").read_text().strip(),
        secret=secret,
    )
    # The namespace has one package UID. Exercise the issuer directly, then use
    # the issued credentials through the packaged Miniflux bootstrap.
    db = pg_issuer.provision(claim, app.name)
    password = secrets.token_hex(24)
    scripts = app / "scripts"
    run(
        scripts / "postinst",
        extra={
            "SYNOPKG_PKG_STATUS": "INSTALL",
            "wizard_db_mode": "manual",
            "wizard_db_name": db["name"],
            "wizard_db_port": str(db["port"]),
            "wizard_db_password": secret,
            "wizard_admin_username": "ciowner",
            "wizard_admin_password": password,
        },
    )
    auth = base64.b64encode(f"ciowner:{password}".encode()).decode()
    control = scripts / "start-stop-status"

    def categories(title=None):
        conn = http.client.HTTPConnection("127.0.0.1", 8660, timeout=8)
        try:
            headers = {"Authorization": "Basic " + auth, "Content-Type": "application/json"}
            body = json.dumps({"title": title}) if title else None
            conn.request("POST" if title else "GET", "/v1/categories", body, headers)
            reply = conn.getresponse()
            require(reply.status == (201 if title else 200), f"Miniflux categories: {reply.status}")
            return json.loads(reply.read())
        finally:
            conn.close()

    run(control, "start")
    try:
        expected = categories("before-backup")
        require(expected["title"] == "before-backup", "Miniflux category creation failed")
    finally:
        run(control, "stop")
    run(CONTROL, "stop", "primary")
    settings = service / "miniflux"
    files = (".initialized", "database-url")
    require({p.name for p in settings.iterdir()} == set(files), "unexpected Miniflux files")
    original = {name: (settings / name).read_bytes() for name in files}
    snapshot = share / "snapshot"
    shutil.copytree(settings, snapshot)
    backup(share, "start")
    record = wait_for(lambda: backup(share, "status"), "complete")
    require(record["format"] == "physical", "expected a physical Miniflux database backup")
    backup(share, "verify", record["archive"])
    wait_for(lambda: backup(share, "verification"), "complete")

    # A write made after the snapshot must disappear in the restored copy.
    run(CONTROL, "start", "primary")
    run(control, "start")
    try:
        categories("after-backup")
    finally:
        run(control, "stop")
    run(CONTROL, "stop", "primary")
    scratch = share / "restore"
    scratch.mkdir()
    receipt = Path("manager/issuance") / (app.name + ".json")
    with Path(record["path"]).open("rb") as stream:
        restored = pg_backup_verify.extract(stream, scratch, record)
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:gz") as archive:
            entry = archive.getmember(str(receipt))
            require(entry.isfile() and 0 < entry.size <= 4096, "invalid Miniflux grant")
            grant = archive.extractfile(entry).read()
    data = work / version.split(".")[0] / "data"
    data.rename(work / "saved-source")
    restored.rename(data)
    require((work / receipt).read_bytes() == grant, "Miniflux grant missing from snapshot")
    (work / receipt).rename(work / "saved-grant")
    (work / receipt).write_bytes(grant)
    settings.rename(share / "saved-settings")
    snapshot.rename(settings)
    for name in files:
        copy = settings / name
        require(
            copy.read_bytes() == original[name] and copy.stat().st_mode & 0o077 == 0,
            "Miniflux configuration or permissions changed",
        )
    run(CONTROL, "start", "primary")
    require(pg_issuer.provision(claim, app.name) == db, "Miniflux grant changed after restore")
    run(scripts / "postinst", extra={"wizard_install_mode": "reuse"})
    run(control, "start")
    try:
        entries = {item["title"]: item["id"] for item in categories()}
        require(entries.get("before-backup") == expected["id"], "lost Miniflux category")
        require("after-backup" not in entries, "Miniflux read the post-backup state")
        require(categories("after-restore")["title"] == "after-restore", "Miniflux write failed")
    finally:
        run(control, "stop")
    print("Miniflux: restored configuration, issued database and grant", flush=True)


def isolated(case, *args, **kwargs):
    port = next(PORT_PAIRS, None)
    require(port is not None, "PostgreSQL scenario port range exhausted")
    pair = {port, port + 1}
    overlap = RESERVED_PORTS.intersection(pair)
    require(not overlap, f"{case.__name__}: reused PostgreSQL ports {sorted(overlap)}")
    RESERVED_PORTS.update(pair)
    print(f"{case.__name__}: PostgreSQL ports {port}/{port + 1}", flush=True)
    token = PRIMARY_PORT.set(port)
    try:
        run_case(case, *args, **kwargs)
    finally:
        PRIMARY_PORT.reset(token)


def run_case(case, *args, **kwargs):
    with tempfile.TemporaryDirectory(dir="/volume1", prefix="ci-") as folder:
        share = Path(folder)
        link = ROOT / "shares/ci"
        link.symlink_to(share)
        try:
            case(share, *args, **kwargs)
        except Exception:
            for log in sorted(share.glob("instances/primary/manager/migration/*/*.log")):
                tail = log.read_text(errors="replace")[-1000:]
                print(log.name, tail.replace(ADMIN, "[redacted]").replace(APP, "[redacted]"))
            raise
        finally:
            for instance in ("primary", "sibling"):
                if (share / "instances" / instance / ".registered").exists():
                    run(CONTROL, "stop", instance)
            link.unlink()


def marker_transition():
    import pg_migration as pg

    with tempfile.TemporaryDirectory(dir="/volume1") as folder:
        work = Path(folder)
        directory = pg.migration_root(work, create=True)
        identifier = secrets.token_hex(12)
        job = directory / identifier
        job.mkdir()
        state = {"id": identifier, "state": "completed", "phase": "completed"}
        pg.atomic_json(job / "status.json", state)
        active, last = directory / "active", directory / "last"
        active.write_text(identifier + "\n")
        original = os.open

        def finish_during_open(path, flags, *args, **kwargs):
            fd = original(path, flags, *args, **kwargs)
            if path == str(active):
                active.replace(last)
            return fd

        with patch.object(pg.os, "open", finish_during_open):
            result = pg.status(work)
        require(last.exists(), "completion race was not exercised")
        require(result == {"active": False, "job": dict(state, actions=[])}, "stale actions")
        last.replace(active)
        pg.atomic_json(job / "status.json", dict(state, state="cutover-running"))

        def finish_during_probe(_state):
            pg.atomic_json(job / "status.json", state)
            return False

        with patch.object(pg, "worker_alive", finish_during_probe):
            result = pg.status(work)
        require(result["job"]["state"] == "completed", "false interruption after worker exit")
        active.replace(last)
        active.symlink_to(last)
        try:
            pg.status(work)
        except (OSError, pg.MigrationError):
            pass
        else:
            raise AssertionError("invalid active marker hidden by last")


def main():
    catalog = install()
    sys.path.insert(0, str(LIB))
    latest = {item["major"]: item["version"] for item in catalog if item["latest"]}
    if os.environ.get("TEST_MINIFLUX") == "1":
        isolated(miniflux_restore, latest[18])
        return
    storage_faults()
    marker_transition()
    older = next(item["version"] for item in catalog if item["major"] == 18 and not item["latest"])
    print(
        f"Pin, minor update, sibling and backup verification ({older} -> {latest[18]})", flush=True
    )
    isolated(minor_and_backup, older, latest[18])
    for source, target in ROUTES:
        for method in ("logical", "copy"):
            print(f"{latest[source]} -> {latest[target]} ({method})", flush=True)
            isolated(migration_case, latest[source], latest[target], method)
    print("Recover original before cutover", flush=True)
    isolated(migration_case, latest[18], latest[19], "logical", recover=True)
    isolated(migration_case, latest[18], latest[19], "copy", recover=True)
    for method in ("logical", "copy"):
        for checkpoint in ("grant-switch", "target-starting"):
            print(f"Interrupted 18 -> 19 ({method}, {checkpoint})", flush=True)
            isolated(migration_case, latest[18], latest[19], method, checkpoint=checkpoint)


if __name__ == "__main__":
    main()
