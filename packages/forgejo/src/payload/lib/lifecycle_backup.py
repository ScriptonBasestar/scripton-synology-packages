"""Back up a stopped Forgejo package and optionally remove its local data.

The caller must stop all instances and hold the package instance lock.
"""

import configparser
import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from channel_layout import channel_root

PG = "/var/packages/scripton-postgresql/target/bin/pg"
OWNED_ROOTS = {
    "custom",
    "data",
    "log",
    "repositories",
    "instances",
}
DSM_ROOTS = {"#recycle", "@eaDir", ".forgejo-instances.lock"}
BACKUP_ROOT = "backups"


def within(path, parent):
    return os.path.commonpath((str(path), str(parent))) == str(parent)


def resolve_share(value):
    share = Path(value).resolve(strict=True)
    trusted = channel_root().resolve(strict=True)
    if share != trusted or not share.is_dir():
        raise ValueError("path is not this package's channel directory")
    return share


def get_instances(share):
    works = [("primary", share / "instances" / "primary")]
    root = share / "instances"
    if root.is_symlink():
        raise ValueError("the instances directory is a symlink")
    primary = root / "primary"
    if primary.is_symlink() or not primary.is_dir():
        raise ValueError("primary instance is missing or is a symlink")
    if root.exists():
        for entry in sorted(root.iterdir()):
            if entry.name == "primary":
                continue
            marker = entry / ".registered"
            if (
                entry.is_symlink()
                or not entry.is_dir()
                or marker.is_symlink()
                or not marker.is_file()
            ):
                raise ValueError("unregistered or invalid instance exists: " + str(entry))
            works.append((entry.name, entry))
    return works


def read_config(work, share, excluded=()):
    path = work / "custom/conf/app.ini"
    if not path.is_file() or path.is_symlink() or not within(path.resolve(), share):
        raise ValueError("instance configuration is missing or is a symlink: " + str(path))
    parser = configparser.RawConfigParser(interpolation=None, strict=True)
    with path.open(encoding="utf-8") as stream:
        parser.read_string("[DEFAULT]\n" + stream.read())
    if not parser.has_section("database"):
        raise ValueError("database configuration is missing: " + str(path))
    work_path = parser.defaults().get("work_path")
    if not work_path or Path(work_path).resolve() != work.resolve():
        raise ValueError("WORK_PATH must identify the instance directory")
    sections = [("top-level", parser.defaults())]
    sections.extend((name, parser._sections[name]) for name in parser.sections())
    for section, values in sections:
        for key, value in values.items():
            raw = value.strip().strip('"')
            if raw.startswith("file:"):
                raw = raw[5:]
            path_key = key.lower() in {
                "path",
                "root",
                "root_path",
                "work_path",
                "app_data_path",
                "custom_conf",
                "custom_path",
                "data_path",
            }
            if raw and (raw.startswith("/") or path_key):
                configured_path = Path(raw)
                if not configured_path.is_absolute():
                    configured_path = work / configured_path
                resolved = configured_path.resolve()
                if any(within(resolved, excluded_path) for excluded_path in excluded):
                    raise ValueError(
                        "configuration references excluded data: " + section + "." + key
                    )
                if within(resolved, share / BACKUP_ROOT):
                    raise ValueError("configuration references reserved backup directory")
                if not within(resolved, share):
                    raise ValueError(
                        "configuration references a path outside the share: " + section + "." + key
                    )
            if key.lower() in ("storage_type", "minio_endpoint") and raw.lower() not in (
                "",
                "local",
            ):
                raise ValueError(
                    "external storage requires a separate backup: " + section + "." + key
                )
    kind = parser.get("database", "DB_TYPE", fallback="").strip().lower()
    if kind not in ("sqlite3", "postgres"):
        raise ValueError("unsupported database type: " + kind)
    return parser, kind


