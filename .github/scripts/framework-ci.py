"""Exercise package contracts on a Linux CI runner without installing any SPK."""

import hashlib
import html
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import warnings
import zipfile
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path

from spkbuild import assemble, cli, impact, policy, service, updates, upstream, wizard
from spkbuild.assemble import render_templates, spk_filename
from spkbuild.manifest import ManifestError, discover_packages


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def rejected(operation, reason):
    try:
        operation()
    except ManifestError as error:
        require(reason in str(error), str(error))
    else:
        raise AssertionError(f"accepted invalid contract: {reason}")


def check_service_lifecycle(package):
    channel = package.channels["stable"]
    files = render_templates(package, channel, package.arches[0])
    with tempfile.TemporaryDirectory(prefix="gatus-ci-") as directory:
        root = Path(directory)
        scripts = root / "scripts"
        scripts.mkdir()
        script = scripts / "start-stop-status"
        script.write_bytes(files["scripts/start-stop-status"][0])
        common = files["scripts/common"][0].decode()
        package_root = f"/var/packages/{channel.id}"
        require(common.count(package_root) == 1, "unexpected Gatus package root")
        # Use the rendered lifecycle and real /proc checks. Only the application
        # and its HTTP response are simulated, without opening a network port.
        (scripts / "common").write_text(
            common.replace(package_root, "$FIXTURE_ROOT")
            + """
nohup() { exec /usr/bin/nohup "$@" 30; }
curl() {
    if [ ! -e "$root/var/first-probe" ]; then
        touch "$root/var/first-probe" || return 1
        return 1
    fi
    touch "$root/var/ready"
}
"""
        )
        data = root / "shares/ci/gatus"
        data.mkdir(parents=True)
        (data / ".initialized").touch()
        (data / "config.yaml").write_text("{}\n")
        binary = root / "target/usr/bin/gatus"
        binary.parent.mkdir(parents=True)
        shutil.copy2("/usr/bin/sleep", binary)
        pid_file = root / "var/gatus.pid"
        pid_file.parent.mkdir()

        def service(action, expected=0):
            result = subprocess.run(
                ["/bin/sh", script, action],
                env={"FIXTURE_ROOT": directory},
                capture_output=True,
                text=True,
                timeout=10,
            )
            require(
                result.returncode == expected,
                f"Gatus {action}: expected {expected}, got {result.returncode}: {result.stderr}",
            )

        # Leave a real child unreaped until both checks have seen its zombie PID.
        with subprocess.Popen(["/usr/bin/true"]) as exited:
            os.waitid(os.P_PID, exited.pid, os.WEXITED | os.WNOWAIT)
            pid_file.write_text(f"{exited.pid}\n")
            service("status", 3)
            service("stop")
            require(not pid_file.exists(), "exited process retained its PID file")

        # The same account owns this unrelated process, but its executable differs.
        with subprocess.Popen(["/usr/bin/sleep", "30"]) as unrelated:
            try:
                pid_file.write_text(f"{unrelated.pid}\n")
                service("status", 3)
                service("stop")
                require(unrelated.poll() is None, "recycled PID was signalled")
                require(not pid_file.exists(), "stale PID file was retained")
            finally:
                unrelated.terminate()

        try:
            service("start")
            require((root / "var/ready").exists(), "startup returned before readiness retry")
            service("status")
        finally:
            service("stop")
        service("status", 3)
        require(not pid_file.exists(), "stopped service retained its PID file")


def check_install_forms(files):
    prefix = "WIZARD_UIFILES/"
    if prefix + "install_form.js" not in files:
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, (content, mode) in files.items():
            if name.startswith(prefix):
                path = root / name.removeprefix(prefix)
                path.write_bytes(content)
                path.chmod(mode)
        for lang, suffix in (("enu", ""), ("krn", "_krn")):
            entry = root / f"install_uifile{suffix}.sh"
            options = json.loads((root / f"install_options{suffix}").read_bytes())
            for build in ("64570", "72806"):
                output = root / "result"
                env = dict(SYNOPKG_TEMP_LOGFILE=str(output), SYNOPKG_DSM_LANGUAGE=lang,
                           SYNOPKG_DSM_VERSION_BUILD=build)
                subprocess.run([entry], env=env, check=True)
                pages = json.loads(output.read_bytes())
                if build == "64570":
                    require(len(pages) == len(options), "missing legacy page")
                    require(pages[0]["step_title"] == options[0]["step_title"], "wrong language")
                    require("list_share" in json.dumps(pages), "no share selector")
                else:
                    script = pages[0]["custom_render_fn"]
                    require("__INSTALL_OPTIONS__" not in script and "__FIELD_RULES__" not in script,
                            "unbound installation form")
                    preinst = root / "preinst"
                    preinst.write_bytes(files["scripts/preinst"][0])
                    subprocess.run(
                        [sys.executable, ".github/scripts/wizard-ci.py", preinst],
                        input=script, text=True, check=True,
                    )


