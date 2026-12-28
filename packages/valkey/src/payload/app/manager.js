"use strict";

const notice = document.querySelector("#notice");
const container = document.querySelector("#instances");
const options = {credentials: "same-origin", mode: "same-origin", cache: "no-store", redirect: "error"};
const policies = {
    "noeviction": "쓰기 거부",
    "allkeys-lru": "전체 · 가장 오래 사용하지 않은 키",
    "allkeys-lfu": "전체 · 사용 빈도가 가장 낮은 키",
    "allkeys-random": "전체 · 임의 선택",
    "volatile-lru": "만료 시간 지정 · 가장 오래 사용하지 않은 키",
    "volatile-lfu": "만료 시간 지정 · 사용 빈도가 가장 낮은 키",
    "volatile-ttl": "만료 시간 지정 · 만료가 가장 가까운 키",
    "volatile-random": "만료 시간 지정 · 임의 선택"
};
const persistence = {rdb: "RDB 스냅샷", aof: "AOF 변경 기록", both: "RDB + AOF"};
const defaults = {port: "@PORT_VALKEY@", maxmemory_mb: 128, policy: "noeviction", persistence: "rdb", username: "app"};
let csrf, syno, tokenTime = 0, renewal, busy = false;

function element(tag, text, css) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (css) node.className = css;
    return node;
}

function message(text, failed = false) {
    notice.textContent = text;
    notice.className = "alert " + (failed ? "alert-danger" : "alert-info");
}

async function request(fields) {
    if (fields && Date.now() - tokenTime > 600000) {
        if (!renewal) renewal = request().finally(() => { renewal = null; });
        await renewal;
    }
    const body = fields ? new URLSearchParams({...fields, token: csrf, SynoToken: syno}) : null;
    const response = await fetch("manager.cgi", {
        ...options, method: body ? "POST" : "GET", body,
        headers: {"X-Syno-Token": syno, "X-Valkey-View": "manager", "X-Valkey-Origin": location.origin}
    });
    if (!response.ok) throw Error("DSM 요청 실패 (HTTP " + response.status + ")");
    const reply = await response.json();
    if (!reply.ok) throw Error(reply.error);
    if (!fields) {
        csrf = reply.result.token;
        tokenTime = Number(csrf.split(".")[0]) * 1000;
    }
    return reply.result;
}

function button(text, handler, css = "btn-outline-secondary") {
    const node = element("button", text, "btn btn-sm " + css);
    node.type = "button";
    node.onclick = handler;
    return node;
}

function section(parent, title) {
    const node = element("details", undefined, "mt-3");
    node.append(element("summary", title));
    parent.append(node);
    return node;
}

function field(parent, key, title, initial, attributes = {}, choices = null) {
    const label = element("label", title, "form-label col-sm-6");
    const input = element(choices ? "select" : "input", undefined, choices ? "form-select" : "form-control");
    input.name = key;
    input.required = true;
    for (const [name, value] of Object.entries(attributes)) input.setAttribute(name, value);
    if (choices) {
        for (const [value, description] of Object.entries(choices)) input.add(new Option(description, value));
    }
    input.value = initial;
    label.append(input);
    parent.append(label);
    return input;
}

function settingsFields(row, item) {
    field(row, "maxmemory_mb", "메모리 상한 (MiB)", item.maxmemory_mb, {type: "number", min: 16, max: 65536});
    field(row, "policy", "메모리 부족 시 키 삭제 기준", item.policy, {}, policies);
    field(row, "persistence", "영속성", item.persistence, {}, persistence);
}

function accountFields(row, item) {
    field(row, "username", "앱 사용자", item.username, {pattern: "[a-z][a-z0-9_\\-]{0,31}", maxlength: 32});
    const password = {type: "password", minlength: 12, maxlength: 128, pattern: "[ -~]{12,128}", autocomplete: "new-password"};
    field(row, "password", "비밀번호 · 인쇄 가능한 ASCII 문자 12~128자", "", password);
    field(row, "password_confirm", "비밀번호 확인", "", password);
}

