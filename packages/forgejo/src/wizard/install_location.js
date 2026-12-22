// Mixed into the administrator page so reuse cannot be selected independently.
({
    data() {
        return {choice: "default", custom: "", selected: "", shares: [], busy: false, status: ""};
    },
    computed: {
        shareName() {
            if (this.choice === "default") return defaultShare;
            return this.choice === "create" ? this.custom : this.selected;
        },
        reuse() { return this.choice === "reuse"; },
        locationError() {
            if (this.busy) return ko ? "불러오는 중…" : "Loading…";
            const value = this.shareName;
            if (this.choice === "select" || this.reuse) {
                if (!this.shares.some(s => s.name === value)) {
                    return ko ? "공유 폴더를 선택하세요." : "Select a shared folder.";
                }
            }
            if (!value || value.trim() !== value || !/^[\p{L}\p{N}_ -]+$/u.test(value)
                    || new TextEncoder().encode(value).length > 32) {
                return ko ? "이름은 문자, 숫자, 공백, 밑줄, 하이픈으로 32바이트까지 입력하세요."
                    : "Use letters, numbers, spaces, underscores or hyphens, up to 32 bytes.";
            }
            if (value !== defaultShare && reservedShares.includes(value.toLowerCase())) {
                return ko ? "전용 공유 폴더를 선택하세요." : "Choose a dedicated share.";
            }
            if (this.choice === "create" && this.shares.some(s => s.name.toLowerCase() === value.toLowerCase())) {
                return ko ? "이미 있는 이름입니다. 다른 이름을 입력하세요." : "This name is already in use.";
            }
            return "";
        }
    },
    methods: {
        locationFields(h) {
            const select = (label, value, choices, change) => h("label", {style: {display: "block", margin: "6px 0"}}, [
                label + " ", h("select", {style: {maxWidth: "100%", padding: "4px"},
                    domProps: {value}, on: {change: e => change(e.target.value)}},
                    choices.map(([key, desc]) => h("option", {key, attrs: {value: key},
                        domProps: {selected: key === value}}, desc)))
            ]);
            const prompt = ko ? "공유 폴더 선택" : "Select share";
            return [
                select(ko ? "데이터 공유 폴더" : "Data share", this.choice, [
                    ["default", (ko ? "기본 이름으로 설치 · " : "Default · ") + defaultShare],
                    ["create", ko ? "새 공유 폴더 이름 입력" : "Create a new share"],
                    ["select", ko ? "기존 빈 공유 폴더 선택" : "Use an existing empty share"],
                    ["reuse", ko ? "기존 Forgejo 설치 재사용" : "Reuse an existing Forgejo installation"]
                ], value => {
                    this.choice = value;
                    this.selected = "";
                    this.visible = false;
                    if (value !== "default" && !this.busy) this.load();
                }),
                this.choice === "create" ? h("label", [
                    ko ? "새 이름 " : "New name ",
                    h("input", {attrs: {type: "text", placeholder: defaultShare},
                        domProps: {value: this.custom}, on: {input: e => { this.custom = e.target.value; }}})
                ]) : null,
                this.choice === "select" || this.reuse ? h("div", [
                    select(prompt, this.selected, [["", prompt], ...this.shares.map(s =>
                        [s.name, s.additional?.real_path || s.name])], name => { this.selected = name; }),
                    h("button", {attrs: {type: "button", disabled: this.busy},
                        on: {click: this.load}}, ko ? "다시 불러오기" : "Reload"),
                    h("span", {attrs: {role: "status"}}, this.status)
                ]) : null,
                h("p", this.reuse ? (ko ? "이 채널의 기존 설정과 관리자를 유지합니다." : "Keep this channel’s configuration and administrator.")
                    : (ko ? "DSM이 새 폴더를 설치 볼륨에 만듭니다. 기존 폴더는 이 채널 전용의 빈 공유 폴더만 사용하세요."
                        : "DSM creates new shares on the installation volume. Use only an empty share dedicated to this channel."))
            ];
        },
        load: async function () {
            this.busy = true;
            this.shares = [];
            this.selected = "";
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
                if (!this.shares.length) this.status = ko ? "표시할 공유 폴더가 없습니다." : "No shares available.";
            } catch (error) {
                this.status = ko ? "File Station 권한을 확인한 뒤 다시 시도하세요." : "Check File Station permissions and retry.";
            } finally {
                this.busy = false;
            }
        }
    }
})
