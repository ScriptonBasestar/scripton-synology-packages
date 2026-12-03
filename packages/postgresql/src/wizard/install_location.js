(function () {
    "use strict";
    const options = __LOCATION_OPTIONS__;
    const ko = options.korean;
    const text = ko ? {
        title: "데이터 공유 폴더",
        help: "서버 데이터와 이관 백업를 저장할 공유 폴더입니다. 패키지 프로그램이 설치될 볼륨은 DSM 패키지 센터에서 선택합니다.",
        defaults: "기본 공유 폴더 사용",
        create: "새 공유 폴더 만들기",
        select: "기존 공유 폴더 선택",
        load: "공유 폴더 불러오기",
        missing: "공유 폴더 이름에는 문자, 숫자, 공백, 밑줄과 하이픈을 사용할 수 있습니다.",
        freshHint: "새 공유 폴더에 새로 설치합니다.",
        mode: "설치 방식",
        auto: "기존 서버 데이터가 있으면 재사용, 없으면 새 설치",
        fresh: "빈 공유 폴더에 새 설치",
        folder: "공유 폴더 이름",
        note: "전용 폴더를 사용하고 접근 권한을 관리자에게만 주세요. 다른 볼륨은 DSM에서 공유 폴더를 먼저 생성한 뒤 선택하세요.",
        error: "공유 폴더 목록을 불러오지 못했습니다. File Station 권한을 확인한 뒤 다시 불러오세요.",
        empty: "표시할 공유 폴더가 없습니다."
    } : {
        title: "Data shared folder",
        help: "Choose the share for PostgreSQL data and migration backups. Select the package installation volume in Package Center.",
        defaults: "Use the default share",
        create: "Create a new shared folder",
        select: "Choose an existing share",
        load: "Load shares",
        missing: "Use letters, digits, spaces, underscores and hyphens in the share name.",
        freshHint: "A new installation will be created in the new share.",
        mode: "Installation mode",
        auto: "Reuse existing configuration or install if empty",
        fresh: "Install into an empty share",
        folder: "Shared folder name",
        note: "Use a dedicated share and restrict access to administrators. To use another volume, create the share there first.",
        error: "Could not load shares. Check File Station access and retry.",
        empty: "No shared folders are available."
    };
    const Location = {
        props: Object.assign({}, SYNO.SDS.PkgManApp.Custom.useHook.props),
        setup: function (props) {
            const hook = SYNO.SDS.PkgManApp.Custom.useHook(props);
            return { getNext: hook.getNext, checkState: hook.checkState, headline: text.title };
        },
        data: function () {
            return { choice: "default", name: "", mode: "auto", shares: [], status: "", busy: false };
        },
        mounted: function () { this.$nextTick(this.updateValidity); },
        watch: { choice: "updateValidity", name: "updateValidity", mode: "updateValidity" },
        methods: {
            updateValidity: function () {
                const owner = this.$props.getOwner();
                this.checkState(owner);
                const name = this.choice === "default" ? options.defaultShare : this.name;
                const validName = !!name.trim() && /^[\p{L}\p{N}_ -]+$/u.test(name);
                const validChoice = this.choice !== "select" || this.shares.some(function (item) {
                    return item.name === name;
                });
                const collision = this.choice === "create" && this.shares.some(item => item.name === name);
                owner.getButton("next").setDisabled(!validName || !validChoice || collision || this.busy);
            },
            getValues: function () {
                return {
                    wizard_share_choice: this.choice,
                    wizard_share_name: this.choice === "default" ? options.defaultShare : this.name,
                    wizard_install_mode: this.choice === "create" ? "fresh" : this.mode
                };
            },
            load: async function () {
                this.busy = true;
                this.status = "";
                try {
                    const login = await fetch("/webman/login.cgi", { credentials: "same-origin", cache: "no-store" });
                    if (!login.ok) throw new Error("DSM login failed");
                    const session = await login.json();
                    if (!session.SynoToken) throw new Error("DSM token missing");
                    const params = new URLSearchParams({ api: "SYNO.FileStation.List", version: "2", method: "list_share", additional: JSON.stringify(["real_path"]) });
                    const response = await fetch("/webapi/entry.cgi?" + params.toString(), {
                        credentials: "same-origin", cache: "no-store",
                        headers: { "X-Syno-Token": session.SynoToken }
                    });
                    const result = await response.json();
                    if (!response.ok || !result.success || !Array.isArray(result.data.shares)) {
                        throw new Error("Share list failed");
                    }
                    this.shares = result.data.shares.filter(function (entry) {
                        return entry.isdir && typeof entry.name === "string";
                    });
                    if (!this.shares.length) this.status = text.empty;
                } catch (error) {
                    this.status = text.error;
                } finally {
                    this.busy = false; this.updateValidity();
                }
            }
        },
        render: function (h) {
            const self = this;
            const choice = function (value, label) {
                return h("label", { class: "postgresql-location-choice" }, [
                    h("input", { attrs: { type: "radio", name: "postgresql-location", value: value },
                        domProps: { checked: self.choice === value },
                        on: { change: function () { self.choice = value; self.name = ""; if (value !== "default") self.load(); } } }),
                    h("span", label)
                ]);
            };
            const shareSelect = self.choice === "select" ? h("div", { class: "postgresql-location-detail" }, [
                h("button", { attrs: { type: "button", disabled: self.busy }, on: { click: self.load } }, text.load),
                h("span", { attrs: { role: "status" } }, self.status),
                h("ul", self.shares.map(function (share) {
                    return h("li", { key: share.name }, [
                        h("button", { attrs: { type: "button" }, on: { click: function () { self.name = share.name; } } }, share.additional && share.additional.real_path || share.name)
                    ]);
                }))
            ]) : null;
            const nameInput = self.choice !== "default" ? h("div", { class: "postgresql-location-detail" }, [
                h("label", { attrs: { for: "postgresql-share-name" } }, text.folder),
                self.choice === "create" ? h("input", {
                    attrs: { id: "postgresql-share-name", type: "text", placeholder: options.defaultShare },
                    domProps: { value: self.name },
                    on: { input: function (event) { self.name = event.target.value; } }
                }) : h("p", self.name),
                !self.name.trim() || !/^[\p{L}\p{N}_ -]+$/u.test(self.name) ? h("p", text.missing) : null
            ]) : null;
            const css = ".postgresql-location{max-width:48rem;color:#29394a;line-height:1.5}.postgresql-location-choice{display:flex;gap:.7rem;align-items:center;padding:.65rem .8rem;margin:.5rem 0;border:1px solid #cbd8e0;border-radius:6px;background:#fff;cursor:pointer}.postgresql-location-detail{margin:.5rem 0 1rem 1.7rem;padding:.8rem;background:#f3f7f9;border-radius:6px}.postgresql-location-detail label{display:block;font-weight:600}.postgresql-location input[type=text],.postgresql-location select{width:min(100%,28rem);padding:.5rem;border:1px solid #9fb1bd;border-radius:4px}.postgresql-location button{padding:.4rem .65rem;border:1px solid #9fb1bd;border-radius:4px;background:#fff;color:#23516c;cursor:pointer}.postgresql-location ul{list-style:none;padding:0;max-height:10rem;overflow:auto}.postgresql-location li{margin:.2rem 0}";
            return h("pkg-center-step-content", [
                h("div", { class: "postgresql-location" }, [
                    h("style", css), h("p", text.help),
                    choice("default", text.defaults + " · " + options.defaultShare),
                    choice("select", text.select),
                    choice("create", text.create),
                    shareSelect, nameInput,
                    self.choice !== "create" ? h("label", { attrs: { for: "postgresql-install-mode" } }, text.mode) : h("p", text.freshHint),
                    self.choice !== "create" ? h("select", {
                        attrs: { id: "postgresql-install-mode" },
                        domProps: { value: self.mode },
                        on: { change: function (event) { self.mode = event.target.value; } }
                    }, [
                        h("option", { attrs: { value: "auto" } }, text.auto),
                        h("option", { attrs: { value: "reuse" } }, ko ? "기존 서버 데이터만 사용" : "Require existing server data"),
                        h("option", { attrs: { value: "fresh" } }, text.fresh)
                    ]) : null,
                    self.choice === "create" && self.shares.some(item => item.name === self.name) ? h("p", ko ? "이미 있는 이름입니다. 기존 공유 폴더 선택을 사용하세요." : "Name already exists. Choose an existing share.") : null,
                    h("p", text.folder + ": " + (self.choice === "default" ? options.defaultShare : self.name)),
                    h("p", text.note)
                ])
            ]);
        }
    };
    SYNO.SDS.PkgManApp.Custom.JsonpLoader.load({
        default: { name: "postgresql_install_location", render: Location }
    });
}());
