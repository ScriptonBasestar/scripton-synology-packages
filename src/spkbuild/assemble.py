"""Assemble a DSM 7 .spk from a package manifest, its src/ tree and an upstream artifact.

Package source layout (packages/<name>/src):
  scripts/   -> SPK scripts/           (templates, mode 0755)
  conf/      -> SPK conf/              (templates; privilege, resource)
  wizard/    -> SPK WIZARD_UIFILES/    (templates)
  payload/   -> package.tgz            (templates; executable bit preserved)
  icons/     -> PACKAGE_ICON*.PNG and package.tgz app/images/ (binary)

Generated: INFO, package.tgz app/config (DSM shortcut or management screen) and
app/<id>.sc (firewall, only when conf/resource declares port-config).
Every template must be UTF-8; @KEY@ placeholders must all resolve or the build fails.
"""

from __future__ import annotations

import gzip
import hashlib
import html
import io
import json
import lzma
import re
import shutil
import stat
import tarfile
import time
import zipfile
import zlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from string import Template

from .deb import DebError, Symlink, read_debs
from .elf import ElfError, load_problems
from .manifest import AptUpstream, Channel, Package
from .policy import pkg_deps
from .service import expand_script
from .service_ui import GUIDES, profile
from .wizard import render_install_helpers, render_wizards

# A file to put into package.tgz: path, content (inline, on disk or a link), mode.
PayloadItem = tuple[str, bytes | Path | Symlink, int]

# Debian's library directory name per DSM arch.
MULTIARCH = {"x86_64": "x86_64-linux-gnu", "aarch64": "aarch64-linux-gnu"}
ICON_SIZES = (16, 24, 32, 48, 64, 72, 256)
TEMPLATE_DIRS = {"scripts": "scripts", "conf": "conf", "wizard": "WIZARD_UIFILES"}
REQUIRED_SCRIPTS = (
    "preinst",
    "postinst",
    "preuninst",
    "postuninst",
    "preupgrade",
    "postupgrade",
    "start-stop-status",
)
_PLACEHOLDER_RE = re.compile(r"@([A-Z][A-Z0-9_]*)@")
_DSM_UI_DIR = "app"


class AssembleError(Exception):
    """The package source tree cannot be assembled into an SPK."""


@dataclass(frozen=True)
class BuildResult:
    path: Path
    spk_name: str


def _library_dirs(up: AptUpstream, arch: str) -> tuple[str, ...]:
    multiarch = MULTIARCH[arch]
    base = f"usr/lib/{multiarch}"
    return (base, f"lib/{multiarch}", *(f"{base}/{name}" for name in up.library_subdirs))


def template_values(pkg: Package, ch: Channel, arch: str) -> dict[str, str]:
    values = {
        "MULTIARCH": MULTIARCH[arch],
        "PKG_ID": ch.id,
        "PKG_NAME": pkg.name,
        "DISPLAYNAME": ch.displayname,
        "UPSTREAM_VERSION": ch.version,
        "SPK_VERSION": ch.spk_version,
    }
    if pkg.lifecycle and pkg.lifecycle.upgrade == "same-major":
        values["UPGRADE_MAJOR"] = ch.version.split(".")[0]
    if isinstance(pkg.upstream, AptUpstream):
        values["APT_LIBRARY_PATH"] = ":".join(
            f"/var/packages/{ch.id}/target/{directory}"
            for directory in _library_dirs(pkg.upstream, arch)
        )
    if isinstance(pkg.upstream, AptUpstream) and pkg.upstream.runtime_versions:
        values["PG_RUNTIME_VERSIONS"] = " ".join(pkg.upstream.runtime_versions)
    if ch.admin_port is not None:
        values["ADMIN_PORT"] = str(ch.ports[ch.admin_port])
    values.update({f"PORT_{name.upper()}": str(port) for name, port in ch.ports.items()})
    clashes = sorted(set(values) & set(ch.vars))
    if clashes:
        raise AssembleError(f"{pkg.name}/{ch.name}: vars override built-ins: {', '.join(clashes)}")
    values.update(ch.vars)
    return values


def render(text: str, values: dict[str, str], origin: str) -> str:
    unknown = sorted({m for m in _PLACEHOLDER_RE.findall(text) if m not in values})
    if unknown:
        raise AssembleError(f"{origin}: unresolved placeholder(s) {', '.join(unknown)}")
    return _PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], text)


