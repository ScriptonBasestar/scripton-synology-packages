"""Inspect built DSM packages without unpacking or running installer scripts."""

import argparse
import configparser
import hashlib
import json
import re
import sys
import tarfile
from pathlib import Path, PurePosixPath

from spkbuild import assemble, deb, elf, manifest, scenarios

PASSWORDS = {
    "rustfs": {"access_key": (3, 20), "secret_key": (20, 64)},
    "beszel": {"admin_password": (12, 72)},
    "ntfy": {"admin_password": (12, 72)},
    "grafana": {"admin_password": (12, 64)},
    "victoriametrics": {"metrics_password": (12, 72)},
    "zot": {"registry_hash": (60, 60)},
    "miniflux": {"admin_password": (12, 72), "db_password": (None, None)},
}
FIELDS = {
    "rustfs": {"api_port", "console_port"},
    "beszel": {"admin_email"},
    "ntfy": {"admin_username"},
    "zot": {"registry_username"},
    "miniflux": {"admin_username", "db_mode", "pg_instance", "db_name", "db_port"},
}
MACHINES = {"x86_64": 62, "aarch64": 183}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def wizard(data):
    """Compare the functional fields, ignoring only translated labels and messages."""
    fields = {}
    for step in json.loads(data):
        for item in step["items"]:
            for field in item.get("subitems", []):
                key = field["key"]
                require(key.startswith("wizard_"), "invalid wizard field")
                key = key.removeprefix("wizard_")
                require(key not in fields, f"duplicate wizard field {key}")
                validator = field.get("validator", {}).copy()
                if "regex" in validator:
                    validator["regex"] = validator["regex"]["expr"]
                fields[key] = (
                    item["type"],
                    field.get("defaultValue"),
                    field.get("editable"),
                    [option[0] for option in field.get("store", [])],
                    validator,
                )
    return fields


def check_wizards(name, channel, files):
    path = "WIZARD_UIFILES/install_options"
    entry = "WIZARD_UIFILES/install_uifile"
    require(files[entry + ".sh"] == files[entry + "_krn.sh"], "inconsistent entry scripts")
    require(entry not in files and entry + "_krn" not in files, "ambiguous installation wizard")
    require(b"__FIELD_RULES__" not in files["WIZARD_UIFILES/install_form.js"], "unbound rules")
    removal = "WIZARD_UIFILES/uninstall_uifile"
    if name in {
        "beszel",
        "gatus",
        "grafana",
        "kopia",
        "rustfs",
        "miniflux",
        "ntfy",
        "victoriametrics",
        "zot",
    }:
        require(
            files[removal + ".sh"] == files[removal + "_krn.sh"],
            f"{name}: inconsistent removal scripts",
        )
    fields = wizard(files[path])
    require(fields == wizard(files[path + "_krn"]), "inconsistent installation wizards")
    passwords = PASSWORDS.get(name, {})
    expected = {"share_name", *passwords, *FIELDS.get(name, set())}
    if passwords:
        expected.add("install_mode")
    require(fields.keys() == expected, "unexpected wizard fields")
    share = fields["share_name"]
    require(
        share[:2] == ("textfield", channel.id) and share[4]["allowBlank"] is False,
        "invalid dedicated share selection",
    )
    for key, default, choices in (
        ("install_mode", "fresh", ["fresh", "reuse"]),
        ("db_mode", "manual", ["manual", "auto"]),
    ):
        if key in fields:
            field = fields[key]
            require(
                field[:4] == ("combobox", default, False, choices)
                and field[4]["allowBlank"] is False,
                f"invalid {key} choices",
            )
    for key, limits in passwords.items():
        field = fields[key]
        validator = field[4]
        if key in {"admin_password", "metrics_password", "db_password"}:
            expr = validator["regex"]
            require(expr.startswith("/") and expr.endswith("/"), "missing password expression")
            rule = re.compile(expr[1:-1])
            require(rule.fullmatch(""), "reuse must accept an empty credential")
            for code in range(129):
                allowed = 33 <= code <= 126 and not (key == "db_password" and code in (39, 92))
                require(bool(rule.fullmatch(chr(code))) == allowed, f"{name}: {key} byte {code}")
        require(
            field[:2] == ("password", None)
            and validator["allowBlank"] is True
            and (validator.get("minLength"), validator.get("maxLength")) == limits,
            f"invalid credential field {key}",
        )
    if name == "rustfs":
        for key, port in (("api_port", "http"), ("console_port", "console")):
            require(
                fields[key][:2] == ("textfield", str(channel.ports[port])), "RustFS port default"
            )
    if name == "beszel":
        email = fields["admin_email"]
        require(
            email[:2] == ("textfield", None) and email[4]["allowBlank"] is True,
            "invalid Beszel administrator email field",
        )
    if name == "miniflux":
        require(
            fields["pg_instance"][1] == "primary"
            and fields["db_name"][1] == "miniflux"
            and fields["db_port"][1] == "5433",
            "invalid PostgreSQL defaults",
        )
    return fields