function form(parent, action, item, submitText) {
    const create = action === "create";
    const form = element("form", undefined, "mt-3");
    const row = element("div", undefined, "row g-2");
    if (create) {
        field(row, "instance", "인스턴스 이름", "", {pattern: "[a-z0-9]+(?:-[a-z0-9]+)*", maxlength: 40});
        field(row, "port", "로컬 포트", "", {type: "number", min: 1024, max: 65535});
    }
    if (create || action === "settings") settingsFields(row, item);
    if (create || action === "acl") accountFields(row, item);
    const submit = element("button", submitText, "btn btn-primary mt-2");
    submit.type = "submit";
    form.append(row, submit);
    parent.append(form);
    form.onsubmit = event => {
        event.preventDefault();
        const fields = Object.fromEntries(new FormData(form));
        if (fields.password !== fields.password_confirm) {
            message("두 비밀번호가 일치하지 않습니다.", true);
            return;
        }
        if (!create) {
            fields.instance = item.name;
            fields.expected = item.revision;
        }
        if (action === "settings") {
            const changed = ["maxmemory_mb", "policy", "persistence"].filter(key => String(item[key]) !== fields[key]);
            if (!changed.length) {
                message("변경된 설정이 없습니다.");
                return;
            }
            const labels = {maxmemory_mb: "메모리 상한 (MiB)", policy: "삭제 정책", persistence: "영속성"};
            const lines = changed.map(key => labels[key] + " · " + item[key] + " → " + fields[key]);
            if (!window.confirm(item.name + " 설정을 저장할까요?\n" + lines.join("\n"))) return;
        }
        if (action === "acl" && !window.confirm(item.name + "의 앱 계정을 변경할까요? 기존 연결 정보도 변경해야 합니다.")) return;
        for (const input of form.querySelectorAll("input[type=password]")) input.value = "";
        operate({...fields, action}, submitText, create ? () => {
            form.reset();
            document.querySelector("#create").open = false;
        } : null);
    };
    if (parent.tagName === "DETAILS") {
        parent.addEventListener("toggle", () => {
            if (!parent.open) for (const input of form.querySelectorAll("input[type=password]")) input.value = "";
        });
    }
}

function monitor(parent, item) {
    const panel = section(parent, "실시간 상태");
    const status = element("p", "상태 조회 중…", "mt-2");
    const data = element("dl", undefined, "row mb-0");
    const pause = button("일시 정지", () => {
        paused = !paused;
        pause.textContent = paused ? "자동 갱신 재개" : "일시 정지";
        if (!paused) poll();
    });
    const labels = {
        used_memory: "사용 메모리", used_memory_peak: "최대 사용 메모리",
        connected_clients: "연결 수", uptime_in_seconds: "가동 시간",
        keys: "키 수", evicted_keys: "삭제된 키 수",
        keyspace_hits: "키 조회 성공", keyspace_misses: "키 조회 실패", hit_rate: "키 적중률"
    };
    const fields = {};
    for (const [key, title] of Object.entries(labels)) {
        fields[key] = element("dd", "—", "col-6");
        data.append(element("dt", title, "col-6"), fields[key]);
    }
    panel.append(status, data, pause);
    let paused = false, pending = false, timer;
    async function poll() {
        clearTimeout(timer);
        if (!panel.open || !panel.isConnected || paused || pending) return;
        pending = true;
        try {
            const result = await request({action: "stats", instance: item.name});
            for (const [key, value] of Object.entries(fields)) {
                if (key === "hit_rate") {
                    value.textContent = result.hit_rate === null ? "조회 기록 없음" : result.hit_rate + "%";
                    continue;
                }
                const n = Number(result[key]);
                value.textContent = !Number.isFinite(n) ? "—" : key.startsWith("used_memory")
                    ? (n / 1048576).toFixed(1) + " MiB" : n.toLocaleString() + (key === "uptime_in_seconds" ? "초" : "");
            }
            status.textContent = "최근 조회 · " + new Date().toLocaleTimeString();
        } catch (error) {
            status.textContent = error.message;
        } finally {
            pending = false;
            if (panel.isConnected && panel.open && !paused) timer = setTimeout(poll, 5000);
        }
    }
    panel.ontoggle = poll;
}

function backups(parent, item) {
    const panel = section(parent, "백업 및 복원");
    panel.append(element("p", "RDB 스냅샷은 전용 공유 폴더에 보관됩니다. 복원하려면 인스턴스를 중지하세요.", "mt-2"),
        button("백업 생성", () => operate({action: "backup", instance: item.name}, "백업 생성")));
    if (item.backup_error) return;
    const list = element("ul", undefined, "list-unstyled mt-2");
    for (const backup of item.backups) {
        const row = element("li", undefined, "d-flex flex-wrap align-items-center gap-2 mb-2");
        row.append(element("span", backup.date + " · " + backup.id));
        row.append(element("code", "생성 시 SHA-256 · " + backup.sha256, "text-break"));
        if (!item.running) {
            row.append(button("복원", () => {
                if (!window.confirm(item.name + "을 " + backup.date + " 백업으로 복원할까요? 기존 데이터는 별도 보관됩니다.")) return;
                operate({action: "restore", instance: item.name, backup_id: backup.id, expected: item.revision}, "복원");
            }));
        }
        list.append(row);
    }
    if (!item.backups.length) list.append(element("li", "저장된 백업이 없습니다."));
    panel.append(list);
}