def _read_template(path: Path, values: dict[str, str], src_root: Path) -> bytes:
    origin = str(path.relative_to(src_root.parent))
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise AssembleError(f"{origin}: templates must be UTF-8 text") from exc
    if path == src_root / "scripts/start-stop-status":
        try:
            text = expand_script(path, text)
        except ValueError as exc:
            raise AssembleError(str(exc)) from exc
    return render(text, values, origin).encode("utf-8")


def _files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.rglob("*") if p.is_file())


def _include_service_ui(pkg: Package, ch: Channel, rendered: dict[str, tuple[bytes, int]]) -> None:
    guide = GUIDES.get(pkg.name)
    if guide is None:
        return
    source = pkg.root.parent.parent / "shared" / "service-ui"
    values = {
        "PKG_ID": ch.id,
        "DISPLAYNAME": ch.displayname,
        "SPK_VERSION": ch.spk_version,
        "PROFILE": ascii(profile(pkg, ch)),
        "FIRST_USE": html.escape(guide.first_use),
        "RECOVERY": html.escape(guide.recovery),
        "GRADE": html.escape(pkg.grade_label),
        "UNVERIFIED": html.escape(", ".join(pkg.unverified_arches) or "없음"),
    }
    for name in ("config", "manager-body.html", "manager.js", "manager.cgi"):
        key = f"payload/app/{name}"
        path = source / name
        if key in rendered:
            raise AssembleError(f"{pkg.name}: shared service manager conflicts with {key}")
        text = render(path.read_text(encoding="utf-8"), values, str(path))
        if name == "config":
            json.loads(text)
        if name == "manager.cgi":
            compile(text, str(path), "exec")
        rendered[key] = (text.encode(), 0o755 if name == "manager.cgi" else 0o644)


def _include_manager_ui(pkg: Package, ch: Channel, rendered: dict[str, tuple[bytes, int]]) -> None:
    prefix = "payload/app/"
    fragment = rendered.pop(prefix + "manager-body.html", None)
    if fragment is None:
        return

    shared = pkg.root.parent.parent / "shared" / "manager-ui"
    for path in _files(shared):
        name = path.relative_to(shared).as_posix()
        if prefix + name in rendered:
            raise AssembleError(f"{pkg.name}: shared manager file conflicts with {name}")
        if name != "manager.html":
            rendered[prefix + name] = (path.read_bytes(), 0o644)

    card = Template(rendered[prefix + "instance-card.html"][0].decode())
    empty_card = card.substitute(
        dict.fromkeys(("instance", "name", "status", "meta", "actions", "sections"), "")
    )
    version = html.escape(ch.spk_version, quote=True)
    product_style = (
        f'<link rel="stylesheet" href="manager.css?v={version}">'
        if prefix + "manager.css" in rendered
        else ""
    )
    guide = f"packages/{pkg.name}/README.md" if pkg.name in GUIDES else f"docs/{pkg.name}.md"
    values = {
        "MANAGER_BODY": fragment[0].decode(),
        "EMPTY_CARD": empty_card,
        "TITLE": html.escape(ch.displayname),
        "SPK_VERSION": version,
        "PKG_ID": html.escape(ch.id, quote=True),
        "PRODUCT_STYLE": product_style,
        "GUIDE_URL": f"https://github.com/ScriptonBasestar/scripton-synology-packages/blob/master/{guide}",
    }
    shell = shared / "manager.html"
    rendered[prefix + "manager.html"] = (
        render(shell.read_text(), values, str(shell)).encode(),
        0o644,
    )