def destination(value, share, create=False):
    if value == "@data/backups" or value.startswith("@data/backups/"):
        suffix = value[len("@data/backups"):].lstrip("/")
        parts = Path(suffix).parts
        target = share / BACKUP_ROOT
        for part in parts:
            if part in (".", "..") or not part:
                raise ValueError("invalid backup directory")
            target /= part
    else:
        target = Path(value)
        if not target.is_absolute() or ".." in target.parts:
            raise ValueError("backup directory must be an absolute path or @data/backups")
    backup_root = share / BACKUP_ROOT
    if within(target, backup_root):
        if target == share:
            raise ValueError("invalid backup directory")
        relative = target.relative_to(share)
        descriptor = os.open(str(share), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        missing = False
        try:
            for part in relative.parts:
                if missing:
                    continue
                try:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                    dir_fd=descriptor)
                except FileNotFoundError:
                    if not create:
                        if not os.access("/proc/self/fd/" + str(descriptor), os.W_OK | os.X_OK):
                            raise ValueError("backup parent directory is not writable") from None
                        missing = True
                        continue
                    os.mkdir(part, 0o700, dir_fd=descriptor)
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                    dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            if not missing and not os.access("/proc/self/fd/" + str(descriptor), os.W_OK | os.X_OK):
                raise ValueError("backup directory is not writable")
        finally:
            os.close(descriptor)
        return target

    target = target.resolve(strict=True)
    if not target.is_dir() or within(target, share.parent):
        raise ValueError("backup directory must be outside the Forgejo share or under backups")
    parts = target.parts
    if len(parts) < 3 or not re.fullmatch(r"volume[0-9]+", parts[1]):
        raise ValueError("backup directory must be inside a /volumeN shared folder")
    return target


def backup_free_space(target):
    while not target.exists():
        target = target.parent
    return shutil.disk_usage(target).free


def snapshot(share, instance=False):
    result = {}
    root_dev = share.stat().st_dev
    excluded = [share / BACKUP_ROOT, *(share / name for name in DSM_ROOTS)]
    for entry in sorted(share.iterdir()):
        if not instance and entry.name not in ("instances", BACKUP_ROOT, *DSM_ROOTS):
            raise ValueError("unrecognized channel item: " + str(entry))
        if entry.name == BACKUP_ROOT:
            if entry.is_symlink() or not entry.is_dir():
                raise ValueError("reserved backups must be a directory, not a symlink")
            continue
        if entry.name in DSM_ROOTS:
            continue
        if entry.name not in OWNED_ROOTS and not (instance and entry.name in {
            ".disabled", ".registered", "home"
        }):
            raise ValueError("unrecognized item in Forgejo share: " + str(entry))
        if entry.is_symlink():
            raise ValueError("top-level Forgejo data must not be a symlink: " + str(entry))
        paths = [entry]
        while paths:
            path = paths.pop()
            st = path.lstat()
            if st.st_dev != root_dev:
                raise ValueError("mounted filesystem inside share: " + str(path))
            relative = str(path.relative_to(share))
            if stat.S_ISDIR(st.st_mode):
                result[relative] = ("dir", st.st_mode, st.st_mtime_ns, (st.st_dev, st.st_ino))
                paths.extend(sorted(path.iterdir(), reverse=True))
            elif stat.S_ISREG(st.st_mode):
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                after = path.lstat()
                if (st.st_ino, st.st_size, st.st_mtime_ns) != (
                    after.st_ino,
                    after.st_size,
                    after.st_mtime_ns,
                ):
                    raise ValueError("file changed while backing up: " + str(path))
                result[relative] = (
                    "file",
                    st.st_mode,
                    st.st_size,
                    digest.hexdigest(),
                    (st.st_dev, st.st_ino),
                )
            elif stat.S_ISLNK(st.st_mode):
                if instance and any(within(path.resolve(), target) for target in excluded):
                    raise ValueError("data symlink references excluded data: " + str(path))
                if within(path.resolve(), share / BACKUP_ROOT):
                    raise ValueError("data symlink references excluded backups: " + str(path))
                if not within(path.resolve(), share):
                    raise ValueError("symlink target is outside the share: " + str(path))
                result[relative] = ("link", st.st_mode, os.readlink(path), (st.st_dev, st.st_ino))
            else:
                raise ValueError("unsupported special file: " + str(path))
    return result