def check_removal(package, channel, files):
    form = package.src_dir / "wizard/install.toml"
    if not form.exists():
        return
    translations = tomllib.loads(form.read_text()).get("reinstall")
    if not translations:
        return
    prefix = "WIZARD_UIFILES/uninstall_uifile"
    script, mode = files[prefix + ".sh"]
    require(mode == 0o755 and files[prefix + "_krn.sh"] == (script, mode), "removal pair")
    root = f"/var/packages/{channel.id}/shares"
    text = script.decode()
    require(text.count(root) == 1 and "@REINSTALL_" not in text, "removal placeholders")
    # Only render the informational form against a disposable directory, never DSM hooks.
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        shares = base / "shares"
        log = base / "result"
        fixture = text.replace(root, str(shares))
        for case in ("missing", "empty", "single", "multiple"):
            if case == "empty":
                shares.mkdir()
            if case == "single":
                target = base / "volume & data"
                target.mkdir()
                (shares / "original").symlink_to(target)
            if case == "multiple":
                (shares / "other").mkdir()
            for lang, key in (("enu", "en"), ("krn", "ko")):
                env = {"SYNOPKG_DSM_LANGUAGE": lang, "SYNOPKG_TEMP_LOGFILE": str(log)}
                log.unlink(missing_ok=True)
                subprocess.run(["/bin/sh", "-s"], input=fixture, text=True, env=env, check=True)
                (page,) = json.loads(log.read_text())
                lines = [item["desc"] for item in page["items"]]
                require(lines[-1] == html.escape(translations[key]), "incorrect reinstall advice")
                if case == "single":
                    require(html.escape(str(target)) in lines[1], "missing retained path")
                    require(lines[2].endswith("original"), "missing share name")
                else:
                    warning = "확인하지 못했습니다" if key == "ko" else "Could not identify"
                    require(len(lines) == 3 and warning in lines[1], f"missing warning: {case}")


def check_release_notes(package):
    channel = package.channels["stable"]
    with tempfile.TemporaryDirectory(prefix="release-notes-ci-") as directory:
        dist = Path(directory)
        for arch in package.arches:
            (dist / spk_filename(package, channel, arch)).write_bytes(arch.encode())

        def notes(*options):
            output = io.StringIO()
            args = ["release-notes", package.name, "--channel", "stable", "--dist", directory]
            with redirect_stdout(output):
                require(cli.main([*args, *options]) == 0, "release notes generation failed")
            return output.getvalue()

        full = notes()
        summary = notes("--split-provenance")
        asset = dist / f"{channel.release_tag}-provenance.md"
        details = asset.read_text(encoding="utf-8")
        require(asset.name in summary, "missing provenance asset name")
        digest = hashlib.sha256(asset.read_bytes()).hexdigest()
        require(digest in summary, "wrong provenance digest")
        prefix, separator, suffix = full.partition(details)
        require(separator and suffix.startswith("\n### SPK SHA-256"), "incomplete upstream data")
        require(summary.startswith(prefix), "release summary changed the installation guidance")
        require(len(summary.encode()) < 16 * 1024, "oversized release summary")
        require("### PostgreSQL 런타임" not in summary, "runtime tables still in the summary")
        require(
            summary.split("### SPK SHA-256")[1] == full.split("### SPK SHA-256")[1],
            "SPK checksums or build instructions changed",
        )
        for version in package.upstream.runtime_versions:
            require(f"### PostgreSQL 런타임 {version}\n" in details, "missing runtime")