def render_templates(pkg: Package, ch: Channel, arch: str) -> dict[str, tuple[bytes, int]]:
    """Render every template; returns SPK-relative or payload-relative path -> (data, mode).

    Payload entries are keyed with a 'payload/' prefix.
    """
    src = pkg.src_dir
    values = template_values(pkg, ch, arch)
    rendered: dict[str, tuple[bytes, int]] = {}

    if deps := pkg_deps(pkg.dependencies):
        rendered["PKG_DEPS"] = (deps, 0o644)

    scripts_dir = src / "scripts"
    missing = [s for s in REQUIRED_SCRIPTS if not (scripts_dir / s).is_file()]
    if missing:
        raise AssembleError(f"{scripts_dir}: missing script(s) {', '.join(missing)}")

    for src_name, spk_name in TEMPLATE_DIRS.items():
        directory = src / src_name
        if not directory.is_dir():
            if src_name == "wizard":
                continue
            raise AssembleError(f"{directory}: required directory is missing")
        for path in _files(directory):
            rel = path.relative_to(directory).as_posix()
            if src_name == "wizard" and rel == "install.toml":
                forms, reinstall = render_wizards(directory)
                if reinstall:
                    if any(directory.glob("uninstall_uifile*")):
                        raise AssembleError(f"{path}: duplicate uninstall wizard source")
                    source = pkg.root.parent.parent / "shared/wizard/uninstall_uifile.sh"
                    variables = dict(
                        values, REINSTALL_KO=ascii(reinstall.ko), REINSTALL_EN=ascii(reinstall.en)
                    )
                    script = render(
                        source.read_text(encoding="utf-8"), variables, str(source)
                    ).encode()
                    for suffix in ("", "_krn"):
                        rendered[f"{spk_name}/uninstall_uifile{suffix}.sh"] = (script, 0o755)
                outputs = render_install_helpers(directory, forms)
                if "install_form.js" in outputs:
                    source = pkg.root.parent.parent / "shared/wizard/share_preinst.sh"
                    preinst, mode = rendered["scripts/preinst"]
                    check = source.read_bytes().split(b"\n", 1)[1]
                    rendered["scripts/preinst"] = (preinst.rstrip(b"\n") + b"\n" + check, mode)
                names = {*outputs, *forms, "install_uifile.sh", "install_uifile_krn.sh"}
                for name in names:
                    if (directory / name).exists():
                        raise AssembleError(f"{path}: duplicate wizard source for {name}")
                for filename, (template, mode) in outputs.items():
                    generated = render(template, values, str(path)).encode()
                    if not filename.endswith((".js", ".sh")):
                        try:
                            json.loads(generated)
                        except json.JSONDecodeError as exc:
                            raise AssembleError(f"{path}: invalid generated JSON: {exc}") from exc
                    rendered[f"{spk_name}/{filename}"] = (generated, mode)
                continue
            data = _read_template(path, values, src)
            if src_name == "conf" or (src_name == "wizard" and not rel.endswith((".sh", ".js"))):
                try:
                    json.loads(data)
                except json.JSONDecodeError as exc:
                    raise AssembleError(f"{path}: rendered file is not valid JSON: {exc}") from exc
            mode = 0o755 if src_name == "scripts" or rel.endswith(".sh") else 0o644
            rendered[f"{spk_name}/{rel}"] = (data, mode)
            if src_name == "wizard" and rel in (
                "install_uifile.sh",
                "uninstall_uifile.sh",
                "upgrade_uifile.sh",
            ):
                rendered[f"{spk_name}/{rel[:-3]}_krn.sh"] = (data, mode)

    payload_dir = src / "payload"
    if payload_dir.is_dir():
        for path in _files(payload_dir):
            rel = path.relative_to(payload_dir).as_posix()
            mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
            data = _read_template(path, values, src)
            if rel == f"{_DSM_UI_DIR}/config":
                try:
                    json.loads(data)
                except json.JSONDecodeError as exc:
                    raise AssembleError(f"{path}: invalid desktop configuration: {exc}") from exc
            rendered[f"payload/{rel}"] = (data, mode)

            if pkg.name == "forgejo" and rel == "lib/instance_settings.py":
                # The incoming wizard runs before the new target is installed.
                rendered[f"WIZARD_UIFILES/{path.name}"] = (data, 0o644)
                rendered[f"scripts/{path.name}"] = (data, 0o644)

            # postuninst can run after DSM removes the target directory.
            if pkg.name == "forgejo" and rel in (
                "lib/lifecycle_backup.py",
                "lib/channel_layout.py",
            ):
                rendered[f"scripts/{path.name}"] = (data, 0o644)

    if isinstance(pkg.upstream, AptUpstream) and pkg.upstream.library_subdirs:
        entrypoints = ["scripts/start-stop-status"]
        if ch.mode == "cli":
            entrypoints = [
                name
                for name, (_, mode) in rendered.items()
                if name.startswith("payload/bin/") and mode == 0o755
            ]
            if not entrypoints:
                raise AssembleError(f"{src}: library_subdirs requires executable CLI wrappers")
        assignment = b'export LD_LIBRARY_PATH="' + values["APT_LIBRARY_PATH"].encode() + b'"'
        for name in entrypoints:
            if not any(line.strip() == assignment for line in rendered[name][0].splitlines()):
                raise AssembleError(
                    f"{src / name}: library_subdirs requires "
                    'export LD_LIBRARY_PATH="@APT_LIBRARY_PATH@"'
                )

    _include_service_ui(pkg, ch, rendered)
    _include_manager_ui(pkg, ch, rendered)
    port_config = _port_config(rendered)
    if ch.mode == "cli" and port_config is not None:
        raise AssembleError(f"{pkg.name}/{ch.name}: CLI packages cannot declare port-config")
    expected = {"protocol-file": _sc_path(ch)}
    if port_config is not None and port_config != expected:
        raise AssembleError(
            f"{pkg.name}/{ch.name}: conf/resource port-config must be {json.dumps(expected)}"
        )
    return rendered


