"""Apply an explicitly requested public URL to the primary instance."""

import configparser
import fcntl
import hashlib
import http.client
import json
import os
import secrets
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(__file__))
import domain_connection


def atomic_write(path, content):
    descriptor, temporary = tempfile.mkstemp(prefix=".config-upgrade-", dir=os.path.dirname(path))
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def update_server(text, replacements):
    lines = text.splitlines(keepends=True)
    output = []
    found = set()
    in_server = False
    seen_server = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_server:
                if output and not output[-1].endswith("\n"):
                    output[-1] += "\n"
                output.extend(key + " = " + value + "\n" for key, value in replacements.items()
                              if key not in found)
            in_server = stripped[1:-1].strip().lower() == "server"
            if in_server:
                if seen_server:
                    raise ValueError("duplicate server section")
                seen_server = True
        if in_server and "=" in stripped and not stripped.startswith((";", "#")):
            key = stripped.split("=", 1)[0].strip().upper()
            if key in replacements:
                if key in found:
                    raise ValueError("duplicate server setting: " + key)
                output.append(key + " = " + replacements[key] + "\n")
                found.add(key)
                continue
        output.append(line)
    if not seen_server:
        raise ValueError("missing server section")
    if in_server:
        if output and not output[-1].endswith("\n"):
            output[-1] += "\n"
        output.extend(key + " = " + value + "\n" for key, value in replacements.items()
                      if key not in found)
    return "".join(output)


def prepare(share, public, ddns):
    public, ddns = domain_connection.normalize_pair(public, ddns)
    config_path = os.path.join(share, "custom", "conf", "app.ini")
    state_path = os.path.join(share, "custom", "conf", "domain-connection.json")
    if any(os.path.islink(path) for path in (os.path.join(share, "custom"),
            os.path.dirname(config_path), config_path, state_path)):
        raise ValueError("configuration or domain state is a symbolic link")
    with open(config_path, "rb") as stream:
        original = stream.read()
    text = original.decode("utf-8")
    parser = configparser.RawConfigParser(strict=True)
    parser.read_string("[DEFAULT]\n" + text)
    if parser.get("server", "PROTOCOL", fallback="http").lower() != "http":
        raise ValueError("DDNS 전환에는 HTTP 백엔드가 필요합니다.")
    port = parser.getint("server", "HTTP_PORT")
    if not 1 <= port <= 65535:
        raise ValueError("invalid HTTP port")
    domain_connection.ensure_unique(share, share, public)
    domain_connection.verify_install_route(public, ddns, port)
    replacements = {"DOMAIN": public, "ROOT_URL": "https://" + public + "/",
                    "HTTP_ADDR": "127.0.0.1"}
    old_domain = parser.get("server", "DOMAIN", fallback="")
    if parser.get("server", "SSH_DOMAIN", fallback="") == old_domain:
        replacements["SSH_DOMAIN"] = public
    updated = update_server(text, replacements).encode("utf-8")
    return public, ddns, config_path, state_path, original, updated


def apply(share, public, ddns):
    lock_path = os.path.join(share, ".forgejo-instances.lock")
    descriptor = os.open(lock_path, os.O_NOFOLLOW | os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(descriptor, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        public, ddns, config_path, state_path, original, updated = prepare(share, public, ddns)
        digest = hashlib.sha256(updated).hexdigest()
        if original == updated and domain_connection.is_confirmed(share, public, digest):
            current = domain_connection.load_state(share)
            if current.get("ddns_host") == ddns:
                print("DDNS configuration is already applied")
                return
        backup = config_path + ".before-ddns-" + secrets.token_hex(8) + ".bak"
        fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(original)
            stream.flush()
            os.fsync(stream.fileno())
        with open(backup, "rb") as stream:
            if stream.read() != original:
                raise OSError("configuration backup verification failed")
        now = int(time.time())
        state = {"mode": "ddns", "public_host": public, "ddns_host": ddns,
                 "dns": {"status": "matched", "message": "CNAME 확인 완료", "checked_at": now,
                         "public_host": public, "ddns_host": ddns},
                 "confirmed": {"host": public, "config_hash": digest,
                               "verified_at": now, "applied_at": now}}
        # The confirmation only matches after app.ini is replaced. If interrupted
        # between writes the manager treats it as pending and a retry is safe.
        atomic_write(state_path, (json.dumps(state, ensure_ascii=True) + "\n").encode("ascii"))
        atomic_write(config_path, updated)
        print("DDNS configured; original configuration saved to " + backup)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 5 and sys.argv[1] == "preflight":
            prepare(*sys.argv[2:])
        elif len(sys.argv) == 4:
            apply(*sys.argv[1:])
        else:
            raise ValueError("usage: config_upgrade.py [preflight] SHARE PUBLIC_HOST DDNS_HOST")
    except (OSError, ValueError, configparser.Error, http.client.HTTPException) as error:
        print("DDNS configuration failed: " + str(error), file=sys.stderr)
        raise SystemExit(1) from error
