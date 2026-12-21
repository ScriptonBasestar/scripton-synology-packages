(function () {
    "use strict";
    const settings = __BACKUP_OPTIONS__;
    const ko = settings.korean;
    const labels = ko ? {
        title: "백업 위치",
        help: "백업 위치를 선택하세요. 설치 중에는 경로만 저장하며, 업데이트 또는 제거에서 백업할 때 사용합니다.",
        required: "이 단계에서 선택하면 업데이트 전에 바로 백업하고 위치를 기본값으로 저장합니다. Forgejo 자체 버전이 바뀌면 백업이 필수입니다.",
        externalExists: "다른 공유 폴더의 선택 경로와 추가 하위 경로는 미리 존재해야 합니다.",
        defaults: "데이터 공유 폴더의 기본 백업 폴더",
        defaultsHint: "선택한 데이터 공유 폴더 아래 backups 폴더에 저장합니다.",
        custom: "데이터 공유 폴더의 백업 하위 폴더",
        customHint: "backups 아래의 상대 경로를 입력합니다. 예: daily 또는 team/daily",
        external: "다른 공유 폴더에서 선택",
        externalHint: "공유 폴더와 하위 폴더를 탐색하고 선택하세요. 다른 공유 폴더에 보관할 수 있습니다.",
        absolute: "NAS 절대 경로 직접 입력",
        absoluteHint: "예: /volume1/backups/forgejo. 다른 공유 폴더에서는 미리 생성한 경로를 입력하세요.",
        relative: "추가 하위 경로 (선택)",
        browse: "공유 폴더 보기",
        up: "상위 폴더",
        choose: "현재 폴더 선택",
        loading: "폴더를 불러오는 중입니다.",
        empty: "하위 폴더가 없습니다.",
        denied: "폴더 목록을 불러오지 못했습니다. DSM 로그인과 File Station 권한을 확인하거나 절대 경로를 직접 입력하세요.",
        selected: "현재 탐색 위치",
        destination: "저장할 경로",
        permission: "선택한 위치에 패키지 사용자에게 쓰기 권한이 필요합니다.",
        invalid: "상대 경로는 폴더 이름을 /로 구분해 입력하세요. 절대 경로와 .. 은 사용할 수 없습니다.",
        missing: "폴더를 선택하거나 경로를 입력하세요."
    } : {
        title: "Backup location",
        help: "Choose a backup location. Installation saves the path for use by later backup operations.",
        required: "Choosing a location starts a backup before the update and saves that location as the default. A backup is required when the Forgejo upstream version changes.",
        externalExists: "The selected location and additional subfolder in another share must already exist.",
        defaults: "Default backups folder in the data share",
        defaultsHint: "Use the backups folder in the selected data share.",
        custom: "Subfolder under the data share backups folder",
        customHint: "Enter a path relative to backups, for example daily or team/daily.",
        external: "Choose another shared folder",
        externalHint: "Browse shares and subfolders to choose a destination in another share.",
        absolute: "Enter a NAS absolute path",
        absoluteHint: "Example: /volume1/backups/forgejo. Paths in another share must already exist.",
        relative: "Additional subfolder (optional)",
        browse: "Browse shares",
        up: "Parent folder",
        choose: "Select this folder",
        loading: "Loading folders.",
        empty: "No subfolders.",
        denied: "Could not load folders. Check your DSM session and File Station permissions, or enter an absolute path.",
        selected: "Browsing",
        destination: "Backup destination",
        permission: "The package user needs write permission to the chosen location.",
        invalid: "Enter relative folder names separated by /. Absolute paths and .. are not allowed.",
        missing: "Choose a folder or enter a path."
    };
    const initial = settings.initial || settings.saved || "@data/backups";
    const saved = settings.saved || initial;
    const withinData = initial === "@data/backups" || initial.startsWith("@data/backups/");
    const initialMode = initial === "@data/backups" ? "default" :
        withinData ? "custom" : "absolute";

    const Browser = {
        props: Object.assign({}, SYNO.SDS.PkgManApp.Custom.useHook.props),
        data: function () {
            return {
                mode: initialMode,
                relativePath: withinData ? initial.slice("@data/backups/".length) : "",
                selectedExternal: "",
                externalRelative: "",
                absolutePath: saved.startsWith("/") ? saved : "",
                currentVirtual: "",
                currentReal: "",
                directories: [],
                stack: [],
                statusText: "",
                busy: false
            };
        },
        mounted: function () {
            this.$nextTick(() => {
                if (!this.$refs.scroller) return;
                this.updateValidity();
                this.fitToWizard();
                this.layoutObserver = new ResizeObserver(this.fitToWizard);
                for (let node = this.$refs.scroller.parentElement; node; node = node.parentElement) {
                    this.layoutObserver.observe(node);
                }
                window.addEventListener("resize", this.fitToWizard);
            });
        },
        beforeDestroy: function () {
            if (this.layoutObserver) this.layoutObserver.disconnect();
            window.removeEventListener("resize", this.fitToWizard);
        },
        watch: {
            mode: "updateValidity",
            relativePath: "updateValidity",
            selectedExternal: "updateValidity",
            externalRelative: "updateValidity",
            absolutePath: "updateValidity"
        },
        setup: function (props) {
            const hook = SYNO.SDS.PkgManApp.Custom.useHook(props);
            return { getNext: hook.getNext, checkState: hook.checkState, headline: labels.title };
        },
        methods: {
            fitToWizard: function () {
                const panel = this.$refs.scroller;
                if (!panel || !panel.getClientRects().length) return;
                const top = panel.getBoundingClientRect().top;
                let bottom = document.documentElement.clientHeight;
                for (let node = panel.parentElement; node; node = node.parentElement) {
                    if (getComputedStyle(node).overflowY !== "visible") {
                        const edge = node.getBoundingClientRect().top + node.clientTop + node.clientHeight;
                        bottom = Math.min(bottom, edge);
                    }
                }
                const next = this.$props.getOwner().getButton("next");
                const element = next?.getEl?.()?.dom || next?.el?.dom || next?.$el;
                if (element?.getClientRects?.().length) {
                    const footerTop = element.getBoundingClientRect().top;
                    if (footerTop > top) bottom = Math.min(bottom, footerTop - 12);
                }
                // Leave padding inside the scroller. Subtracting padding from an
                // auto-sized ancestor on each resize would shrink the panel repeatedly.
                if (bottom > top) panel.style.maxHeight = Math.floor(bottom - top) + "px";
            },
            updateValidity: function () {
                const owner = this.$props.getOwner();
                this.checkState(owner);
                const validRelative = function (value) {
                    return !value.startsWith("/") && !/[\\\r\n]/.test(value) &&
                        value.split("/").every(function (part) { return part && part !== "." && part !== ".."; });
                };
                let valid = true;
                if (this.mode === "custom") valid = validRelative(this.relativePath);
                if (this.mode === "external") {
                    valid = !!this.selectedExternal &&
                        (!this.externalRelative || validRelative(this.externalRelative));
                }
                if (this.mode === "absolute") valid = /^\/volume[0-9]+\/[^\r\n]+/.test(this.absolutePath);
                owner.getButton("next").setDisabled(!valid);
            },
            getValues: function () {
                const values = {};
                let path = "";
                if (this.mode === "default") path = "@data/backups";
                if (this.mode === "custom") path = "@data/backups/" + this.relativePath;
                if (this.mode === "external") {
                    path = this.selectedExternal + (this.externalRelative ? "/" + this.externalRelative : "");
                }
                if (this.mode === "absolute") path = this.absolutePath;
                values[settings.key] = path;
                return values;
            },
            selectMode: function (mode) {
                this.mode = mode;
                if (mode === "external" && !this.currentVirtual && !this.directories.length && !this.busy) {
                    this.list("", "");
                }
                this.$nextTick(() => {
                    const detail = this.$refs[mode + "Detail"];
                    if (detail) {
                        this.fitToWizard();
                        const panel = this.$refs.scroller;
                        const bounds = panel.getBoundingClientRect();
                        const target = detail.getBoundingClientRect();
                        if (target.bottom > bounds.bottom) {
                            panel.scrollTop += Math.min(target.top - bounds.top, target.bottom - bounds.bottom);
                        }
                    }
                    if (mode === "absolute" && this.$refs.absoluteInput) {
                        this.$refs.absoluteInput.focus({ preventScroll: true });
                    }
                });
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
                return h("button", { class: "forgejo-backup-button", attrs: { type: "button", disabled: disabled }, on: { click: callback } }, label);
            };
            const input = function (id, value, placeholder, change) {
                return h("input", {
                    class: "forgejo-backup-input",
                    ref: id === "forgejo-absolute" ? "absoluteInput" : undefined,
                    attrs: { id: id, type: "text", placeholder: placeholder },
                    domProps: { value: value },
                    on: { input: function (event) { change(event.target.value); } }
                });
            };
            const choice = function (value, name, hint) {
                return h("label", { class: ["forgejo-backup-choice", { active: self.mode === value }], key: value }, [
                    h("input", {
                        attrs: { type: "radio", name: "forgejo-backup-mode", value: value },
                        domProps: { checked: self.mode === value },
                        on: { change: function () { self.selectMode(value); } }
                    }),
                    h("span", [h("strong", name), hint ? h("small", hint) : null])
                ]);
            };
            const relativeInvalid = function (value) {
                return value.startsWith("/") || /[\\\r\n]/.test(value) || value.split("/").some(function (part) {
                    return part === "." || part === ".." || (part === "" && value !== "");
                });
            };
            let extra = null;
            if (self.mode === "custom") {
                extra = h("div", { class: "forgejo-backup-detail", ref: self.mode + "Detail" }, [
                    h("label", { attrs: { for: "forgejo-relative" } }, labels.relative),
                    input("forgejo-relative", self.relativePath, "daily", function (value) { self.relativePath = value; }),
                    relativeInvalid(self.relativePath) ? h("p", { class: "forgejo-backup-error" }, labels.invalid) : null
                ]);
            } else if (self.mode === "absolute") {
                extra = h("div", { class: "forgejo-backup-detail", ref: self.mode + "Detail" }, [
                    h("label", { attrs: { for: "forgejo-absolute" } }, labels.destination),
                    input("forgejo-absolute", self.absolutePath, "/volume1/backups/forgejo", function (value) { self.absolutePath = value; }),
                    h("p", labels.externalExists)
                ]);
            } else if (self.mode === "external") {
                extra = h("div", { class: "forgejo-backup-detail", ref: self.mode + "Detail" }, [
                    h("p", labels.externalExists),
                    h("div", { class: "forgejo-backup-toolbar" }, [
                        button(labels.browse, async function () { if (await self.list("", "")) self.stack = []; }, self.busy),
                        self.stack.length ? button(labels.up, self.parent, self.busy) : null,
                        self.currentReal ? button(labels.choose, function () { self.selectedExternal = self.currentReal; }, self.busy) : null
                    ]),
                    self.currentReal ? h("p", labels.selected + ": " + self.currentReal) : null,
                    h("p", { attrs: { role: "status" } }, self.statusText),
                    h("ul", { class: "forgejo-backup-folders" }, self.directories.map(function (entry) {
                        return h("li", { key: entry.path }, [button(entry.name, function () { self.descend(entry); }, self.busy)]);
                    })),
                    self.selectedExternal ? h("p", labels.destination + ": " + self.selectedExternal) : h("p", labels.missing),
                    h("label", { attrs: { for: "forgejo-external-relative" } }, labels.relative),
                    input("forgejo-external-relative", self.externalRelative, "forgejo", function (value) { self.externalRelative = value; }),
                    relativeInvalid(self.externalRelative) ? h("p", { class: "forgejo-backup-error" }, labels.invalid) : null
                ]);
            }
            const css = ".forgejo-backup{max-width:48rem;box-sizing:border-box;min-height:0;max-height:min(42vh,18rem);overflow-y:scroll;scrollbar-gutter:stable;overscroll-behavior-y:contain;padding-bottom:1rem;color:#29394a;line-height:1.35;padding-right:.5rem}.forgejo-backup-choice{display:flex;gap:.55rem;align-items:flex-start;padding:.48rem .65rem;margin:.4rem 0;border:1px solid #cbd8e0;border-radius:6px;background:#fff;cursor:pointer}.forgejo-backup-choice.active{border-color:#3984ac;background:#f3f9fc}.forgejo-backup-choice input{margin-top:.3rem}.forgejo-backup-choice span{display:grid;gap:.1rem}.forgejo-backup-choice small{color:#526777}.forgejo-backup-detail{margin:.3rem 0 .7rem 1.5rem;padding:.65rem;background:#f3f7f9;border-radius:6px}.forgejo-backup-detail label{display:block;font-weight:600}.forgejo-backup-input{width:min(100%,32rem);padding:.5rem;border:1px solid #9fb1bd;border-radius:4px}.forgejo-backup-toolbar{display:flex;gap:.4rem;flex-wrap:wrap}.forgejo-backup-button{padding:.4rem .65rem;border:1px solid #9fb1bd;border-radius:4px;background:white;color:#23516c;cursor:pointer}.forgejo-backup-folders{list-style:none;padding:0;}.forgejo-backup-folders li{margin:.2rem 0}.forgejo-backup-error{color:#a02d19}.forgejo-backup-note{color:#526777}";
            return h("pkg-center-step-content", [
                h("div", { class: "forgejo-backup", ref: "scroller", attrs: {
                    tabindex: "0", role: "region", "aria-label": labels.title
                } }, [
                    h("style", css), settings.upgrade ? null : h("p", labels.help),
                    settings.upgrade ? h("p", { class: "forgejo-backup-note" }, labels.required) : null,
                    choice("default", labels.defaults, labels.defaultsHint),
                    choice("custom", labels.custom, labels.customHint),
                    self.mode === "custom" ? extra : null,
                    choice("external", labels.external, labels.externalHint),
                    self.mode === "external" ? extra : null,
                    choice("absolute", labels.absolute, labels.absoluteHint),
                    self.mode === "absolute" ? extra : null,
                    h("p", { class: "forgejo-backup-note" }, labels.permission)
                ])
            ]);
        }
    };
    SYNO.SDS.PkgManApp.Custom.JsonpLoader.load({
        default: { name: "forgejo_backup_browser", render: Browser }
    });
}());
