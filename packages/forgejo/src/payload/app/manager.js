"use strict";

const manager = document.getElementById("manager");
const notice = document.getElementById("notice");
const lifecycleToast = document.getElementById("lifecycle-toast");
const lifecycleMessage = document.getElementById("lifecycle-message");
document.getElementById("lifecycle-dismiss").addEventListener("click", () => {
    lifecycleToast.hidden = true;
});

function showLifecycle(message, state) {
    lifecycleMessage.textContent = message;
    lifecycleToast.dataset.state = state;
    lifecycleToast.hidden = false;
}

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

async function fetchManager(body, creationStatus=false) {
    const token = await dsmSessionToken();
    if (body) body.set("SynoToken", token);
    const reply = await fetch("manager.cgi", {
        ...options,
        method: body ? "POST" : "GET",
        headers: {"X-Syno-Token": token, "X-Forgejo-View": "manager",
                  "X-Forgejo-Create-Status": creationStatus ? "1" : "0",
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

async function pollBackup(detail) {
    if (!detail.isConnected) return;
    const form = detail.querySelector("form");
    const status = detail.querySelector(".backup-status");
    const button = form.querySelector("button");
    try {
        const data = new URLSearchParams({action: "backup-status", token: form.elements.token.value,
                                          instance: form.elements.instance.value});
        const page = await fetchManager(data);
        if (!detail.isConnected) return;
        const result = page.querySelector("[data-backup-state]");
        if (!result) throw new Error("백업 상태 응답을 확인할 수 없습니다.");
        status.textContent = result.textContent;
        const running = result.dataset.backupState === "running";
        const starting = detail.dataset.backupStarting === "true";
        button.disabled = running || starting || button.dataset.instanceStopped !== "true";
        if (running || starting) setTimeout(() => pollBackup(detail), 5000);
    } catch (error) {
        if (detail.isConnected) {
            button.disabled = true;
            status.textContent = "백업 상태 확인 실패. 다시 확인합니다. " + error.message;
            setTimeout(() => pollBackup(detail), 10000);
        }
    }
}

async function watchCreation(status) {
    if (!status.isConnected) return;
    const fields = manager.querySelector(".create-instance fieldset");
    fields.disabled = true;
    try {
        const page = await fetchManager(null, true);
        if (!status.isConnected) return;
        const current = page.querySelector("[data-create-state]");
        if (!current) throw new Error("생성 상태가 없습니다.");
        if (current.dataset.createState === "running") {
            status.textContent = current.textContent;
        } else if (!submitting) {
            await requestManager(null, ManagerCards.capture(manager));
            return;
        }
    } catch (error) {
        status.textContent = "생성 결과 미확인. 세션과 목록을 확인하세요. " + error.message;
    }
    if (status.isConnected) setTimeout(() => watchCreation(status), 5000);
}

async function requestManager(body, savedDetails) {
    if (body) {
        const check = new URLSearchParams({action: "check-write", token: body.get("token")});
        try {
            const result = await fetchManager(check);
            if (result !== null) throw new Error("서버와 관리 화면의 버전이 일치하지 않습니다.");
        } catch (error) {
            throw new Error("변경 요청을 보내기 전 인증 확인에 실패했습니다. " + error.message);
        }
    }
    let page = await fetchManager(body);
    if (body?.get("action") === "create") {
        // The worker owns creation. Reload the authenticated view, never resend the POST.
        page = await fetchManager();
    }
    const result = page.querySelector("[data-lifecycle-result]");
    const lifecycle = result ? {message: result.textContent, state: result.dataset.lifecycleResult} : null;
    if (result) result.remove();
    notice.hidden = true;
    manager.replaceChildren(...page.body.childNodes);
    for (const field of manager.querySelectorAll("input:not([type=hidden]), select, textarea")) {
        if (field.matches('input[type=checkbox], input[type=radio]')) {
            field.classList.add("form-check-input");
        } else {
            field.classList.add(field.tagName === "SELECT" ? "form-select" : "form-control");
        }
    }
    for (const button of manager.querySelectorAll("button:not(.btn)")) {
        button.classList.add("btn", "btn-primary");
    }
    for (const panel of manager.querySelectorAll(".fg-settings")) initializeSettings(panel);
    for (const form of manager.querySelectorAll(".valkey-form")) initializeValkey(form);
    if (savedDetails) ManagerCards.restore(manager, savedDetails);
    const creating = manager.querySelector('[data-create-state="running"]');
    if (creating) watchCreation(creating);
    for (const detail of manager.querySelectorAll(".instance-backup")) {
        const button = detail.querySelector("button");
        button.dataset.instanceStopped = String(!button.disabled);
        pollBackup(detail);
    }
    if (lifecycle) showLifecycle(lifecycle.message, lifecycle.state);
}

function report(error) {
    if (!manager.querySelector("form")) manager.textContent = "";
    notice.hidden = false;
    notice.textContent = error.message || "DSM 관리자 요청을 완료하지 못했습니다.";
    notice.scrollIntoView({block: "nearest"});
}

function initializeValkey(form) {
    const mode = form.elements.mode;
    const scope = form.querySelector("[data-valkey-scope]");
    const manual = form.querySelector("[data-valkey-manual]");
    function sync() {
        scope.hidden = mode.value === "builtin";
        manual.hidden = mode.value !== "manual";
        scope.querySelector("[data-valkey-auto]").hidden = mode.value !== "auto";
        for (const group of [scope, manual]) {
            for (const input of group.querySelectorAll("input")) input.disabled = group.hidden;
        }
        if (manual.hidden) form.elements.password.value = "";
    }
    mode.addEventListener("change", sync);
    sync();
}

function initializeSettings(panel) {
  const editor = panel.querySelector("textarea");
  const help = panel.querySelector(".fg-help");
  const error = panel.querySelector(".fg-error");
  const buttons = Array.from(panel.querySelectorAll("[data-key]"));
  const byKey = new Map(buttons.map(button => [button.dataset.key, button]));
  const domain = panel.querySelector("input[readonly]");
  const url = panel.querySelector("input[name=root_url]");
  url.addEventListener("input", () => {
    try { domain.value = new URL(url.value).hostname; }
    catch { domain.value = ""; }
  });
  panel.querySelector(".fg-search").addEventListener("input", event => {
    const query = event.target.value.trim().toLowerCase();
    buttons.forEach(button => {
      button.hidden = !(button.textContent + button.dataset.help).toLowerCase().includes(query);
    });
  });
  function validate() {
    let section = "";
    const seen = new Set();
    let message = "";
    for (const line of editor.value.split("\n")) {
      const text = line.split(/[;#]/, 1)[0].trim();
      if (!text) continue;
      const heading = /^\[\s*(server|service)\s*\]$/i.exec(text);
      if (heading) {
        section = heading[1].toLowerCase();
        if (seen.has(section)) {
          message = "섹션이 중복되었습니다.";
          break;
        }
        seen.add(section);
        continue;
      }
      const match = /^([A-Z_]+)\s*=\s*(.*)$/i.exec(text);
      const key = match && match[1].toUpperCase();
      const button = byKey.get(key);
      if (!button || button.hasAttribute("data-readonly") || button.dataset.section !== section) {
        message = "편집 가능한 속성과 섹션 이름을 확인하세요.";
        break;
      }
      if (seen.has(key)) {
        message = key + " 항목이 중복되었습니다.";
        break;
      }
      seen.add(key);
      const value = match[2];
      if (section === "service" && !["true", "false"].includes(value)) {
        message = key + " 값은 true 또는 false여야 합니다.";
      } else if (key === "ROOT_URL" &&
                 !/^https?:\/\/[a-zA-Z0-9.-]+(:[0-9]{1,5})?(\/[A-Za-z0-9:/._~-]*)?$/.test(value)) {
        message = "외부 URL 형식을 확인하세요.";
      } else if (key === "HTTP_ADDR" &&
                 ![button.dataset.value, "127.0.0.1", "0.0.0.0"].includes(value)) {
        message = "HTTP 수신 주소를 확인하세요.";
      } else if (key === "SSH_DOMAIN" && value && !/^[a-zA-Z0-9.-]+$/.test(value)) {
        message = "SSH 도메인에는 호스트 이름만 입력하세요.";
      }
      if (message) break;
    }
    if (!message && !["ROOT_URL", "SSH_DOMAIN", "HTTP_ADDR"].every(key => seen.has(key))) {
      message = "[server]의 ROOT_URL, SSH_DOMAIN, HTTP_ADDR 항목을 모두 입력하세요.";
    }
    error.textContent = message;
    editor.setCustomValidity(message);
  }
  editor.addEventListener("input", validate);
  buttons.forEach(button => button.addEventListener("click", () => {
    const {key, section, value} = button.dataset;
    help.textContent = key + " · " + button.dataset.help;
    if (button.hasAttribute("data-readonly")) {
      help.textContent += " 현재 값 " + value;
      return;
    }
    const lines = editor.value.split("\n");
    let line = lines.find(item => item.split("=")[0].trim().toUpperCase() === key);
    if (!line && section === "service") {
      const sectionIndex = lines.findIndex(item => /^\s*\[\s*service\s*\]/i.test(item));
      line = key + " = " + value;
      if (sectionIndex < 0) lines.push("[service]", line);
      else lines.splice(sectionIndex + 1, 0, line);
      editor.value = lines.join("\n");
      validate();
    }
    editor.focus();
    if (line) {
      const start = editor.value.indexOf(line);
      const end = line.split(/[;#]/, 1)[0].trimEnd().length;
      editor.setSelectionRange(start + line.indexOf("=") + 1, start + end);
    }
  }));
}

let submitting = false;
manager.addEventListener("input", event => {
    const input = event.target;
    if (!input.matches('.create-instance input[name="http_port"], .create-instance input[name="ssh_port"]')) return;
    const form = input.form;
    const http = form.elements.http_port;
    const ssh = form.elements.ssh_port;
    const inventory = form.querySelector("#port-inventory");
    const warning = form.querySelector("#port-warning");
    const same = http.value !== "" && http.valueAsNumber === ssh.valueAsNumber;
    const duplicate = "HTTP와 SSH에는 서로 다른 포트를 지정하세요.";
    ssh.setCustomValidity(same ? duplicate : "");
    const used = new Set(inventory.dataset.ports.split(",").filter(Boolean).map(Number));
    const messages = same ? [duplicate] : [];
    for (const [label, field] of [["HTTP", http], ["SSH", ssh]]) {
        if (used.has(field.valueAsNumber)) {
            messages.push(label + " " + field.value + "번은 사용 중이거나 인스턴스에 배정된 포트입니다.");
        }
    }
    warning.textContent = messages.join(" ");
    warning.hidden = !messages.length;
});

manager.addEventListener("submit", async event => {
    event.preventDefault();
    if (submitting) return;
    const data = new URLSearchParams(new FormData(event.target));
    const button = event.submitter;
    if (button && button.name) data.append(button.name, button.value);
    const form = event.target;
    const action = data.get("action");
    const creating = action === "create";
    const lifecycle = action === "start" || action === "stop";
    const archiving = action === "archive";
    const backingUp = action === "backup";
    const settingsApply = action === "settings-apply" || action === "valkey-apply";
    if (action === "valkey-apply") form.elements.password.value = "";
    const savedDetails = (lifecycle || archiving || backingUp || settingsApply) ?
        ManagerCards.capture(manager) : null;
    const progress = creating && form.querySelector(".create-progress");
    const fields = creating && form.querySelector("fieldset");
    submitting = true;
    try {
        if (action === "diagnose") {
            const results = form.closest(".instance-diagnostics").querySelector(".diagnostic-results");
            button.disabled = true;
            results.textContent = "연결을 확인하고 있습니다…";
            try {
                const page = await fetchManager(data);
                const checks = page.querySelector("[data-service-checks]");
                if (!checks) throw new Error("검사 결과를 읽을 수 없습니다.");
                results.replaceChildren(checks);
            } catch (error) {
                results.textContent = error.message;
            } finally {
                button.disabled = false;
            }
            return;
        }
        if (settingsApply) {
            notice.hidden = true;
            if (button) button.disabled = true;
            showLifecycle(data.get("instance") + " 인스턴스 설정을 적용하는 중입니다…", "pending");
        }
        if (lifecycle) {
            notice.hidden = true;
            for (const control of form.querySelectorAll("button")) control.disabled = true;
            if (button) button.setAttribute("aria-busy", "true");
            showLifecycle(data.get("instance") + " 인스턴스를 " +
                (action === "start" ? "시작" : "중지") + "하는 중입니다…", "pending");
        }
        if (backingUp) {
            notice.hidden = true;
            const detail = form.closest(".instance-backup");
            detail.dataset.backupStarting = "true";
            if (button) { button.disabled = true; button.setAttribute("aria-busy", "true"); }
            showLifecycle(data.get("instance") + " 인스턴스 백업을 시작하는 중입니다…", "pending");
            try {
                const check = new URLSearchParams({action: "check-write", token: data.get("token")});
                if (await fetchManager(check) !== null) throw new Error("서버와 관리 화면의 버전이 일치하지 않습니다.");
                const response = await fetchManager(data);
                if (!response.querySelector("[data-backup-started]")) throw new Error("백업 요청 응답을 확인할 수 없습니다.");
                showLifecycle(data.get("instance") + " 인스턴스 백업을 시작했습니다. 백업 항목에서 상태를 확인하세요.", "success");
            } catch (error) {
                showLifecycle("백업 요청 결과를 확인하지 못했습니다. 아래 상태를 확인하세요. " + error.message, "error");
            } finally {
                detail.dataset.backupStarting = "false";
                if (button) button.removeAttribute("aria-busy");
                pollBackup(detail);
            }
            return;
        }
        if (archiving) {
            notice.hidden = true;
            for (const control of form.querySelectorAll("button")) control.disabled = true;
            if (button) button.setAttribute("aria-busy", "true");
            showLifecycle(data.get("instance") + " 인스턴스를 보존하고 제거하는 중입니다…", "pending");
        }
        if (creating) {
            notice.hidden = true;
            fields.disabled = true;
            if (button) button.setAttribute("aria-busy", "true");
            progress.hidden = false;
            progress.textContent = data.get("instance") + " 인스턴스를 추가하는 중입니다…";
        }
        await requestManager(data, savedDetails);
        if (creating) {
            const status = manager.querySelector('[role="status"]');
            if (status) {
                status.tabIndex = -1;
                status.focus();
            }
        }
    } catch (error) {
        if (creating) {
            try {
                await requestManager(null);
            } catch (refreshError) {
                form.dataset.unconfirmed = "true";
            }
            report(new Error("생성 요청 결과를 확인하세요. 다시 제출하기 전에 목록을 확인하세요. " + error.message));
        } else if (lifecycle || archiving || settingsApply) {
            try {
                await requestManager(null, savedDetails);
                showLifecycle("요청을 완료하지 못했습니다. 목록의 현재 상태를 확인하세요. " + error.message, "error");
            } catch (refreshError) {
                // A response may have rotated the form cookie before the view was lost.
                // Disable stale controls until a full reload obtains a fresh token and state.
                for (const control of manager.querySelectorAll("form button")) control.disabled = true;
                showLifecycle("현재 상태를 다시 확인하지 못했습니다. DSM 연결을 확인한 뒤 화면을 새로고침하세요.", "error");
            }
        } else {
            report(error);
        }
    } finally {
        if (creating && form.isConnected) {
            fields.disabled = form.dataset.unconfirmed === "true";
            if (button) button.removeAttribute("aria-busy");
            progress.hidden = true;
        }
        submitting = false;
    }
});

requestManager().catch(report);