def check_rustfs_setup():
    src = Path("packages/rustfs/src").resolve()
    forms, _ = wizard.render_wizards(src / "wizard")
    require(set(forms) == {"install_uifile", "install_uifile_krn"}, "RustFS translations")
    script = src / "scripts/start-stop-status"
    expanded = service.expand_script(script, script.read_text())
    subprocess.run(
        ["shellcheck", "-s", "sh", "-x", "-P", ".", "-"],
        cwd=script.parent,
        input=expanded,
        text=True,
        check=True,
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        share = root / "shares/ci"
        scripts = root / "scripts"
        scripts.mkdir()
        common = (src / "scripts/common").read_text()
        require(common.count("/var/packages/@PKG_ID@") == 1, "unexpected RustFS root")
        (scripts / "common").write_text(common.replace("/var/packages/@PKG_ID@", str(root)))
        shutil.copyfile(src / "scripts/postinst", scripts / "postinst")
        keys = dict(wizard_access_key="fixture", wizard_secret_key="X" * 32)

        def install(mode, expected, **settings):
            env = dict(wizard_install_mode=mode, wizard_api_port="9000", wizard_console_port="9001")
            result = subprocess.run(
                ["/bin/sh", scripts / "postinst"], env=env | settings, capture_output=True
            )
            require(result.returncode == expected, f"RustFS {mode}: {result.stderr!r}")
            require(b"X" * 32 not in result.stdout + result.stderr, "credential disclosure")
            return result.stderr

        for state in ("missing", "empty"):
            if state == "empty":
                share.parent.mkdir()
            before = set(root.rglob("*"))
            error = install("fresh", 1, **keys)
            require(
                f"expected one writable RustFS shared folder under {share.parent}".encode()
                in error,
                f"RustFS {state} shares: {error!r}",
            )
            require(set(root.rglob("*")) == before, f"RustFS wrote files with {state} shares")

        share.mkdir()
        install("fresh", 1)
        install("fresh", 1, **keys, wizard_api_port="9001")
        metadata = share / "@eaDir"
        metadata.symlink_to(root, target_is_directory=True)
        install("fresh", 1, **keys)
        metadata.unlink()
        metadata.touch()
        install("fresh", 1, **keys)
        metadata.unlink()
        metadata.mkdir()
        marker = metadata / "fixture"
        marker.write_bytes(b"keep")
        for extra in ("object", ".hidden", "@other"):
            (share / extra).touch()
            install("fresh", 1, **keys)
            (share / extra).unlink()
        install("fresh", 0, **keys)
        require(marker.read_bytes() == b"keep", "DSM metadata changed")
        data = share / "rustfs"
        original = {f: f.read_bytes() for f in data.iterdir() if f.is_file()}
        install("fresh", 1, **keys)
        install("reuse", 1)
        # Exercise the real preflight against a synthetic Linux listener table.
        (root / "var").mkdir()
        binary = root / "target/usr/bin/rustfs"
        binary.parent.mkdir(parents=True)
        binary.symlink_to("/bin/false")
        table = root / "tcp"
        table.write_text("sl local_address remote_address st\n0: 0100007F:2328 00000000:0000 0A\n")
        starter = scripts / "start-stop-status"
        starter.write_text(script.read_text().replace("/proc/net/tcp", str(table)) + "\nstart\n")
        for folder, error in (
            ("first", b"first-start marker"),
            ("objects", b"empty writable volume"),
        ):
            nested = data / folder / "@eaDir"
            nested.mkdir()
            blocked = subprocess.run(["/bin/sh", starter], capture_output=True, timeout=5)
            require(blocked.returncode != 0 and error in blocked.stderr, "nested metadata accepted")
            nested.rmdir()
        attempt = subprocess.run(["/bin/sh", starter], capture_output=True, timeout=5)
        require(attempt.returncode != 0 and b"port 9000 is in use" in attempt.stderr,
                "RustFS missed the port conflict")
        require((data / "first").is_dir() and not (data / "initializing").exists(),
                "RustFS preflight consumed initialization")
        (data / "initializing").mkdir()
        (data / "first").rmdir()
        install("reuse", 1)
        meta = data / "objects/.rustfs.sys"
        meta.mkdir()
        fmt = meta / "format.json"
        fmt.write_text("{}")
        install("reuse", 0)
        install("reuse", 1, **keys)
        fmt.rename(meta / "saved")
        fmt.symlink_to("saved")
        install("reuse", 1)
        require(all(f.read_bytes() == value for f, value in original.items()), "settings changed")


def check_zip():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        artifact = root / "fixture.zip"
        dest = root / "binary"
        link = zipfile.ZipInfo("server")
        link.external_attr = 0o120777 << 16
        for entries in (
            [("other", b"x")],
            [("server", b"")],
            [(link, b"target")],
            [("server", b"x"), ("server", b"y")],
            [("server", b"x"), ("../other", b"y")],
            [("server", b"x"), ("/other", b"y")],
        ):
            with warnings.catch_warnings(), zipfile.ZipFile(artifact, "w") as archive:
                warnings.filterwarnings("ignore", "Duplicate name:", UserWarning)
                for name, content in entries:
                    archive.writestr(name, content)
            try:
                assemble._decompress(artifact, "zip", dest, "server")
            except assemble.AssembleError:
                require(not dest.exists(), "invalid ZIP wrote a binary")
            else:
                raise AssertionError("accepted invalid ZIP")
        with zipfile.ZipFile(artifact, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("server", b"executable")
            archive.writestr("LICENSE", b"notice")
        assemble._decompress(artifact, "zip", dest, "server")
        require(dest.read_bytes() == b"executable", "wrong ZIP member")
        require(not (root / "LICENSE").exists(), "unexpected ZIP output")


def check_service_view(package, channel, files):
    if package.name not in {
        "rustfs", "grafana", "beszel", "gatus", "miniflux", "ntfy", "victoriametrics"
    }:
        return
    prefix = "payload/app/"
    app_id = "com.scripton.packages." + channel.id
    config = json.loads(files[prefix + "config"][0])[".url"][app_id]
    require(config["allUsers"] is False, "manager must be admin-only")
    require("manager.html" in config["url"], "missing service view")
    source, mode = files[prefix + "manager.cgi"]
    require(mode == 0o755, "service view handler must be executable")
    scope = {"__name__": "fixture"}
    exec(compile(source, "manager.cgi", "exec"), scope)
    require(scope["handle"]() == {"ok": False}, "anonymous service view")
    subprocess.run(["node", "--check"], input=files[prefix + "manager.js"][0], check=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        scope["ROOT"] = root
        scope["process_status"] = lambda: "unknown"
        require(scope["snapshot"]()["error"] == "storage", "missing share")
        directory = root / "shares/ci" / scope["PROFILE"]["directory"]
        directory.mkdir(parents=True)
        if package.name == "rustfs":
            require(scope["snapshot"]()["error"] == "ports", "missing ports")
            (directory / "ports").write_text("9900 9901\n")
        scope["response"] = lambda *_: require(False, "probe on stopped or unknown process")
        require(scope["snapshot"]()["process"] == "unknown", "lost unknown state")
        scope["process_status"] = lambda: "stopped"
        require(scope["snapshot"]()["process"] == "stopped", "lost stopped state")
        scope["process_status"] = lambda: "running"
        scope["response"] = lambda *_: 200
        result = scope["snapshot"]()
        require(result["storage"] and result["endpoints"], "missing active status")
        if package.name == "rustfs":
            require([e["port"] for e in result["endpoints"]] == [9900, 9901], "stale ports")


def check_grades(package, attested):
    require(
        package.verification_grade == "B" and package.dsm_support == "community", "RustFS grades"
    )
    require(
        attested.verification_grade == "A" and attested.dsm_support == "community",
        "independent grades",
    )
    official = replace(package, dsm_support_url="https://example.org/dsm")
    require(
        official.verification_grade == "B" and official.dsm_support == "official",
        "support changed verification",
    )
    lock = upstream.read_lock(package)
    version, arch = upstream.required_artifacts(package)[0]
    (entry,) = lock[version][arch]
    for changed in (
        replace(entry, sha256="0" * 64),
        replace(entry, signed_by=entry.signed_by.removeprefix("unsigned:B:")),
    ):
        require(
            upstream.entry_problems(package, version, arch, (changed,)),
            "accepted mismatched B lock",
        )
    newer = version + ".1"
    (proposal,) = updates.plan(package, [newer])
    require(proposal.review_candidate == newer and not proposal.patch, "automatic B update")
    rejected(lambda: updates.apply_version(package, "stable", newer), "approvals")


def main():
    check_rustfs_setup()
    check_zip()
    packages = discover_packages(Path.cwd())
    by_name = {pkg.name: pkg for pkg in packages}
    forgejo = by_name["forgejo"]
    postgres = by_name["postgresql"]
    check_grades(by_name["rustfs"], by_name["beszel"])
    check_release_notes(postgres)
    require(policy.pkg_deps(forgejo.dependencies) == b"[Git]\n", "optional service forced")
    require(not policy.pkg_deps(by_name["miniflux"].dependencies), "manual DB blocked")
    require(
        policy.pkg_deps((policy.Dependency("runtime", "tool", True, False, "2.3-1"),))
        == b"[runtime]\npkg_min_ver=2.3-1\n",
        "minimum package version lost",
    )
    missing = policy.Dependency("missing", "service", True, False)
    rejected(lambda: policy.graph([replace(postgres, dependencies=(missing,))]), "missing provider")
    standalone = replace(forgejo, dependencies=())
    provider = forgejo.channels["lts"]
    required = replace(missing, package=provider.id, minimum=provider.spk_version)
    consumer = replace(postgres, dependencies=(required,))
    require(
        policy.graph([consumer, standalone])[postgres.name] == {forgejo.name},
        "provider at minimum version rejected",
    )
    next_revision = replace(provider, revision=provider.revision + 1).spk_version
    newer = replace(consumer, dependencies=(replace(required, minimum=next_revision),))
    rejected(lambda: policy.graph([newer, standalone]), f"needs {next_revision} or later")
    reverse = replace(missing, package=forgejo.channels["lts"].id)
    cycle = [replace(p, dependencies=(reverse,)) if p is postgres else p for p in packages]
    rejected(lambda: policy.graph(cycle), "dependency cycle")
    require(not impact.plan(packages, ["docs/overview.md"])["packages"], "documentation scope")
    require(
        set(impact.plan(packages, ["src/spkbuild/manifest.py"])["packages"]) == set(by_name),
        "builder scope",
    )
    pg_scope = impact.plan(packages, ["packages/postgresql/package.toml"])
    require({"forgejo", "miniflux", "valkey"} <= set(pg_scope["packages"]), "lost dependants")
    rejected(lambda: policy.upgrade_plan(forgejo, "lts", "1.0.0-1"), "major change")
    target = forgejo.channels["lts"]
    same = policy.upgrade_plan(forgejo, "lts", target.spk_version)
    require(same["schema_check"] == "unknown", "unobserved schemas")

    def plan(config, data):
        return policy.upgrade_plan(
            forgejo, "lts", target.spk_version, config_schema=config, data_schema=data
        )

    config, data = forgejo.lifecycle.config_schema, forgejo.lifecycle.data_schema
    require(plan(config, data)["schema_check"] == "matched", "matching schemas")
    rejected(lambda: plan(config, None), "provide both")
    rejected(lambda: plan(0, data), "invalid installed")
    rejected(lambda: plan(config + 1, data), "config schema migration")
    rejected(lambda: plan(config, data + 1), "data schema migration")
    changed = replace(forgejo, lifecycle=replace(forgejo.lifecycle, data_schema=data + 1))
    rejected(
        lambda: policy.upgrade_plan(
            changed, "lts", target.spk_version, config_schema=config, data_schema=data
        ),
        "data schema migration",
    )
    route = replace(
        forgejo.lifecycle,
        config_schema=2,
        data_schema=2,
        migrations=(("settings", "config"), ("storage", "data")),
    )

    def resume(c, d):
        return policy.upgrade_plan(
            replace(forgejo, lifecycle=route),
            "lts",
            target.spk_version,
            config_schema=c,
            data_schema=d,
        )

    first = resume(1, 1)
    require(
        first["require_upgrade_backup"] and first["action"] == "migrate", "migration preconditions"
    )
    require([s["id"] for s in first["schema_steps"]] == ["settings", "storage"], "migration order")
    require(resume(2, 1)["schema_steps"] == first["schema_steps"][1:], "resume from checkpoint")
    require(resume(2, 2)["schema_steps"] == [], "replayed completed migration")
    rejected(lambda: resume(1, 2), "schema migration")
    rejected(lambda: resume(None, None), "provide both")
    require(same["action"] == "unchanged", "same-version planning")
    check_service_lifecycle(by_name["gatus"])
    for package in packages:
        for channel in package.channels.values():
            files = render_templates(package, channel, package.arches[0])
            check_install_forms(files)
            check_removal(package, channel, files)
            check_service_view(package, channel, files)
            script = files["scripts/start-stop-status"][0]
            if (package.src_dir / "scripts/start-stop-status").read_text().find("# spkbuild:") >= 0:
                require(b"# spkbuild:" not in script, "unexpanded lifecycle")
                subprocess.run(
                    ["shellcheck", "-s", "sh", "-x", "-P", ".", "-"],
                    cwd=package.src_dir / "scripts",
                    input=script,
                    check=True,
                )


if __name__ == "__main__":
    main()
