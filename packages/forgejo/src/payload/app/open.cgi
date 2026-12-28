#!/usr/bin/python3 -I
"""Open the primary Forgejo instance at its configured public/LAN address."""
import configparser
import sys
from urllib.parse import urlsplit

sys.path.insert(0, "/var/packages/@PKG_ID@/target/lib")
import channel_layout

try:
    share = channel_layout.channel_root()
    config = configparser.RawConfigParser()
    with (share / "instances/primary/custom/conf/app.ini").open(encoding="utf-8") as stream:
        config.read_string("[DEFAULT]\n" + stream.read())
    url = config.get("server", "ROOT_URL").strip()
    if not url.isascii() or any(ord(c) < 33 or ord(c) == 127 or c == "\\" for c in url):
        raise ValueError("invalid URL")
    dest = urlsplit(url)
    if (dest.scheme not in ("http", "https") or not dest.hostname or
            dest.username is not None or dest.password is not None or
            dest.query or dest.fragment or dest.port == 0):
        raise ValueError("invalid web address")
except (OSError, ValueError, configparser.Error):
    print("Content-Type: text/plain; charset=utf-8\r\nCache-Control: no-store\r\n\r")
    sys.stdout.buffer.flush()
    print("Forgejo 주소를 읽을 수 없습니다. DSM의 @DISPLAYNAME@ Manager에서 기본 인스턴스 주소를 확인하세요.")
else:
    print("Status: 302 Found\r\nLocation: " + url + "\r\nCache-Control: no-store\r\n\r")