def check_config(name, channel, files, payload, arch, cases):
    """Check persistence and access defaults that matter on fresh install and reuse."""
    if name == "kopia":
        require(
            channel.mode == "cli"
            and not channel.ports
            and payload["bin/kopia"].mode == 0o755
            and payload["bin/kopia-state"].mode == 0o644,
            "Kopia must be a port-free CLI with an executable command and a sourced state file",
        )
        return
    require(channel.mode == "service", "service must be startable")
    port = str(channel.ports["http"])
    endpoint = f"http://127.0.0.1:{port}{cases.health_path}"
    service = files["scripts/start-stop-status"].decode()
    if name == "rustfs":
        endpoint = f"http://127.0.0.1:$api{cases.health_path}"
        require(
            'RUSTFS_ADDRESS="127.0.0.1:$api"' in service
            and 'RUSTFS_CONSOLE_ADDRESS="127.0.0.1:$ui"' in service
            and 'RUSTFS_ACCESS_KEY_FILE="$data/access"' in service
            and 'RUSTFS_SECRET_KEY_FILE="$data/secret"' in service
            and "http://127.0.0.1:$ui/rustfs/console/health" in service,
            "invalid RustFS bind addresses, credentials or console health probe",
        )
    require(
        any(f"{quote}{endpoint}{quote}" in service for quote in ("'", '"')),
        "service does not probe its declared health endpoint",
    )
    if cases.health_status is not None:
        require(
            f'[ "$code" = {cases.health_status} ]' in service,
            "service does not check the declared HTTP status",
        )
    if name == "ntfy":
        # The template uses only flat YAML scalars. Reject ambiguous or duplicate keys.
        values = {}
        for line in files["share/server.yml"].decode().splitlines():
            key, value = line.split(": ", 1)
            require(key not in values, "duplicate ntfy configuration field")
            values[key] = json.loads(value)
        require(
            values["listen-http"] == f"127.0.0.1:{port}"
            and values["auth-file"] == "user.db"
            and values["cache-file"] == "cache.db"
            and values["auth-default-access"] == "deny-all"
            and values["enable-login"] is True
            and values["require-login"] is True
            and values["enable-signup"] is False,
            "invalid ntfy authentication, storage or listener",
        )
    elif name == "beszel":
        require(
            payload["lib/bootstrap.py"].size > 0
            and "check_state install" in files["scripts/postinst"].decode()
            and "check_state reuse" in service
            and re.findall(r'--http\s+"([^"]+)"', service) == [f"127.0.0.1:{port}"]
            and f"http://127.0.0.1:{port}/api/beszel/first-run" in service
            and '{"firstRun":false}' in service,
            "invalid Beszel setup, listener or registration guard",
        )
    elif name == "gatus":
        # The initial config is embedded in the installer, not a separate payload file.
        match = re.search(r"<<'CONFIG'\n(.*?)\nCONFIG\n", files["scripts/postinst"].decode(), re.S)
        require(match, "missing initial Gatus configuration")
        config = match.group(1)
        for key, value in {
            "address": "127.0.0.1",
            "port": port,
            "type": "sqlite",
            "path": "history.db",
            "url": endpoint,
        }.items():
            values = re.findall(rf"^ +{key}: +(.+)$", config, re.M)
            require(values == [value], f"invalid initial Gatus {key}")
    elif name == "zot":
        config = json.loads(files["share/config.json"])
        http = config["http"]
        require(
            http["address"] == "127.0.0.1"
            and http["port"] == port
            and http["auth"]["htpasswd"]["path"] == "htpasswd"
            and config["storage"]["rootDirectory"] == "registry",
            "invalid Zot authentication, storage or listener",
        )
    elif name == "grafana":
        config = configparser.ConfigParser(interpolation=None)
        config.read_string(files["share/grafana.ini"].decode())
        require(
            config["server"]["http_addr"] == "127.0.0.1"
            and config["server"]["http_port"] == port
            and config["database"]["type"] == "sqlite3"
            and config["database"]["path"] == "grafana.db"
            and config.getboolean("security", "disable_initial_admin_creation")
            and not config.getboolean("auth.anonymous", "enabled")
            and not config.getboolean("users", "allow_sign_up")
            and not config.getboolean("snapshots", "external_enabled"),
            "invalid Grafana authentication, storage or listener",
        )
        home = "usr/share/grafana/"
        for path in ("conf/defaults.ini", "NOTICE.md", "LICENSE"):
            require(payload[home + path].size > 0, f"empty Grafana {path}")
        for folder in ("public/", "data/plugins-bundled/"):
            require(any(p.startswith(home + folder) for p in payload), f"missing {folder}")
    elif name == "victoriametrics":
        libraries = [
            f"{root}/{assemble.MULTIARCH[arch]}/libzstd.so.1" for root in ("usr/lib", "lib")
        ]
        require(any(path in payload for path in libraries), "missing private libzstd")
        for package in ("victoria-metrics", "libzstd1"):
            require(payload[f"usr/share/doc/{package}/copyright"].size > 0, "missing notice")
    elif name == "miniflux":
        require(payload["lib/pg_request.py"].size > 0, "missing PostgreSQL issuer client")


