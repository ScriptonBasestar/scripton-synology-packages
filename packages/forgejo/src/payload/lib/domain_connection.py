"""Domain setup state for one Forgejo work directory.

Callers hold the package instance lock for every state or challenge mutation.
DNS queries use Cloudflare's public DNS-over-HTTPS JSON API, not the NAS resolver.
"""

import configparser
import contextlib
import hashlib
import hmac
import http.client
import http.server
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_FILE = re.compile(r"^scripton-check-[a-f0-9]{48}\.txt$")
_TTL = 900


def normalize_host(value):
    """Return a normalized DNS hostname, rejecting URLs, wildcards and IPs."""
    if not isinstance(value, str):
        raise ValueError("도메인 이름이 올바르지 않습니다.")
    value = value.strip().lower().rstrip(".")
    labels = value.split(".")
    if (len(value) > 253 or len(labels) < 2 or
            any(not _LABEL.fullmatch(label) for label in labels) or
            all(label.isdigit() for label in labels)):
        raise ValueError("도메인 이름이 올바르지 않습니다.")
    return value


def normalize_pair(public_host, ddns_host):
    public_host = normalize_host(public_host)
    ddns_host = normalize_host(ddns_host)
    if public_host == ddns_host:
        raise ValueError("서비스 도메인과 DDNS 이름은 달라야 합니다.")
    return public_host, ddns_host


def _state_path(work_path):
    return os.path.join(work_path, "custom", "conf", "domain-connection.json")


def _asset_path(work_path, filename):
    if not isinstance(filename, str) or not _FILE.fullmatch(filename):
        raise ValueError("확인 파일 이름이 올바르지 않습니다.")
    return os.path.join(work_path, "custom", "public", "assets", filename)


def load_state(work_path):
    try:
        with open(_state_path(work_path), encoding="utf-8") as stream:
            state = json.load(stream)
    except FileNotFoundError:
        return {}
    if not isinstance(state, dict):
        raise ValueError("도메인 연결 상태 파일이 올바르지 않습니다.")
    return state


