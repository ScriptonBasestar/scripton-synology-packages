"""Exercise packaged services using only synthetic data inside the CI sandbox."""

import base64
import hashlib
import http.client
import itertools
import json
import os
import pwd
import runpy
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import tomllib
from contextlib import contextmanager
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, ProxyHandler, build_opener

PG = runpy.run_path("/check.py")
require = PG["require"]
run = PG["run"]
CONTROL = PG["CONTROL"]
HEALTH_PATH, HEALTH_STATUS = json.loads(os.environ["FORGEJO_HEALTH"])
HOST = "127.0.0.1"
URL = "http://127.0.0.1:18630"
USER = "ciowner"
PASSWORD = "Ci!1" + secrets.token_hex(18)
AUTH = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
REPO = f"/{USER}/fixture.git"
CONTENT = secrets.token_bytes(4096)
OID = hashlib.sha256(CONTENT).hexdigest()


def unpack(name):
    root = Path("/var/packages") / ("scripton-" + name)
    target = root / "target"
    target.mkdir(parents=True)
    (root / "var").mkdir()
    with (
        tarfile.open("/" + name + ".spk") as outer,
        tarfile.open(fileobj=outer.extractfile("package.tgz"), mode="r:gz") as inner,
    ):
        inner.extractall(target, filter="data")
    sys.path.insert(0, str(target / "lib"))
    return target


class HTTPFailure(AssertionError):
    def __init__(self, method, status):
        super().__init__(f"Forgejo {method} failed: {status}")
        self.status = status


def request(method, path, body=None, headers=None, expected=200, timeout=8):
    conn = http.client.HTTPConnection(HOST, 18630, timeout=timeout)
    try:
        conn.request(method, path, body, {"Authorization": AUTH, **(headers or {})})
        response = conn.getresponse()
        if response.status != expected:
            raise HTTPFailure(method, response.status)
        return response.read()
    finally:
        conn.close()


