"""Exercise packaged services using only synthetic data inside the CI sandbox."""

import base64
import hashlib
import http.client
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
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

PG = runpy.run_path("/check.py")
require = PG["require"]
run = PG["run"]
CONTROL = PG["CONTROL"]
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


def request(method, path, body=None, headers=None, expected=200):
    conn = http.client.HTTPConnection(HOST, 18630, timeout=8)
    try:
        conn.request(method, path, body, {"Authorization": AUTH, **(headers or {})})
        response = conn.getresponse()
        require(response.status == expected, f"Forgejo {method} failed: {response.status}")
        return response.read()
    finally:
        conn.close()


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
def web(command, work):
    child = subprocess.Popen(
        [*command, "web", "--config", work / "app.ini", "--work-path", work],
        cwd=work,
        env={"PATH": "/usr/bin:/bin", "HOME": str(work), "USER": pwd.getpwuid(os.getuid()).pw_name},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(90):
            require(child.poll() is None, "Forgejo exited before ready")
            try:
                request("GET", "/api/healthz")
                break
            except (OSError, http.client.HTTPException, AssertionError):
                time.sleep(1)
        else:
            raise TimeoutError("Forgejo readiness")
        yield
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=60)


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
    try:
        vk.provision(share, channel, dict(claim, proof=secrets.token_hex(32)))
    except vk.Error:
        pass
    else:
        raise AssertionError("foreign claim accepted")

    def client(*words):
        with (
            socket.create_connection((HOST, credentials["port"]), timeout=5) as conn,
            conn.makefile("rb") as stream,
        ):
            vk.command(conn, "AUTH", credentials["username"], credentials["password"])
            require(vk.reply(stream) == b"OK", "Valkey authentication")
            vk.command(conn, *words)
            line = stream.readline(512)
            return line + stream.read(7) if line == b"$5\r\n" else line

    require(client("CONFIG", "GET", "port").startswith(b"-NOPERM"), "Valkey admin access")
    require(client("SET", "fixture", "saved") == b"+OK\r\n", "Valkey write")
    item.stop()
    item.start()
    require(client("GET", "fixture") == b"$5\r\nsaved\r\n", "RDB key missing")
    return item, credentials, claim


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
    item, creds, claim = cache(share / "vk", channel)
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
        with web(command, work):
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
            PG["run"](CONTROL, "stop", "primary")
            PG["run"](CONTROL, "start", "primary")
            request("GET", f"/api/v1/repos/{USER}/fixture")
        # Stop writers, then capture files and a matching physical DB archive.
        run(CONTROL, "stop", "primary")
        shutil.copytree(work, share / "snapshot")
        PG["backup"](share, "start")
        record = PG["wait_for"](lambda: PG["backup"](share, "status"), "complete")
        PG["backup"](share, "verify", record["archive"])
        PG["wait_for"](lambda: PG["backup"](share, "verification"), "complete")
        scratch = share / "restore"
        scratch.mkdir()
        with Path(record["path"]).open("rb") as stream:
            restored = pg_backup_verify.extract(stream, scratch, record)
        data = cluster / version.split(".")[0] / "data"
        data.rename(cluster / "saved-source")
        restored.rename(data)
        work.rename(share / "saved-service")
        (share / "snapshot").rename(work)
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
        with web(command, work):
            git(share, "clone", "--branch", "main", URL + REPO, "recovered")
            require(
                git(share / "recovered", "rev-parse", "HEAD") == expected,
                "restored Git ref changed",
            )
            lfs("download")
            git(share / "recovered", "push", "origin", "HEAD:refs/heads/recovery-check")
    finally:
        if item.status():
            item.stop()


def main():
    os.umask(0o077)
    versions = PG["install"]()
    sys.path.insert(0, str(PG["LIB"]))
    unpack("valkey")
    version = next(r["version"] for r in versions if r["latest"] and r["major"] == 18)
    channel = os.environ["STACK_CHANNEL"]
    require(channel in ("lts", "stable"), "invalid channel")
    print("Checking PostgreSQL, Valkey and Forgejo", channel, flush=True)
    PG["isolated"](fixture, version, channel, unpack("forgejo-" + channel))


if __name__ == "__main__":
    main()
