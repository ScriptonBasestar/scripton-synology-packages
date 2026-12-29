"use strict";

const byId = id => document.getElementById(id);
const options = {
    credentials: "same-origin", mode: "same-origin", cache: "no-store", redirect: "error"
};
const states = {running: "실행 중", stopped: "중지", unknown: "조회 실패"};

function describe(endpoint, process) {
    const {label, port, path, expected, code} = endpoint;
    let status = "응답 검사 생략";
    if (process === "running") {
        if (code === null) status = "응답 확인 실패";
        else if (code !== expected) status = `HTTP ${code} · 예상 HTTP ${expected}`;
        else status = code === 401 ? "HTTP 401 · 인증 요구 확인" : `HTTP ${code} · 응답 확인`;
    }
    return `${label} · http://127.0.0.1:${port} · ${path} · ${status}`;
}

function diagnosis({process, error, endpoints}) {
    if (error === "storage") {
        return "데이터 위치를 확인하지 못했습니다. 원래 공유 폴더의 연결과 패키지 계정 권한을 확인하세요.";
    }
    if (error === "ports") {
        return "저장된 포트를 확인하지 못했습니다. 원본을 보존하고 RustFS의 ports 파일과 백업을 대조하세요.";
    }
    if (process === "unknown") {
        return "프로세스 상태를 확인하지 못했습니다. 패키지 센터의 작업이 끝난 뒤 다시 확인하세요.";
    }
    if (process === "stopped") {
        return "패키지 센터에서 시작 상태와 최근 오류를 확인하세요. 시작에 실패했다면 권한과 포트 충돌을 점검하세요.";
    }
    if (endpoints.some(endpoint => endpoint.code !== endpoint.expected)) {
        return "프로세스는 실행 중이지만 예상 응답을 받지 못했습니다. 기동이 끝난 뒤 다시 확인하고, 계속 실패하면 패키지 로그와 포트 충돌을 점검하세요.";
    }
    return "응답 검사가 완료됐습니다. 로그인과 실제 데이터 접근은 아래 절차로 확인하세요.";
}

function show(result) {
    byId("process").textContent = states[result.process];
    byId("storage").textContent = result.storage || "조회 실패";
    byId("checked").textContent = new Date(result.checked).toLocaleString("ko-KR");
    byId("diagnosis").textContent = diagnosis(result);
    const list = byId("endpoints");
    list.replaceChildren();
    for (const endpoint of result.endpoints) {
        const row = document.createElement("li");
        row.textContent = describe(endpoint, result.process);
        list.append(row);
    }
    if (!result.endpoints.length) list.textContent = "주소 확인 실패";
    byId("overview").hidden = false;
}

async function refresh() {
    const button = byId("refresh");
    const notice = byId("notice");
    button.disabled = true;
    byId("overview").hidden = true;
    notice.textContent = "DSM 관리자 권한과 서비스 상태를 확인하고 있습니다.";
    try {
        const login = await fetch("/webman/login.cgi", options);
        const {SynoToken} = await login.json();
        if (!login.ok || !SynoToken) throw Error();
        const response = await fetch("manager.cgi", {
            ...options, headers: {"X-Syno-Token": SynoToken, "X-Service-View": "manager"}
        });
        const reply = await response.json();
        if (!response.ok || !reply.ok) throw Error();
        show(reply.result);
        notice.textContent = "조회 전용 · 서비스 제어는 패키지 센터에서 진행하세요.";
    } catch {
        notice.textContent = "상태를 조회하지 못했습니다. DSM 관리자 계정으로 로그인한 뒤 다시 확인하세요.";
    } finally {
        button.disabled = false;
    }
}

byId("refresh").addEventListener("click", refresh);
refresh();
