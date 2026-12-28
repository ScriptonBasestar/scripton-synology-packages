"""Local DSM package provisioning. No PostgreSQL administrator secret crosses the socket."""
import contextlib
import fcntl
import hashlib
import json
import os
import pwd
import re
import shlex
import socket
import stat
import struct
import subprocess
import sys
import syslog
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pg_admin as admin
import pg_migration as pg
import private_dir

OWNER = "@PKG_ID@"
ADDRESS = "\0scripton-postgresql.issuer.v1"
# An authenticated package account selects exactly one role and database.
# Clients cannot supply arbitrary role names or choose a different consumer.
CONSUMERS = {
    "scripton-forgejo-lts": "forgejo_lts",
    "scripton-forgejo-stable": "forgejo_stable",
    "scripton-miniflux": "miniflux",
}


class Refused(Exception):
    pass


def private(path):
    if not os.path.lexists(path):
        private_dir.create(path)
    info = path.lstat()
    if (path.is_symlink() or not path.is_dir() or info.st_uid != os.geteuid()
            or info.st_mode & 0o077):
        raise Refused("unsafe issuer directory")
    return path


def valid_oid(value):
    # Preserve the JSON representation for exact comparisons with the live grant.
    return (type(value) in (int, str)
            and re.fullmatch("[1-9][0-9]{0,9}", str(value)) is not None
            and int(value) <= 4294967295)


def issued_grants(work):
    """Only completed issuance records may enable a matching local app login."""
    folder = work / "manager" / "issuance"
    if not os.path.lexists(folder):
        return {}
    for directory in (work / "manager", folder):
        private(directory)
    identifier = (work / ".registered").read_text(encoding="ascii").strip()
    grants = {}
    for package, name in CONSUMERS.items():
        path = folder / (package + ".json")
        if not os.path.lexists(path):
            continue
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_size > 4096):
            raise Refused("unsafe grant record")
        record = json.loads(path.read_text(encoding="utf-8"))
        claim = record["claim"]
        if (claim["instance"] != identifier or claim["consumer"] != package
                or claim["name"] != name or not re.fullmatch("[0-9a-f]{64}", claim["request"])):
            raise Refused("invalid grant identity")
        complete = record.get("complete")
        if complete is None:
            continue
        if (complete["valid"] is not True
                or any(not valid_oid(complete[key]) for key in ("role", "db"))):
            raise Refused("invalid grant completion record")
        grants[name] = record
    return grants


def auth_content(filename, major, names):
    if filename == "pg_hba.conf":
        lines = ["local postgres postgres peer map=scripton_issuer"]
        lines.extend(f"local {name} {name} peer map=scripton_backup" for name in names)
        lines.append("local all all reject")
    else:
        lines = ["scripton_issuer " + OWNER + " postgres"]
        lines.extend(f"scripton_backup {OWNER} {name}" for name in names)
    lines.append(f'include "../{major}/data/{filename}"')
    return "\n".join(lines) + "\n"


def install_auth(work, data, major, *, live=False):
    directory = private(work / ".issuer")
    try:
        names = list(issued_grants(work))
    except (OSError, KeyError, ValueError, TypeError, Refused):
        if live:
            raise
        # A damaged issuance record must not prevent the database from starting.
        # Deny all application peer logins until the grant records are repaired.
        syslog.syslog(syslog.LOG_WARNING, "PostgreSQL app peer authentication disabled")
        names = []
    changed = False
    for filename in ("pg_ident.conf", "pg_hba.conf"):
        original = data / filename
        if original.is_symlink() or not original.is_file():
            raise Refused("invalid PostgreSQL authentication file")
        path = directory / (major + "-" + filename)
        content = auth_content(filename, major, names)
        if os.path.lexists(path):
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_size > 4096):
                raise Refused("unsafe issuer configuration")
            previous = path.read_text(encoding="utf-8")
            if previous == content:
                continue
            # Only migrate configurations that the package itself generates.
            # Previous releases may have generated any ordered subset of these grants.
            words = previous.split()
            old_names = [name for name in CONSUMERS.values() if name in words]
            if previous != auth_content(filename, major, old_names):
                raise Refused("issuer configuration conflict")
        elif live:
            raise Refused("missing issuer configuration")
        with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, path)
        pg.sync_directory(directory)
        changed = True
    return changed


