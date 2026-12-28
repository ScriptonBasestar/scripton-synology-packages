"""Forgejo Manager settings panel. Only render the public, editable settings."""

import html

from settings_store import EDITABLE, SERVICE, restore_values

FIELDS = {
    "ROOT_URL": ("외부 URL", "http 또는 https로 시작하는 외부 접속 주소입니다."),
    "DOMAIN": ("도메인", "외부 URL에서 자동으로 가져옵니다."),
    "SSH_DOMAIN": ("SSH 도메인", "비워 두면 외부 URL의 도메인을 사용합니다."),
    "HTTP_ADDR": (
        "HTTP 수신 주소",
        "같은 NAS의 프록시는 127.0.0.1, 외부 프록시나 직접 접속은 0.0.0.0을 사용합니다.",
    ),
    "HTTP_PORT": ("HTTP 포트", "인스턴스에 할당된 포트입니다. 읽기 전용입니다."),
    "DISABLE_REGISTRATION": ("회원 가입 차단", "true로 설정하면 신규 회원 가입을 차단합니다."),
    "REQUIRE_SIGNIN_VIEW": ("열람 시 로그인 요구", "true로 설정하면 열람에 로그인이 필요합니다."),
}


def hidden(key, value):
    return f'<input type="hidden" name="{key}" value="{html.escape(value)}">'


def ini_text(values):
    lines = ["[server]"]
    for key in EDITABLE["server"]:
        lines.append(f"{key} = {values[key]}")
    service = [f"{key} = {values[key]}" for key in SERVICE if values[key]]
    if service:
        lines.extend(["", "[service]", *service])
    return "\n".join(lines) + "\n"


def compare(current, proposed):
    rows = []
    for key, (label, _) in FIELDS.items():
        if current[key] == proposed[key]:
            continue
        before = html.escape(current[key] or "기본값")
        after = html.escape(proposed[key] or "기본값")
        rows.append(
            f'<tr><th scope="row">{label}<br><code>{key}</code></th>'
            f"<td>{before}</td><td>{after}</td></tr>"
        )
    if not rows:
        return "<p>현재 설정과 같습니다.</p>"
    return (
        "<table><thead><tr><th>속성</th><th>현재</th><th>변경 후</th></tr></thead>"
        "<tbody>" + "".join(rows) + "</tbody></table>"
    )


def basic(values):
    root = html.escape(values["ROOT_URL"])
    domain = html.escape(values["DOMAIN"])
    ssh = values["SSH_DOMAIN"]
    ssh = html.escape(ssh if ssh != values["DOMAIN"] else "")
    address = html.escape(values["HTTP_ADDR"])
    port = html.escape(values["HTTP_PORT"])
    fields = f"""
<div class="fg-grid">
<label>외부 URL <input name="root_url" type="url" value="{root}" required></label>
<label>도메인 · 외부 URL에서 자동 설정 <input value="{domain}" readonly></label>
<label>SSH 도메인 <input name="ssh_domain" value="{ssh}" placeholder="외부 URL의 도메인 사용">
<small>비워 두면 외부 URL과 같은 도메인을 사용합니다.</small></label>
<label>HTTP 수신 주소 <select name="bind">
<option value="keep">기존 설정 유지 ({address})</option>
<option value="127.0.0.1">같은 NAS의 프록시 · 127.0.0.1</option>
<option value="0.0.0.0">외부 프록시 또는 직접 접속 · 0.0.0.0</option>
</select><small>수신 주소를 바꾸면 접속이 끊길 수 있습니다.</small></label>
<label>HTTP 포트 <input value="{port}" readonly></label>
</div>
<h3>회원 및 열람</h3><div class="fg-grid">"""
    for key in SERVICE:
        options = ""
        for value, label in (("true", "사용"), ("false", "사용 안 함")):
            selected = " selected" if value == values[key] else ""
            options += f'<option value="{value}"{selected}>{label}</option>'
        fields += f'<label>{FIELDS[key][0]}<select name="{key.lower()}">{options}</select></label>'
    return fields + "</div>"


