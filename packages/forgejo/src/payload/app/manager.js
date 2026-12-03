"use strict";

const manager = document.getElementById("manager");
const notice = document.getElementById("notice");
const options = {referrerPolicy: "same-origin", credentials: "same-origin", mode: "same-origin", redirect: "error", cache: "no-store"};

let sessionToken;

async function dsmSessionToken() {
    if (sessionToken) return sessionToken;
    // Resolve the token from the current DSM origin only. Never persist it or add it to a browser URL.
    const login = await fetch("/webman/login.cgi", options);
    if (!login.ok) throw new Error("DSM 로그인 정보를 확인할 수 없습니다.");
    const session = await login.json();
    if (typeof session.SynoToken !== "string" || !session.SynoToken) {
        throw new Error("DSM이 이 주소의 세션 토큰을 발급하지 않았습니다.");
    }
    sessionToken = session.SynoToken;
    return sessionToken;
}

async function fetchManager(body) {
    const token = await dsmSessionToken();
    if (body) body.set("SynoToken", token);
    const reply = await fetch("manager.cgi", {
        ...options,
        method: body ? "POST" : "GET",
        headers: {"X-Syno-Token": token, "X-Forgejo-View": "manager",
                  "X-Forgejo-Origin": window.location.origin},
        body
    });
    if (reply.headers.get("X-Forgejo-Manager") !== "1") {
        throw new Error("DSM이 HTTP " + reply.status + " 응답을 반환했습니다. 처리 여부를 확인하려면 다시 제출하기 전에 목록을 새로고침하세요.");
    }
    if (reply.headers.get("X-Forgejo-Write-Check") === "ok") return null;
    const page = new DOMParser().parseFromString(await reply.text(), "text/html");
    if (!reply.ok || reply.headers.get("X-Forgejo-Error")) {
        throw new Error(page.querySelector("p")?.textContent || "요청을 처리할 수 없습니다.");
    }
    return page;
}

async function requestManager(body) {
    if (body) {
        const check = new URLSearchParams({action: "check-write", token: body.get("token")});
        try {
            const result = await fetchManager(check);
            if (result !== null) throw new Error("서버와 관리 화면의 버전이 일치하지 않습니다.");
        } catch (error) {
            throw new Error("변경 요청을 보내기 전 인증 확인에 실패했습니다. " + error.message);
        }
    }
    const page = await fetchManager(body);
    notice.hidden = true;
    manager.replaceChildren(...page.body.childNodes);
}

function report(error) {
    if (!manager.querySelector("form")) manager.textContent = "";
    notice.hidden = false;
    notice.textContent = error.message || "DSM 관리자 요청을 완료하지 못했습니다.";
    notice.scrollIntoView({block: "nearest"});
}

let submitting = false;
manager.addEventListener("submit", async event => {
    event.preventDefault();
    if (submitting) return;
    const data = new URLSearchParams(new FormData(event.target));
    const button = event.submitter;
    if (button && button.name) data.append(button.name, button.value);
    submitting = true;
    try {
        await requestManager(data);
    } catch (error) {
        report(error);
    } finally {
        submitting = false;
    }
});

requestManager().catch(report);
