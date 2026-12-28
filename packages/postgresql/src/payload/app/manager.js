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
    const label=el("label",labelText,"col-md-4 form-label");
    const input=el("select",undefined,"form-select");
    label.append(input);
    return {label,input};
}
function versionFields(f) {
    const major=selectField("PostgreSQL 메이저"), version=selectField("마이너 버전");
    const warning=el("p",undefined,"text-warning mb-1");
    const majors=[...new Set(runtimes.map(r=>String(r.major)))].sort((a,b)=>Number(a)-Number(b));
    const defaultMajor="@PG_NEW_MAJOR@";
    for (const m of majors) major.input.add(new Option(m === defaultMajor ? m + " (기본값)" : m,m));
    major.input.value=defaultMajor;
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
    const f = el("form", undefined, fields.length ? "row g-2 my-2" : "m-0");
    if (action === "create-instance") versionFields(f);
    for (const field of fields) {
        const label = el("label",labels[field],"col-md-4 form-label");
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
    const row = el("div",undefined,fields.length ? "col-12" : ""); row.append(button); f.append(row); parent.append(f);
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
const columns={name:"이름",owner:"소유 역할",bytes:"크기",allow_connections:"접속 허용",
    owned_databases:"소유 DB",applications:"접속 앱",application:"앱 이름",idle_candidate:"점검 후보",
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
        for (const key of keys) {
            const value=row[key];
            const cell=tr.insertCell();
            if (key==="idle_candidate") cell.textContent=value ? "현재 연결 없음" : "—";
            else if (key==="bytes" && value!==null) {
                cell.textContent=(value / 1048576).toLocaleString(undefined,{maximumFractionDigits:2}) + " MiB";
                cell.title=value.toLocaleString() + " 바이트";
            } else if (Array.isArray(value)) cell.textContent=value.join(", ") || "—";
            else if (typeof value==="boolean") cell.textContent=value ? "예" : "아니요";
            else cell.textContent=value || (value===0 ? "0" : "—");
        }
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
            result.append(el("p","DB와 역할의 연결 수는 현재 클라이언트 연결 기준이며 이 조회는 제외합니다. "
                + "점검 후보는 조회 시점에 연결이 없는 항목입니다. 예약 작업과 앱 설정을 함께 확인하세요. "
                + "앱 이름은 클라이언트가 제공하며 DB별 최대 20개를 표시합니다."));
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
// PostgreSQL Global Development Group versioning schedule. Do not infer dates for new majors.
function catalog(instances) {
    const dates={15:"2027-11-11",16:"2028-11-09",17:"2029-11-08",18:"2030-11-14",19:"2031-11-19"};
    const box=document.querySelector("#runtime-summary");
    const partial=instances.some(i=>i.unavailable || i.migration_active);
    const rows=runtimes.map(r=>{
        const date=dates[r.major], remaining=(Date.parse(date)-Date.now())/86400000;
        const users=instances.flatMap(i=>{
            const roles=[];
            if (i.runtime_version===r.version && i.running) roles.push("실행");
            if (i.runtime_selected===r.version) roles.push(i.runtime_track==="pin"?"고정":"선택");
            if (i.runtime_planned===r.version) roles.push("다음 시작");
            if (i.last_started===r.version && !i.running) roles.push("마지막 기동");
            return roles.length ? [i.name+" ("+roles.join(" · ")+")"] : [];
        });
        const state=remaining<=0?"지원 종료":remaining<=365?"1년 이내 종료":"지원 중";
        return {"버전":r.version,"배포 상태":r.latest?"동봉 최신":"이전 마이너",
            "사용 인스턴스":users.length ? users : partial?"일부 확인 불가":"현재 선택 없음",
            "지원 종료":date?date+" · "+state:"확인 필요"};
    });
    box.replaceChildren(el("p","현재 설치된 패키지 기준입니다. 사용 목록에 없는 버전도 보관 중인 원본이나 백업의 복원에 필요할 수 있습니다."),
        table(rows));
    const link=el("a","공식 버전별 지원 일정");
    link.href="https://www.postgresql.org/support/versioning/";
    link.target="_blank"; link.rel="noopener noreferrer"; box.append(link);
}
function humanSize(bytes) {
    return (bytes/1048576).toLocaleString(undefined,{maximumFractionDigits:1})+" MiB";
}
function preflightReport(result) {
    const area=el("div",undefined,"border rounded p-3 mt-2");
    area.append(el("h4",result.source_version+" → "+result.target_version+" · 사전 진단"));
    if (result.disk) {
        const disk=result.disk;
        area.append(el("p","원본 "+humanSize(disk.used)+" · 예상 필요 "+humanSize(disk.required)+
            " · 여유 "+humanSize(disk.free)+" · 부족 "+humanSize(disk.shortfall)));
    }
    const labels={ok:"확인",warn:"주의",block:"차단"};
    for (const c of result.checks) area.append(el("p",labels[c.level]+" · "+c.label+" — "+c.message,
        c.level==="block"?"text-danger":c.level==="warn"?"text-warning":"mb-1"));
    if (result.clients.length) area.append(el("h5","현재 연결"),table(result.clients));
    if (result.extensions.length) area.append(el("h5","확장 모듈"),table(result.extensions.map(e=>({
        "DB":e.database,"확장":e.name,"버전":e.version,"대상 확인":labels[e.level]}))));
    area.append(el("p","조회 시점의 결과입니다. 실제 이관 시 다시 검사하며 복사 방식의 최종 호환성 검사는 중지 후 실행합니다."));
    return area;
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
    const diagnose=el("button","중단 없이 사전 진단","btn btn-outline-primary");
    const report=el("div"); report.setAttribute("aria-live","polite");
    let blocked=false;
    const run=el("button","업데이트 준비 시작","btn btn-primary");
    const commit=el("button","검증한 대상으로 전환","btn btn-primary");
    const recover=el("button","전환 전 원본 복구","btn btn-outline-secondary");
    const controls=el("div",undefined,"d-flex gap-2 flex-wrap");
    for (const button of [diagnose,run,commit,recover]) {button.type="button"; controls.append(button);}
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
    function resetReport() {
        report.replaceChildren(); blocked=false; confirm.checked=false; buttons();
    }
    target.input.onchange=()=>{modes();resetReport();};
    method.input.onchange=resetReport; modes();
    function buttons() {
        diagnose.hidden=active || !target.input.value || method.input.value==="minor";
        diagnose.disabled=locked;
        target.input.disabled=method.input.disabled=locked || active;
        run.disabled=locked || active || !target.input.value || blocked;
        const exposed=job && ["target-starting","completed"].includes(job.phase);
        const actions=active && Array.isArray(job?.actions) ? job.actions : [];
        commit.textContent=exposed ? "대상 확인 및 전환 완료" : "검증한 대상으로 전환";
        commit.disabled=locked || !actions.includes("cutover");
        recover.disabled=locked || !actions.includes("recover");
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
    diagnose.onclick=async ()=>{
        if (locked || active) return;
        if (!password.value) {message("현재 postgres 비밀번호를 입력하세요.",true); return;}
        locked=true; buttons(); confirm.checked=false;
        report.textContent="서비스를 유지한 채 대상 환경을 확인합니다…";
        try {
            const result=await request({action:"migration-preflight",instance:item.name,version:target.input.value,
                method:method.input.value,admin_password:password.value,track:item.runtime_track==="pin"?"pin":"major"});
            blocked=result.checks.some(c=>c.level==="block");
            report.replaceChildren(preflightReport(result));
        } catch(err) {blocked=true; report.textContent=err.message;}
        finally {password.value=""; locked=false; buttons();}
    };
    run.onclick=()=>submit("start"); commit.onclick=()=>submit("cutover"); recover.onclick=()=>submit("recover");
    d.ontoggle=()=>d.open ? poll() : clearTimeout(timer);
    f.onsubmit=e=>e.preventDefault();
    f.append(target.label,method.label,passwordLabel,consent,controls);
    d.append(hint,status,f,report); buttons();
}
function backupPanel(article, item) {
    const panel=el("details",undefined,"mt-3");
    const status=el("p"); status.setAttribute("role","status");
    const completed=el("p");
    const button=el("button","백업하기","btn btn-outline-primary");
    const hint=el("p","중지된 인스턴스의 데이터와 설정을 전용 공유 폴더의 backups에 저장합니다.");
    panel.append(el("summary","인스턴스 백업"),hint,completed,button,status);
    article.append(panel);
    let timer, busy=false;
    async function update(start) {
        if (busy || !panel.isConnected) return;
        clearTimeout(timer);
        busy=true; button.disabled=true;
        try {
            const result=await request({action:start ? "backup-start" : "backup-status",instance:item.name});
            const running=result?.state==="running";
            const timestamp=result?.state==="complete" ? result.created : result?.last_completed;
            completed.textContent=timestamp ? "최근 완료 " + new Date(timestamp * 1000).toLocaleString() : "";
            status.textContent=running ? "백업 중입니다." : result?.path ? "백업 완료 · " + result.path + " · SHA256 " + result.sha256 :
                result?.message || (timestamp ? "최근 작업 기록이 없습니다." : "백업 기록이 없습니다.");
            if (running && panel.isConnected && panel.open) timer=setTimeout(()=>update(false),3000);
            button.disabled=running || item.running || item.unavailable;
        } catch(error) {
            completed.textContent="";
            status.textContent=error.message; button.disabled=item.running || item.unavailable;
        } finally {busy=false;}
    }
    button.disabled=true;
    button.onclick=()=>update(true);
    const history=backupHistory(panel,item);
    panel.ontoggle=()=>{if (panel.open) {update(false); history();} else clearTimeout(timer);};
}
function backupHistory(panel,item) {
    const drawer=el("details",undefined,"mt-3"), log=el("p"), list=el("div"), info=el("p");
    const refreshList=settingsButton("목록 갱신",reload);
    const result=el("p"); result.setAttribute("role","status");
    const form=el("form",undefined,"row g-2 align-items-end");
    const cycle=selectField("예약 주기");
    for (const [key,label] of [["off","사용 안 함"],["daily","매일"],["weekly","매주 월요일"],["monthly","매월 1일"]])
        cycle.input.add(new Option(label,key));
    const target=selectField("예약 대상");
    const hint=el("p",undefined,"col-12 mb-0 text-secondary");
    const inputs={frequency:cycle.input};
    form.append(target.label,cycle.label,hint);
    for (const [key,label,min,max] of [["hour","NAS 현지 시각 (0~23시)",0,23],["keep","최소 보존 개수",1,365],["days","최소 보존 일수",1,3650]]) {
        const l=el("label",label,"col-md-4 form-label"), input=el("input",undefined,"form-control");
        Object.assign(input,{type:"number",min,max,required:true}); l.append(input);form.append(l);inputs[key]=input;
    }
    const save=el("button","정책 저장","btn btn-primary"); save.disabled=true;
    const row=el("div",undefined,"col-12"); row.append(save); form.append(row);
    const summary=el("summary","예약 및 보존 정책");
    drawer.append(summary,el("p","전체 물리 백업과 자동 발급된 앱 DB별 논리 백업을 따로 예약합니다. 패키지가 실행 중일 때 같은 인스턴스의 백업을 한 번에 하나씩 실행합니다. 작업자를 일시적으로 생성할 수 없을 때만 예약 시간 안에 5분 간격으로 최대 3회 시도합니다. 저장 오류나 원인 미확인 실패는 즉시 중단합니다. 보존 개수와 기간을 모두 넘긴 예약 백업은 정리 후보로만 표시합니다."),form,info);
    panel.append(drawer,el("h4","백업 목록과 복원 검증","mt-3"),el("p","체크섬을 대조하고 물리 백업은 임시 복원, 논리 백업은 덤프 읽기 검사를 합니다. 실제 서버 기동 및 앱 접속 확인은 별도로 필요합니다."),refreshList,log,result,list);
    const call=(action,extra={})=>request({instance:item.name,action,...extra});
    let policy, timer, busy=false, dirty=false;
    const targetLabel=name=>name ? "논리 · "+name : "물리 · 전체";
    function selectPolicy() {
        const selected=policy.policies.find(entry=>entry.database===target.input.value);
        if (!selected) return;
        for (const [key,input] of Object.entries(inputs)) input.value=selected[key];
        const unavailable=selected.database && !policy.targets.includes(selected.database);
        hint.textContent=unavailable ? "발급 기록을 확인하세요. 현재는 예약 해제만 가능합니다." :
            selected.database ? "실행 중인 DB 하나를 백업합니다. 역할, 서버 설정과 앱 파일은 별도로 보관하세요." :
            "중지된 인스턴스만 백업합니다. 실행 중인 DB를 자동으로 중지하지 않습니다.";
        dirty=false;
    }
    target.input.onchange=selectPolicy;
    for (const input of Object.values(inputs)) input.oninput=()=>{dirty=true;};
    function showPolicies(current) {
        const previous=policy?.id===current.id ? target.input.value : current.database;
        const selected=current.policies.some(entry=>entry.database===previous) ? previous : current.database;
        const preserve=dirty && policy?.id===current.id && selected===previous;
        policy=current;
        target.input.replaceChildren();
        info.replaceChildren();
        const failures=policy.policies.filter(entry=>entry.state==="failed");
        summary.textContent="예약 및 보존 정책"+(failures.length?" · 실패 "+failures.length+"건":"");
        summary.classList.toggle("text-danger",failures.length>0);
        for (const entry of policy.policies) {
            const label=targetLabel(entry.database);
            target.input.add(new Option(label,entry.database));
            const note=entry.last ? entry.last+" · "+entry.note : "예약 실행 기록 없음";
            const cycleLabel=Array.from(cycle.input.options).find(option=>option.value===entry.frequency).text;
            const status=entry.frequency==="off" ? cycleLabel : cycleLabel+" "+entry.hour+"시";
            info.append(el("p",label+" · "+status+" · "+note,
                           entry.state==="failed"?"text-danger":""));
        }
        target.input.value=selected;
        if (!preserve) selectPolicy();
    }
    form.onsubmit=async event=>{
        event.preventDefault();
        if (!policy || busy || save.disabled) return;
        save.disabled=true;
        try {
            const fields=Object.fromEntries(Object.entries(inputs).map(([k,v])=>[k,v.value]));
            fields.database=target.input.value;
            fields.mode=fields.database?"online":"offline";
            const current=await call("schedule-set",{id:policy.id,...fields});
            dirty=false;
            showPolicies(current);
            message("백업 정책을 저장했습니다.");
            await reload();
        } catch(err) {message(err.message,true);}
        finally {save.disabled=false;}
    };
    function render(items,checking) {
        list.replaceChildren();
        const counts=new Map();
        for (const a of items.slice().sort((a,b)=>(b.created||0)-(a.created||0))) {
            const entry=el("details",undefined,"border rounded p-2 my-2");
            list.append(entry);
            if(a.state!=="complete") {
                entry.append(el("summary",a.archive+" · 확인 필요","text-danger"),el("p",a.message)); continue;
            }
            const scheduled=a.kind==="scheduled";
            const logical=a.format==="logical";
            const database=logical?a.database:"";
            const key=targetLabel(database);
            const retention=policy.policies.find(entry=>entry.database===database);
            if (scheduled) counts.set(key,(counts.get(key)||0)+1);
            const old=scheduled && retention && counts.get(key)>retention.keep &&
                Date.now()/1000-a.created>retention.days*86400;
            entry.append(el("summary",new Date(a.created*1000).toLocaleString()+" · PostgreSQL "+a.version+
                " · "+key+" · "+humanSize(a.size)+(scheduled?" · 예약":" · 수동")+(old?" · 정리 후보":"")),
                el("p",a.archive),el("code","SHA-256 "+a.sha256,"text-break"));
            const v=a.verification;
            entry.append(el("p",v ? (v.state==="complete"?"오프라인 검증 완료":"검증 미완료")+" · "+v.message : "복원 미검증"));
            const verify=settingsButton(logical?"덤프 읽기 검증":"임시 복원 검증",async ()=>{
                if (busy || checking) return;
                verify.disabled=true;
                try {
                    busy=true;
                    await call("backup-verify",{archive:a.archive});
                    busy=false; await reload();
                } catch(err) {result.textContent=err.message;}
                finally {busy=false; verify.disabled=false;}
            });
            verify.disabled=checking; entry.append(verify);
        }
    }
    async function reload() {
        if (busy || !panel.isConnected || !panel.open) return;
        busy=true; clearTimeout(timer); refreshList.disabled=true;
        try {
            const current=await call("schedule-get");
            showPolicies(current);
            const check=await call("backup-verification"), running=check.state==="running";
            result.textContent=check.state==="none"?"":[check.archive,check.message || check.stage || "검증 중"].filter(Boolean).join(" · ");
            const data=await call("backup-list");
            log.textContent="총 "+data.archives.length+"개";
            render(data.archives,running);
            if (running || current.policies.some(entry=>entry.state==="running" || entry.retry_at))
                timer=setTimeout(reload,running?4000:15000);
        } catch(err) {result.textContent=err.message; list.replaceChildren();}
        finally {busy=false; refreshList.disabled=false; save.disabled=!policy;}
    }
    return reload;
}
function settingsButton(title, handler, css="btn btn-sm btn-outline-secondary") {
    const button=el("button",title,css);
    button.type="button";
    button.onclick=handler;
    return button;
}

function settingsInput(label, value, choices) {
    const wrapper=el("label",label,"form-label");
    const input=el(choices ? "select" : "input",undefined,choices ? "form-select" : "form-control");
    if (choices) {
        for (const choice of choices) input.add(new Option(choice.label,choice.value));
    }
    input.value=value ?? "";
    wrapper.append(input);
    return {wrapper,input};
}

function settingsTable(headers, rows) {
    const wrap=el("div",undefined,"table-responsive");
    const grid=el("table",undefined,"table table-vcenter table-hover");
    const header=grid.createTHead().insertRow();
    for (const label of headers) {
        const cell=el("th",label);
        cell.scope="col";
        header.append(cell);
    }
    const body=grid.createTBody();
    for (const row of rows) {
        const line=body.insertRow();
        for (const value of row) {
            const cell=line.insertCell();
            if (value instanceof Node) cell.append(value);
            else cell.textContent=value ?? "—";
        }
    }
    wrap.append(grid);
    return wrap;
}

const settingFiles={config:"90-manager.conf",hba:"접속 규칙",ident:"사용자 매핑"};
const settingContexts={postmaster:"재시작 필요",sighup:"다시 읽기",backend:"새 연결",
    "superuser-backend":"새 연결",user:"세션 설정",superuser:"관리자 설정",internal:"내부 설정"};

function settingInfo(info) {
    const details=[info.description, info.type, info.unit,
        info.min != null && info.max != null ? info.min + " ~ " + info.max : "",
        info.enum?.join(" / "), settingContexts[info.context] || info.context,
        info.pending ? "재시작 대기" : ""];
    return details.filter(Boolean).join(" · ");
}

function configLines(text, settings) {
    const values=new Map();
    const lines=text.split("\n");
    for (const [index,line] of lines.entries()) {
        if (!line.trim() || line.trimStart().startsWith("#")) continue;
        const match=/^\s*([a-z_][a-z0-9_]*)\s*=\s*(?:'([^'\\]*)'|([^#'\\]+?))\s*(?:#.*)?$/i.exec(line);
        const name=match?.[1].toLowerCase();
        if (!match || !settings[name]?.editable || values.has(name)) {
            throw Error((index + 1) + "행의 설정 이름, 값 또는 중복 항목을 확인하세요.");
        }
        values.set(name,{index,value:match[2] ?? match[3].trim()});
    }
    return {lines,values};
}

function settingValue(name, info, value) {
    let choices;
    if (info.type==="bool" || info.type==="enum") {
        const options=info.type==="bool" ? ["on","off"] : info.enum;
        choices=[{label:"관리 설정 해제",value:""},...options.map(v=>({label:v,value:v}))];
    }
    const field=settingsInput(name,value,choices);
    if (!choices) {
        field.input.placeholder="미지정 · 기존 설정 사용";
        field.input.spellcheck=false;
        if (info.type==="integer" || info.type==="real") {
            const units=info.unit?.endsWith("B") ? ["kB","MB","GB"] :
                ["ms","s","min","h","d"].includes(info.unit) ? ["ms","s","min","h","d"] : [];
            const match=/^([+-]?\d+(?:\.\d+)?)\s*([A-Za-z]+)$/.exec(value || "");
            if (units.length) {
                const group=el("div",undefined,"input-group");
                const unit=el("select",undefined,"form-select");
                unit.setAttribute("aria-label",name+" 단위");
                unit.add(new Option(info.unit+" (기본 단위)",""));
                for (const suffix of units) unit.add(new Option(suffix,suffix));
                if (match && units.includes(match[2])) {
                    field.input.value=match[1];
                    unit.value=match[2];
                }
                unit.onchange=()=>field.input.dispatchEvent(new Event("input"));
                field.wrapper.append(group);
                group.append(field.input,unit);
                field.unit=unit;
            }
            field.input.inputMode="decimal";
        }
    }
    field.wrapper.append(el("small",settingInfo(info),"d-block text-secondary mt-1"));
    return field;
}

function settingsForm(data, draft, update) {
    const panel=el("div");
    const filter=settingsInput("설정 검색","");
    filter.input.type="search";
    const categories=[...new Set(Object.values(data.settings).filter(s=>s.editable).map(s=>s.category))];
    const category=settingsInput("분류","",[{label:"전체",value:""},
        ...categories.map(c=>({label:c,value:c}))]);
    const filters=el("div",undefined,"row g-2 mb-2");
    for (const field of [filter,category]) {
        field.wrapper.classList.add("col-md-6");
        filters.append(field.wrapper);
    }
    const cards=el("div",undefined,"row g-3");
    panel.append(filters,cards);
    let parsed;
    try {parsed=configLines(draft.config,data.settings);}
    catch (err) {
        return el("p",err.message + " 고급 편집에서 수정하세요.","alert alert-warning");
    }
    const controls=[];
    for (const [name,info] of Object.entries(data.settings)) {
        if (!info.editable) continue;
        const field=settingValue(name,info,parsed.values.get(name)?.value);
        const card=el("div",undefined,"col-lg-6");
        const current=el("div",undefined,"small mb-2 text-secondary");
        current.textContent="현재 " + (info.value ?? "미확인") + " · 기본값 " +
            (info.default ?? "미확인") + " · " + (info.file || info.source || "출처 미확인");
        if (info.file && info.file!=="conf.d/90-manager.conf" && parsed.values.has(name)) {
            current.append(el("div","관리 설정과 다른 출처가 적용되어 있습니다.","text-warning"));
        }
        const reset=settingsButton("관리 설정 해제",()=>{
            field.input.value="";
            if (field.unit) field.unit.value="";
            field.input.dispatchEvent(new Event("input"));
        });
        field.input.oninput=()=>{
            const {lines,values}=parsed;
            const entry=values.get(name);
            const raw=field.input.value.trim();
            const value=raw ? raw + (field.unit?.value || "") : "";
            const replacement=value ? name + " = '" + value + "'" : "";
            if (entry) lines[entry.index]=replacement;
            else if (value) {
                values.set(name,{index:lines.length,value});
                lines.push(replacement);
            }
            update("config",lines.join("\n"));
        };
        card.append(field.wrapper,current,reset);
        cards.append(card);
        controls.push({card,info});
    }
    filter.input.oninput=category.input.onchange=()=>{
        const query=filter.input.value.toLowerCase();
        for (const {card,info} of controls) {
            card.hidden=Boolean(category.input.value && category.input.value!==info.category) ||
                !card.textContent.toLowerCase().includes(query);
        }
    };
    return panel;
}

function settingProperties(data) {
    const panel=el("div");
    const search=settingsInput("속성 이름 또는 설명 검색","");
    search.input.type="search";
    const table=el("div");
    function render() {
        const query=search.input.value.toLowerCase();
        const rows=Object.entries(data.settings).filter(([name,info])=>
            [name,info.category,info.description].join(" ").toLowerCase().includes(query)
        ).map(([name,info])=>{
            const title=el("div");
            title.append(el("code",name),el("div",settingInfo(info),"small text-secondary"));
            return [title,info.value,info.default,info.file || info.source,
                info.editable ? "편집 가능" : "읽기 전용"];
        });
        table.replaceChildren(settingsTable(["속성","현재","기본값","출처","권한"],rows));
    }
    search.input.oninput=render;
    panel.append(search.wrapper,table);
    render();
    return panel;
}

function settingsText(data, draft, update) {
    const panel=el("div",undefined,"row g-3");
    const left=el("div",undefined,"col-lg-8");
    const editor=el("textarea",undefined,"form-control font-monospace");
    editor.rows=16;
    editor.spellcheck=false;
    editor.setAttribute("aria-label","90-manager.conf 편집");
    editor.value=draft.config;
    const help=el("p",undefined,"text-secondary mt-2");
    const error=el("p",undefined,"text-danger");
    error.setAttribute("role","status");
    const sidebar=el("div",undefined,"col-lg-4");
    const search=settingsInput("속성 검색","");
    search.input.type="search";
    const props=el("div",undefined,"list-group");
    function show() {
        const line=editor.value.slice(0,editor.selectionStart).split("\n").length-1;
        const name=editor.value.split("\n")[line].split("=")[0].trim().toLowerCase();
        help.textContent=data.settings[name] ? name + " · " + settingInfo(data.settings[name]) : "";
        try {configLines(editor.value,data.settings); error.textContent="";}
        catch (err) {error.textContent=err.message;}
    }
    editor.oninput=()=>{update("config",editor.value); show();};
    editor.onselect=editor.onkeyup=editor.onclick=show;
    const entries=Object.entries(data.settings).sort((a,b)=>Number(b[1].editable)-Number(a[1].editable));
    const next=settingsButton("속성 더 보기",()=>{limit+=12; list();});
    let limit=12;
    function list() {
        const query=search.input.value.toLowerCase();
        props.replaceChildren();
        let matches=0;
        for (const [name,info] of entries) {
            if (![name,info.category,info.description].join(" ").toLowerCase().includes(query)) continue;
            if (++matches>limit) continue;
            const button=settingsButton(name,()=>{
                const lines=editor.value.split("\n");
                let index=lines.findIndex(line=>line.split("=")[0].trim().toLowerCase()===name);
                if (index<0) {
                    const existing=info.value ?? info.default ?? "";
                    const prefix=editor.value && !editor.value.endsWith("\n") ? "\n" : "";
                    editor.value+=prefix+name+" = '"+existing+"'\n";
                    index=editor.value.split("\n").length-2;
                    update("config",editor.value);
                }
                const line=editor.value.split("\n")[index];
                const offset=editor.value.split("\n").slice(0,index).reduce((sum,s)=>sum+s.length+1,0);
                const start=line.indexOf("=")+1;
                editor.focus();
                editor.setSelectionRange(offset+start,offset+line.length);
                show();
            },"list-group-item list-group-item-action text-start text-break");
            button.disabled=!info.editable;
            button.title=settingInfo(info);
            button.append(el("small",info.editable ? info.category : "읽기 전용","d-block text-secondary"));
            props.append(button);
        }
        next.hidden=matches<=limit;
        if (!matches) props.append(el("p","일치하는 속성이 없습니다.","text-secondary"));
    }
    search.input.oninput=()=>{limit=12; list();};
    list();
    left.append(el("h4","90-manager.conf"),editor,help,error);
    sidebar.append(search.wrapper,props,next);
    panel.append(left,sidebar);
    show();
    return panel;
}

function settingsRules(data, draft, kind, update) {
    const hba=kind==="hba";
    const panel=el("div");
    const existing=hba ? data.existing_hba : data.existing_ident;
    const title=hba ? "접속 규칙" : "사용자 매핑";
    const fields=hba ? ["유형","DB","역할","IP / CIDR","인증","매핑"] :
        ["매핑 이름","인증서 사용자","DB 역할"];
    const source=el("textarea",undefined,"form-control font-monospace");
    source.rows=5;
    source.spellcheck=false;
    source.value=draft[kind];
    source.setAttribute("aria-label",title+" 고급 편집");
    const raw=el("details",undefined,"mt-2");
    raw.append(el("summary",title+" 고급 편집"),source);
    const table=el("div");
    const current=el("details",undefined,"mb-3");
    current.append(el("summary","기존 "+title+" · 읽기 전용"),
        el("pre",existing.join("\n") || "등록된 항목이 없습니다.","mt-2"));
    panel.append(current);
    if (hba) panel.append(el("p","규칙은 위에서 아래로 검사합니다. host는 TLS 없이도 접속을 허용합니다. " +
        "인증서 규칙에는 hostssl과 사용자 매핑이 필요합니다.","text-secondary"));
    else panel.append(el("p","인증서로 확인한 이름을 데이터베이스 역할에 연결합니다. " +
        "접속 규칙에서 같은 매핑과 역할을 지정하세요.","text-secondary"));
    const warning=el("p",undefined,"text-danger");
    const controls=el("div",undefined,"d-flex flex-wrap gap-2");
    const available=name=>!/^(pg_|scripton_|postgres$|template[01]$|all$)/.test(name);
    const roles=data.roles.filter(available);
    const databases=data.databases.filter(available);
    const add=settingsButton(hba ? "규칙 추가" : "매핑 추가",()=>{
        const initial=hba ? ["hostssl","","","","scram-sha-256",""] : ["","",""];
        rows.push({index:lines.length,values:initial});
        lines.push("");
        render();
        write();
    });
    const removeAll=settingsButton("관리 항목 모두 제거",()=>{
        source.value="";
        update(kind,"");
        parse();
    });
    controls.append(add,removeAll);
    panel.append(table,warning,controls,raw);
    let rows,lines;
    function write() {
        for (const {index,values} of rows) {
            const parts=values.slice(0,hba ? 5 : 3);
            if (hba && values[4]==="cert") parts.push("map="+values[5]);
            lines[index]=parts.join(" ");
        }
        source.value=lines.join("\n");
        update(kind,source.value);
    }
    function parse() {
        rows=[];
        lines=source.value.split("\n");
        warning.textContent="";
        for (const [index,line] of lines.entries()) {
            if (!line.trim() || line.trimStart().startsWith("#")) continue;
            const values=line.split("#")[0].trim().split(/\s+/);
            const valid=hba ? (values.length===5 && values[4]==="scram-sha-256") ||
                (values.length===6 && values[4]==="cert" && values[5].startsWith("map=")) :
                values.length===3;
            if (!valid) {
                warning.textContent=(index+1)+"행의 형식을 고급 편집에서 확인하세요.";
                table.replaceChildren();
                add.disabled=true;
                raw.open=true;
                return;
            }
            if (hba) values[5]=values[5]?.slice(4) || "";
            rows.push({index,values});
        }
        add.disabled=!data.running;
        render();
    }
    function render() {
        const grid=rows.map((row,index)=>{
            const {values}=row;
            const choices=hba ? [["hostssl","host"],databases,roles,null,
                ["scram-sha-256","cert"],null] : [null,null,roles];
            const inputs=fields.map((label,i)=>{
                const options=choices[i] && [...new Set([values[i],...choices[i]])]
                    .map(value=>({label:value || "선택",value}));
                const field=settingsInput("",values[i],options);
                field.input.setAttribute("aria-label",label+" "+(index+1));
                field.input.disabled=!data.running || (hba && i===5 && values[4]!=="cert");
                field.input.oninput=()=>{
                    values[i]=field.input.value.trim();
                    if (hba && i===4) {
                        if (values[4]==="cert") values[0]="hostssl";
                        render();
                    }
                    write();
                };
                return field.input;
            });
            const actions=el("div",undefined,"btn-group");
            if (hba) {
                for (const [step,label] of [[-1,"위로"],[1,"아래로"]]) {
                    const move=settingsButton(label,()=>{
                        const other=rows[index+step];
                        [row.values,other.values]=[other.values,row.values];
                        write();
                        render();
                    });
                    move.disabled=!data.running || !rows[index+step];
                    actions.append(move);
                }
            }
            const remove=settingsButton("삭제",()=>{
                lines[row.index]="";
                rows.splice(index,1);
                write();
                render();
            });
            remove.disabled=!data.running;
            actions.append(remove);
            return [index+1,...inputs,actions];
        });
        table.replaceChildren(settingsTable(["순서",...fields,"동작"],grid));
    }
    source.readOnly=!data.running;
    source.oninput=()=>{update(kind,source.value); parse();};
    parse();
    return panel;
}

function settingsFiles(data) {
    const panel=el("div");
    if (!data.running) {
        panel.append(el("p","중지 상태에서는 서버의 적용 결과를 확인할 수 없습니다.","text-secondary"),
            settingsTable(["확인된 설정 파일","관리 방식"],data.files.map(row=>[row.file,
                ({"conf.d/90-manager.conf":"관리 설정","pg_hba.conf":"접속 규칙",
                    "pg_ident.conf":"사용자 매핑"})[row.file] || "읽기 전용"])));
        return panel;
    }
    const rows=data.files.map(row=>[row.file,row.line,row.name,
        row.error ? "오류" : (row.applied ? "적용 대상" : "다른 설정이 우선")]);
    panel.append(settingsTable(["파일","행","속성","상태"],rows));
    return panel;
}

function settingsCompare(before, after) {
    const panel=el("div");
    for (const [key,title] of Object.entries(settingFiles)) {
        if (before[key]===after[key]) continue;
        const row=el("div",undefined,"row g-2");
        for (const [text,label] of [[before[key],"현재"],[after[key],"변경 후"]]) {
            const cell=el("div",undefined,"col-md-6");
            cell.append(el("strong",label),el("pre",text || "비어 있음","mt-1"));
            row.append(cell);
        }
        panel.append(el("h4",title,"mt-2"),row);
    }
    if (!panel.children.length) panel.append(el("p","현재 설정과 같습니다."));
    return panel;
}

function settingsHistory(data, preview) {
    const panel=el("div");
    if (!data.history.length) panel.append(el("p","저장된 복원 지점이 없습니다."));
    for (const record of data.history) {
        const item=el("details",undefined,"mb-2");
        item.append(el("summary",record.date+" · "+record.user),
            settingsCompare(data,record),
            settingsButton("복원 내용 확인",()=>preview(record.id)));
        panel.append(item);
    }
    if (data.events?.length) {
        panel.append(el("h4","작업 기록","mt-3"),
            settingsTable(["일시","관리자","결과"],data.events.map(e=>[e.date,e.user,e.status])));
    }
    return panel;
}

function settingsPanel(parent,item) {
    const panel=document.querySelector("#settings-template").content.firstElementChild.cloneNode(true);
    const find=key=>panel.querySelector("[data-"+key+"]");
    const auth=find("auth"), password=auth.querySelector("input");
    const editor=find("editor"), content=find("content"), status=find("status");
    const review=find("review"), tabs=panel.querySelector("nav"), read=find("refresh");
    let data, draft, busy=false, selected="basic";
    parent.append(panel);
    auth.hidden=!item.running && !item.unavailable;
    if (item.unavailable) {
        auth.firstChild.textContent="서버 상태 미확인 · 실행 중이면 postgres 비밀번호를 입력하세요.";
    }
    read.textContent="설정 읽기";
    function report(text,failed=false) {
        status.textContent=text;
        status.className=failed ? "text-danger" : "text-secondary";
    }
    function changes() {
        return Object.keys(settingFiles).filter(key=>draft[key]!==data[key]);
    }
    function update(key,value) {
        draft[key]=value;
        review.hidden=true;
        review.replaceChildren();
        const changed=changes();
        find("changes").textContent=changed.length ?
            changed.map(key=>settingFiles[key]).join(" · ")+" 변경됨" : "변경 없음";
        find("preview").disabled=!changed.length;
    }
    async function send(action,fields,onSuccess) {
        if (busy) return;
        if (!auth.hidden && !password.value && (data ? data.running : !item.unavailable)) {
            report("이 인스턴스의 postgres 비밀번호를 입력하세요.",true);
            password.focus();
            return;
        }
        const admin_password=auth.hidden ? "" : password.value;
        password.value="";
        busy=editor.disabled=read.disabled=password.disabled=true;
        report(item.name+" · "+({read:"설정 조회 중",preview:"변경 검사 중",apply:"설정 적용 중"})[action]);
        try {
            const result=await request({action:"settings-"+action,instance:item.name,
                admin_password,...fields});
            if (panel.isConnected) onSuccess(result);
        } catch (err) {
            if (action==="apply") {
                review.replaceChildren();
                review.hidden=true;
                report(err.message+" · 설정을 다시 읽어 적용 상태를 확인하세요.",true);
            } else report(err.message,true);
        } finally {
            busy=editor.disabled=read.disabled=password.disabled=false;
        }
    }
    function preview(restore_id) {
        const fields=restore_id ? {restore_id} : draft;
        review.hidden=true;
        review.replaceChildren();
        send("preview",{digest:data.digest,...fields},proposed=>{
            review.replaceChildren(el("h3","변경 내용 확인"),settingsCompare(data,proposed));
            for (const warning of proposed.warnings) review.append(el("p",warning,"alert alert-warning"));
            const actions=el("div",undefined,"d-flex gap-2 flex-wrap");
            const payload={digest:proposed.digest,config:proposed.config,
                hba:proposed.hba,ident:proposed.ident};
            const modes=data.running ? (proposed.restart ? ["restart"] : ["reload","restart"]) : ["save"];
            const titles={save:"저장",reload:"저장 및 다시 읽기",restart:"저장 및 재시작"};
            const needsRestart=proposed.restart ? "재시작이 필요한 변경입니다." : "설정 다시 읽기로 반영할 수 있습니다.";
            review.append(el("p",data.running ? needsRestart : "중지 상태로 저장하고 다음 시작 때 적용합니다."));
            for (const mode of modes) {
                const button=settingsButton(titles[mode],()=>{
                    if (mode==="restart" && !window.confirm(item.name+
                        " 인스턴스를 재시작하면 기존 연결이 끊깁니다. 계속할까요?")) return;
                    send("apply",{...payload,mode},result=>{
                        load(result);
                        message(item.name+" · "+(result.message || "설정을 적용했습니다."));
                    });
                },"btn btn-primary");
                actions.append(button);
            }
            actions.append(settingsButton("검토 닫기",()=>{review.hidden=true;}));
            review.append(actions);
            review.hidden=false;
            report("변경 내용을 확인하세요.");
            review.scrollIntoView({block:"nearest"});
        });
    }
    const views={
        basic:["기본 설정",()=>settingsForm(data,draft,update)],
        properties:["전체 속성",()=>settingProperties(data)],
        advanced:["고급 편집",()=>settingsText(data,draft,update)],
        files:["설정 파일",()=>settingsFiles(data)],
        hba:["접속 규칙",()=>settingsRules(data,draft,"hba",update)],
        ident:["사용자 매핑",()=>settingsRules(data,draft,"ident",update)],
        history:["변경 이력",()=>settingsHistory(data,preview)]
    };
    function show(key) {
        selected=key;
        for (const button of tabs.children) {
            const active=button.dataset.view===key;
            button.classList.toggle("active",active);
            button.setAttribute("aria-pressed",String(active));
        }
        content.replaceChildren(views[key][1]());
    }
    for (const [key,[label]] of Object.entries(views)) {
        const button=settingsButton(label,()=>show(key),"nav-link");
        button.dataset.view=key;
        tabs.append(button);
    }
    function reset() {
        draft={config:data.config,hba:data.hba,ident:data.ident};
        update("config",draft.config);
        show(selected);
    }
    function load(result) {
        data=result;
        auth.hidden=!data.running;
        editor.hidden=false;
        read.textContent="설정 다시 읽기";
        report(result.message || (data.errors ? "설정 파일의 오류를 확인하세요." :
            data.running ? "실행 중인 서버의 설정을 읽었습니다." : "중지 상태 · 파일 설정 및 복원 지점을 조회했습니다."),
            data.errors);
        reset();
    }
    read.onclick=()=>{
        if (draft && changes().length && !window.confirm("작성 중인 변경을 버리고 다시 읽을까요?")) return;
        send("read",{},load);
    };
    find("preview").onclick=()=>preview();
    find("reset").onclick=reset;
    panel.ontoggle=()=>{
        if (!panel.open) password.value="";
        else if (!data && auth.hidden) read.click();
    };
}

async function refresh() {
    const savedSections=ManagerCards.capture(document);
    const data=await request(); csrf=data.token; runtimes=data.runtimes;
    catalog(data.instances);
    const container=document.querySelector("#instances"); container.replaceChildren();
    for (const item of data.instances) {
        const template=document.querySelector("#instance-card-template");
        const c=template.content.firstElementChild.cloneNode(true);
        const slot=name=>c.querySelector('[data-slot="' + name + '"]');
        const name=slot("name"), status=slot("status"), meta=slot("meta");
        const actions=slot("actions"), sections=slot("sections");
        c.dataset.instance=item.name;
        name.textContent=item.name;
        container.append(c);
        if (item.unavailable) {
            status.textContent="상태 확인 불가";
            status.className="badge bg-secondary-lt";
            meta.textContent="진행 중인 작업 또는 패키지 로그를 확인하세요.";
            const retry=el("button","다시 조회","btn btn-outline-secondary btn-sm");
            retry.onclick=()=>refresh().catch(err=>message(err.message,true));
            actions.append(retry);
            settingsPanel(sections,item);
            backupPanel(sections,item);
            continue;
        }
        if (item.migration_active) {
            status.textContent="버전 변경 중";
            status.className="badge bg-yellow-lt";
            migrationPanel(sections,item); continue;
        }
        status.textContent=item.running ? "실행 중" : item.enabled ? "시작 필요" : "중지됨";
        status.className=item.running ? "badge bg-green-lt" : item.enabled ? "badge bg-yellow-lt" : "badge bg-secondary-lt";
        meta.textContent=(item.running ? "실행 중 PostgreSQL " : "선택 PostgreSQL ") + item.runtime_version + " · " +
            (item.runtime_track === "pin" ? "마이너 고정" : item.runtime_major + ".x 최신 추적") +
            " · 127.0.0.1:" + item.port;
        const endpoint="127.0.0.1:" + item.port;
        const copy=el("button","연결 주소 복사","btn btn-outline-secondary btn-sm");
        copy.onclick=async () => {
            try {await navigator.clipboard.writeText(endpoint); message("복사했습니다. " + endpoint);}
            catch {message("연결 주소를 선택해 복사하세요. " + endpoint);}
        };
        form(actions,"start","시작",[],item.name).disabled=item.running;
        form(actions,"stop","중지",[],item.name).disabled=!item.running;
        actions.append(copy);
        settingsPanel(sections,item);
        backupPanel(sections,item);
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
        if (!item.running) {
            if (item.enabled) meta.append(" · 자동 시작 대상입니다. 패키지 로그와 포트를 확인하세요.");
            meta.append(" · 마지막 기동 " + (item.last_started || "기록 없음"));
        }
        if (item.runtime_planned && (!item.running || item.runtime_planned!==item.runtime_version)) {
            meta.append(" · 다음 시작 예정 " + item.runtime_planned);
        }
        migrationPanel(sections,item);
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
        monitor(sections,item.name);
        const d=el("details",undefined,"mt-3"); sections.append(d); d.append(el("summary","계정 및 데이터베이스 관리"));
        form(d,"enable-monitor","모니터링 계정 설정",["admin_password"],item.name);
        form(d,"create","앱 로그인과 소유 DB 생성",["role","database","password","admin_password"],item.name);
        form(d,"create-role","로그인 역할 생성",["role","password","admin_password"],item.name);
        form(d,"create-database","기존 역할에 DB 생성",["database","owner","admin_password"],item.name);
        d.append(el("p","비밀번호를 바꾸면 기존 연결은 유지되지만 새 연결에는 새 비밀번호가 필요합니다. "
            + "해당 역할을 사용하는 앱과 예약 작업의 접속 정보를 함께 갱신하세요."));
        form(d,"reset-password","로그인 비밀번호 변경",["role","password","admin_password"],item.name);
        form(d,"change-admin-password","postgres 비밀번호 변경",["admin_password","password"],item.name);
        form(d,"disable-login","로그인 비활성화",["role","admin_password"],item.name);
    }
    ManagerCards.restore(document, savedSections);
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