def select_pg_client(env, connection):
    env.pop("SCRIPTON_PG_VERSION", None)
    server = subprocess.check_output(
        [PG, "psql", "-XAt", *connection, "-c", "SHOW server_version_num"], env=env,
        text=True, timeout=30,
    ).strip()
    if not server.isdecimal():
        raise ValueError("cannot read PostgreSQL server version")
    major = int(server) // 10000
    root = Path(PG).parent.parent
    bundled = subprocess.check_output([PG, "pg_dump", "--version"], env=env, text=True)
    found = re.search(r"PostgreSQL\) (\d+)\.(\d+)", bundled)
    if not found:
        raise ValueError("cannot identify packaged pg_dump")
    default_version = (int(found[1]), int(found[2]))
    available = {default_version}
    for directory in (root / "runtimes").glob("*"):
        if re.fullmatch(r"[0-9]+\.[0-9]+", directory.name) and directory.is_dir():
            available.add(tuple(map(int, directory.name.split("."))))
    matches = [version for version in available if version[0] == major]
    if matches:
        selected = max(matches)
    else:
        newer = [version for version in available if version[0] > major]
        if not newer:
            raise ValueError(f"install a pg_dump runtime compatible with PostgreSQL {major}")
        selected = min(newer, key=lambda version: (version[0], -version[1]))
    return ".".join(map(str, selected))


def postgres_connection(parser, share, env):
    if not os.access(PG, os.X_OK):
        raise ValueError("Backup requires PostgreSQL with compatible pg_dump")
    host = parser.get("database", "HOST", fallback="")
    match = re.fullmatch(r"([A-Za-z0-9.-]+):([0-9]+)", host)
    if not match:
        raise ValueError("unsupported PostgreSQL host")
    name = parser.get("database", "NAME", fallback="")
    user = parser.get("database", "USER", fallback="")
    if not name or not user:
        raise ValueError("PostgreSQL database and user are required")
    uri = parser.get("database", "PASSWD_URI", fallback="")
    if not uri.startswith("file:"):
        raise ValueError("PostgreSQL password must use a local password file")
    password = Path(uri[5:]).resolve(strict=True)
    if not within(password, share) or not password.is_file():
        raise ValueError("PostgreSQL password file is outside the share")
    env.update(
        PGPASSWORD=password.read_text(encoding="utf-8"),
        PGSSLMODE=parser.get("database", "SSL_MODE", fallback="disable"),
        PGCONNECT_TIMEOUT="10",
    )
    connection = ["--no-password", "--host", match.group(1), "--port", match.group(2),
                  "--username", user, "--dbname", name]
    return env, connection


def dump_postgres(parser, output, share):
    env, connection = postgres_connection(parser, share, os.environ.copy())
    env["SCRIPTON_PG_VERSION"] = select_pg_client(env, connection)
    subprocess.run([PG, "pg_dump", "--format=custom", "--file", str(output), *connection],
                   env=env, check=True)
    subprocess.run([PG, "pg_restore", "--list", str(output)], env=env, check=True,
                   stdout=subprocess.DEVNULL)
    return env["SCRIPTON_PG_VERSION"]