def members(archive, *, links=False):
    result = {}
    for entry in archive:
        name = entry.name
        require(name and all(p not in ("", ".", "..") for p in name.split("/")), "unsafe path")
        require(name not in result, f"duplicate archive path {name}")
        require(not entry.uid and not entry.gid, f"invalid archive owner for {name}")
        require(
            (entry.isdir() and entry.mode == 0o755)
            or (entry.isfile() and entry.mode in (0o644, 0o755))
            or (links and entry.issym() and entry.mode == 0o777),
            f"invalid archive type or mode for {name}",
        )
        result[name] = entry
    for name in result:
        for parent in PurePosixPath(name).parents:
            if str(parent) != ".":
                require(result[str(parent)].isdir(), f"invalid parent directory for {name}")
    return {name: entry for name, entry in result.items() if not entry.isdir()}


def verify_templates(archive, entries, templates):
    files = {}
    for name in sorted(templates, key=lambda key: entries[key].offset_data):
        data, mode = templates[name]
        entry = entries[name]
        require(entry.isfile() and entry.mode == mode, f"invalid mode for {name}")
        files[name] = archive.extractfile(entry).read()
        require(files[name] == data, f"stale or altered template {name}")
    return files


def check_apt_payload(upstream, tar, payload, inner, files):
    patterns = upstream.payload
    if upstream.license_from_package:
        notice = f"usr/share/doc/{upstream.license_from_package}/copyright"
        patterns = (*patterns, notice)
        require(
            payload[notice].isfile()
            and tar.extractfile(payload[notice]).read() == files["LICENSE"],
            "missing or inconsistent packaged license",
        )
    for name in payload.keys() - inner.keys():
        relative = PurePosixPath(name)
        require(
            any(relative.full_match(pattern) for pattern in patterns)
            and not any(relative.full_match(pattern) for pattern in upstream.exclude_payload),
            f"unexpected upstream file {name}",
        )
    for pattern in upstream.payload:
        require(
            any(PurePosixPath(name).full_match(pattern) for name in payload)
            or pattern.startswith(("lib/", "usr/lib/")),
            f"missing upstream selection {pattern}",
        )


