"""Exercise generated DSM custom form methods and share checks in disposable CI fixtures."""

import subprocess
import sys
import tempfile
from pathlib import Path

CHECK_FORM = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
let component;
function useHook() {}
useHook.props = {};
const Custom = {useHook, JsonpLoader: {load: data => { component = data.default.render; }}};
const source = require("node:fs").readFileSync(0, "utf8");
vm.runInNewContext(source, {SYNO: {SDS: {PkgManApp: {Custom}}}});
const form = Object.assign(component.data(), component.methods, {checkState() {}, load() {}});
for (const [name, fn] of Object.entries(component.computed)) {
    Object.defineProperty(form, name, {get: fn.bind(form)});
}
const set = (key, value) => form.update("wizard_" + key, value);
const values = () => form.getValues();
assert.equal(values().wizard_share_choice, "default");
form.choose("select");
form.loaded = true;
form.shares = [{name: "existing"}];
set("share_name", "missing");
assert.ok(form.shareError);
set("share_name", "existing");
assert.equal(form.shareError, "");
assert.equal(values().wizard_share_choice, "select");
assert.equal(values().wizard_share_name, "existing");
form.choose("create");
set("share_name", "existing");
assert.ok(form.shareError);
set("share_name", "new");
assert.equal(form.shareError, "");
assert.equal(values().wizard_share_choice, "create");
assert.equal(values().wizard_share_name, "new");
if ("wizard_install_mode" in form.values) {
    assert.equal(form.valid, false, "fresh credentials required");
    if ("wizard_db_mode" in form.values) {
        set("admin_password", "X".repeat(20));
        set("db_password", "fixture");
        set("db_name", "postgres");
        assert.equal(form.valid, false);
        set("db_name", "example");
        for (const port of ["1023", "8660", "65536"]) {
            set("db_port", port);
            assert.equal(form.valid, false, port);
        }
        set("db_port", "1024");
        assert.equal(form.valid, true);
        set("db_mode", "auto");
        assert.equal(form.valid, true);
        assert.equal(values().wizard_db_name, "miniflux");
        assert.equal(values().wizard_db_password, "");
        assert.equal(values().wizard_db_port, "");
        assert.equal(values().wizard_pg_instance, "primary");
        set("db_mode", "manual");
        assert.equal(form.valid, false, "manual secret must be entered again");
    }
    if ("wizard_api_port" in form.values) {
        set("access_key", "fixture");
        set("secret_key", "X".repeat(20));
        set("api_port", "9001");
        assert.equal(form.valid, false, "duplicate ports");
        set("api_port", "1023");
        assert.equal(form.valid, false);
        set("api_port", "1024");
        assert.equal(form.valid, true);
        set("api_port", "65535");
        assert.equal(form.valid, true);
        set("api_port", "65536");
        assert.equal(form.valid, false);
    }
    form.choose("select");
    set("share_name", "existing");
    set("install_mode", "reuse");
    assert.equal(form.valid, true);
    for (const [key, value] of Object.entries(values())) {
        if (!["wizard_share_name", "wizard_share_choice", "wizard_install_mode"].includes(key)) {
            assert.equal(value, "", "retained hidden input: " + key);
        }
    }
    form.choose("create");
    assert.equal(values().wizard_install_mode, "fresh");
}
"""


def check_share(preinst: Path):
    fragment = Path("shared/wizard/share_preinst.sh").read_text().partition("\n")[2]
    if not preinst.read_text().endswith(fragment):
        raise AssertionError("missing shared-folder preflight")
    with tempfile.TemporaryDirectory() as tmp:
        volume = Path(tmp) / "volume1"
        (volume / "existing").mkdir(parents=True)
        script = fragment.replace("/volume", str(Path(tmp) / "volume"))
        for status, choice, name, allowed in (
            ("INSTALL", "select", "existing", True),
            ("INSTALL", "select", "missing", False),
            ("INSTALL", "create", "existing", False),
            ("INSTALL", "create", "new", True),
            ("INSTALL", "create", "../escape", False),
            ("INSTALL", "unknown", "new", False),
            ("INSTALL", "", "missing", True),
            ("UPGRADE", "create", "existing", True),
        ):
            env = dict(
                SYNOPKG_PKG_STATUS=status, wizard_share_choice=choice, wizard_share_name=name
            )
            result = subprocess.run(["sh", "-c", script], env=env, capture_output=True)
            if (result.returncode == 0) != allowed or (not allowed and not result.stderr):
                raise AssertionError(f"preflight {status}/{choice}/{name}: {result.stderr!r}")


if __name__ == "__main__":
    check_share(Path(sys.argv[1]))
    subprocess.run(["node", "-e", CHECK_FORM], check=True)