class LoginForm(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inputs = None
        self.fields = None

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "form":
            self.inputs = {} if fields.get("method", "").lower() == "post" else None
        elif (
            tag == "input"
            and self.inputs is not None
            and fields.get("name")
            and fields.get("type", "text") in ("hidden", "text", "password", "email")
        ):
            self.inputs[fields["name"]] = fields.get("value", "")

    def handle_endtag(self, tag):
        if tag == "form" and self.inputs is not None:
            if {"user_name", "password"} <= self.inputs.keys():
                self.fields = self.inputs
            self.inputs = None


def web_login():
    # Exercise a normal browser login, independent of the Git/API Basic header.
    browser = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
    browser.addheaders = [("Origin", URL), ("Referer", URL + "/user/login")]
    private_page = URL + "/" + USER + "/fixture"
    try:
        with browser.open(private_page, timeout=8) as response:
            require(urlsplit(response.url).path == "/user/login", "unexpected anonymous access")
    except HTTPError as error:
        error.close()
        if error.code not in (401, 403, 404):
            raise
    form = LoginForm()
    with browser.open(URL + "/user/login", timeout=8) as response:
        form.feed(response.read().decode())
        form.close()
    require(form.fields is not None, "missing Forgejo login form")
    body = urlencode(dict(form.fields, user_name=USER, password=PASSWORD)).encode()
    with browser.open(URL + "/user/login", data=body, timeout=10) as response:
        require(urlsplit(response.url).path != "/user/login", "interactive login failed")

    def check_session():
        with browser.open(private_page, timeout=8) as response:
            require(
                response.url.rstrip("/") == private_page and response.status == 200,
                "private repository requires login again",
            )
            require(b"fixture" in response.read(), "private repository page missing")

    check_session()
    return check_session


def lfs(operation):
    media = "application/vnd.git-lfs+json"
    obj = {"oid": OID, "size": len(CONTENT)}
    data = json.dumps({"operation": operation, "transfers": ["basic"], "objects": [obj]})
    result = json.loads(
        request(
            "POST", REPO + "/info/lfs/objects/batch", data, {"Content-Type": media, "Accept": media}
        )
    )
    action = result["objects"][0]["actions"][operation]
    url = urlsplit(action["href"])
    require(url.scheme == "http" and url.netloc == urlsplit(URL).netloc, "unexpected LFS origin")
    path = url.path + ("?" + url.query if url.query else "")
    if operation == "upload":
        request(
            "PUT",
            path,
            CONTENT,
            {"Content-Type": "application/octet-stream", **action.get("header", {})},
        )
    else:
        require(
            request("GET", path, headers=action.get("header")) == CONTENT, "LFS content changed"
        )


def upload_attachment():
    issues = f"/api/v1/repos/{USER}/fixture/issues"
    issue = json.loads(
        request(
            "POST",
            issues,
            json.dumps({"title": "Restore attachment"}),
            {"Content-Type": "application/json"},
            201,
        )
    )
    assets = f"{issues}/{issue['number']}/assets"
    content = secrets.token_hex(128).encode()
    boundary = secrets.token_hex(24)
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="attachment"; filename="restore.txt"\r\n'
        "Content-Type: text/plain\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    attachment = json.loads(request("POST", assets, body, headers, 201))
    return f"{assets}/{attachment['id']}", attachment["uuid"], hashlib.sha256(content).digest()


def verify_attachment(asset, uuid, digest):
    attachment = json.loads(request("GET", asset))
    require(
        attachment["uuid"] == uuid and attachment["name"] == "restore.txt",
        "Forgejo issue attachment identity changed",
    )
    url = urlsplit(attachment["browser_download_url"])
    require(
        url.scheme == "http" and url.netloc == urlsplit(URL).netloc,
        "unexpected attachment origin",
    )
    path = url.path + ("?" + url.query if url.query else "")
    require(hashlib.sha256(request("GET", path)).digest() == digest, "attachment content changed")


def git(work, *args):
    return run(
        "git",
        "-C",
        work,
        *args,
        extra={
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": "Authorization: " + AUTH,
        },
    )


@contextmanager
def web(command, work, after_launch=None):
    child = subprocess.Popen(
        [*command, "web", "--config", work / "app.ini", "--work-path", work],
        cwd=work,
        env={"PATH": "/usr/bin:/bin", "HOME": str(work), "USER": pwd.getpwuid(os.getuid()).pw_name},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        if after_launch is not None:
            after_launch()
        for _ in range(90):
            require(child.poll() is None, "Forgejo exited before ready")
            try:
                request("GET", HEALTH_PATH, expected=HEALTH_STATUS)
                break
            except (OSError, http.client.HTTPException, AssertionError):
                time.sleep(1)
        else:
            raise TimeoutError("Forgejo readiness")
        yield child
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=60)


def check_valkey_share():
    import valkey_manager as vk

    shares = vk.ROOT / "shares"
    require(not shares.exists(), "Valkey fixture already has a share")
    with (
        patch.object(pwd, "getpwnam", return_value=pwd.getpwuid(os.geteuid())),
        patch.object(vk, "locked", side_effect=AssertionError("locked before share validation")),
    ):
        try:
            vk.run("install")
        except vk.Error as error:
            require("공유 폴더 연결" in str(error) and "제어판" in str(error), str(error))
        else:
            raise AssertionError("Valkey accepted a missing share directory")
        require(not shares.exists(), "Valkey created the missing share directory")

        with patch.object(Path, "iterdir", side_effect=PermissionError):
            try:
                vk.run("install")
            except PermissionError:
                pass
            else:
                raise AssertionError("Valkey hid the share permission error")


def cache(share, channel):
    import valkey_manager as vk

    share.mkdir()
    vk.create(
        share,
        dict(
            instance="primary",
            username="client",
            password=secrets.token_hex(24),
            port="16370",
            policy="noeviction",
            persistence="rdb",
            maxmemory_mb="128",
        ),
        {},
        primary=True,
    )
    vk.publish(share / ".valkey-package-state", {"boot": vk.boot_id()})
    claim = dict(
        instance="primary", installation=secrets.token_hex(16), proof=secrets.token_hex(32)
    )
    credentials = vk.provision(share, channel, claim)
    item = vk.instances(share)[
        vk.forgejo_name(
            dict(channel=channel, instance="primary", installation=claim["installation"])
        )
    ]
    with patch.object(item, "status", side_effect=OSError("unavailable")):
        require(item.view()["status_unknown"], "unreadable Valkey status reported as stopped")
    with patch.object(item, "status", return_value=False):
        stopped = item.view()
        require(not stopped["status_unknown"] and not stopped["running"], "known stop lost")
    try:
        vk.provision(share, channel, dict(claim, proof=secrets.token_hex(32)))
    except vk.Error:
        pass
    else:
        raise AssertionError("foreign claim accepted")

    def client(*words, database=0):
        with (
            socket.create_connection((HOST, credentials["port"]), timeout=5) as conn,
            conn.makefile("rb") as stream,
        ):
            vk.command(conn, "AUTH", credentials["username"], credentials["password"])
            require(vk.reply(stream) == b"OK", "Valkey authentication")
            vk.command(conn, "SELECT", str(database))
            require(vk.reply(stream) == b"OK", "Valkey SELECT")
            vk.command(conn, *words)
            line = stream.readline(512)
            return line + stream.read(7) if line == b"$5\r\n" else line

    require(client("CONFIG", "GET", "port").startswith(b"-NOPERM"), "Valkey admin access")
    require(client("SET", "fixture", "saved") == b"+OK\r\n", "Valkey write")
    item.stop()
    item.start()
    require(client("GET", "fixture") == b"$5\r\nsaved\r\n", "RDB key missing")
    require(client("SET", "fixture", "login", database=1) == b"+OK\r\n", "session write")

    def verify_cache():
        for database, marker in enumerate((b"saved", b"login")):
            require(
                client("GET", "fixture", database=database) == b"$5\r\n" + marker + b"\r\n",
                f"Valkey DB {database} lost its marker",
            )

    return item, credentials, claim, verify_cache


def diagnostics(work):
    # Never publish raw logs, DSNs, server responses or generated credentials.
    patterns = {
        "db-shutdown": b"terminating connection due to administrator command",
        "db-starting": b"database system is starting up",
        "connection-refused": b"connection refused",
        "connection-reset": b"connection reset",
        "broken-pipe": b"broken pipe",
        "bad-connection": b"bad connection",
        "eof": b"eof",
    }
    matches = set()
    for path in (work / "log").glob("*.log"):
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 32768))
            tail = stream.read(32768).lower()
        matches.update(label for label, marker in patterns.items() if marker in tail)
    print("Recent log markers:", sorted(matches), flush=True)


