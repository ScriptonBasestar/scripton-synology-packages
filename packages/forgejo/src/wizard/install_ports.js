(function () {
    "use strict";
    const settings = __PORT_OPTIONS__;
    const ko = settings.korean;
    const title = ko ? "기본 인스턴스 포트" : "Primary instance ports";
    const occupied = new Set(settings.occupied);
    const Ports = {
        props: Object.assign({}, SYNO.SDS.PkgManApp.Custom.useHook.props),
        setup(props) {
            const {getNext, checkState} = SYNO.SDS.PkgManApp.Custom.useHook(props);
            return {getNext, checkState, headline: title};
        },
        data() {
            return {http: settings.http, ssh: settings.ssh};
        },
        watch: {http: "validate", ssh: "validate"},
        mounted() { this.validate(); },
        methods: {
            validNumber(value) {
                return /^[1-9][0-9]{0,4}$/.test(value) && Number(value) >= 1024 && Number(value) <= 65535;
            },
            validate() {
                const owner = this.$props.getOwner();
                this.checkState(owner);
                owner.getButton("next").setDisabled(
                    !this.validNumber(this.http) || !this.validNumber(this.ssh) || this.http === this.ssh
                );
            },
            getValues() {
                return {wizard_http_port: this.http, wizard_ssh_port: this.ssh};
            },
            warning(key) {
                const value = this[key];
                if (!this.validNumber(value)) {
                    return ko ? "1024~65535 사이의 정수를 입력하세요." : "Enter an integer from 1024 to 65535.";
                }
                if (this.http === this.ssh) {
                    return ko ? "HTTP와 SSH는 서로 다른 포트가 필요합니다." : "HTTP and SSH need different ports.";
                }
                if (occupied.has(Number(value))) {
                    return ko ? "마법사를 열 때 이미 사용 중인 포트였습니다. 새 설치라면 다른 포트를 입력하세요."
                        : "This port was in use when the wizard opened. Choose another for a new installation.";
                }
                return "";
            }
        },
        render(h) {
            const fields = ["http", "ssh"].map(key => {
                const warning = this.warning(key);
                const id = "forgejo-port-" + key;
                return h("div", {key, style: {margin: "12px 0"}}, [
                    h("label", {attrs: {for: id}, style: {display: "block", fontWeight: "600"}}, key.toUpperCase()),
                    h("input", {attrs: {id, inputmode: "numeric", maxlength: "5", "aria-describedby": id + "-warning"},
                        style: {margin: "4px 0", width: "9em", padding: "6px 9px", border: "1px solid #8799aa", borderRadius: "4px"},
                        domProps: {value: this[key]}, on: {input: e => { this[key] = e.target.value; }}}),
                    h("div", {attrs: {id: id + "-warning", role: "status"}, style: {color: "#994200"}}, warning)
                ]);
            });
            return h("pkg-center-step-content", [
                h("p", ko ? "새 설치에 사용할 포트를 선택하세요. 기존 설치를 재사용하면 저장된 포트를 유지합니다."
                    : "Choose ports for a new installation. Reusing an installation keeps its configured ports."),
                ...fields,
                h("p", ko ? "설치 직전에 두 포트를 다시 검사합니다. DSM 방화벽 사용 시 선택한 포트를 허용하세요."
                    : "Availability is checked again before installation. Allow the chosen ports in the DSM firewall if enabled.")
            ]);
        }
    };
    SYNO.SDS.PkgManApp.Custom.JsonpLoader.load({default: {name: "forgejo_install_ports", render: Ports}});
}());
