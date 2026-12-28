"""Inline the common DSM lifecycle while retaining each application's startup checks.

The optional identity fragment runs in check_process after UID and executable checks.
The four required shell fragments run in the same shell as the lifecycle, so the
launcher can pass its background PID via $! and the readiness probe can call
check_process and stop. No shared runtime is
required on the NAS.
"""

import re
from pathlib import Path

_SLOTS = ("prepare", "launch", "readiness", "timeout")
_SLOT = re.compile(r"^ +# spkbuild: (\w+)\n", re.M)
_DECLARATION = re.compile(r"# spkbuild: service ([A-Za-z0-9][A-Za-z0-9 ._-]*) ([1-9][0-9]{0,2})")


def expand_script(path: Path, text: str) -> str:
    """Expand a service template before normal SPK placeholder substitution."""
    if "# spkbuild:" not in text:
        return text

    header, marker, body = text.partition("# spkbuild: service ")
    declaration, _, body = body.partition("\n")
    match = _DECLARATION.fullmatch(marker + declaration)
    if not match or not header.endswith("\n") or not body.startswith("start() {\n"):
        raise ValueError(f"{path}: invalid service declaration")
    if not body.endswith("}\n"):
        raise ValueError(f"{path}: incomplete start function")

    parts = _SLOT.split(body[len("start() {\n") : -2])
    slots = tuple(parts[1::2])
    if (
        parts[0]
        or slots not in (_SLOTS, ("identity", *_SLOTS))
        or any(not part.strip() for part in parts[2::2])
    ):
        raise ValueError(
            f"{path}: expected nonempty service fragments in order: {', '.join(_SLOTS)}"
        )

    template = path.parents[4] / "framework/service/lifecycle.sh"
    try:
        lifecycle = template.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"{template}: cannot read lifecycle template") from exc
    if tuple(_SLOT.findall(lifecycle)) != ("identity", *_SLOTS):
        raise ValueError(f"{template}: missing or repeated lifecycle slots")
    name, seconds = match.groups()
    lifecycle = lifecycle.replace("@SERVICE_NAME@", name).replace("@STARTUP_SECONDS@", seconds)
    fragments = {"identity": "", **dict(zip(slots, parts[2::2], strict=True))}
    lifecycle = _SLOT.sub(lambda slot: fragments[slot.group(1)], lifecycle)
    if "# spkbuild:" in lifecycle:
        raise ValueError(f"{path}: unrecognized service marker")
    return header + lifecycle
