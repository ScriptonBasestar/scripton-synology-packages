"""Read selected files out of Debian binary packages into one payload tree.

A .deb is an ar archive holding ``data.tar.*``. Nothing is written to disk: the
selected members stay in memory under their Debian paths, so relocatable
programs keep their relative layout.
"""

from __future__ import annotations

import io
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_AR_MAGIC = b"!<arch>\n"
_AR_HEADER_SIZE = 60
_DATA_MODES = {"data.tar.xz": "r:xz", "data.tar.zst": "r:zst", "data.tar.gz": "r:gz"}


class DebError(Exception):
    """A .deb cannot be read, or its contents are unsafe to repackage."""


@dataclass(frozen=True)
class Symlink:
    target: str


@dataclass(frozen=True)
class Member:
    content: bytes | Symlink
    mode: int
    package: str  # the .deb that ships it


def _ar_members(data: bytes, origin: str) -> Iterator[tuple[str, bytes]]:
    if not data.startswith(_AR_MAGIC):
        raise DebError(f"{origin}: not an ar archive")
    offset = len(_AR_MAGIC)
    while offset < len(data):
        header = data[offset : offset + _AR_HEADER_SIZE]
        if len(header) != _AR_HEADER_SIZE or header[58:60] != b"`\n":
            raise DebError(f"{origin}: corrupt ar header at byte {offset}")
        try:
            name = header[0:16].decode("ascii").rstrip().rstrip("/")
            size = int(header[48:58])
        except ValueError as exc:
            raise DebError(f"{origin}: corrupt ar header at byte {offset}") from exc
        start = offset + _AR_HEADER_SIZE
        body = data[start : start + size]
        if len(body) != size:
            raise DebError(f"{origin}: truncated member '{name}'")
        yield name, body
        offset = start + size + (size % 2)  # members are padded to even offsets


def _member_path(name: str, origin: str) -> str:
    path = PurePosixPath(name)  # drops the leading "./" of data.tar members
    if path.is_absolute() or ".." in path.parts:
        raise DebError(f"{origin}: unsafe member path '{name}'")
    return path.as_posix()


def _selected(path: str, patterns: tuple[str, ...]) -> bool:
    return any(PurePosixPath(path).full_match(pattern) for pattern in patterns)


def _read_data(
    deb: Path, patterns: tuple[str, ...], exclude: tuple[str, ...]
) -> Iterator[tuple[str, Member]]:
    package = deb.name.split("_", 1)[0]  # pool files are named <package>_<version>_<arch>.deb
    datas = [
        (name, body)
        for name, body in _ar_members(deb.read_bytes(), deb.name)
        if name.startswith("data.tar")
    ]
    if len(datas) != 1 or datas[0][0] not in _DATA_MODES:
        found = ", ".join(name for name, _ in datas) or "none"
        raise DebError(f"{deb.name}: expected one of {sorted(_DATA_MODES)}, found {found}")
    name, body = datas[0]
    try:
        with tarfile.open(fileobj=io.BytesIO(body), mode=_DATA_MODES[name]) as tar:
            for info in tar:
                if info.isdir():
                    continue
                path = _member_path(info.name, deb.name)
                if not _selected(path, patterns) or _selected(path, exclude):
                    continue
                if info.issym():
                    yield path, Member(Symlink(info.linkname), 0o777, package)
                elif info.isreg():
                    content = tar.extractfile(info)
                    assert content is not None  # regular members always have data
                    # Ownership and special bits are dropped on purpose.
                    mode = 0o755 if info.mode & 0o111 else 0o644
                    yield path, Member(content.read(), mode, package)
                else:
                    raise DebError(f"{deb.name}: {path} is a hard link or special file")
    except tarfile.TarError as exc:
        raise DebError(f"{deb.name}: corrupt {name}: {exc}") from exc


def _directories(paths: set[str]) -> set[str]:
    return {parent.as_posix() for path in paths for parent in PurePosixPath(path).parents}


def resolve(members: dict[str, Member], directories: set[str], path: str) -> str | None:
    """Follow symlinks inside the payload to a file or directory; None if impossible.

    Absolute targets, targets that leave the payload, targets that climb back up
    after descending, cycles and dangling links all resolve to None.
    """
    seen: set[str] = set()
    while path in members and isinstance(members[path].content, Symlink):
        if path in seen:
            return None
        seen.add(path)
        target = members[path].content.target
        parts = [p for p in target.split("/") if p not in ("", ".")]
        climbs = 0
        while climbs < len(parts) and parts[climbs] == "..":
            climbs += 1
        base = path.split("/")[:-1]
        rest = parts[climbs:]
        if target.startswith("/") or ".." in rest or climbs > len(base):
            return None
        path = "/".join(base[: len(base) - climbs] + rest)
    return path if path in members or path in directories else None


def read_debs(
    debs: list[Path],
    patterns: tuple[str, ...],
    exclude: tuple[str, ...] = (),
    *,
    license_file: tuple[str, Path] | None = None,
) -> dict[str, Member]:
    """Merge the selected members of every .deb; reject anything unsafe to ship."""
    members: dict[str, Member] = {}
    if license_file:
        package, license_path = license_file
        if len(debs) != 1 or debs[0].name.split("_", 1)[0] != package:
            raise DebError(f"{package}: local license requires one matching .deb")
        doc = f"usr/share/doc/{package}"
        if _selected(doc, exclude) or _selected(f"{doc}/copyright", exclude):
            raise DebError(f"{package}: exclude_payload cannot hide upstream license paths")
        # Inspect even unselected upstream notices and Debian doc-directory links.
        patterns = (*patterns, doc, f"{doc}/copyright")
    for deb in debs:
        for path, member in _read_data(deb, patterns, exclude):
            if path in members:
                raise DebError(f"{path}: shipped by {members[path].package} and {member.package}")
            members[path] = member

    if license_file:
        notice = f"{doc}/copyright"
        if doc in members or notice in members:
            raise DebError(f"{package}: use the .deb copyright instead of license_from_package")
        text = license_path.read_bytes()
        if not text.strip():
            raise DebError(f"{package}: empty package license")
        members[notice] = Member(text, 0o644, package)

    directories = _directories(set(members))
    problems: list[str] = []
    for path, member in sorted(members.items()):
        if path in directories:
            problems.append(f"{path}: is both a file and a directory")
        if isinstance(member.content, Symlink) and resolve(members, directories, path) is None:
            problems.append(
                f"{path} -> {member.content.target} ({member.package}): "
                "does not resolve inside the payload"
            )
    # Every bundled package must carry its licence text, possibly through the
    # usr/share/doc/<package> -> <sibling> directory link Debian uses.
    for package in sorted({deb.name.split("_", 1)[0] for deb in debs}):
        doc = f"usr/share/doc/{package}"
        real = resolve(members, directories, doc) if doc in members else doc
        if f"{real}/copyright" not in members:
            problems.append(f"{package}: no {doc}/copyright in the payload")
    if problems:
        raise DebError("unsafe or incomplete payload:\n  " + "\n  ".join(problems))
    return members