def options(data, version):
    # Only service starts use peer. Temporary migration servers keep SCRAM.
    major = version.split(".")[0]
    if not pg.VERSIONS.fullmatch(version) or int(major) < 16:
        return ""
    data = data.resolve(strict=True)
    work = data.parent.parent
    if data != pg.data_path(work, version):
        raise Refused("unexpected PostgreSQL cluster path")
    directory = work / ".issuer"
    # Do not replace a custom authentication or socket setup. Long DSM share
    # names can also exceed Linux sockaddr_un. Manual connections still work.
    if len(os.fsencode(directory / ".s.PGSQL.65535")) >= 108:
        return ""
    for key, expected in (("hba_file", data / "pg_hba.conf"),
                          ("ident_file", data / "pg_ident.conf"),
                          ("unix_socket_directories", "")):
        actual = pg.command(version, "postgres", ["-D", data, "-C", key], timeout=15)
        if actual.decode().strip() != str(expected):
            return ""
    install_auth(work, data, major)
    return " ".join("-c " + shlex.quote(key + "=" + str(value)) for key, value in (
        ("hba_file", directory / (major + "-pg_hba.conf")),
        ("ident_file", directory / (major + "-pg_ident.conf")),
        ("unix_socket_directories", directory),
        ("unix_socket_permissions", "0700"),
    ))


def peer(connection):
    return struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]


def send(connection, result):
    connection.sendall(json.dumps(result).encode() + b"\n")


def receive(connection):
    with connection.makefile("rb") as stream:
        line = stream.readline(1025)
    if len(line) > 1024 or not line.endswith(b"\n"):
        raise Refused("invalid request")
    result = json.loads(line)
    if not isinstance(result, dict):
        raise Refused("invalid request")
    return result


def grant_lookup(name, request_hash):
    if name not in CONSUMERS.values() or not re.fullmatch("[0-9a-f]{64}", request_hash):
        raise Refused("invalid grant identity")
    return f"""
SELECT json_build_object(
 'role', r.oid, 'db', d.oid,
 'valid', r.rolcanlogin AND NOT (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
    OR r.rolreplication OR r.rolbypassrls) AND d.datdba = r.oid AND d.datallowconn
    AND NOT EXISTS (SELECT FROM aclexplode(COALESCE(d.datacl, acldefault('d', d.datdba)))
                    WHERE grantee = 0)
    AND shobj_description(r.oid, 'pg_authid') = 'scripton:{request_hash}')
FROM (SELECT 1) AS seed LEFT JOIN pg_roles r ON r.rolname = '{name}'
LEFT JOIN pg_database d ON d.datname = '{name}';
"""


def issue(work, package, details, secret, sql):
    if not isinstance(secret, str) or not re.fullmatch("[0-9a-f]{64}", secret):
        raise Refused("invalid credential format")
    name = details["name"]
    folder = private(private(work / "manager") / "issuance")
    path = folder / (package + ".json")
    claim = {"instance": details["id"], "consumer": package, "name": name,
             "request": hashlib.sha256(secret.encode()).hexdigest()}
    if path.is_symlink():
        raise Refused("invalid grant record")
    # Never modify a pre-existing object. Only a replay of this exact claim
    # can inspect its completed pair, including a lost response after COMMIT.
    lookup = grant_lookup(name, claim["request"])
    current = sql(lookup)
    if path.exists():
        previous = json.loads(path.read_text())
        if not isinstance(previous, dict) or previous.get("claim") != claim:
            raise Refused("this package already has a grant; recover its original configuration")
        if previous.get("complete") and previous["complete"] != current:
            raise Refused("issued database identity changed; inspect it in PostgreSQL Manager")
    else:
        if current["role"] or current["db"]:
            raise Refused("existing role or database; choose manual connection")
        pg.atomic_json(path, {"claim": claim})
    if not current["role"] and not current["db"]:
        sql(admin.app_sql(name, name, admin.scram_verifier(secret), claim["request"]))
        current = sql(lookup)
    if not current["valid"]:
        raise Refused("incomplete or changed grant; inspect role and DB in PostgreSQL Manager")
    pg.atomic_json(path, {"claim": claim, "complete": current})


