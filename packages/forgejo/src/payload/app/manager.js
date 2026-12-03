"use strict";

const manager = document.getElementById("manager");
const notice = document.getElementById("notice");
const options = {referrerPolicy: "same-origin", credentials: "same-origin", mode: "same-origin", redirect: "error", cache: "no-store"};

async function requestManager(body) {
    // Resolve the token from the current DSM origin only. Never persist it or add it to a browser URL.
    const login = await fetch("/webman/login.cgi", options);
    if (!login.ok) throw new Error("DSM 로그인 정보를 확인할 수 없습니다.");
    const session = await login.json();
    if (typeof session.SynoToken !== "string" || !session.SynoToken) {
        throw new Error("DSM이 이 주소의 세션 토큰을 발급하지 않았습니다.");
    }
    const reply = await fetch("manager.cgi", {
        ...options,
        method: body ? "POST" : "GET",
        headers: {"X-Syno-Token": session.SynoToken, "X-Forgejo-View": "manager"},
        body
    });
    if (reply.headers.get("X-Forgejo-Manager") !== "1") {
        throw new Error("DSM이 HTTP " + reply.status + " 응답을 반환했습니다. 처리 여부를 확인하려면 다시 제출하기 전에 목록을 새로고침하세요.");
    }
    const page = new DOMParser().parseFromString(await reply.text(), "text/html");
    if (!reply.ok || reply.headers.get("X-Forgejo-Error")) {
        throw new Error(page.querySelector("p")?.textContent || "요청을 처리할 수 없습니다.");
    }
    notice.hidden = true;
    const style = page.querySelector("style");
    manager.replaceChildren(...page.body.childNodes);
    if (style) manager.prepend(style);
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
