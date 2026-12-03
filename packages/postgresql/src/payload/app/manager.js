"use strict";
const notice = document.querySelector("#notice");
const options = {credentials:"same-origin", mode:"same-origin", cache:"no-store", redirect:"error"};
let csrf, syno, tokenTime = 0, renewal, runtimes = [];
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
function selectField(labelText) {
    const label=el("label",labelText,"col-md-4");
    const input=el("select",undefined,"form-select");
    label.append(input);
    return {label,input};
}
function versionFields(f) {
    const major=selectField("PostgreSQL 메이저"), version=selectField("마이너 버전");
    const warning=el("p",undefined,"text-warning mb-1");
    const majors=[...new Set(runtimes.map(r=>String(r.major)))].sort((a,b)=>Number(a)-Number(b));
    for (const m of majors) major.input.add(new Option(m === "18" ? "18 (기본값)" : m,m));
    major.input.value="18";
    version.input.name="version_choice"; version.input.required=true;
    function updateVersions() {
        version.input.replaceChildren();
        for (const r of runtimes.filter(r=>String(r.major)===major.input.value)) {
            if (r.latest) version.input.add(new Option("최신 마이너 추적 · " + r.version,"major:" + r.version),0);
            version.input.add(new Option(r.version + " 고정","pin:" + r.version));
        }
        version.input.selectedIndex=0;
        updateWarning();
    }
    function updateWarning() {
        warning.textContent=version.input.value.startsWith("pin:")
            ? "고정하면 이후 보안 및 데이터 손상 수정이 자동으로 적용되지 않습니다." : "";
    }
    major.input.onchange=updateVersions; version.input.onchange=updateWarning;
    updateVersions();
    f.append(major.label,version.label,warning);
}
function form(parent, action, title, fields, name) {
    const f = el("form", undefined, "row g-2 my-2");
    if (action === "create-instance") versionFields(f);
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
            if (fields.version_choice) {
                [fields.track,fields.version]=fields.version_choice.split(":");
                delete fields.version_choice;
            }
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
function migrationPanel(card, item) {
    const d=el("details",undefined,"mt-3");
    d.id="migration-"+item.name;
    d.append(el("summary","버전 업데이트 및 메이저 이관")); card.append(d);
    const status=el("p",undefined,"my-2");
    const f=el("form",undefined,"row g-2 align-items-end");
    const target=selectField("대상 버전"), method=selectField("적용 방식");
    const password=el("input",undefined,"form-control");
    password.type="password"; password.autocomplete="current-password";
    const passwordLabel=el("label","이 인스턴스의 postgres 비밀번호","col-md-4");
    passwordLabel.append(password);
    const confirm=el("input"); confirm.type="checkbox";
    const consent=el("label", " 앱의 쓰기를 중지하고 서비스 중단을 확인했습니다.","col-12");
    consent.prepend(confirm);
    const hint=el("p","작업 백업과 이전 데이터는 인스턴스 폴더의 manager/migration 아래에 보관됩니다.");
    const run=el("button","업데이트 준비 시작","btn btn-primary");
    const commit=el("button","검증한 대상으로 전환","btn btn-primary");
    const recover=el("button","전환 전 원본 복구","btn btn-outline-secondary");
    const controls=el("div",undefined,"d-flex gap-2 flex-wrap");
    for (const button of [run,commit,recover]) {button.type="button"; controls.append(button);}
    let job=null, timer, locked=false, active=Boolean(item.migration_active);
    const installed=item.runtime_version || "";
    for (const r of runtimes) {
        const [major, minor]=r.version.split(".").map(Number);
        const [current, patch]=installed.split(".").map(Number);
        if (item.runtime_track!=="pin" && !r.latest) continue;
        if (major>current || (major===current && minor>patch)) {
            const policy=item.runtime_track==="pin" ? "고정" : "최신 추적";
            target.input.add(new Option(r.version + " · " + policy,r.version));
        }
    }
    function modes() {
        method.input.replaceChildren();
        if (target.input.value.split(".")[0]===installed.split(".")[0]) {
            method.input.add(new Option("마이너 업데이트","minor"));
        } else {
            method.input.add(new Option("논리 백업 및 복원","logical"));
            method.input.add(new Option("pg_upgrade 호환성 검사 및 복사","copy"));
        }
    }
    target.input.onchange=modes; modes();
    function buttons() {
        run.disabled=locked || active || !target.input.value;
        const exposed=job && ["target-starting","completed"].includes(job.phase);
        const available=active && job && !["running","cutover-running","recover-running"].includes(job.state);
        commit.textContent=exposed ? "대상 확인 및 전환 완료" : "검증한 대상으로 전환";
        commit.disabled=locked || !available || (job.state!=="ready" && !exposed);
        recover.disabled=locked || !available || exposed;
    }
    function paint(data) {
        active=data.active;
        job=data.job || null;
        if (job && job.worker_alive===false && job.state==="running") job.state="interrupted";
        const states={"cutover-running":"전환 중","recover-running":"원본 복구 중",ready:"전환 대기 · 원본과 대상이 중지됨",running:"처리 중",completed:"전환 완료",
            recovered:"원본 복구 완료",failed:"작업 실패",interrupted:"작업 중단"};

        status.textContent=job ? [job.source_version,job.target_version].filter(Boolean).join(" → ")
            + " · " + [states[job.state] || job.state,job.phase,job.message].filter(Boolean).join(" · ") : "이관 작업 기록 없음";
        buttons();
    }
    async function poll() {
        clearTimeout(timer);
        if (!d.open || !d.isConnected) return;
        try {
            const wasActive=active;
            paint(await request({action:"migration-status",instance:item.name}));
            if (wasActive && !active) {
                message(job?.message || "버전 변경 작업이 끝났습니다.");
                await refresh(); return;
            }
        }
        catch(err) {status.textContent=err.message;}
        if (d.open && d.isConnected) timer=setTimeout(poll,5000);
    }
    async function submit(action) {
        if (locked) return;
        const minor=action==="start" && method.input.value==="minor";
        if (!confirm.checked || (!minor && action!=="recover" && !password.value)) {message("서비스 중단 확인과 현재 postgres 비밀번호가 필요합니다.",true);return;}
        locked=true; buttons();
        try {
            await request({action:minor ? "apply-minor" : "migration-"+action,instance:item.name,version:target.input.value,
                method:method.input.value,admin_password:password.value,ack:"yes",job_id:job?.id || "",
                track:item.runtime_track==="pin" ? "pin" : "major"});
            password.value=""; confirm.checked=false;
            if (minor) {await refresh();message("마이너 버전을 적용했습니다.");return;}
            message("요청을 접수했습니다. 이관 작업 상태에서 진행 결과를 확인하세요.");
            await refresh();
            const opened=document.getElementById("migration-"+item.name);
            if (opened) opened.open=true;
        } catch(err) {message(err.message,true);}
        finally {locked=false;buttons();}
    }
    run.onclick=()=>submit("start"); commit.onclick=()=>submit("cutover"); recover.onclick=()=>submit("recover");
    d.ontoggle=()=>d.open ? poll() : clearTimeout(timer);
    f.onsubmit=e=>e.preventDefault();
    f.append(target.label,method.label,passwordLabel,consent,controls);
    d.append(hint,status,f); buttons();
}
function backupPanel(article, item) {
    const panel=el("details",undefined,"mt-3");
    const status=el("p"); status.setAttribute("role","status");
    const button=el("button","백업하기","btn btn-outline-primary");
    const hint=el("p","중지된 인스턴스의 데이터와 설정을 전용 공유 폴더의 instance-backups에 저장합니다.");
    panel.append(el("summary","인스턴스 백업"),hint,button,status);
    article.append(panel);
    let timer, busy=false;
    async function update(start) {
        if (busy || !panel.isConnected) return;
        clearTimeout(timer);
        busy=true; button.disabled=true;
        try {
            const result=await request({action:start ? "backup-start" : "backup-status",instance:item.name});
            const running=result?.state==="running";
            status.textContent=running ? "백업 중입니다." : result?.path ? "백업 완료 · " + result.path :
                result?.message || "백업 기록이 없습니다.";
            if (running && panel.isConnected && panel.open) timer=setTimeout(()=>update(false),3000);
            button.disabled=running || item.running || item.unavailable;
        } catch(error) {
            status.textContent=error.message; button.disabled=item.running || item.unavailable;
        } finally {busy=false;}
    }
    button.disabled=true;
    button.onclick=()=>update(true);
    panel.ontoggle=()=>panel.open ? update(false) : clearTimeout(timer);
}
function instanceDetails(article) {
    return Array.from(article.querySelectorAll(":scope > details"));
}
function saveExpandedSections() {
    const saved = new Map();
    for (const article of document.querySelectorAll("#instances article[data-instance]")) {
        const sections = new Map();
        for (const detail of instanceDetails(article)) {
            const summary = detail.querySelector(":scope > summary");
            if (summary) sections.set(summary.textContent, detail.open);
        }
        saved.set(article.dataset.instance, sections);
    }
    return saved;
}
function restoreExpandedSections(saved) {
    for (const article of document.querySelectorAll("#instances article[data-instance]")) {
        const sections = saved.get(article.dataset.instance);
        if (!sections) continue;
        for (const detail of instanceDetails(article)) {
            const summary = detail.querySelector(":scope > summary");
            if (summary && sections.has(summary.textContent)) detail.open = sections.get(summary.textContent);
        }
    }
}
document.addEventListener("click", event => {
    const button = event.target.closest("[data-expand-all], [data-expand-instance]");
    if (!button) return;
    const article = button.closest("article[data-instance]");
    const details = article ? instanceDetails(article) :
        Array.from(document.querySelectorAll("#instances article[data-instance] > details"));
    const value = article ? button.dataset.expandInstance : button.dataset.expandAll;
    for (const detail of details) detail.open = value === "open";
});
async function refresh() {
    const savedSections=saveExpandedSections();
    const data=await request(); csrf=data.token; runtimes=data.runtimes;
    const container=document.querySelector("#instances"); container.replaceChildren();
    for (const item of data.instances) {
        const c=el("article",undefined,"card card-body mb-3"); container.append(c);
        c.dataset.instance=item.name;
        const sectionControls=el("div",undefined,"d-flex gap-2 mb-2");
        for (const [value,title] of [["open","이 인스턴스 펼치기"],["close","이 인스턴스 접기"]]) {
            const button=el("button",title,"btn btn-outline-secondary btn-sm");
            button.type="button"; button.dataset.expandInstance=value; sectionControls.append(button);
        }
        c.append(sectionControls);
        if (item.unavailable) {
            c.append(el("h2",item.name),el("p","상태를 읽을 수 없습니다. 진행 중인 작업 또는 패키지 로그를 확인하세요."));
            const retry=el("button","다시 조회","btn btn-outline-secondary");
            retry.onclick=()=>refresh().catch(err=>message(err.message,true));
            c.append(retry); backupPanel(c,item); continue;
        }
        if (item.migration_active) {
            c.append(el("h2",item.name),el("p","버전 변경 작업 중"));
            migrationPanel(c,item); continue;
        }
        c.append(el("h2",item.name),el("p","PostgreSQL " + item.runtime_version + " · " +
            (item.runtime_track === "pin" ? "마이너 고정" : item.runtime_major + ".x 최신 추적")),el("p",(item.running ? "실행 중" : "중지됨") + " · 127.0.0.1:" + item.port));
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
        backupPanel(c,item);
        if (item.name !== "primary") {
            const remove=el("button","인스턴스 제거","btn btn-outline-danger btn-sm");
            remove.disabled=item.running;
            remove.onclick=async () => {
                const name=window.prompt("인스턴스를 목록에서 제거합니다. 데이터는 보관됩니다. 확인하려면 인스턴스 이름을 입력하세요.\n\n" + item.name);
                if (name === null) return;
                if (name !== item.name) {message("인스턴스 이름이 일치하지 않습니다.",true); return;}
                remove.disabled=true;
                message("인스턴스를 제거하고 데이터를 보관하는 중입니다.");
                try {
                    const result=await request({action:"retire-instance",instance:item.name,ack:name});
                    await refresh();
                    message("인스턴스를 제거했습니다. 보관 경로 " + result.retained_path);
                } catch (err) {message(err.message,true); remove.disabled=false;}
            };
            actions.append(remove);
        }
        if (item.runtime_planned && item.runtime_planned!==item.runtime_version) {
            c.append(el("p","다음 시작 예정 버전 " + item.runtime_planned));
        }
        migrationPanel(c,item);
        const policy=el("button",item.runtime_track==="pin" ? "최신 마이너 추적으로 변경" : "현재 마이너에 고정",
                        "btn btn-outline-secondary");
        policy.onclick=async () => {
            const track=item.runtime_track==="pin" ? "major" : "pin";
            if (track==="pin" && !window.confirm("현재 버전에 고정하면 이후 보안 수정이 자동 적용되지 않습니다. 고정할까요?")) return;
            policy.disabled=true;
            try {await request({action:"set-policy",instance:item.name,track}); await refresh();message("업데이트 정책을 저장했습니다.");}
            catch(err) {message(err.message,true);policy.disabled=false;}
        };
        actions.append(policy);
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
    restoreExpandedSections(savedSections);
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