def advanced(values):
    props = []
    for key, (label, description) in FIELDS.items():
        section = "service" if key in SERVICE else "server"
        readonly = key in ("DOMAIN", "HTTP_PORT")
        hint = "읽기 전용" if readonly else section
        props.append(
            f'<button type="button" data-key="{key}" data-section="{section}" '
            f'data-help="{description}" data-value="{html.escape(values[key])}"'
            f"{' data-readonly' if readonly else ''}>"
            f"<code>{key}</code><small>{label} · {hint}</small></button>"
        )
    return f"""
<div class="fg-editor">
<div><label>app.ini · 편집 가능한 항목
<textarea name="ini" rows="12" required spellcheck="false"
 wrap="off">{html.escape(ini_text(values))}</textarea>
</label>
<p class="fg-help" role="status">속성을 선택하면 설명과 입력 형식을 볼 수 있습니다.</p>
<p class="fg-error" role="alert"></p></div>
<aside><label>속성 검색 <input type="search" class="fg-search" placeholder="이름 또는 설명"></label>
<div class="fg-props">{"".join(props)}</div></aside>
</div>"""


def render(token, name, digest, values, history, changes=None):
    """Render one instance's forms and optional server-validated preview."""
    common = hidden("token", token) + hidden("instance", name) + hidden("config_hash", digest)
    proxy = """<label><span><input type="checkbox" name="private_proxy" value="1">
사설 DNS 및 다른 장비의 HTTPS 프록시 사용</span></label>
<p>NAS에서 사설 IP로만 조회되어야 합니다. 외부 프록시에는 0.0.0.0을 사용하고
방화벽에서 접근을 제한하세요.</p>"""
    preview = ""
    if changes is not None:
        proposed, restore_id, proof, private = changes
        if restore_id:
            inputs = hidden("mode", "restore") + hidden("restore_id", restore_id)
        else:
            inputs = hidden("mode", "advanced") + hidden("ini", ini_text(proposed))
        inputs += hidden("settings_proof", proof)
        if private:
            inputs += hidden("private_proxy", "1")
        proxy_notice = "<p>사설 DNS와 외부 HTTPS 프록시 연결을 확인합니다.</p>" if private else ""
        submit = "복원" if restore_id else "설정 적용"
        preview = f"""
<div class="fg-confirm"><h3>변경 내용 확인</h3>
{compare(values, proposed)}
{proxy_notice}
<p>적용하면 이전 설정을 저장하고 실행 중인 인스턴스를 재시작합니다.</p>
<form method="post">{common}{inputs}
<button type="submit" name="action" value="settings-apply">{submit}</button>
</form></div>"""
    records = []
    for record_id, timestamp, snapshot in history:
        snapshot = restore_values(snapshot, values)
        records.append(f"""
<details><summary>{html.escape(timestamp)} · 현재 설정과 비교</summary>
{compare(values, snapshot)}
<form method="post">{common}{hidden("mode", "restore")}{hidden("restore_id", record_id)}
{proxy}
<button type="submit" name="action" value="settings-preview">복원 내용 확인</button>
</form></details>""")
    records_html = "".join(records) or "<p>저장된 변경 이력이 없습니다.</p>"
    tabs = []
    labels = (("basic", "기본 설정"), ("advanced", "고급 설정"), ("history", "변경 이력"))
    for mode, label in labels:
        tab_id = f"fg-{mode}-{html.escape(name)}"
        checked = " checked" if mode == "basic" else ""
        tabs.append(
            f'<input class="fg-tab fg-{mode}" type="radio" name="fg-tabs-{html.escape(name)}" '
            f'id="{tab_id}"{checked}><label for="{tab_id}">{label}</label>'
        )
    return f"""
<fieldset class="fg-settings"><legend>{html.escape(name)} · app.ini 설정</legend>
{preview}
<div class="fg-tabs">{"".join(tabs)}
<div class="fg-panels" style="width:100%;min-width:0">
<form class="fg-panel fg-basic-panel" method="post">{common}{hidden("mode", "basic")}
{basic(values)}
{proxy}
<button type="submit" name="action" value="settings-preview">변경 내용 확인</button>
</form>
<form class="fg-panel fg-advanced-panel" method="post">{common}{hidden("mode", "advanced")}
<p>속성을 선택해 값을 편집하세요. [service] 항목을 지우면 Forgejo 기본값으로 돌아갑니다.
회원 가입 허용과 로그인 없이 열람이 기본값입니다.</p>
{advanced(values)}
{proxy}
<button type="submit" name="action" value="settings-preview">변경 내용 확인</button>
</form>
<div class="fg-panel fg-history-panel">{records_html}</div>
</div></div></fieldset>
"""
