"""Request one local database for this channel's fresh primary installation."""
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from channel_layout import channel_root

ADDRESS = "\0scripton-postgresql.issuer.v1"


def request(**fields):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(80)
        client.connect(ADDRESS)
        uid = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        if uid != pwd.getpwnam("scripton-postgresql").pw_uid:
            sys.exit("unexpected PostgreSQL issuer owner")
        client.sendall(json.dumps(fields).encode() + b"\n")
        with client.makefile("rb") as stream:
            reply = json.loads(stream.readline(1025))
    if not isinstance(reply, dict):
        sys.exit("invalid PostgreSQL issuer response")
    if "error" in reply:
        sys.exit("PostgreSQL issuer: " + reply["error"])
    return reply


def read_secret(path, links=1):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != links
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 64):
        sys.exit("invalid Forgejo database credential file")
    value = path.read_text(encoding="ascii")
    if not re.fullmatch("[0-9a-f]{0,64}", value):
        sys.exit("invalid pending credential")
    return value


def credential(work, identifier, claimed):
    # The deterministic pending name is accepted by the fresh install guard.
    # Lock the directory until the credential and its directory entry are durable.
    target = work / (".pg-" + identifier + ".secret")
    pending = target.with_suffix(".pending")
    fd = os.open(work, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if any(path not in (target, pending) for path in work.glob(".pg-*")):
            sys.exit("pending PostgreSQL claim belongs to another instance")
        if not os.path.lexists(target):
            if claimed:
                sys.exit("issued database exists; restore its original Forgejo configuration")
            if not os.path.lexists(pending):
                with pending.open("xb") as stream:
                    os.fchmod(stream.fileno(), 0o600)
            prefix = read_secret(pending)
            with pending.open("ab") as stream:
                stream.write(secrets.token_hex(32)[:64 - len(prefix)].encode())
                stream.flush()
                os.fsync(stream.fileno())
            os.link(pending, target, follow_symlinks=False)
        if os.path.lexists(pending):
            # A crash between link and unlink leaves exactly this pair.
            if (not os.path.samestat(pending.lstat(), target.lstat())
                    or len(read_secret(pending, links=2)) != 64):
                sys.exit("conflicting database credential files")
            pending.unlink()
        os.fsync(fd)
        secret = read_secret(target)
        if len(secret) != 64:
            sys.exit("incomplete database credential")
        return secret
    finally:
        os.close(fd)


def main(instance):
    os.umask(0o077)
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,39}", instance):
        sys.exit("invalid PostgreSQL instance name")
    work = channel_root() / "instances" / "primary"
    details = request(action="inspect", instance=instance)
    name, port, identifier = details["name"], details["port"], details["id"]
    if (name != "forgejo_@CHANNEL_DIR@" or not isinstance(port, int) or not 1024 <= port <= 65535
            or not re.fullmatch("[0-9a-f]{32}", identifier)):
        sys.exit("invalid PostgreSQL issuer response")
    secret = credential(work, identifier, details.pop("claimed", False))
    if request(action="issue", instance=instance, id=identifier, secret=secret) != details:
        sys.exit("PostgreSQL endpoint changed during provisioning")
    print(name, port, identifier)


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except (KeyError, TypeError, ValueError, OSError):
        sys.exit("Check PostgreSQL 0.1.0-6+, local issuer and share permissions")
