"use strict";
const notice = document.querySelector("#notice");
const options = {credentials:"same-origin", mode:"same-origin", cache:"no-store", redirect:"error"};
let csrf, syno, tokenTime = 0, renewal;
function el(tag, text, css) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (css) node.className = css;
    return node;
}
function message(text, failed=false) {
    notice.textContent = text;
    notice.className = "alert " + (failed ? "alert-danger" : "alert-info");
}
async function request(fields) {
    if (fields && Date.now() - tokenTime > 600000) {
        if (!renewal) renewal = request().finally(() => { renewal = null; });
        await renewal;
    }
    const body = fields ? new URLSearchParams({...fields, token:csrf, SynoToken:syno}) : null;
    const res = await fetch("manager.cgi", {...options, method:body ? "POST" : "GET", body,
        headers:{"X-Syno-Token":syno, "X-PostgreSQL-View":"manager", "X-PostgreSQL-Origin":location.origin}});
    if (!res.ok) throw Error("DSM 요청 실패 (HTTP " + res.status + ")");
    const reply = await res.json();
    if (!reply.ok) throw Error(reply.error);
    if (!fields) {
        csrf = reply.result.token;
        tokenTime = Number(csrf.split(".")[0]) * 1000;
    }
    return reply.result;
}
const labels = {admin_password:"이 인스턴스의 postgres 비밀번호",password:"새 로그인 비밀번호",
    role:"PostgreSQL 로그인 역할", owner:"기존 소유자 역할", database:"데이터베이스 이름",instance:"인스턴스 이름",port:"루프백 TCP 포트"};
function form(parent, action, title, fields, name) {
    const f = el("form", undefined, "row g-2 my-2");
    for (const field of fields) {
        const label = el("label",labels[field],"col-md-4");
        const input = el("input",undefined,"form-control");
        input.name = field;
        input.type = field.includes("password") ? "password" : field === "port" ? "number" : "text";
        input.required = true;
        if (field === "port") {input.min = "1024"; input.max = "65535";}
        if (field === "instance") {
            input.pattern = "[a-z0-9]+(-[a-z0-9]+)*";
            input.maxLength = 40;
            input.title = "소문자, 숫자, 단어 사이의 하이픈을 사용하세요. primary는 기본 인스턴스입니다.";
        }
        if (field === "password" || (action === "create-instance" && field === "admin_password")) {
            input.minLength = 12;
            input.placeholder = "12자 이상";
        }
        input.autocomplete = field.includes("password") ? "new-password" : "off";
        label.append(input); f.append(label);
    }
    const button = el("button",title,"btn btn-primary");
    const row = el("div",undefined,"col-12"); row.append(button); f.append(row); parent.append(f);
    f.onsubmit = async e => {
        e.preventDefault(); if (button.disabled) return;
        button.disabled = true; message(title + " 처리 중…");
        try {
            const fields = Object.fromEntries(new FormData(f));
            await request({...fields, action, instance:name || fields.instance});
            f.reset();
            await refresh();
            message(action === "create-instance" ? "인스턴스를 추가했습니다. 시작 버튼을 누르면 접속할 수 있습니다." : title + " 완료");
        } catch (err) {message(err.message,true);}
        finally {button.disabled = false;}
    };
    return button;
}
const columns={name:"이름",owner:"소유자",bytes:"크기 (바이트)",allow_connections:"접속 허용",
    connections:"연결 수",can_login:"로그인 허용",superuser:"슈퍼유저",member_of:"소속 역할",
    pid:"PID",database:"DB",username:"사용자",state:"상태",wait_event_type:"대기 유형",
    wait_event:"대기 이벤트",backend_type:"프로세스 유형",started_at:"연결 시각"};