def _save(work_path, state):
    path = _state_path(work_path)
    fd, temporary = tempfile.mkstemp(prefix=".domain-connection-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, ensure_ascii=True, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _remove_challenge(work_path, state):
    challenge = state.get("challenge")
    if isinstance(challenge, dict) and challenge.get("filename"):
        path = _asset_path(work_path, challenge["filename"])
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
    state.pop("challenge", None)


def init_pending(work_path, public_host, ddns_host):
    public_host, ddns_host = normalize_pair(public_host, ddns_host)
    previous = load_state(work_path)
    _remove_challenge(work_path, previous)
    state = {"mode": "ddns", "public_host": public_host, "ddns_host": ddns_host}
    _save(work_path, state)
    return state


def dns_status(public_host, ddns_host):
    """Query a bounded CNAME chain. Matching IP addresses are never treated as proof."""
    current = normalize_host(public_host)
    target = normalize_host(ddns_host)
    seen = set()
    try:
        for _ in range(8):
            if current in seen:
                return "mismatch", "CNAME 순환이 발견되었습니다."
            seen.add(current)
            query = urllib.parse.urlencode({"name": current, "type": "CNAME"})
            request = urllib.request.Request(
                "https://cloudflare-dns.com/dns-query?" + query,
                headers={"Accept": "application/dns-json"},
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                result = json.load(response)
            status = result.get("Status")
            if status == 3:
                return "pending", "공개 DNS에서 도메인을 찾지 못했습니다."
            if status != 0:
                return "unavailable", "공개 DNS 조회에 실패했습니다."
            answers = result.get("Answer", [])
            aliases = [answer.get("data", "") for answer in answers
                       if answer.get("type") == 5 and
                       answer.get("name", "").rstrip(".").lower() == current]
            if not aliases:
                return "mismatch", "CNAME이 DDNS 이름을 가리키지 않습니다."
            if len(aliases) != 1:
                return "mismatch", "CNAME 응답이 올바르지 않습니다."
            current = normalize_host(aliases[0])
            if current == target:
                return "matched", "공개 DNS의 CNAME이 지정한 DDNS 이름을 가리킵니다."
        return "mismatch", "CNAME 연결이 너무 깁니다."
    except (OSError, ValueError, TypeError, KeyError, urllib.error.URLError):
        return "unavailable", "공개 DNS 조회에 실패했습니다. 네트워크 상태를 확인하세요."


def verify_install_route(public_host, ddns_host, port):
    """Prove that HTTPS reaches the exact loopback socket reserved for this install."""
    host, target = normalize_pair(public_host, ddns_host)
    status, detail = dns_status(host, target)
    if status != "matched":
        raise ValueError(detail)
    path = "/assets/scripton-check-" + secrets.token_hex(24) + ".txt"
    proof = secrets.token_hex(32).encode("ascii")

    class Probe(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != path:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(proof)))
            self.end_headers()
            self.wfile.write(proof)

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", int(port)), Probe) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        conn = http.client.HTTPSConnection(host, timeout=5)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            if response.status != 200 or response.read(len(proof) + 1) != proof:
                raise ValueError("HTTPS did not reach the selected Forgejo port")
        finally:
            conn.close()
            server.shutdown()
            thread.join()


def record_dns(work_path, status, message):
    state = load_state(work_path)
    if state.get("mode") != "ddns" or status not in (
        "matched", "mismatch", "pending", "unavailable"
    ):
        raise ValueError("DNS 확인 결과가 올바르지 않습니다.")
    if not isinstance(message, str) or len(message) > 512:
        raise ValueError("DNS 확인 메시지가 올바르지 않습니다.")
    state["dns"] = {
        "status": status,
        "message": message,
        "checked_at": int(time.time()),
        "public_host": normalize_host(state.get("public_host")),
        "ddns_host": normalize_host(state.get("ddns_host")),
    }
    _save(work_path, state)


def issue_challenge(work_path, public_host, config_hash):
    host = normalize_host(public_host)
    state = load_state(work_path)
    if state.get("mode") != "ddns" or state.get("public_host") != host:
        raise ValueError("먼저 해당 인스턴스의 도메인 설정을 저장하세요.")
    if not re.fullmatch(r"[a-f0-9]{64}", config_hash):
        raise ValueError("설정 확인값이 올바르지 않습니다.")
    _remove_challenge(work_path, state)
    state.pop("confirmed", None)
    _save(work_path, state)
    filename = "scripton-check-" + secrets.token_hex(24) + ".txt"
    code = secrets.token_hex(16)
    path = _asset_path(work_path, filename)
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            stream.write(code + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        state["challenge"] = {
            "filename": filename,
            "code_hash": hashlib.sha256(code.encode("ascii")).hexdigest(),
            "config_hash": config_hash,
            "expires_at": int(time.time()) + _TTL,
        }
        _save(work_path, state)
    except BaseException:
        os.unlink(path)
        raise
    return "https://" + host + "/assets/" + filename


def confirm_challenge(work_path, public_host, config_hash, code):
    host = normalize_host(public_host)
    state = load_state(work_path)
    challenge = state.get("challenge")
    if state.get("mode") != "ddns" or state.get("public_host") != host:
        return False
    if not isinstance(challenge, dict):
        return False
    if challenge.get("expires_at", 0) < time.time():
        _remove_challenge(work_path, state)
        _save(work_path, state)
        return False
    if challenge.get("config_hash") != config_hash or not isinstance(code, str):
        return False
    submitted = hashlib.sha256(code.strip().encode("utf-8")).hexdigest()
    if not hmac.compare_digest(submitted, challenge.get("code_hash", "")):
        return False
    _remove_challenge(work_path, state)
    state["confirmed"] = {"host": host, "config_hash": config_hash, "verified_at": int(time.time())}
    _save(work_path, state)
    return True


def is_confirmed(work_path, public_host, config_hash):
    host = normalize_host(public_host)
    state = load_state(work_path)
    confirmation = state.get("confirmed")
    return bool(
        state.get("mode") == "ddns" and state.get("public_host") == host and
        isinstance(confirmation, dict) and confirmation.get("host") == host and
        confirmation.get("config_hash") == config_hash
    )


def mark_applied(work_path, public_host, old_hash, new_hash):
    """Move a verified binding to the configuration written by the caller."""
    if not is_confirmed(work_path, public_host, old_hash):
        raise ValueError("도메인 연결 확인이 만료되었습니다.")
    if not re.fullmatch(r"[a-f0-9]{64}", new_hash):
        raise ValueError("설정 확인값이 올바르지 않습니다.")
    state = load_state(work_path)
    state["confirmed"]["config_hash"] = new_hash
    state["confirmed"]["applied_at"] = int(time.time())
    _save(work_path, state)


def ensure_unique(share, target_work, public_host):
    """Check registered instances while the caller holds the package instance lock."""
    host = normalize_host(public_host)
    instance_root = os.path.join(share, "instances")
    works = [share]
    if os.path.islink(instance_root):
        raise ValueError("인스턴스 폴더가 심볼릭 링크입니다.")
    if os.path.isdir(instance_root):
        for name in os.listdir(instance_root):
            path = os.path.join(instance_root, name)
            marker = os.path.join(path, ".registered")
            if os.path.islink(path) or os.path.islink(marker):
                continue
            if os.path.isdir(path) and os.path.isfile(marker):
                works.append(path)
    elif os.path.exists(instance_root):
        raise ValueError("인스턴스 폴더를 읽을 수 없습니다.")
    target = os.path.realpath(target_work)
    for work in works:
        if os.path.realpath(work) == target:
            continue
        state = load_state(work)
        if state.get("mode") == "ddns" and normalize_host(state.get("public_host")) == host:
            raise ValueError("다른 인스턴스에서 이미 이 도메인을 사용합니다.")
        path = os.path.join(work, "custom", "conf", "app.ini")
        if not os.path.isfile(path):
            raise ValueError("다른 인스턴스의 설정 파일을 읽을 수 없습니다.")
        parser = configparser.RawConfigParser(strict=True)
        try:
            with open(path, encoding="utf-8") as stream:
                parser.read_string("[DEFAULT]\n" + stream.read())
            root_url = parser.get("server", "ROOT_URL", fallback="")
            current_host = urllib.parse.urlsplit(root_url).hostname
        except (OSError, UnicodeError, configparser.Error, ValueError) as exc:
            raise ValueError("다른 인스턴스의 도메인 설정을 확인할 수 없습니다.") from exc
        if current_host and current_host.lower().rstrip(".") == host:
            raise ValueError("다른 인스턴스에서 이미 이 도메인을 사용합니다.")
    return True


if __name__ == "__main__":
    try:
        if len(sys.argv) == 5 and sys.argv[1] == "verify-install":
            verify_install_route(*sys.argv[2:])
        elif len(sys.argv) == 5 and sys.argv[1] == "install-state":
            public, ddns = normalize_pair(sys.argv[2], sys.argv[3])
            with open(sys.argv[4], "rb") as config:
                digest = hashlib.sha256(config.read()).hexdigest()
            now = int(time.time())
            print(json.dumps({
                "mode": "ddns", "public_host": public, "ddns_host": ddns,
                "dns": {"status": "matched", "message": "CNAME 확인 완료", "checked_at": now,
                        "public_host": public, "ddns_host": ddns},
                "confirmed": {"host": public, "config_hash": digest,
                              "verified_at": now, "applied_at": now},
            }))
        elif len(sys.argv) == 5 and sys.argv[1] == "ensure-unique":
            ensure_unique(*sys.argv[2:])
        elif len(sys.argv) == 4 and sys.argv[1] == "normalize-pair":
            print("\n".join(normalize_pair(*sys.argv[2:])))
        else:
            raise ValueError(
                "usage: domain_connection.py ensure-unique SHARE WORK HOST "
                "| normalize-pair PUBLIC_HOST DDNS_HOST"
            )
    except (OSError, ValueError) as error:
        print("error: " + str(error), file=sys.stderr)
        raise SystemExit(1) from error
