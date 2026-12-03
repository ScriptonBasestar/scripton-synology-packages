(function () {
    "use strict";
    const settings = __BACKUP_OPTIONS__;
    const ko = settings.korean;
    const labels = ko ? {
        title: "백업 폴더",
        help: "백업할 기존 공유 폴더를 탐색하거나 절대 경로를 직접 입력하세요. 예: /volume1/backups/forgejo",
        browse: "공유 폴더 보기",
        up: "상위 폴더",
        choose: "현재 폴더 선택",
        loading: "폴더를 불러오는 중입니다.",
        empty: "하위 폴더가 없습니다.",
        denied: "폴더 목록을 불러오지 못했습니다. DSM 로그인과 File Station 권한을 확인하거나 경로를 직접 입력하세요.",
        selected: "선택한 경로",
        permission: "패키지 사용자에게 해당 폴더의 쓰기 권한이 필요합니다."
    } : {
        title: "Backup folder",
        help: "Browse an existing shared folder or enter an absolute path, for example /volume1/backups/forgejo.",
        browse: "Browse shares",
        up: "Parent folder",
        choose: "Select this folder",
        loading: "Loading folders.",
        empty: "No subfolders.",
        denied: "Could not load folders. Check your DSM session and File Station permissions, or enter a path.",
        selected: "Selected path",
        permission: "The package user needs write permission to the selected folder."
    };

    const Browser = {
        props: Object.assign({}, SYNO.SDS.PkgManApp.Custom.useHook.props),
        data: function () {
            return {
                backupPath: settings.initial || "",
                currentVirtual: "",
                currentReal: "",
                directories: [],
                stack: [],
                statusText: "",
                busy: false
            };
        },
        setup: function (props) {
            const hook = SYNO.SDS.PkgManApp.Custom.useHook(props);
            return { getNext: hook.getNext, checkState: hook.checkState, headline: labels.title };
        },
        methods: {
            getValues: function () {
                const values = {};
                values[settings.key] = this.backupPath;
                return values;
            },
            list: async function (virtualPath, realPath) {
                this.busy = true;
                this.statusText = labels.loading;
                try {
                    const login = await fetch("/webman/login.cgi", { credentials: "same-origin", cache: "no-store" });
                    if (!login.ok) throw new Error("DSM login failed");
                    const session = await login.json();
                    if (!session.SynoToken) throw new Error("DSM token missing");
                    const params = new URLSearchParams({
                        api: "SYNO.FileStation.List",
                        version: "2",
                        method: virtualPath ? "list" : "list_share",
                        additional: JSON.stringify(["real_path"])
                    });
                    if (virtualPath) {
                        params.set("folder_path", virtualPath);
                        params.set("filetype", "dir");
                    }
                    const response = await fetch("/webapi/entry.cgi?" + params.toString(), {
                        credentials: "same-origin", cache: "no-store",
                        headers: { "X-Syno-Token": session.SynoToken }
                    });
                    const result = await response.json();
                    if (!response.ok || !result.success) throw new Error("File Station rejected request");
                    const entries = virtualPath ? result.data.files : result.data.shares;
                    if (!Array.isArray(entries)) throw new Error("Invalid File Station response");
                    this.directories = entries.filter(function (item) {
                        return item.isdir && typeof item.path === "string" &&
                            item.additional && typeof item.additional.real_path === "string" &&
                            /^\/volume[0-9]+\//.test(item.additional.real_path);
                    });
                    this.currentVirtual = virtualPath;
                    this.currentReal = realPath;
                    this.statusText = this.directories.length ? "" : labels.empty;
                    return true;
                } catch (error) {
                    this.statusText = labels.denied;
                    return false;
                } finally {
                    this.busy = false;
                }
            },
            descend: async function (entry) {
                const previous = {virtualPath: this.currentVirtual, realPath: this.currentReal};
                if (await this.list(entry.path, entry.additional.real_path)) {
                    this.stack.push(previous);
                }
            },
            parent: async function () {
                const previous = this.stack[this.stack.length - 1];
                if (previous && await this.list(previous.virtualPath, previous.realPath)) {
                    this.stack.pop();
                }
            }
        },
        render: function (h) {
            const self = this;
            const button = function (label, callback, disabled) {
                return h("button", { attrs: { type: "button", disabled: disabled }, on: { click: callback } }, label);
            };
            return h("pkg-center-step-content", [
                h("p", labels.help),
                h("label", { attrs: { for: "forgejo-backup-path" } }, labels.selected),
                h("input", {
                    attrs: { id: "forgejo-backup-path", type: "text", placeholder: "/volume1/backups/forgejo", size: 45 },
                    domProps: { value: self.backupPath },
                    on: { input: function (event) { self.backupPath = event.target.value; } }
                }),
                h("p", labels.permission),
                button(labels.browse, async function () {
                    if (await self.list("", "")) self.stack = [];
                }, self.busy),
                self.stack.length ? button(labels.up, self.parent, self.busy) : null,
                self.currentReal ? button(labels.choose, function () { self.backupPath = self.currentReal; }, self.busy) : null,
                self.currentReal ? h("p", labels.selected + ": " + self.currentReal) : null,
                h("p", { attrs: { role: "status" } }, self.statusText),
                h("ul", self.directories.map(function (entry) {
                    return h("li", { key: entry.path }, [
                        button(entry.name, function () { self.descend(entry); }, self.busy)
                    ]);
                }))
            ]);
        }
    };
    SYNO.SDS.PkgManApp.Custom.JsonpLoader.load({
        default: { name: "forgejo_backup_browser", render: Browser }
    });
}());
