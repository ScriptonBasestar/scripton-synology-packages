(function () {
    "use strict";
    const {pages, ko} = __INSTALL_OPTIONS__;
    const rules = __FIELD_RULES__;
    const fields = pages.flatMap(page => page.items.flatMap(item => item.subitems || []));
    const share = fields.find(field => field.key === "wizard_share_name");
    const mode = fields.find(field => field.key === "wizard_install_mode");
    const text = ko ? {
        default: "기본 공유 폴더 사용",
        select: "기존 공유 폴더 선택",
        create: "새 공유 폴더 만들기",
        load: "목록 다시 불러오기",
        loading: "공유 폴더 목록을 불러오는 중입니다.",
        empty: "선택할 공유 폴더가 없습니다.",
        failed: "목록을 불러오지 못했습니다. File Station 권한을 확인하고 다시 시도하세요.",
        collision: "이미 있는 이름입니다. 기존 폴더를 선택하거나 다른 이름을 입력하세요.",
        required: "값을 입력하세요.",
        length: "입력한 값의 길이를 확인하세요.",
        different: "두 값은 서로 달라야 합니다.",
        reused: "기존 계정·설정과 데이터를 유지합니다.",
        summary: "설치 설정 확인",
        notice: "기본 폴더와 새 폴더는 설치 볼륨에 생성됩니다. 다른 볼륨은 기존 폴더를 선택하세요."
    } : {
        default: "Use the default share",
        select: "Choose an existing share",
        create: "Create a new share",
        load: "Reload shares",
        loading: "Loading shared folders.",
        empty: "No shared folders are available.",
        failed: "Could not load shares. Check File Station access and retry.",
        collision: "This name already exists. Select the existing share or enter another name.",
        required: "Enter a value.",
        length: "Check the length of the value.",
        different: "The two values must differ.",
        reused: "Existing accounts, settings and data will be kept.",
        summary: "Review installation settings",
        notice: "The default or new share is created on the installation volume. Select an existing share for another volume."
    };

    const Form = {
        props: Object.assign({}, SYNO.SDS.PkgManApp.Custom.useHook.props),
        setup(props) {
            const hook = SYNO.SDS.PkgManApp.Custom.useHook(props);
            return {getNext: hook.getNext, baseCheckState: hook.checkState, headline: pages[0].step_title};
        },
        data() {
            return {
                values: Object.fromEntries(fields.map(field => [field.key, field.defaultValue || ""])),
                choice: "default", shares: [], status: "", busy: false, loaded: false
            };
        },
        computed: {
            selectedShare() {
                return this.shares.find(item => item.name === this.values.wizard_share_name);
            },
            shareError() {
                if (this.choice === "default") return "";
                if (this.busy || !this.loaded) return this.status;
                if (this.choice === "select" && !this.selectedShare) return this.status || text.select;
                if (this.choice === "select") return this.error(share);
                if (this.choice === "create" && this.selectedShare) return text.collision;
                return "";
            },
            valid() {
                return !this.shareError && fields.every(field => !this.error(field));
            }
        },
        watch: {
            valid() { this.checkState(); }
        },
        mounted() {
            this.$nextTick(() => {
                this.checkState();
                this.fit();
                this.observer = new ResizeObserver(this.fit);
                for (let node = this.$refs.panel; node; node = node.parentElement) {
                    this.observer.observe(node);
                }
                window.addEventListener("resize", this.fit);
            });
        },
        activated() { this.checkState(); },
        beforeDestroy() {
            if (this.observer) this.observer.disconnect();
            window.removeEventListener("resize", this.fit);
        },
        methods: {
            fit() {
                const panel = this.$refs.panel;
                if (!panel || !panel.getClientRects().length) return;
                const top = panel.getBoundingClientRect().top;
                let bottom = document.documentElement.clientHeight;
                for (let node = panel.parentElement; node; node = node.parentElement) {
                    if (getComputedStyle(node).overflowY !== "visible") {
                        bottom = Math.min(bottom, node.getBoundingClientRect().top + node.clientTop + node.clientHeight);
                    }
                }
                const next = this.$props.getOwner().getButton("next");
                const button = next?.getEl?.()?.dom || next?.el?.dom || next?.$el;
                const footer = button?.getBoundingClientRect?.().top;
                if (footer > top) bottom = Math.min(bottom, footer - 12);
                if (bottom > top) panel.style.maxHeight = Math.floor(bottom - top) + "px";
            },
            checkState(owner) {
                owner = owner || this.$props.getOwner();
                this.baseCheckState(owner);
                owner.getButton("next").setDisabled(!this.valid);
            },
            visible(field) {
                return Object.entries(rules[field.key]?.when || {}).every(
                    ([key, value]) => this.values[key] === value
                );
            },
            error(field) {
                if (!this.visible(field)) return "";
                const value = this.values[field.key];
                const validator = field.validator;
                if (!value.trim()) return text.required;
                if (field.key === share.key && value !== value.trim()) return validator.regex.errorText;
                if (validator.regex) {
                    const expr = validator.regex.expr;
                    const end = expr.lastIndexOf("/");
                    if (!new RegExp(expr.slice(1, end), expr.slice(end + 1)).test(value)) {
                        return validator.regex.errorText;
                    }
                }
                if (value.length < validator.minLength || value.length > validator.maxLength) return text.length;
                const other = rules[field.key]?.differentFrom;
                if (other && value === this.values[other]) return text.different;
                return "";
            },
            update(key, value) {
                this.values[key] = value;
                for (const field of fields) {
                    if (!this.visible(field)) this.values[field.key] = field.defaultValue || "";
                }
                this.checkState();
            },
            getValues() {
                const result = Object.fromEntries(fields.map(field => [
                    field.key, this.visible(field) ? this.values[field.key] : ""
                ]));
                result.wizard_share_choice = this.choice;
                // Automatic provisioning requires the fixed database name even though it is hidden.
                if (result.wizard_db_mode === "auto") {
                    result.wizard_db_name = fields.find(field => field.key === "wizard_db_name").defaultValue;
                }
                return result;
            },
            choose(value) {
                this.choice = value;
                this.values.wizard_share_name = value === "default" ? share.defaultValue : "";
                if (mode && value === "create") this.update(mode.key, "fresh");
                if (value !== "default") this.load();
                this.checkState();
            },
            async load() {
                if (this.busy) return;
                this.busy = true;
                this.loaded = false;
                this.shares = [];
                this.status = text.loading;
                try {
                    const login = await fetch("/webman/login.cgi", {credentials: "same-origin", cache: "no-store"});
                    if (!login.ok) throw new Error("DSM login failed");
                    const session = await login.json();
                    if (!session.SynoToken) throw new Error("DSM token missing");
                    const params = new URLSearchParams({
                        api: "SYNO.FileStation.List", version: "2", method: "list_share",
                        additional: JSON.stringify(["real_path"])
                    });
                    const response = await fetch("/webapi/entry.cgi?" + params.toString(), {
                        credentials: "same-origin", cache: "no-store",
                        headers: {"X-Syno-Token": session.SynoToken}
                    });
                    const result = await response.json();
                    if (!response.ok || !result.success || !Array.isArray(result.data.shares)) {
                        throw new Error("Share list failed");
                    }
                    this.shares = result.data.shares.filter(item => item.isdir && typeof item.name === "string");
                    this.loaded = true;
                    this.status = this.shares.length ? "" : text.empty;
                } catch (error) {
                    this.status = text.failed;
                } finally {
                    this.busy = false;
                    this.checkState();
                }
            },
            location(h, item) {
                const choices = ["default", "select", "create"].map(value => h("label", {
                    style: {display: "block", padding: "4px 0"}
                }, [
                    h("input", {
                        attrs: {type: "radio", name: "scripton-location", value},
                        domProps: {checked: this.choice === value},
                        on: {change: () => this.choose(value)}
                    }),
                    " " + text[value] + (value === "default" ? " · " + share.defaultValue : "")
                ]));
                const select = this.choice === "select" ? h("select", {
                    attrs: {"aria-label": share.desc, disabled: this.busy || !this.shares.length},
                    domProps: {value: this.values[share.key]},
                    on: {change: event => this.update(share.key, event.target.value)}
                }, [
                    h("option", {attrs: {value: "", disabled: true}}, text.select),
                    ...this.shares.map(entry => h("option", {key: entry.name, attrs: {value: entry.name}},
                        entry.additional?.real_path || entry.name))
                ]) : null;
                return h("div", [
                    h("p", item.desc || text.notice), ...choices,
                    this.choice !== "default" ? h("div", [
                        h("button", {attrs: {type: "button", disabled: this.busy}, on: {click: this.load}}, text.load),
                        h("span", {attrs: {role: "status"}}, " " + this.status),
                        select,
                        this.choice === "create" ? this.control(h, item, share) : null,
                        this.shareError && this.shareError !== this.status ? h("p", {attrs: {role: "alert"}}, this.shareError) : null
                    ]) : null,
                    h("p", text.notice)
                ]);
            },
            control(h, item, field) {
                const key = field.key;
                const value = this.values[key];
                const error = this.error(field);
                const attrs = {id: key, "aria-invalid": Boolean(error), required: true};
                const input = field.store ? h("select", {
                    attrs, domProps: {value}, on: {change: event => this.update(key, event.target.value)}
                }, field.store.map(([id, label]) => h("option", {key: id, attrs: {value: id}}, label))) :
                    h("input", {
                        attrs: {...attrs, type: item.type === "password" ? "password" : "text",
                            autocomplete: item.type === "password" ? "new-password" : "off",
                            maxlength: field.validator.maxLength},
                        domProps: {value}, on: {input: event => this.update(key, event.target.value)}
                    });
                return h("div", {key}, [
                    h("label", {attrs: {for: key}}, field.desc),
                    input, item.desc ? h("p", item.desc) : null,
                    error ? h("p", {attrs: {role: "alert"}}, error) : null
                ]);
            },
            summary(h) {
                const values = fields.filter(field => this.visible(field) && field.key !== share.key)
                    .filter(field => !pages.some(page => page.items.some(item =>
                        item.type === "password" && item.subitems[0] === field)));
                return h("section", [
                    h("h3", text.summary),
                    h("p", this.selectedShare?.additional?.real_path || this.values[share.key]),
                    ...values.map(field => {
                        const value = this.values[field.key];
                        const label = field.store?.find(option => option[0] === value)?.[1] || value;
                        return h("p", field.desc + " · " + label);
                    }),
                    this.values.wizard_install_mode === "reuse" ? h("p", text.reused) : null
                ]);
            }
        },
        render(h) {
            const reuse = this.values.wizard_install_mode === "reuse";
            const sections = pages.map((page, index) => {
                const items = page.items.map(item => {
                    const field = item.subitems?.[0];
                    if (!field) return h("p", item.desc);
                    if (!this.visible(field)) return null;
                    if (field.key === share.key) return this.location(h, item);
                    if (field.key === mode?.key && this.choice === "create") return null;
                    return this.control(h, item, field);
                });
                return h("section", [index ? h("h3", page.step_title) : null, ...items]);
            });
            const css = ".scripton-form{overflow-y:auto;scrollbar-gutter:stable;padding:0 .5rem .6rem 0;line-height:1.5;white-space:normal;word-break:keep-all;overflow-wrap:anywhere}.scripton-form label{display:block}.scripton-form input:not([type=radio]),.scripton-form select{box-sizing:border-box;width:min(100%,28rem);padding:.45rem;margin:.25rem 0 .55rem}.scripton-form [role=alert]{color:#aa241b;margin-top:0}.scripton-form h3{font-size:1.1em;margin:1em 0 .4em}";
            return h("pkg-center-step-content", [
                h("div", {class: "scripton-form", ref: "panel", attrs: {tabindex: "0", role: "region", "aria-label": pages[0].step_title}}, [
                    h("style", css), ...(reuse ? sections.slice(0, 1) : sections), this.summary(h)
                ])
            ]);
        }
    };
    SYNO.SDS.PkgManApp.Custom.JsonpLoader.load({
        default: {name: "scripton_install_form", render: Form}
    });
}());