def backup(share, target, configs, instance=False):
    before = snapshot(share, instance=instance)
    required = sum(item[2] for item in before.values() if item[0] == "file")
    if backup_free_space(target) < required:
        raise ValueError("insufficient free space for the backup")
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    with tempfile.TemporaryDirectory(prefix=".forgejo-backup-", dir=str(target)) as staging:
        temp = Path(staging)
        dumps = []
        versions = {}
        for name, parser, kind in configs:
            if kind == "postgres":
                dump = temp / ("postgres-" + name + ".dump")
                versions["postgres/" + dump.name] = dump_postgres(parser, dump, share)
                dumps.append(dump)
        # The staged dumps already occupy disk space. The tar needs a second
        # copy and verify_archive decodes one additional dump at a time.
        sizes = [dump.stat().st_size for dump in dumps]
        if backup_free_space(temp) < required + sum(sizes) + max(sizes, default=0):
            raise ValueError("insufficient space for the archive and dump verification")
        archive = temp / "backup.tar"
        fd = os.open(str(archive), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as output, \
                tarfile.open(fileobj=output, mode="w", dereference=False) as tf:
            for name in sorted(before):
                tf.inodes.clear()
                info = tf.gettarinfo(str(share / name), arcname="data/" + name)
                if info.issym():
                    info.linkname = os.path.relpath((share / name).resolve(),
                                                   (share / name).parent)
                if info.isfile():
                    with (share / name).open("rb") as source:
                        tf.addfile(info, source)
                else:
                    tf.addfile(info)
            for dump in dumps:
                tf.add(str(dump), arcname="postgres/" + dump.name, recursive=False)
            checksums = {"data/" + name: item[3] for name, item in before.items()
                         if item[0] == "file"}
            for dump in dumps:
                digest = hashlib.sha256()
                with dump.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                checksums["postgres/" + dump.name] = digest.hexdigest()
            metadata = {"data/" + name: {
                "type": item[0], "mode": stat.S_IMODE(item[1]),
                **({"target": os.path.relpath((share / name).resolve(),
                                               (share / name).parent)}
                   if item[0] == "link" else {}),
            } for name, item in before.items() if item[0] != "file"}
            contents = json.dumps({"schema": 1, "files": checksums, "postgres": versions,
                                   "metadata": metadata},
                                  sort_keys=True).encode("utf-8")
            if len(contents) > 16 * 1024 * 1024 or not before:
                raise ValueError("backup manifest too large or data is empty")
            info = tarfile.TarInfo("manifest.json")
            info.size = len(contents)
            info.mode = 0o600
            tf.addfile(info, io.BytesIO(contents))
        # Compare the stored manifest with the source snapshot, then use the
        # same acceptance path as offline verification before publishing.
        if sizes and backup_free_space(temp) < max(sizes):
            raise ValueError("insufficient space to verify the stored PostgreSQL dump")
        verify_archive(archive, expected=contents, scratch=temp)
        with archive.open("rb") as stream:
            os.fsync(stream.fileno())
        if snapshot(share, instance=instance) != before:
            raise ValueError("Forgejo data changed during backup; no data was deleted")
        fd, final = tempfile.mkstemp(
            prefix="forgejo-" + share.name + "-" + stamp + "-", suffix=".tar", dir=str(target)
        )
        os.close(fd)
        os.replace(archive, final)
        directory_fd = os.open(str(target), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        print("backup: " + final, flush=True)
    return before


def purge(share, expected):
    if snapshot(share) != expected:
        raise ValueError("Forgejo data changed before removal")
    share_fd = os.open(str(share), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    removed = 0
    current_name = ""
    try:
        for name in sorted(expected, key=lambda item: (item.count("/"), item), reverse=True):
            current_name = name
            components = name.split("/")
            parent_fd = os.dup(share_fd)
            try:
                parent_name = ""
                for component in components[:-1]:
                    child_fd = os.open(
                        component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd
                    )
                    os.close(parent_fd)
                    parent_fd = child_fd
                    parent_name = component if not parent_name else parent_name + "/" + component
                    info = os.fstat(parent_fd)
                    if (info.st_dev, info.st_ino) != expected[parent_name][-1]:
                        raise ValueError("parent directory was replaced: " + parent_name)
                leaf = components[-1]
                info = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
                item = expected[name]
                if (info.st_dev, info.st_ino) != item[-1]:
                    raise ValueError("entry was replaced: " + name)
                if item[0] == "dir":
                    if not stat.S_ISDIR(info.st_mode) or info.st_mode != item[1]:
                        raise ValueError("directory changed: " + name)
                    os.rmdir(leaf, dir_fd=parent_fd)
                elif item[0] == "link":
                    if (
                        not stat.S_ISLNK(info.st_mode)
                        or os.readlink(leaf, dir_fd=parent_fd) != item[2]
                    ):
                        raise ValueError("symlink changed: " + name)
                    os.unlink(leaf, dir_fd=parent_fd)
                else:
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_mode != item[1]
                        or info.st_size != item[2]
                    ):
                        raise ValueError("file changed: " + name)
                    fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
                    try:
                        opened = os.fstat(fd)
                        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                            raise ValueError("file was replaced: " + name)
                        digest = hashlib.sha256()
                        with os.fdopen(fd, "rb", closefd=False) as stream:
                            for block in iter(lambda: stream.read(1024 * 1024), b""):
                                digest.update(block)
                        if digest.hexdigest() != item[3]:
                            raise ValueError("file changed: " + name)
                        latest = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
                        if (latest.st_dev, latest.st_ino, latest.st_size, latest.st_mtime_ns) != (
                            opened.st_dev,
                            opened.st_ino,
                            opened.st_size,
                            opened.st_mtime_ns,
                        ):
                            raise ValueError("file was replaced: " + name)
                        os.unlink(leaf, dir_fd=parent_fd)
                    finally:
                        os.close(fd)
                removed += 1
            finally:
                os.close(parent_fd)
    except (OSError, ValueError) as exc:
        raise ValueError(
            "removal stopped at "
            + current_name
            + " after "
            + str(removed)
            + " entries; remaining data is retained at "
            + str(share)
            + ": "
            + str(exc)
        ) from exc
    finally:
        os.close(share_fd)


def verify_archive(path, expected=None, scratch=None):
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("use an absolute path to a regular backup archive")
    with tarfile.open(path, "r") as tf:
        members = tf.getmembers()
        names = [member.name for member in members]
        if len(set(names)) != len(names):
            raise ValueError("duplicate archive member")
        leaves = {m.name for m in members if not m.isdir()}
        links = {m.name for m in members if m.issym()}
        for member in members:
            parts = member.name.split("/")
            if (member.name.startswith("/") or any(part in ("", ".", "..") for part in parts)
                    or (len(parts) == 1 and member.name != "manifest.json")
                    or any("/".join(parts[:i]) in leaves for i in range(1, len(parts)))
                    or not (member.isfile() or member.isdir() or member.issym())
                    or (member.name != "manifest.json" and parts[0] not in ("data", "postgres"))):
                raise ValueError("unsafe archive member")
            if member.issym():
                target = posixpath.normpath(posixpath.join(
                    posixpath.dirname(member.name), member.linkname))
                # The writer resolves links first. Only accept its canonical
                # relative form, with no link traversal before or after '..'.
                components = target.split("/")
                if (not member.name.startswith("data/") or not member.linkname
                        or member.linkname.startswith("/")
                        or member.linkname != posixpath.relpath(
                            target, posixpath.dirname(member.name))
                        or any("/".join(components[:i]) in links
                               for i in range(1, len(components) + 1))
                        or (target != "data" and not target.startswith("data/"))):
                    raise ValueError("unsafe archive symlink")
        if "manifest.json" not in names:
            if expected is not None:
                raise ValueError("missing backup manifest")
            print("insufficient evidence: legacy archive has no manifest")
            return 2
        manifest_member = tf.getmember("manifest.json")
        if not manifest_member.isfile() or manifest_member.size > 16 * 1024 * 1024:
            raise ValueError("invalid manifest")
        encoded = tf.extractfile(manifest_member).read()
        if expected is not None and encoded != expected:
            raise ValueError("backup manifest differs from source snapshot")
        manifest = json.loads(encoded)
        if (not isinstance(manifest, dict) or manifest.get("schema") != 1
                or not isinstance(manifest.get("files"), dict)
                or not isinstance(manifest.get("postgres"), dict)
                or not isinstance(manifest.get("metadata"), dict)):
            raise ValueError("unsupported manifest")
        metadata = {m.name: m for m in members if m.isdir() or m.issym()}
        if set(metadata) != set(manifest["metadata"]) or not any(
                name.startswith("data/") for name in names):
            raise ValueError("archive metadata does not match manifest or data is empty")
        for name, member in metadata.items():
            attributes = manifest["metadata"][name]
            actual = {"type": "dir" if member.isdir() else "link", "mode": member.mode}
            if member.issym():
                actual["target"] = member.linkname
            if attributes != actual:
                raise ValueError("archive metadata differs: " + name)
        files = {m.name for m in members if m.isfile() and m.name != "manifest.json"}
        if files != set(manifest["files"]):
            raise ValueError("archive files do not match manifest")
        dumps = {name for name in files if name.startswith("postgres/")}
        if dumps != set(manifest["postgres"]):
            raise ValueError("PostgreSQL runtime list does not match dumps")
        with tempfile.TemporaryDirectory(prefix="forgejo-verify-", dir=scratch) as tmp:
            for name in sorted(files):
                digest = hashlib.sha256()
                output = Path(tmp) / "dump"
                with tf.extractfile(name) as stream, (
                    output.open("wb") if name in dumps else open(os.devnull, "wb")
                ) as destination:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                        if name in dumps:
                            destination.write(block)
                if digest.hexdigest() != manifest["files"][name]:
                    raise ValueError("archive checksum differs: " + name)
                if name in dumps:
                    version = manifest["postgres"][name]
                    if (not isinstance(version, str)
                            or not re.fullmatch(r"[0-9]+\.[0-9]+", version)):
                        raise ValueError("invalid PostgreSQL runtime version")
                    env = {"PATH": "/usr/bin:/bin", "SCRIPTON_PG_VERSION": version}
                    subprocess.run([PG, "pg_restore", "--format=custom", "--exit-on-error",
                                    "--file=/dev/null", str(output)], env=env, check=True)
    if expected is None:
        print("Checksums and dump decoding passed. Provenance and restore remain unverified.")
    return 0


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "verify-archive":
        return verify_archive(Path(sys.argv[2]))
    if sys.argv[1:] == ["select-pg-client"]:
        print(select_pg_client(os.environ.copy(), []))
        return
    if len(sys.argv) == 5 and sys.argv[1] == "instance-backup":
        share = resolve_share(sys.argv[2])
        name = sys.argv[3]
        if name == "primary":
            work = share / "instances" / "primary"
            if work.is_symlink() or work.parent.is_symlink() or not work.is_dir():
                raise ValueError("primary instance is missing or is a symlink")
        elif re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) and len(name) <= 40:
            work = share / "instances" / name
            marker = work / ".registered"
            if (work.is_symlink() or work.parent.is_symlink() or marker.is_symlink()
                    or not marker.is_file()):
                raise ValueError("instance is not registered")
        else:
            raise ValueError("invalid instance name")
        excluded = [work / BACKUP_ROOT, *(work / item for item in DSM_ROOTS)]
        config = read_config(work, work, excluded)
        backup(work, destination(sys.argv[4], share, create=True),
               [(name, *config)], instance=True)
        return
    if len(sys.argv) < 3:
        raise ValueError(
            "usage: backup SHARE BACKUP_DIR | backup-purge SHARE BACKUP_DIR SHARE_NAME "
            "| purge SHARE SHARE_NAME"
        )
    mode, share = sys.argv[1], resolve_share(sys.argv[2])
    check_only = mode.startswith("check-")
    if check_only:
        mode = mode[6:]
    if mode not in ("backup", "backup-purge", "purge"):
        raise ValueError("unknown operation")
    expected_args = 4 if mode in ("backup", "purge") else 5
    if len(sys.argv) != expected_args:
        raise ValueError("incorrect number of arguments")
    if mode != "backup" and sys.argv[-1] != share.parent.name + "/" + share.name:
        raise ValueError("confirmation must match the Forgejo shared folder and channel")
    configs = [(name, *read_config(work, share)) for name, work in get_instances(share)]
    if check_only:
        current = snapshot(share)
        if mode != "purge":
            target = destination(sys.argv[3], share)
            required = sum(item[2] for item in current.values() if item[0] == "file")
            if (
                (target.exists() and not os.access(target, os.W_OK | os.X_OK))
                or backup_free_space(target) < required
            ):
                raise ValueError("backup destination is not writable or has insufficient space")
            if any(kind == "postgres" for _, _, kind in configs) and not os.access(PG, os.X_OK):
                raise ValueError("Backup requires PostgreSQL with compatible pg_dump")
        print("preflight passed")
        return
    if mode == "purge":
        before = snapshot(share)
    else:
        before = backup(share, destination(sys.argv[3], share, create=True), configs)
    if mode != "backup":
        purge(share, before)
        print("Forgejo local data removed; external PostgreSQL databases remain.")


if __name__ == "__main__":
    try:
        raise SystemExit(main() or 0)
    except (
        OSError,
        ValueError,
        configparser.Error,
        subprocess.CalledProcessError,
        tarfile.TarError,
    ) as exc:
        print("error: " + str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
