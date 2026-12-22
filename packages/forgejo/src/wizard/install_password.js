(function () {
    "use strict";
    const ko = __PASSWORD_KOREAN__;
    const title = ko ? "임시 비밀번호 생성 (선택)" : "Generate a temporary password (optional)";
    function generate() {
        try {
            const bytes = window.crypto.getRandomValues(new Uint8Array(18));
            return btoa(String.fromCharCode(...bytes)).replace(/\+/g, "_").replace(/\//g, "-");
        } catch {
            return "";
        }
    }
    const Password = {
        props: Object.assign({}, SYNO.SDS.PkgManApp.Custom.useHook.props),
        setup(props) {
            const {getNext, checkState} = SYNO.SDS.PkgManApp.Custom.useHook(props);
            return {getNext, checkState, headline: title};
        },
        data() {
            return {secret: generate(), visible: false, message: ""};
        },
        mounted() {
            const owner = this.$props.getOwner();
            this.checkState(owner);
            owner.getButton("next").setDisabled(false);
        },
        methods: {
            // Only the native DSM password field on the next page submits a value.
            getValues() { return {}; },
            async copy() {
                try {
                    await navigator.clipboard.writeText(this.secret);
                    this.message = ko ? "복사했습니다. 안전한 곳에 저장하고 다음 화면에 붙여넣으세요."
                        : "Copied. Save it securely and paste it on the next page.";
                } catch {
                    this.message = ko ? "자동 복사가 차단되었습니다. 표시 버튼을 누르고 직접 복사하세요."
                        : "Clipboard unavailable. Reveal the password and copy it manually.";
                }
            }
        },
        render(h) {
            if (!this.secret) {
                return h("pkg-center-step-content", [h("p", ko
                    ? "비밀번호를 생성할 수 없습니다. 다음 화면에서 직접 입력하세요."
                    : "Password generation unavailable. Enter your own password on the next page.")]);
            }
            const button = (label, click) => h("button", {
                attrs: {type: "button"}, style: {marginLeft: "8px", padding: "5px 10px"}, on: {click}
            }, label);
            return h("pkg-center-step-content", [
                h("p", ko ? "새 설치라면 아래 비밀번호를 저장한 뒤 다음 화면의 임시 비밀번호에 붙여넣으세요. 첫 로그인 시 변경합니다."
                    : "For a new installation, save this password and paste it into the temporary password field on the next page. Change it at first login."),
                h("input", {attrs: {type: this.visible ? "text" : "password", readonly: true,
                    autocomplete: "off", "aria-label": title}, style: {width: "27ch", fontFamily: "monospace"},
                    domProps: {value: this.secret}}),
                button(this.visible ? (ko ? "숨기기" : "Hide") : (ko ? "표시" : "Reveal"),
                    () => { this.visible = !this.visible; }),
                button(ko ? "복사" : "Copy", this.copy),
                h("p", {attrs: {role: "status"}}, this.message),
                h("p", ko ? "직접 입력하거나 기존 설치를 재사용하려면 이 단계를 건너뛰세요. 이 화면은 비밀번호를 제출하지 않습니다."
                    : "Skip this step to choose your own password or reuse an installation. This page does not submit a password.")
            ]);
        }
    };
    SYNO.SDS.PkgManApp.Custom.JsonpLoader.load({default: {name: "forgejo_install_password", render: Password}});
}());