function table(rows) {
    if (!rows.length) return el("p","항목 없음");
    const wrap=el("div",undefined,"table-responsive");
    const t=el("table",undefined,"table table-striped"); wrap.append(t);
    const keys=Object.keys(rows[0]);
    const head=t.createTHead().insertRow();
    for (const key of keys) head.append(el("th",columns[key] || key));
    const body=t.createTBody();
    for (const row of rows) {
        const tr=body.insertRow();
        for (const key of keys) tr.insertCell().textContent = row[key] ?? "—";
    }
    return wrap;
}
function monitor(parent,name) {
    const details=el("details",undefined,"mt-3");
    details.append(el("summary","실시간 상태 · DB · 역할 · 연결"));
    const pause=el("input"); pause.type="checkbox";
    const label=el("label"," 자동 갱신 일시 정지 "); label.prepend(pause);
    const manual=el("button","지금 갱신","btn btn-sm btn-outline-secondary ms-2");
    const status=el("p"), result=el("div"); details.append(label,manual,status,result); parent.append(details);
    let timer, busy=false;
    async function poll() {
        clearTimeout(timer);
        if (busy || !details.open || !details.isConnected) return;
        busy=true;
        try {
            const data=await request({action:"inventory",instance:name});
            result.replaceChildren(el("p","서버 프로세스 " + data.session_count + "개 · 최근 200개까지 표시"));
            for (const [key,title] of [["databases","데이터베이스"],["roles","역할"],["sessions","연결"]]) {
                result.append(el("h3",title),table(data[key]));
            }
            status.textContent="마지막 갱신 " + new Date().toLocaleTimeString();
        } catch(err) {status.textContent="갱신 실패 · 이전 결과가 남아 있습니다. " + err.message;}
        finally {
            busy=false;
            if (details.isConnected && details.open && !pause.checked) timer=setTimeout(poll,5000);
        }
    }
    details.ontoggle=()=>details.open ? poll() : clearTimeout(timer);
    pause.onchange=()=>pause.checked ? clearTimeout(timer) : poll();
    manual.onclick=poll;
}
async function refresh() {
    const data=await request(); csrf=data.token;
    const container=document.querySelector("#instances"); container.replaceChildren();
    for (const item of data.instances) {
        const c=el("article",undefined,"card card-body mb-3"); container.append(c);
        c.append(el("h2",item.name),el("p",(item.running ? "실행 중" : "중지됨") + " · 127.0.0.1:" + item.port));
        const endpoint="127.0.0.1:" + item.port;
        const copy=el("button","연결 주소 복사","btn btn-outline-secondary btn-sm");
        copy.onclick=async () => {
            try {await navigator.clipboard.writeText(endpoint); message("복사했습니다. " + endpoint);}
            catch {message("연결 주소를 선택해 복사하세요. " + endpoint);}
        };
        const actions=el("div",undefined,"d-flex gap-3"); c.append(actions);
        form(actions,"start","시작",[],item.name).disabled=item.running;
        form(actions,"stop","중지",[],item.name).disabled=!item.running;
        actions.append(copy);
        if (!item.running) continue;
        monitor(c,item.name);
        const d=el("details",undefined,"mt-3"); c.append(d); d.append(el("summary","계정 및 데이터베이스 관리"));
        form(d,"enable-monitor","모니터링 계정 설정",["admin_password"],item.name);
        form(d,"create","앱 로그인과 소유 DB 생성",["role","database","password","admin_password"],item.name);
        form(d,"create-role","로그인 역할 생성",["role","password","admin_password"],item.name);
        form(d,"create-database","기존 역할에 DB 생성",["database","owner","admin_password"],item.name);
        form(d,"reset-password","로그인 비밀번호 변경",["role","password","admin_password"],item.name);
        form(d,"change-admin-password","postgres 비밀번호 변경",["admin_password","password"],item.name);
        form(d,"disable-login","로그인 비활성화",["role","admin_password"],item.name);
    }
}
(async () => {
    try {
        const res=await fetch("/webman/login.cgi",options);
        syno=(await res.json()).SynoToken;
        if (!syno) throw Error("DSM 관리자 계정으로 로그인하세요.");
        await refresh();
        form(document.querySelector("#new"),"create-instance","중지 상태로 생성",["instance","port","admin_password"]);
        message("인스턴스를 선택하세요.");
    } catch(err) {message(err.message,true);}
})();
