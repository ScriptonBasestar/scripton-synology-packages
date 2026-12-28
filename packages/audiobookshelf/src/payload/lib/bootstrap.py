"""Provision Audiobookshelf without opening a TCP listener."""

import fcntl
import http.client
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path("/var/packages/@PKG_ID@")
APP = ROOT / "target/usr/share/audiobookshelf"
MEDIA = Path("/var/packages/scripton-ffmpeg/target/bin")
MARKER = ".initialized"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def media_paths():
    paths = {}
    for tool in ("ffmpeg", "ffprobe"):
        path = MEDIA / tool
        require(path.is_file() and os.access(path, os.X_OK), f"Missing executable: {path}")
        result = subprocess.run(
            [str(path), "-version"],
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        require(
            result.returncode == 0 and result.stdout.startswith((tool + " version ").encode()),
            f"Cannot run {path} as the package account",
        )
        paths[tool.upper() + "_PATH"] = str(path)
    return paths


def request(address, body=None):
    # Explicit AF_UNIX only. Never retry a POST or follow redirects.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(5)
        client.connect(address)
        data = b"GET /status HTTP/1.1\r\n"
        if body is not None:
            data = (
                b"POST /init HTTP/1.1\r\nContent-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n".encode()
            )
        client.sendall(data + b"Host: localhost\r\nConnection: close\r\n\r\n" + (body or b""))
        with http.client.HTTPResponse(client) as response:
            response.begin()
            require(response.status == 200, f"Local API returned HTTP {response.status}")
            if body is None:
                status = json.loads(response.read(65536))
                require(
                    isinstance(status, dict) and status.get("app") == "audiobookshelf",
                    "Unexpected local status response",
                )
                return status.get("isInit")


def private_start(state, tools, password=None):
    # Server.js strips 'unix/' and chmods the socket to 0666. Keep the absolute
    # path (double slash) and restrict traversal before the process starts.
    with tempfile.TemporaryDirectory(prefix="abs-", dir="/tmp") as private:
        require(stat.S_IMODE(os.stat(private).st_mode) == 0o700, "Unsafe socket directory")
        address = private + "/init.sock"
        env = {
            **tools,
            "PATH": "/usr/bin:/bin",
            "HOME": str(state),
            "CONFIG_PATH": str(state / "config"),
            "METADATA_PATH": str(state / "metadata"),
            "REACT_CLIENT_PATH": str(APP / "client-react"),
            "LD_LIBRARY_PATH": "@APT_LIBRARY_PATH@",
            "SKIP_BINARIES_CHECK": "1",
            "NEXT_TELEMETRY_DISABLED": "1",
            "HOST": "unix/" + address,
        }
        proc = subprocess.Popen(
            [str(APP / "audiobookshelf")],
            cwd=state,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 90
            while True:
                require(proc.poll() is None, "Audiobookshelf exited before readiness")
                try:
                    initialized = request(address)
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    require(time.monotonic() < deadline, "Timed out waiting for private socket")
                    time.sleep(0.25)
            if password is not None:
                require(initialized is False, "Fresh database already initialized or invalid")
                body = json.dumps({"newRoot": {"username": "root", "password": password}}).encode()
                request(address, body)
                initialized = request(address)
            require(initialized is True, "Administrator not confirmed; restore a complete backup")
            require(proc.poll() is None, "Unexpected exit during initialization")
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise RuntimeError("Private server did not shut down cleanly") from None
        require(proc.returncode == 0, "Private server shutdown failed")


def check_data(state):
    for folder in (state, state / "config", state / "metadata"):
        require(stat.S_ISDIR(folder.lstat().st_mode), f"Invalid data directory: {folder}")
    db = state / "config/absdatabase.sqlite"
    info = db.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_size > 0, "Invalid Audiobookshelf database")


def install():
    os.umask(0o077)
    require(os.geteuid() != 0, "Run as the DSM package account")
    password = os.environ.pop("wizard_admin_password", "")
    mode = os.environ.pop("wizard_install_mode", None)
    if os.environ.get("SYNOPKG_PKG_STATUS") == "UPGRADE":
        mode = "reuse"
    require(mode in ("fresh", "reuse"), "Select fresh installation or reuse")
    shares = [p for p in (ROOT / "shares").iterdir() if p.is_dir()]
    require(len(shares) == 1, "Select one dedicated local share")
    share = shares[0]
    state = share / "audiobookshelf"
    with Path(__file__).open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        tools = media_paths()
        if mode == "reuse":
            require(not password, "Leave the password blank when reusing data")
            check_data(state)
            marker = state / MARKER
            require(stat.S_ISREG(marker.lstat().st_mode), "Missing installation marker")
            require(marker.read_bytes() == b"v1\n", "Invalid installation marker")
            private_start(state, tools)
            check_data(state)
            return
        require(
            re.fullmatch(r"[!-~]{12,72}", password),
            "Use 12-72 printable ASCII characters without spaces",
        )
        require(
            all(p.name in ("@eaDir", "#recycle") for p in share.iterdir()),
            "Fresh installation requires an empty dedicated share",
        )
        state.mkdir(mode=0o700)
        (state / "config").mkdir()
        (state / "metadata").mkdir()
        private_start(state, tools, password)
        check_data(state)
        private_start(state, tools)
        check_data(state)
        with (state / MARKER).open("xb") as marker:
            marker.write(b"v1\n")


if __name__ == "__main__":
    try:
        install()
    except (
        OSError,
        RuntimeError,
        subprocess.SubprocessError,
        http.client.HTTPException,
        ValueError,
    ) as error:
        print(f"Audiobookshelf setup failed: {error}", file=sys.stderr)
        sys.exit(1)
