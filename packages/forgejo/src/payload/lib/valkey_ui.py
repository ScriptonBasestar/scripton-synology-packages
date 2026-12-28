"""Forgejo Manager controls for cache and session storage."""

import html

import valkey_link
from settings_ui import hidden


def render(token, name, digest, original):
    section = '<details class="instance-valkey"><summary>Valkey · 캐시 및 세션</summary>'
    try:
        current = valkey_link.describe(original)
    except valkey_link.LinkError:
        return section + '<p role="alert">app.ini의 캐시 및 세션 설정을 확인하세요.</p></details>'
    mode = current["mode"]
    if mode == "custom":
        return (
            section
            + '<p role="alert">직접 구성한 저장소 설정이 있습니다. 기존 설정을 보호하기 위해 '
            "관리 화면에서 변경할 수 없습니다.</p></details>"
        )
    options = []
    for value, label in (
        ("builtin", "Forgejo 내장 기능"),
        ("auto", "Valkey 자동 연결"),
        ("manual", "Valkey 직접 입력"),
    ):
        selected = " selected" if mode == value else ""
        options.append(f'<option value="{value}"{selected}>{label}</option>')
    common = hidden("token", token) + hidden("instance", name) + hidden("config_hash", digest)
    cache = " checked" if mode == "builtin" or current["cache"] == "true" else ""
    session = " checked" if mode == "builtin" or current["session"] == "true" else ""
    port = html.escape(current["port"] if mode == "manual" else "6379")
    username = html.escape(current["username"] if mode == "manual" else "")
    hint = (
        "주소, 포트와 계정이 같으면 비워 두어 기존 비밀번호를 유지할 수 있습니다."
        if mode == "manual"
        else "Valkey 계정의 비밀번호를 입력하세요."
    )
    endpoint = ""
    if mode == "auto":
        endpoint = f"<p>현재 자동 연결 포트 {html.escape(current['port'])}</p>"
    return (
        section
        + f"""
<form method="post" class="valkey-form" autocomplete="off">
{common}
<fieldset><legend>캐시 및 로그인 세션 저장소</legend>
<label>연결 방식 <select name="mode">{"".join(options)}</select></label>
{endpoint}
<div data-valkey-scope>
<p data-valkey-auto>자동 연결은 설치별 전용 Valkey를 사용합니다.
같은 이름의 이전 설치가 남아 있다면 사용 여부를 확인한 뒤
Valkey Manager에서 중지하세요.</p>
<p>선택하지 않은 기능은 Forgejo 내장 저장소를 사용합니다.</p>
<div class="fields">
<label><span><input type="checkbox" name="cache" value="true"{cache}> 캐시</span></label>
<label><span><input type="checkbox" name="session" value="true"{session}> 로그인 세션</span></label>
</div></div>
<div data-valkey-manual>
<div class="fields">
<label>호스트 <input name="host" value="127.0.0.1" readonly></label>
<label>포트 <input name="port" type="number" min="1" max="65535" value="{port}" required></label>
<label>사용자 이름 <input name="username" value="{username}" autocomplete="off">
<small>비워 두면 기본 사용자로 인증합니다.</small></label>
<label>비밀번호 <input name="password" type="password" autocomplete="new-password">
<small>{hint}</small></label>
</div></div>
<p>실행 중인 인스턴스는 적용 시 재시작합니다.
세션 저장소를 변경하면 다시 로그인해야 할 수 있습니다.
자동 연결을 해제하면 기존 전용 서버를 중지하고 데이터를 보관합니다.</p>
<button type="submit" name="action" value="valkey-apply">연결 설정 적용</button>
</fieldset></form></details>"""
    )


def fields(form):
    mode = form["mode"]
    manual = mode == "manual"
    return {
        "mode": mode,
        "host": form.get("host", "") if manual else "",
        "port": form.get("port", "") if manual else "",
        "username": form.get("username", "") if manual else "",
        "password": form.get("password", "") if manual else "",
        "cache": form.get("cache", "false"),
        "session": form.get("session", "false"),
    }