def recovered(child, work, label, expected):
    # Probe only the authenticated, read-only repository endpoint. Never replay writes.
    started = time.monotonic()
    deadline = started + 30
    consecutive = 0
    outcomes = []
    while time.monotonic() < deadline:
        require(child.poll() is None, f"{label}: Forgejo process exited")
        try:
            data = request(
                "GET",
                f"/api/v1/repos/{USER}/fixture",
                timeout=max(0.01, min(3, deadline - time.monotonic())),
            )
            repo = json.loads(data)
            require(
                repo["full_name"] == f"{USER}/fixture" and repo["private"],
                "unexpected repository after restart",
            )
            outcome = "200"
        except HTTPFailure as error:
            if error.status not in (500, 502, 503, 504):
                raise
            outcome = str(error.status)
        except (OSError, http.client.HTTPException) as error:
            outcome = type(error).__name__
        outcomes.append(outcome)
        consecutive = consecutive + 1 if outcome == "200" else 0
        if consecutive == 3:
            break
        time.sleep(0.5)
    elapsed = time.monotonic() - started
    print(f"{label}: GET {','.join(outcomes)} stable after {elapsed:.2f}s", flush=True)
    if any(code != "200" for code in outcomes):
        diagnostics(work)
    require(consecutive == 3 and elapsed <= 30, f"{label}: recovery deadline exceeded")
    # Once marked ready, a separate read must work immediately without retry.
    request("GET", f"/api/v1/repos/{USER}/fixture")
    ref = git(work, "ls-remote", URL + REPO, "refs/heads/main")
    require(ref.split() == [expected, "refs/heads/main"], f"{label}: Git ref changed")
    lfs("download")


def boot_orders(command, work, item, verify_cache, expected):
    def start_services(order):
        for name in order:
            if name == "db":
                run(CONTROL, "start", "primary")
            else:
                item.start()

    for order in itertools.permutations(("db", "cache", "app")):
        label = "cold start " + "/".join(order)
        print(label, flush=True)
        item.stop()
        run(CONTROL, "stop", "primary")
        index = order.index("app")
        start_services(order[:index])

        def late_services(remaining=order[index + 1 :]):
            if remaining:
                time.sleep(1)
                start_services(remaining)

        with web(command, work, late_services) as child:
            verify_cache()
            recovered(child, work, label, expected)


def backup_components():
    with Path("/forgejo.toml").open("rb") as manifest:
        declared = tomllib.load(manifest)["lifecycle"]["backup"]
    require(
        isinstance(declared, list) and declared and all(isinstance(name, str) for name in declared),
        "invalid Forgejo backup declaration",
    )
    require(len(declared) == len(set(declared)), "duplicate Forgejo backup component")
    return set(declared)


