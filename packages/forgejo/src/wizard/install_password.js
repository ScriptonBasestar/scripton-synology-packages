(function () {
    "use strict";
    const {ko, page, defaultShare} = __ADMIN_OPTIONS__;
    const reservedShares = ["scripton-forgejo", "scripton-forgejo-lts", "scripton-forgejo-stable",
        "scripton-postgresql", "home", "homes", "web", "web_packages", "docker", "photo",
        "music", "video", "public", "surveillance", "usbshare", "netbackup"];
    const location = __LOCATION_MIXIN__;
    const [account, reserved, password, help] = page.items;
    const [username, email] = account.subitems;
    const [temporary] = password.subitems;
    function pattern(field) {
        const expr = field.validator.regex.expr;
        const end = expr.lastIndexOf("/");
        return new RegExp(expr.slice(1, end), expr.slice(end + 1));
    }
    const validName = pattern(username);
    const validEmail = pattern(email);
    const Admin = {
        mixins: [location],
        props: Object.assign({}, SYNO.SDS.PkgManApp.Custom.useHook.props),
        setup(props) {
            const {getNext, checkState} = SYNO.SDS.PkgManApp.Custom.useHook(props);
            return {getNext, baseCheckState: checkState, headline: page.step_title};
        },
        data() {
            return {name: username.defaultValue, email: "", secret: "", visible: false, message: ""};
        },
        computed: {
            error() {
                if (this.locationError) return this.locationError;
                if (this.reuse) return "";
                if (!validName.test(this.name)) return username.validator.regex.errorText;
                if (!this.email.trim() || !validEmail.test(this.email)) return email.validator.regex.errorText;
                if (this.secret.length < temporary.validator.minLength) {
                    return ko ? "10자 이상 입력하거나 자동 생성하세요." : "Enter at least 10 characters or generate a password.";
                }
                return "";
            }
        },
        watch: {
            error() { this.checkState(); },
            email() { this.checkState(); },
            secret() { this.checkState(); }
        },
        mounted() { this.$nextTick(() => this.checkState()); },
        activated() { this.checkState(); },
        methods: {
            // DSM calls checkState again when it activates a step or refreshes the footer.
            checkState(owner) {
                owner = owner || this.$props.getOwner();
                this.baseCheckState(owner);
                owner.getButton("next").setDisabled(Boolean(this.error));
            },
            getValues() {
                return {
                    wizard_share_name: this.shareName,
                    wizard_share_choice: this.reuse ? "select" : this.choice,
                    wizard_install_mode: this.reuse ? "reuse" : "fresh",
                    wizard_admin_username: this.reuse ? "" : this.name,
                    wizard_admin_email: this.reuse ? "" : this.email,
                    wizard_admin_password: this.reuse ? "" : this.secret
                };
            },
            generate() {
                try {
                    const bytes = window.crypto.getRandomValues(new Uint8Array(18));
                    this.secret = btoa(String.fromCharCode(...bytes)).replace(/\+/g, "_").replace(/\//g, "-");
                    this.visible = false;
                    this.message = ko ? "생성했습니다. 다음 단계로 가기 전에 안전하게 보관하세요."
                        : "Generated. Save the password securely before continuing.";
                } catch {
                    this.message = ko ? "생성할 수 없습니다. 직접 입력하세요." : "Generation unavailable. Enter a password.";
                }
            },
            async copy() {
                const value = this.secret;
                try {
                    await navigator.clipboard.writeText(value);
                    if (value === this.secret) this.message = ko ? "복사했습니다." : "Copied.";
                } catch {
                    this.message = ko ? "표시를 눌러 직접 복사하세요." : "Reveal the password to copy it manually.";
                }
            }
        },
        render(h) {
            const button = (text, click, disabled = false) => h("button", {
                attrs: {type: "button", disabled}, style: {margin: "4px", padding: "4px 8px"}, on: {click}
            }, text);
            const field = (spec, key, type, autocomplete) => h("div", {key, style: {margin: "6px 0"}}, [
                h("label", {attrs: {for: spec.key}, style: {display: "inline-block", minWidth: "13em"}}, spec.desc),
                h("input", {
                    attrs: {id: spec.key, type, autocomplete, required: true, spellcheck: "false"},
                    style: {width: "28ch", padding: "5px", border: "1px solid #8799aa", borderRadius: "4px"},
                    domProps: {value: this[key]},
                    on: {input: e => { this[key] = e.target.value; this.message = ""; }}
                })
            ]);
            return h("pkg-center-step-content", [
                h("div", {style: {maxHeight: "min(48vh, 340px)", overflowY: "auto", paddingRight: "8px"}}, [
                    ...this.locationFields(h),
                    h("div", {attrs: {role: "alert"}, style: {color: "#994200"}}, this.error),
                    ...this.reuse ? [] : [
                        h("p", account.desc),
                        field(username, "name", "text", "username"),
                        field(email, "email", "email", "email"),
                        field(temporary, "secret", this.visible ? "text" : "password", "new-password"),
                        button(ko ? "자동 생성" : "Generate", this.generate),
                        button(this.visible ? (ko ? "숨기기" : "Hide") : (ko ? "표시" : "Reveal"),
                            () => { this.visible = !this.visible; }, !this.secret),
                        button(ko ? "복사" : "Copy", this.copy, !this.secret),
                        h("div", {attrs: {role: "status"}}, this.message),
                        h("details", [h("summary", ko ? "예약 이름" : "Reserved names"), reserved.desc])
                    ],
                    h("p", help.desc)
                ])
            ]);
        }
    };
    SYNO.SDS.PkgManApp.Custom.JsonpLoader.load({default: {name: "forgejo_install_admin", render: Admin}});
}());
