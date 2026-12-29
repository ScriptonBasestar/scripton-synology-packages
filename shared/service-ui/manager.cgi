#!/usr/bin/python3 -I
"""Read-only DSM administrator status. Never pass CGI credentials to a service."""

import grp
import http.client
import http.cookies
import json
import os
import pwd
import re
import stat
import subprocess
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

PACKAGE = "@PKG_ID@"
ROOT = Path("/var/packages") / PACKAGE
PROFILE = @PROFILE@


def authenticated_admin():
    env = os.environ
    if (
        env.get("REQUEST_METHOD") != "GET"
        or env.get("QUERY_STRING")
        or env.get("HTTP_X_SERVICE_VIEW") != "manager"
        or env.get("HTTP_SEC_FETCH_SITE", "") not in ("", "same-origin")
        or os.geteuid() != pwd.getpwnam(PACKAGE).pw_uid
    ):
        return False
    cookie = http.cookies.SimpleCookie(env.get("HTTP_COOKIE", ""))
    token = env.get("HTTP_X_SYNO_TOKEN")
    if not token or "id" not in cookie or not cookie["id"].value:
        return False
    auth_env = env.copy()
    auth_env["QUERY_STRING"] = urllib.parse.urlencode({"SynoToken": token})
    auth_env.pop("CONTENT_LENGTH", None)
    auth_env.pop("CONTENT_TYPE", None)
    result = subprocess.run(
        ["/usr/syno/synoman/webman/modules/authenticate.cgi"],
        env=auth_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=10,
        check=False,
    )
    if result.returncode:
        return False
    name = result.stdout.decode("utf-8").strip()
    if not name or "\n" in name or "\r" in name:
        return False
    account = pwd.getpwnam(name)
    return grp.getgrnam("administrators").gr_gid in os.getgrouplist(name, account.pw_gid)


def process_status():
    # status verifies PID, package UID and executable under the lifecycle lock.
    # Never forward cookies, request headers or SYNOPKG_TEMP_LOGFILE to the script.
    try:
        result = subprocess.run(
            [str(ROOT / "scripts/start-stop-status"), "status"],
            env={"PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return {0: "running", 3: "stopped"}.get(result.returncode, "unknown")


def storage():
    # DSM supplies the share link. Reject ambiguous shares and redirected data.
    shares = [path for path in (ROOT / "shares").iterdir() if not path.name.startswith(".")]
    pattern = r"[A-Za-z0-9_-]+" if PROFILE["configured_ports"] else r"[A-Za-z0-9 _-]+"
    if len(shares) != 1 or not re.fullmatch(pattern, shares[0].name):
        raise ValueError("unknown share")
    directory = shares[0] / PROFILE["directory"]
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("invalid data directory")
    if not os.access(directory, os.R_OK | os.W_OK | os.X_OK):
        raise ValueError("inaccessible data directory")
    return directory


def configured_ports(directory):
    # RustFS saves both wizard-selected ports. Read only the small regular file.
    fd = os.open(directory / "ports", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("invalid port file")
        raw = os.read(fd, 32)
    finally:
        os.close(fd)
    match = re.fullmatch(rb"([1-9][0-9]{3,4}) ([1-9][0-9]{3,4})\n", raw)
    if not match:
        raise ValueError("invalid ports")
    ports = [int(value) for value in match.groups()]
    if ports[0] == ports[1] or not all(1024 <= port <= 65535 for port in ports):
        raise ValueError("invalid ports")
    return ports


def response(port, path):
    # The target and path come from the package, never the request. No proxy,
    # redirects, authentication headers, or response bodies are used.
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", path)
        with connection.getresponse() as reply:
            return reply.status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def snapshot():
    process = process_status()
    result = {"process": process, "storage": None, "endpoints": [], "error": None}
    try:
        directory = storage()
    except (OSError, ValueError):
        result["error"] = "storage"
        return result
    result["storage"] = f"{directory.parent.name}/{directory.name}/"
    endpoints = PROFILE["endpoints"]
    ports = [endpoint[1] for endpoint in endpoints]
    if PROFILE["configured_ports"]:
        try:
            ports = configured_ports(directory)
        except (OSError, ValueError):
            result["error"] = "ports"
            return result
    for port, (label, _, path, expected) in zip(ports, endpoints):
        code = response(port, path) if process == "running" else None
        result["endpoints"].append({
            "label": label, "port": port, "path": path, "expected": expected, "code": code
        })
    if process == "running" and process_status() != "running":
        # A service may have stopped while the probe was in flight.
        result["process"] = "unknown"
        for endpoint in result["endpoints"]:
            endpoint["code"] = None
    return result


def handle():
    try:
        if not authenticated_admin():
            return {"ok": False}
    except (KeyError, OSError, ValueError, http.cookies.CookieError, subprocess.TimeoutExpired):
        return {"ok": False}
    result = snapshot()
    result["checked"] = datetime.now(timezone.utc).isoformat()
    return {"ok": True, "result": result}


if __name__ == "__main__":
    print("Content-Type: application/json; charset=utf-8")
    print("Cache-Control: no-store")
    print("X-Content-Type-Options: nosniff")
    print()
    print(json.dumps(handle(), ensure_ascii=True))