def fixture(share, version, channel, target):
    import pg_backup_verify
    import pg_issuer
    import settings_store as store
    import valkey_link
    import valkey_manager as vk

    PG["create"](version)
    cluster = share / "instances/primary"
    password = secrets.token_hex(32)
    db = pg_issuer.provision(
        dict(
            action="issue",
            instance="primary",
            id=(cluster / ".registered").read_text().strip(),
            secret=password,
        ),
        "scripton-forgejo-" + channel,
    )
    work = share / "service"
    work.mkdir()
    secret = work / "dbpass"
    secret.write_text(password)
    exe = target / "bin/forgejo"
    command = [exe]

    def generate(key):
        return run(exe, "generate", "secret", key)

    values = dict(
        WORK_PATH=work,
        RUN_USER=pwd.getpwuid(os.getuid()).pw_name,
        HTTP_PORT=18630,
        SSH_PORT=18631,
        ROOT_URL=URL + "/",
        HTTP_BIND=HOST,
        DOMAIN=HOST,
        DB_TYPE="postgres",
        DB_HOST=f"{HOST}:{db['port']}",
        DB_USER=db["name"],
        DB_NAME=db["name"],
        DB_PASSWORD_URI="file:" + str(secret),
        DB_SSL_MODE="disable",
        SECRET_KEY=generate("SECRET_KEY"),
        JWT_SECRET=generate("JWT_SECRET"),
        LFS_JWT_SECRET=generate("LFS_JWT_SECRET"),
    )
    text = (target / "share/app.ini.tmpl").read_text()
    for name, value in values.items():
        text = text.replace("%%" + name + "%%", str(value))
    require("%%" not in text, "incomplete Forgejo config")
    text += "\n[service]\nDISABLE_REGISTRATION = true\nREQUIRE_SIGNIN_VIEW = false\n"
    current = store.current(text)
    require(
        store.prepare_backup([["id", "time", current]], current) is None,
        "redundant settings backup",
    )
    snapshot = dict(
        current, HTTP_ADDR="0.0.0.0", ROOT_URL="http://127.0.0.1:18080/", HTTP_PORT="18080"
    )
    require(store.restore_values(snapshot, current)["ROOT_URL"] == URL + "/", "direct port restore")
    proxy = dict(snapshot, ROOT_URL="https://git.example.org/")
    require(
        store.restore_values(proxy, current)["ROOT_URL"] == proxy["ROOT_URL"],
        "proxy URL overwritten",
    )
    item, creds, claim, verify_cache = cache(share / "vk", channel)
    try:
        linked = valkey_link.render(
            text,
            "primary",
            dict(
                mode="manual",
                cache="true",
                session="true",
                host=HOST,
                port=str(creds["port"]),
                username=creds["username"],
                password=creds["password"],
            ),
            None,
        )
        config = work / "app.ini"
        config.write_text(linked)
        args = ["--work-path", work, "--config", config]
        run(exe, "migrate", *args)
        run(
            exe,
            "admin",
            "user",
            "create",
            *args,
            "--username",
            USER,
            "--email",
            "owner@example.org",
            "--password",
            PASSWORD,
            "--admin",
            "--must-change-password=false",
        )
        with web(command, work) as child:
            request(
                "POST",
                "/api/v1/user/repos",
                json.dumps({"name": "fixture", "private": True}),
                {"Content-Type": "application/json"},
                201,
            )
            lfs("upload")
            checkout = share / "client"
            checkout.mkdir()
            git(checkout, "init", "-b", "main")
            (checkout / "asset").write_text(
                f"version https://git-lfs.github.com/spec/v1\n"
                f"oid sha256:{OID}\nsize {len(CONTENT)}\n"
            )
            git(checkout, "add", "asset")
            git(
                checkout,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=ci@example.org",
                "commit",
                "-m",
                "snapshot",
            )
            git(checkout, "push", URL + REPO, "main")
            expected = git(checkout, "rev-parse", "HEAD")
            attachment = upload_attachment()
            verify_attachment(*attachment)
            check_session = web_login()
            for cycle in (1, 2):
                run(CONTROL, "stop", "primary")
                run(CONTROL, "start", "primary")
                recovered(child, work, f"PostgreSQL restart {cycle}", expected)
                check_session()
                item.stop()
                item.start()
                verify_cache()
                recovered(child, work, f"Valkey restart {cycle}", expected)
                check_session()
                print(f"{channel} cycle {cycle}: browser session retained", flush=True)
        boot_orders(command, work, item, verify_cache, expected)

        # Compare the actual repository row in the issued database across the restore.
        def fixture_sql(statement):
            return PG["sql"](
                version,
                statement,
                user="postgres",
                database=db["name"],
                port=db["port"],
            )

        def repository_row():
            return fixture_sql("SELECT id, owner_id FROM repository WHERE name = 'fixture';")

        expected_row = repository_row()
        require(expected_row, "missing Forgejo repository row before backup")
        recovery_id = secrets.token_hex(32)
        fixture_sql(
            "CREATE TABLE ci_recovery_point (value text);"
            f"INSERT INTO ci_recovery_point VALUES ('{recovery_id}');"
        )
        # Stop writers, then capture files and a matching physical DB archive.
        run(CONTROL, "stop", "primary")
        files = {
            "configuration": (config, secret),
            "data": (work / "data/ci-restore-marker",),
        }
        marker = files["data"][0]
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(recovery_id)
        before = {
            path: hashlib.sha256(path.read_bytes()).digest()
            for group in files.values()
            for path in group
        }
        shutil.copytree(work, share / "snapshot")
        PG["backup"](share, "start")
        record = PG["wait_for"](lambda: PG["backup"](share, "status"), "complete")
        PG["backup"](share, "verify", record["archive"])
        PG["wait_for"](lambda: PG["backup"](share, "verification"), "complete")
        # Distinguish the snapshot from successfully reopening the original.
        marker.write_text("after-backup")
        run(CONTROL, "start", "primary")
        fixture_sql("UPDATE ci_recovery_point SET value = 'after-backup';")
        run(CONTROL, "stop", "primary")
        scratch = share / "restore"
        scratch.mkdir()
        with Path(record["path"]).open("rb") as stream:
            restored = pg_backup_verify.extract(stream, scratch, record)
        data = cluster / version.split(".")[0] / "data"
        data.rename(cluster / "saved-source")
        restored.rename(data)
        work.rename(share / "saved-service")
        (share / "snapshot").rename(work)
        # Verify the original configuration before deliberately switching away from Valkey.
        verified = set()
        for name, paths in files.items():
            for path in paths:
                require(
                    hashlib.sha256(path.read_bytes()).digest() == before[path],
                    f"restored {name} changed",
                )
            verified.add(name)
        (work / "app.ini").write_text(
            valkey_link.render(
                (work / "app.ini").read_text(),
                "primary",
                dict(mode="builtin", cache="false", session="false"),
                None,
            )
        )
        vk.provision(share / "vk", channel, dict(claim, release=True))
        require(not item.status(), "dedicated Valkey still running")
        run(CONTROL, "start", "primary")
        require(repository_row() == expected_row, "restored Forgejo repository row changed")
        require(
            fixture_sql("SELECT value FROM ci_recovery_point;").strip()
            == marker.read_text()
            == recovery_id,
            "Forgejo files and database do not share the recovery point",
        )
        verified.add("database")
        with web(command, work):
            git(share, "clone", "--branch", "main", URL + REPO, "recovered")
            require(
                git(share / "recovered", "rev-parse", "HEAD") == expected,
                "restored Git ref changed",
            )
            lfs("download")
            verified.add("lfs")
            verify_attachment(*attachment)
            verified.add("attachments")
            git(share / "recovered", "push", "origin", "HEAD:refs/heads/recovery-check")
            verified.add("repositories")
            declared = backup_components()
            require(
                verified == declared,
                f"Forgejo backup coverage mismatch: missing={sorted(declared - verified)}, "
                f"undeclared={sorted(verified - declared)}",
            )
            print(f"{channel}: restored Forgejo components: {sorted(verified)}", flush=True)
    finally:
        if item.status():
            item.stop()


def main():
    os.umask(0o077)
    versions = PG["install"]()
    sys.path.insert(0, str(PG["LIB"]))
    unpack("valkey")
    check_valkey_share()
    version = next(r["version"] for r in versions if r["latest"] and r["major"] == 18)
    channel = os.environ["STACK_CHANNEL"]
    require(channel in ("lts", "stable"), "invalid channel")
    print("Checking PostgreSQL, Valkey and Forgejo", channel, flush=True)
    PG["isolated"](fixture, version, channel, unpack("forgejo-" + channel))


if __name__ == "__main__":
    main()
