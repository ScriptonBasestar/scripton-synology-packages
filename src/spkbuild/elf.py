"""Check that bundled ELF files can load on the target NAS.

Reads only program headers and the dynamic section (64-bit little-endian, which
covers both supported architectures). The gate runs at build time, because a
missing library or a too-new glibc symbol would otherwise surface on the NAS.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from fnmatch import fnmatchcase

MAGIC = b"\x7fELF"
_MACHINES = {"x86_64": 62, "aarch64": 183}  # e_machine
_HEADER = struct.Struct("<16sHHIQQQIHHHHHH")
_SEGMENT = struct.Struct("<IIQQQQQQ")
_DYNAMIC = struct.Struct("<qQ")
_VERNEED = struct.Struct("<HHIII")
_VERNAUX = struct.Struct("<IHHII")
_PT_LOAD, _PT_DYNAMIC = 1, 2
_DT_NULL, _DT_NEEDED, _DT_STRTAB = 0, 1, 5
_DT_VERNEED, _DT_VERNEEDNUM = 0x6FFFFFFE, 0x6FFFFFFF
_GLIBC_RE = re.compile(r"GLIBC_(\d+(?:\.\d+)+)")
# Marker versions without a number, mapped to the release that introduced them.
_GLIBC_MARKERS = {"GLIBC_ABI_DT_RELR": "2.36"}


class ElfError(Exception):
    """An ELF file in the payload is malformed or of an unsupported kind."""


@dataclass(frozen=True)
class ElfInfo:
    machine: int
    needed: tuple[str, ...]
    versions: tuple[tuple[str, str], ...]  # (library, required symbol version)


def parse_elf(data: bytes) -> ElfInfo:
    try:
        ident, _, machine, _, _, phoff, _, _, _, phentsize, phnum, _, _, _ = _HEADER.unpack_from(
            data
        )
        if ident[:4] != MAGIC or ident[4:6] != b"\x02\x01":
            raise ElfError("not a 64-bit little-endian ELF file")
        segments = [_SEGMENT.unpack_from(data, phoff + i * phentsize) for i in range(phnum)]
        loads = [(s[3], s[2], s[5]) for s in segments if s[0] == _PT_LOAD]  # vaddr, offset, size

        def offset_of(address: int) -> int:
            for vaddr, offset, size in loads:
                if vaddr <= address < vaddr + size:
                    return offset + address - vaddr
            raise ElfError(f"address {address:#x} is outside every loaded segment")

        entries: list[tuple[int, int]] = []
        for segment in segments:
            if segment[0] != _PT_DYNAMIC:
                continue
            for position in range(segment[2], segment[2] + segment[5], _DYNAMIC.size):
                tag, value = _DYNAMIC.unpack_from(data, position)
                if tag == _DT_NULL:
                    break
                entries.append((tag, value))
        tags = dict(entries)
        if not any(tag in (_DT_NEEDED, _DT_VERNEED) for tag, _ in entries):
            return ElfInfo(machine, (), ())
        strings = offset_of(tags[_DT_STRTAB])

        def text(index: int) -> str:
            start = strings + index
            return data[start : data.index(b"\0", start)].decode("utf-8")

        needed = tuple(text(value) for tag, value in entries if tag == _DT_NEEDED)
        versions: list[tuple[str, str]] = []
        if _DT_VERNEED in tags:
            position = offset_of(tags[_DT_VERNEED])
            for _ in range(tags[_DT_VERNEEDNUM]):
                _, count, file, aux, following = _VERNEED.unpack_from(data, position)
                library = text(file)
                aux_position = position + aux
                for _ in range(count):
                    _, _, _, name, aux_next = _VERNAUX.unpack_from(data, aux_position)
                    versions.append((library, text(name)))
                    aux_position += aux_next
                position += following
        return ElfInfo(machine, needed, tuple(versions))
    except (KeyError, ValueError, struct.error) as exc:
        raise ElfError(f"malformed ELF file: {exc!r}") from exc


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _glibc_too_new(required: str, host: str) -> bool:
    """True when the DSM glibc of release ``host`` cannot satisfy the version."""
    version = _GLIBC_MARKERS.get(required)
    if version is None:
        match = _GLIBC_RE.fullmatch(required)
        if match is None:
            return True  # GLIBC_PRIVATE and unknown markers tie to one exact build
        version = match.group(1)
    return _numbers(version) > _numbers(host)


def load_problems(
    files: dict[str, bytes],
    bundled: set[str],
    arch: str,
    host_libs: tuple[str, ...],
    host_glibc: str,
) -> list[str]:
    """Every reason a payload ELF file would fail to load, aggregated.

    files maps payload path to content (non-ELF files are skipped); bundled holds
    the file names the dynamic loader can find in the payload's library paths.
    """
    wrong_arch: list[str] = []
    missing: dict[str, list[str]] = {}
    too_new: dict[str, list[str]] = {}
    for path, data in sorted(files.items()):
        if not data.startswith(MAGIC):
            continue
        try:
            info = parse_elf(data)
        except ElfError as exc:
            raise ElfError(f"{path}: {exc}") from exc
        if info.machine != _MACHINES[arch]:
            wrong_arch.append(f"{path}: machine {info.machine} is not {arch}")
        for library in info.needed:
            if library not in bundled and not any(fnmatchcase(library, p) for p in host_libs):
                missing.setdefault(library, []).append(path)
        for library, version in info.versions:
            from_host = any(fnmatchcase(library, p) for p in host_libs)
            if from_host and version.startswith("GLIBC_") and _glibc_too_new(version, host_glibc):
                too_new.setdefault(f"{library} {version}", []).append(path)

    problems = wrong_arch
    for library, users in sorted(missing.items()):
        problems.append(f"{library}: not bundled and not a host library (needed by {users[0]})")
    for requirement, users in sorted(too_new.items()):
        problems.append(f"{requirement}: newer than DSM glibc {host_glibc} (needed by {users[0]})")
    return problems