function card(item) {
    const node = document.querySelector("#instance-card-template").content.firstElementChild.cloneNode(true);
    const slot = key => node.querySelector('[data-slot="' + key + '"]');
    node.dataset.instance = item.name;
    slot("name").textContent = item.forgejo
        ? "Forgejo " + item.forgejo.channel.toUpperCase() + " · " + item.forgejo.instance
        : item.name;
    const status = slot("status");
    status.textContent = item.failed ? "기동 상태 확인 필요" : item.running ? "실행 중" : "중지됨";
    status.className = "badge " + (item.failed ? "bg-red-lt" : item.running ? "bg-green-lt" : "bg-secondary-lt");
    slot("meta").textContent = "127.0.0.1:" + item.port + " · " + item.username + " · " +
        item.maxmemory_mb + " MiB · " + persistence[item.persistence] + " · " + (item.enabled ? "자동 시작" : "수동 시작");
    if (item.backup_error) {
        slot("sections").append(element("p", "백업 목록 조회 실패 · 백업 폴더 권한과 backup.json을 확인한 뒤 새로고침하세요.", "alert alert-danger"));
    }
    if (item.status_unknown) {
        status.textContent = "상태 확인 불가";
        slot("sections").append(element("p",
            "프로세스와 관리 소켓 상태를 읽지 못했습니다. 패키지 로그와 접근 권한을 확인한 뒤 새로고침하세요. 상태 확인 전에는 이 인스턴스를 변경할 수 없습니다.",
            "alert alert-danger"));
        return node;
    }
    if (!item.forgejo || (item.enabled && !item.running)) {
        const label = item.running ? "중지" : "시작";
        slot("actions").append(button(label, () => {
            if (item.running && !window.confirm(item.name + "을 중지하면 앱 연결이 끊깁니다. 계속할까요?")) return;
            operate({action: item.running ? "stop" : "start", instance: item.name}, label);
        }, item.running ? "btn-outline-secondary" : "btn-primary"));
    }
    if (item.forgejo && (item.running || item.enabled)) {
        slot("actions").append(button("중지 및 자동 시작 해제", () => {
            if (!window.confirm("Forgejo 캐시와 세션 연결이 끊깁니다. 서버를 중지하고 자동 시작을 해제할까요? 데이터는 보관됩니다.")) return;
            operate({action: "stop", instance: item.name, expected: item.revision}, "중지 및 자동 시작 해제");
        }));
    }
    const sections = slot("sections");
    if (item.running) monitor(sections, item);
    if (item.forgejo) {
        const installation = item.forgejo.installation || "기존 설치";
        sections.append(element("p", "설치 ID " + installation + " · " + policies[item.policy], "mt-2"));
        if (!item.enabled) {
            sections.append(element("p", "미사용 후보 · Forgejo에서 자동 연결을 다시 선택하면 재활성화할 수 있습니다.", "mt-2"));
        }
        return node;
    }
    const settings = section(sections, "메모리 및 영속성");
    const account = section(sections, "앱 계정 및 비밀번호");
    if (item.running) {
        settings.append(element("p", "삭제 정책 · " + policies[item.policy] + " · 변경하려면 인스턴스를 중지하세요.", "mt-2"));
        account.append(element("p", "앱 사용자 · " + item.username + " · 계정을 변경하려면 인스턴스를 중지하세요.", "mt-2"));
    } else {
        form(settings, "settings", item, "설정 저장");
        form(account, "acl", item, "앱 계정 변경");
    }
    backups(sections, item);
    return node;
}

async function refresh() {
    const result = await request();
    const saved = ManagerCards.capture(container);
    container.replaceChildren(...result.instances.map(card));
    if (result.failures?.length) {
        container.prepend(element("p", "설정을 읽을 수 없는 인스턴스 · " + result.failures.join(", "), "alert alert-danger"));
    }
    ManagerCards.restore(container, saved);
    document.querySelector("#create").hidden = false;
}

async function operate(fields, label, complete) {
    if (busy) return;
    busy = true;
    const buttons = [...document.querySelectorAll("button")].filter(node => !node.disabled);
    for (const node of buttons) node.disabled = true;
    const name = fields?.instance || "인스턴스 목록";
    message(name + " · " + label + " 중…");
    try {
        if (fields) {
            await request(fields);
            if (complete) complete();
        }
        await refresh();
        message(name + " · " + label + " 완료");
    } catch (error) {
        message(error.message + " · 새로고침으로 현재 상태를 확인하세요.", true);
    } finally {
        for (const node of buttons) node.disabled = false;
        busy = false;
    }
}

(async () => {
    try {
        const response = await fetch("/webman/login.cgi", options);
        syno = (await response.json()).SynoToken;
        if (!syno) throw Error("DSM 관리자 계정으로 로그인하세요.");
        form(document.querySelector("#new"), "create", defaults, "중지 상태로 생성");
        document.querySelector("#refresh").onclick = () => operate(null, "조회");
        await operate(null, "조회");
    } catch (error) {
        message(error.message, true);
    }
})();
