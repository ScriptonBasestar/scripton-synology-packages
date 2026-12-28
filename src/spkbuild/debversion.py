"""Compare Debian package versions the way dpkg does (Debian Policy 5.6.12)."""

from __future__ import annotations

import re
from functools import cmp_to_key


def split_version(version: str) -> tuple[int, str, str]:
    """(epoch, upstream version, Debian revision); absent parts are 0 and ''."""
    epoch_text, colon, rest = version.partition(":")
    if not colon:
        epoch_text, rest = "0", version
    upstream, dash, revision = rest.rpartition("-")
    if not dash:
        upstream, revision = rest, ""
    if not epoch_text.isdigit() or not upstream:
        raise ValueError(f"malformed Debian version '{version}'")
    return int(epoch_text), upstream, revision


def upstream_part(version: str) -> str:
    # Debian repacks upstream tarballs without non-DFSG content. Keep the full
    # repack version for dpkg ordering, source attribution and the signed lock.
    upstream = split_version(version)[1]
    return re.sub(r"(?<=\d)\+dfsg\d*$", "", upstream)


def _order(char: str) -> int:
    """Sort weight of a non-digit run character: '~' < end/digit < letters < others."""
    if not char or char.isdigit():
        return 0
    if char == "~":
        return -1
    if char.isalpha():
        return ord(char)
    return ord(char) + 256


def _compare_part(a: str, b: str) -> int:
    i = j = 0
    while i < len(a) or j < len(b):
        while (i < len(a) and not a[i].isdigit()) or (j < len(b) and not b[j].isdigit()):
            difference = _order(a[i : i + 1]) - _order(b[j : j + 1])
            if difference:
                return difference
            i += 1
            j += 1
        # Digit runs compare numerically: skip leading zeros, then the longer run
        # wins, else the first differing digit decides.
        while a[i : i + 1] == "0":
            i += 1
        while b[j : j + 1] == "0":
            j += 1
        first_difference = 0
        while a[i : i + 1].isdigit() and b[j : j + 1].isdigit():
            first_difference = first_difference or ord(a[i]) - ord(b[j])
            i += 1
            j += 1
        if a[i : i + 1].isdigit():
            return 1
        if b[j : j + 1].isdigit():
            return -1
        if first_difference:
            return first_difference
    return 0


def compare_versions(a: str, b: str) -> int:
    """Negative, zero or positive as version a is older than, equal to or newer than b."""
    epoch_a, upstream_a, revision_a = split_version(a)
    epoch_b, upstream_b, revision_b = split_version(b)
    return (
        epoch_a - epoch_b
        or _compare_part(upstream_a, upstream_b)
        or _compare_part(revision_a, revision_b)
    )


version_key = cmp_to_key(compare_versions)