def check_spk(path, package, channel, arch, cases):
    require(path.is_file() and not path.is_symlink(), "missing or linked SPK")
    rendered = assemble.render_templates(package, channel, arch)
    outer = {p: v for p, v in rendered.items() if not p.startswith("payload/")}
    inner = {p.removeprefix("payload/"): v for p, v in rendered.items() if p.startswith("payload/")}
    icons = assemble.icon_paths(package)
    outer["PACKAGE_ICON.PNG"] = (icons[64].read_bytes(), 0o644)
    outer["PACKAGE_ICON_256.PNG"] = (icons[256].read_bytes(), 0o644)
    outer["LICENSE"] = (package.license_path.read_bytes(), 0o644)
    for size, icon in icons.items():
        inner[f"app/images/{channel.id}-{size}.png"] = (icon.read_bytes(), 0o644)
    with tarfile.open(path, "r:") as spk:
        entries = members(spk)
        require(entries.keys() == outer.keys() | {"INFO", "package.tgz"}, "unexpected SPK layout")
        files = verify_templates(spk, entries, outer)
        for name in ("INFO", "package.tgz"):
            require(entries[name].mode == 0o644, f"invalid {name} mode")
        info = spk.extractfile(entries["INFO"]).read()
        stream = spk.extractfile(entries["package.tgz"])
        checksum = hashlib.file_digest(stream, "md5").hexdigest()
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:gz") as tar:
            payload = members(tar, links=True)
            files.update(verify_templates(tar, payload, inner))
            for name in cases.programs:
                program = payload[name]
                require(program.isfile() and program.mode == 0o755, f"missing executable {name}")
                binary = elf.parse_elf(tar.extractfile(program).read())
                require(binary.machine == MACHINES[arch], f"wrong executable architecture: {name}")
            if package.name == "ffmpeg":
                require(
                    set(cases.programs) == {"usr/bin/ffmpeg", "usr/bin/ffprobe"},
                    "expected FFmpeg and FFprobe executables",
                )
                for tool in ("ffmpeg", "ffprobe"):
                    wrapper = f"bin/{tool}"
                    command = f'exec "/var/packages/{channel.id}/target/usr/bin/{tool}" "$@"'
                    require(
                        payload[wrapper].mode == 0o755
                        and files[wrapper].decode().splitlines()[-1] == command,
                        f"invalid {tool} wrapper",
                    )
            links = {
                p: deb.Member(deb.Symlink(m.linkname), m.mode, "")
                for p, m in payload.items()
                if m.issym()
            }
            targets = set(payload)
            targets.update(
                str(parent) for name in payload for parent in PurePosixPath(name).parents
            )
            for name in links:
                require(deb.resolve(links, targets, name), f"invalid symlink {name}")
            upstream = package.upstream
            if isinstance(upstream, manifest.AptUpstream):
                check_apt_payload(upstream, tar, payload, inner, files)
            else:
                require(
                    upstream.install_as == cases.programs[0]
                    and payload.keys() - inner.keys() == {upstream.install_as}
                    and not binary.needed,
                    "expected one static release executable",
                )
            size = sum(m.size for m in payload.values())
        expected = assemble.info_file(
            package, channel, arch, checksum, (size + 1023) // 1024, entries["INFO"].mtime
        )
        require(info == expected, "INFO, payload checksum or extract size mismatch")
    require(
        json.loads(files["conf/privilege"])
        == {"defaults": {"run-as": "package"}, "username": channel.id, "groupname": channel.id},
        "invalid package identity",
    )
    if package.name == "ffmpeg":
        require(channel.mode == "cli" and not channel.ports, "expected a port-free CLI")
        require("conf/resource" not in files, "FFmpeg must not request DSM resources")
        require(not any(p.startswith("WIZARD_UIFILES/") for p in files), "unexpected wizard")
        return {}
    require(
        json.loads(files["conf/resource"])
        == {
            "data-share": {
                "shares": [{"name": "{{wizard_share_name}}", "permission": {"rw": [channel.id]}}]
            }
        },
        "invalid shared folder permissions",
    )
    check_config(package.name, channel, files, payload, arch, cases)
    return check_wizards(package.name, channel, files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("packages", nargs="*", metavar="PACKAGE")
    args = parser.parse_args()
    try:
        packages = (
            [manifest.find_package(Path.cwd(), name) for name in args.packages]
            if args.packages
            else manifest.discover_packages(Path.cwd())
        )
        selected = [(pkg, scenarios.load_scenarios(pkg)) for pkg in packages]
    except manifest.ManifestError as error:
        parser.error(str(error))
    for package, cases in selected:
        name = package.name
        if cases.suite != "archive":
            if args.packages:
                parser.error(f"{name} requires stack-integration")
            continue
        require(set(package.arches) == MACHINES.keys(), f"{name}: expected both architectures")
        for channel in package.channels.values():
            fields = None
            for arch in package.arches:
                path = args.directory / assemble.spk_filename(package, channel, arch)
                try:
                    current = check_spk(path, package, channel, arch, cases)
                    require(fields is None or current == fields, "wizard differs by architecture")
                    fields = current
                except (
                    OSError,
                    ValueError,
                    KeyError,
                    TypeError,
                    tarfile.TarError,
                    configparser.Error,
                    elf.ElfError,
                ) as error:
                    sys.exit(f"{path}: {error}")
                print(f"{path}: static SPK checks passed")


if __name__ == "__main__":
    main()