def provision(request, package):
    if package not in CONSUMERS:
        raise Refused("unsupported application package")
    links = list((pg.ROOT / "shares").iterdir())
    if len(links) != 1 or not links[0].is_symlink():
        raise Refused("cannot identify PostgreSQL share")
    share = links[0].resolve(strict=True)
    fd = os.open(share / ".postgresql-instances.lock", os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        instance = request["instance"]
        _, work = pg.resolve_work({"share": str(share), "instance": instance})
        info, version = pg.instance_info(instance, work)
        if not info["running"] or int(version.split(".")[0]) < 16:
            raise Refused("start a PostgreSQL 16+ instance before automatic setup")
        identifier = (work / ".registered").read_text().strip()
        if not re.fullmatch("[0-9a-f]{32}", identifier):
            raise Refused("invalid PostgreSQL instance UUID")
        port = info["port"]
        directory = work / ".issuer"
        if not directory.is_dir() or not (private(directory) / f".s.PGSQL.{port}").is_socket():
            raise Refused("private provisioning socket unavailable; use manual connection")
        details = {"id": identifier, "port": port, "name": CONSUMERS[package]}
        os.environ["SCRIPTON_PG_VERSION"] = version

        def sql(statement):
            return admin.psql(port, pg.data_path(work, version), "postgres", "",
                              statement, admin=True, peer_dir=directory)

        if request["action"] == "inspect":
            # Reject a conflicting or unavailable DB before creating any client file.
            name = details["name"]
            record = work / "manager" / "issuance" / (package + ".json")
            if record.is_symlink() or record.parent.is_symlink():
                raise Refused("invalid grant path")
            if record.exists():
                details["claimed"] = True
            elif sql(f"SELECT to_json(EXISTS (SELECT FROM pg_roles WHERE rolname='{name}') OR "
                     f"EXISTS (SELECT FROM pg_database WHERE datname='{name}'));"):
                raise Refused("existing role or database; choose manual connection")
            return details
        if request["action"] != "issue" or request["id"] != identifier:
            raise Refused("instance changed; verify the installation target")
        issue(work, package, details, request["secret"], sql)
        data = pg.data_path(work, version)
        if install_auth(work, data, version.split(".")[0], live=True):
            pg.command(version, "pg_ctl", ["reload", "-D", data], timeout=15)
        return details


def serve(listener):
    # Do not block the credential socket on database I/O or archiving.
    listener.settimeout(30)
    next_tick = 0
    child = None
    while True:
        if time.monotonic() >= next_tick:
            next_tick = time.monotonic() + 60
            if child is None or child.poll() is not None:
                if child is not None and child.returncode:
                    syslog.syslog(syslog.LOG_WARNING, "PostgreSQL backup scheduler scan failed")
                try:
                    child = subprocess.Popen(
                        [sys.executable, "-I", str(Path(__file__).with_name("pg_schedule.py")),
                         "tick"],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        close_fds=True, env={"PATH": "/usr/bin:/bin", "HOME": "/"},
                    )
                except OSError:
                    syslog.syslog(syslog.LOG_WARNING, "PostgreSQL backup scheduler unavailable")
        try:
            connection, _ = listener.accept()
        except socket.timeout:
            continue
        with connection:
            connection.settimeout(4)
            try:
                uid = peer(connection)
                account = pwd.getpwuid(uid).pw_name
                if account != OWNER and account not in CONSUMERS:
                    continue
                request = receive(connection)
                if uid == os.geteuid():
                    if request["action"] == "stop":
                        listener.close()
                        send(connection, {"ok": True})
                        return
                    send(connection, {"ok": request["action"] == "ping"})
                else:
                    send(connection, provision(request, account))
            except (OSError, KeyError, ValueError, TypeError, Refused, pg.MigrationError,
                    admin.ManagementError, subprocess.SubprocessError) as error:
                with contextlib.suppress(OSError):
                    send(connection, {"error": str(error) if isinstance(error, Refused)
                                      else "provisioning failed; check instance status and grants"})


def control(action):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(45)
        try:
            connection.connect(ADDRESS)
        except ConnectionRefusedError:
            return False
        if peer(connection) != os.geteuid():
            if action == "stop":
                # A foreign listener cannot be this package's issuer.
                return False
            raise Refused("unexpected issuer owner")
        send(connection, {"action": action})
        if not receive(connection).get("ok"):
            raise Refused("issuer did not acknowledge request")
        return True


def main():
    os.umask(0o077)
    if pwd.getpwuid(os.geteuid()).pw_name != OWNER:
        raise Refused("issuer requires the PostgreSQL package account")
    action = sys.argv[1]
    if action == "options":
        print(options(Path(sys.argv[2]), sys.argv[3]))
    elif action == "serve":
        serve(socket.socket(fileno=int(sys.argv[2])))
    elif action == "start":
        if control("ping"):
            return
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(ADDRESS)
            listener.listen(8)
            fd = listener.fileno()
            child = subprocess.Popen(
                [sys.executable, "-I", __file__, "serve", str(fd)], cwd="/",
                pass_fds=(fd,), start_new_session=True, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={"PATH": "/usr/bin:/bin", "HOME": "/"},
            )
        if child.poll() is not None or not control("ping"):
            raise Refused("issuer failed to start")
    elif action == "stop":
        control("stop")
    elif action != "status" or not control("ping"):
        raise Refused("issuer is not running")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, Refused, pg.MigrationError) as error:
        sys.exit("PostgreSQL issuer: " + str(error))