def _sc_path(ch: Channel) -> str:
    return f"{_DSM_UI_DIR}/{ch.id}.sc"


def _port_config(rendered: dict[str, tuple[bytes, int]]) -> object:
    """The port-config section of conf/resource; None opens nothing in the firewall."""
    if "conf/resource" not in rendered:
        return None
    return json.loads(rendered["conf/resource"][0]).get("port-config")


def icon_paths(pkg: Package) -> dict[int, Path]:
    icons = {size: pkg.src_dir / "icons" / f"icon_{size}.png" for size in ICON_SIZES}
    missing = [str(p) for p in icons.values() if not p.is_file()]
    if missing:
        raise AssembleError(f"missing icon(s): {', '.join(missing)}")
    return icons


def firewall_sc(pkg: Package, ch: Channel) -> bytes:
    ports = ",".join(str(p) for p in ch.ports.values())
    title = f"{ch.displayname} ({', '.join(name.upper() for name in ch.ports)})"
    if pkg.name == "forgejo":
        title += " - default ports"
    lines = [
        f"[{ch.id}]",
        f'title="{title}"',
        f'desc="{ch.displayname}"',
        # Never suggest router port forwarding; exposing a forge to the internet is
        # the administrator's explicit decision.
        'port_forward="no"',
        f'dst.ports="{ports}/tcp"',
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def dsm_ui_config(pkg: Package, ch: Channel) -> bytes:
    if ch.admin_port is None:
        raise AssembleError(f"{pkg.name}/{ch.name}: a DSM shortcut needs admin_port")
    config = {
        ".url": {
            f"com.scripton.packages.{ch.id}": {
                "title": ch.displayname,
                "desc": pkg.description,
                "icon": f"images/{ch.id}-{{0}}.png",
                "type": "url",
                "protocol": "http",
                "port": str(ch.ports[ch.admin_port]),
                "url": "/",
                "allUsers": True,
                "grantPrivilege": "all",
                "advanceGrantPrivilege": True,
            }
        }
    }
    return (json.dumps(config, indent=2) + "\n").encode("utf-8")


def info_file(
    pkg: Package, ch: Channel, arch: str, checksum: str, extractsize_kb: int, epoch: int
) -> bytes:
    fields: list[tuple[str, str]] = [
        ("package", ch.id),
        ("version", ch.spk_version),
        ("os_min_ver", pkg.os_min_ver),
        ("arch", arch),
        ("displayname", ch.displayname),
        ("description", pkg.description),
        ("description_krn", pkg.description_krn),
        ("maintainer", pkg.maintainer),
        ("maintainer_url", pkg.maintainer_url),
        ("distributor", pkg.distributor),
        ("distributor_url", pkg.distributor_url),
        ("support_url", pkg.support_url),
        ("helpurl", pkg.helpurl),
        ("changelog", ch.changelog),
        ("startable", "yes" if ch.mode == "service" else "no"),
        ("ctl_stop", "yes" if ch.mode == "service" else "no"),
        ("thirdparty", "yes"),
    ]
    custom_ui = pkg.name in GUIDES or (pkg.src_dir / "payload" / _DSM_UI_DIR / "config").is_file()
    if ch.admin_port is not None or custom_ui:
        fields += [
            ("dsmuidir", _DSM_UI_DIR),
            ("dsmappname", f"com.scripton.packages.{ch.id}"),
        ]
        # Forgejo's DSM application launches the configured instance URL. A
        # fixed INFO adminport would reject a wizard-selected alternative.
        if ch.admin_port is not None and not custom_ui:
            fields.extend(
                [
                    ("adminport", str(ch.ports[ch.admin_port])),
                    ("adminprotocol", "http"),
                    ("adminurl", "/"),
                ]
            )
    fields += [
        ("checksum", checksum),
        ("extractsize", str(extractsize_kb)),
        ("create_time", time.strftime("%Y%m%d-%H:%M:%S", time.gmtime(epoch))),
    ]
    if pkg.install_dep_packages:
        fields.append(("install_dep_packages", ":".join(pkg.install_dep_packages)))
    return "".join(f'{key}="{value}"\n' for key, value in fields).encode("utf-8")


class _DeterministicTar:
    """USTAR writer with fixed ownership and mtime, emitting parent directories."""

    def __init__(self, tar: tarfile.TarFile, epoch: int) -> None:
        self._tar = tar
        self._epoch = epoch
        self._dirs: set[str] = set()

    def _info(self, name: str, kind: bytes, mode: int, size: int = 0) -> tarfile.TarInfo:
        info = tarfile.TarInfo(name)
        info.type = kind
        info.mode = mode
        info.size = size
        info.mtime = self._epoch
        info.uid = info.gid = 0
        info.uname = info.gname = "root"
        return info

    def _parents(self, name: str) -> None:
        parts = name.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            directory = "/".join(parts[:i])
            if directory not in self._dirs:
                self._dirs.add(directory)
                self._tar.addfile(self._info(directory, tarfile.DIRTYPE, 0o755))

    def add_bytes(self, name: str, data: bytes, mode: int) -> None:
        self._parents(name)
        self._tar.addfile(self._info(name, tarfile.REGTYPE, mode, len(data)), io.BytesIO(data))

    def add_file(self, name: str, path: Path, mode: int) -> None:
        self._parents(name)
        info = self._info(name, tarfile.REGTYPE, mode, path.stat().st_size)
        with path.open("rb") as fh:
            self._tar.addfile(info, fh)

    def add_symlink(self, name: str, target: str) -> None:
        """Store a link that read_debs has already confined to the payload."""
        self._parents(name)
        info = self._info(name, tarfile.SYMTYPE, 0o777)
        info.linkname = target
        self._tar.addfile(info)

    def add_hardlink(self, name: str, target: str, mode: int) -> None:
        self._parents(name)
        info = self._info(name, tarfile.LNKTYPE, mode)
        info.linkname = target
        self._tar.addfile(info)


def _zip_binary(artifact: Path, dest: Path, member: str | None, limit_mib: int) -> None:
    # Never extract archive paths. Only a single top-level executable is consumed.
    if not member or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", member):
        raise AssembleError(f"{artifact.name}: invalid ZIP member name")
    try:
        with zipfile.ZipFile(artifact) as archive:
            entries = archive.infolist()
            names = set()
            for entry in entries:
                name = entry.filename
                if (
                    name != entry.orig_filename
                    or "\\" in name
                    or ":" in name
                    or any(part in ("", ".", "..") for part in name.removesuffix("/").split("/"))
                    or name in names
                ):
                    raise AssembleError(f"{artifact.name}: unsafe or duplicate ZIP entry {name!r}")
                names.add(name)
            if member not in names:
                raise AssembleError(f"{artifact.name}: missing ZIP member {member}")
            item = archive.getinfo(member)
            if (
                stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                or item.external_attr & 0x10
                or item.flag_bits & 1
                or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or not 0 < item.file_size <= limit_mib * 1024 * 1024
            ):
                raise AssembleError(f"{artifact.name}: invalid ZIP executable {member}")
            with archive.open(item) as src, dest.open("xb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
                if out.tell() != item.file_size:
                    raise AssembleError(f"{artifact.name}: truncated ZIP executable {member}")
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, ValueError, zlib.error) as exc:
        raise AssembleError(f"{artifact.name}: invalid ZIP: {exc}") from exc


def _decompress(
    artifact: Path, compression: str, dest: Path, member: str | None, limit_mib: int = 512
) -> None:
    if compression == "xz":
        with lzma.open(artifact, "rb") as src, dest.open("wb") as out:
            shutil.copyfileobj(src, out, 1 << 20)
    elif compression == "tar.gz":
        # Never materialize archive paths, links, metadata or other entries.
        try:
            with tarfile.open(artifact, "r:gz") as archive:
                matches = [item for item in archive if item.name == member]
                if len(matches) != 1 or not matches[0].isfile() or matches[0].size <= 0:
                    raise AssembleError(
                        f"{artifact.name}: expected one regular file named {member}"
                    )
                with archive.extractfile(matches[0]) as src, dest.open("wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise AssembleError(f"{artifact.name}: invalid tar.gz: {exc}") from exc
    elif compression == "zip":
        _zip_binary(artifact, dest, member, limit_mib)
    elif compression == "none":
        shutil.copyfile(artifact, dest)
    else:
        raise AssembleError(f"unsupported compression '{compression}'")


def _apt_payload(pkg: Package, up: AptUpstream, arch: str, debs: list[Path]) -> list[PayloadItem]:
    """Merge the locked .debs and refuse a payload that could not load on the NAS."""
    library_dirs = _library_dirs(up, arch)
    try:
        license_file = (
            (up.license_from_package, pkg.license_path) if up.license_from_package else None
        )
        members = read_debs(debs, up.payload, up.exclude_payload, license_file=license_file)
        bundled = {
            PurePosixPath(path).name
            for path in members
            if str(PurePosixPath(path).parent) in library_dirs
        }
        files = {p: m.content for p, m in members.items() if isinstance(m.content, bytes)}
        problems = load_problems(files, bundled, arch, up.host_libs, up.host_glibc)
    except (DebError, ElfError) as exc:
        raise AssembleError(f"{pkg.name}/{arch}: {exc}") from exc
    if problems:
        raise AssembleError(
            f"{pkg.name}/{arch}: the payload cannot load on DSM:\n  " + "\n  ".join(problems)
        )
    return [(path, member.content, member.mode) for path, member in sorted(members.items())]


def _upstream_payload(
    pkg: Package, arch: str, artifacts: list[Path], work: Path
) -> list[PayloadItem]:
    up = pkg.upstream
    if isinstance(up, AptUpstream):
        return _apt_payload(pkg, up, arch, artifacts)
    (artifact,) = artifacts
    binary = work / "upstream-binary"
    _decompress(artifact, up.compression, binary, up.archive_member, up.zip_limit_mib)
    return [(up.install_as, binary, 0o755)]


def _runtime_hardlinks(upstream_payload: list[PayloadItem]) -> dict[str, str]:
    """Share identical system libraries across PostgreSQL runtimes.

    Only upstream regular files at the same Debian path can share an inode.
    Keep executables, PostgreSQL extensions, templates and symlinks independent.
    """
    targets: dict[tuple[str, int, bytes], str] = {}
    links: dict[str, str] = {}
    for name, content, mode in sorted(upstream_payload, key=lambda item: item[0]):
        if isinstance(content, Symlink):
            continue
        relative = re.sub(r"^runtimes/[0-9]+\.[0-9]+/", "", name)
        library = PurePosixPath(relative)
        if (
            library.parent.parent not in (PurePosixPath("usr/lib"), PurePosixPath("lib"))
            or library.parent.name not in MULTIARCH.values()
            or not re.fullmatch(r"[^/]+\.so(?:\.[^/]+)?", library.name)
        ):
            continue
        if isinstance(content, Path):
            with content.open("rb") as fh:
                digest = hashlib.file_digest(fh, "sha256").digest()
        else:
            digest = hashlib.sha256(content).digest()
        key = (relative, mode, digest)
        if key in targets:
            links[name] = targets[key]
        elif len(name.encode("utf-8")) <= 100:
            # USTAR linknames have no prefix field. Always point directly to
            # an earlier regular file, never to another hard link.
            targets[key] = name
    return links


def _build_package_tgz(
    pkg: Package,
    ch: Channel,
    rendered: dict[str, tuple[bytes, int]],
    upstream_payload: list[PayloadItem],
    dest: Path,
    epoch: int,
) -> int:
    """Write package.tgz; return the uncompressed payload size in bytes."""
    payload = list(upstream_payload)
    payload += [
        (name.removeprefix("payload/"), data, mode)
        for name, (data, mode) in sorted(rendered.items())
        if name.startswith("payload/")
    ]
    if ch.admin_port is not None and f"payload/{_DSM_UI_DIR}/config" not in rendered:
        payload.append((f"{_DSM_UI_DIR}/config", dsm_ui_config(pkg, ch), 0o644))
    if _port_config(rendered) is not None:
        payload.append((_sc_path(ch), firewall_sc(pkg, ch), 0o644))
    for size, icon in icon_paths(pkg).items():
        payload.append((f"{_DSM_UI_DIR}/images/{ch.id}-{size}.png", icon, 0o644))

    names = [name for name, _, _ in payload]
    duplicates = sorted(name for name, count in Counter(names).items() if count > 1)
    if duplicates:
        raise AssembleError(f"payload path collision: {', '.join(duplicates)}")
    links = {name for name, content, _ in payload if isinstance(content, Symlink)}
    shadowed = [n for n in names if any(str(p) in links for p in PurePosixPath(n).parents)]
    if shadowed:
        raise AssembleError(f"payload paths below a symlink: {', '.join(sorted(shadowed))}")

    hardlinks = _runtime_hardlinks(upstream_payload) if pkg.name == "postgresql" else {}
    total = 0
    with (
        dest.open("wb") as raw,
        gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=epoch) as gz,
        tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tar,
    ):
        writer = _DeterministicTar(tar, epoch)
        for name, content, mode in sorted(payload, key=lambda item: item[0]):
            if name in hardlinks:
                writer.add_hardlink(name, hardlinks[name], mode)
            elif isinstance(content, Path):
                writer.add_file(name, content, mode)
                total += content.stat().st_size
            elif isinstance(content, Symlink):
                writer.add_symlink(name, content.target)
            else:
                writer.add_bytes(name, content, mode)
                total += len(content)
    return total


def md5_file(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def spk_filename(pkg: Package, ch: Channel, arch: str) -> str:
    dsm = pkg.os_min_ver.split("-")[0]
    return f"{ch.id}_{arch}-{dsm}_{ch.spk_version}.spk"


def build_spk(
    pkg: Package,
    ch: Channel,
    arch: str,
    artifacts: list[Path],
    work_dir: Path,
    out_dir: Path,
    epoch: int,
    runtimes: dict[str, list[Path]] | None = None,
) -> BuildResult:
    if arch not in pkg.arches:
        raise AssembleError(f"{pkg.name}: arch '{arch}' not in {pkg.arches}")
    if not pkg.license_path.is_file():
        raise AssembleError(f"{pkg.license_path}: upstream license text is required")

    rendered = render_templates(pkg, ch, arch)
    icons = icon_paths(pkg)

    work = work_dir / ch.id / arch
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    upstream_payload = _upstream_payload(pkg, arch, artifacts, work)
    if runtimes:
        if not isinstance(pkg.upstream, AptUpstream):
            raise AssembleError("runtime bundles require apt upstream")
        upstream_payload.append(("runtime-version", (ch.version + "\n").encode(), 0o644))
        for version, files in sorted(runtimes.items()):
            if version == ch.version:
                continue
            for path, content, mode in _apt_payload(
                pkg, pkg.upstream.runtime(version), arch, files
            ):
                name = f"runtimes/{version}/{path}"
                if isinstance(content, bytes):
                    staged = work / "runtime-staging" / name
                    staged.parent.mkdir(parents=True, exist_ok=True)
                    staged.write_bytes(content)
                    content = staged
                upstream_payload.append((name, content, mode))
    package_tgz = work / "package.tgz"
    extract_bytes = _build_package_tgz(pkg, ch, rendered, upstream_payload, package_tgz, epoch)
    info = info_file(pkg, ch, arch, md5_file(package_tgz), -(-extract_bytes // 1024), epoch)

    out_dir.mkdir(parents=True, exist_ok=True)
    spk_name = spk_filename(pkg, ch, arch)
    spk_path = out_dir / spk_name
    part = spk_path.with_name(spk_name + ".part")
    with tarfile.open(part, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        writer = _DeterministicTar(tar, epoch)
        writer.add_bytes("INFO", info, 0o644)
        writer.add_file("package.tgz", package_tgz, 0o644)
        for name, (data, mode) in sorted(rendered.items()):
            if not name.startswith("payload/"):
                writer.add_bytes(name, data, mode)
        writer.add_file("PACKAGE_ICON.PNG", icons[64], 0o644)
        writer.add_file("PACKAGE_ICON_256.PNG", icons[256], 0o644)
        writer.add_file("LICENSE", pkg.license_path, 0o644)
    part.replace(spk_path)
    shutil.rmtree(work)
    return BuildResult(path=spk_path, spk_name=spk_name)
