"""Provision Miniflux on the selected local PostgreSQL instance."""

import fcntl
import json
import os
import pwd
import re
import secrets
import socket
import stat
import struct
import sys
from pathlib import Path

ADDRESS = "\0scripton-postgresql.issuer.v1"


def request(**fields):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(80)
        client.connect(ADDRESS)
        uid = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        if uid != pwd.getpwnam("scripton-postgresql").pw_uid:
            raise ValueError("unexpected PostgreSQL issuer owner")
        client.sendall(json.dumps(fields).encode() + b"\n")
        with client.makefile("rb") as stream:
            line = stream.readline(1025)
        if len(line) > 1024 or not line.endswith(b"\n"):
            raise ValueError("invalid PostgreSQL issuer response")
        reply = json.loads(line)
    if not isinstance(reply, dict) or "error" in reply:
        raise ValueError("PostgreSQL refused the request")
    return reply


def credential(pending, port, claimed):
    # Persist the only copy of the credential before sending a request. An
    # interrupted connection can then be retried with exactly the same claim.
    prefix = f"host=127.0.0.1 port={port} dbname=miniflux user=miniflux password='"
    suffix = "' sslmode=disable connect_timeout=10"
    if not os.path.lexists(pending):
        if claimed:
            raise ValueError("recover the original configuration")
        secret = secrets.token_hex(32)
        with pending.open("xb") as stream:
            stream.write((prefix + secret + suffix).encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
    info = pending.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink not in (1, 2)
        or info.st_size != len(prefix) + 64 + len(suffix)
    ):
        raise ValueError("invalid pending configuration")
    match = re.fullmatch(
        re.escape(prefix) + "([0-9a-f]{64})" + re.escape(suffix),
        pending.read_text(encoding="ascii"),
    )
    if not match:
        raise ValueError("invalid pending configuration")
    return match.group(1)


def provision(instance, data):
    if not re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", instance) or len(instance) > 40:
        raise ValueError("invalid PostgreSQL instance")
    details = request(action="inspect", instance=instance)
    identifier, port = details["id"], details["port"]
    claimed = details.pop("claimed", False)
    if (
        details["name"] != "miniflux"
        or type(port) is not int
        or not 1024 <= port <= 65535
        or port == int("@PORT_HTTP@")
        or not re.fullmatch("[0-9a-f]{32}", identifier)
        or type(claimed) is not bool
    ):
        raise ValueError("invalid PostgreSQL endpoint")
    pending = data / (".pg-" + identifier + ".pending")
    dsn = data / "database-url"
    data.mkdir(mode=0o700, exist_ok=True)
    # Make the new directory durable before the external grant can be committed.
    parent_fd = os.open(data.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)
    fd = os.open(data, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("unsafe Miniflux directory")
        if any(path not in (pending, dsn) for path in data.iterdir()):
            raise ValueError("unexpected installation state")
        published = os.path.lexists(dsn)
        if published:
            # Recover a crash between publishing the hard link and removing
            # the pending name. An existing independent DSN is never replaced.
            if pending.lstat().st_nlink != 2 or not os.path.samestat(pending.lstat(), dsn.lstat()):
                raise ValueError("existing configuration")
        elif os.path.lexists(pending) and pending.lstat().st_nlink != 1:
            raise ValueError("unexpected credential link")
        secret = credential(pending, port, claimed)
        os.fsync(fd)
        if request(action="issue", instance=instance, id=identifier, secret=secret) != details:
            raise ValueError("PostgreSQL endpoint changed")
        if not published:
            os.link(pending, dsn, follow_symlinks=False)
            os.fsync(fd)
        pending.unlink()
        os.fsync(fd)
    finally:
        os.close(fd)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        provision(sys.argv[1], Path(sys.argv[2]))
    except (KeyError, OSError, TypeError, ValueError):
        sys.exit("Check PostgreSQL 0.1.0-11+, the selected instance and original Miniflux share.")
