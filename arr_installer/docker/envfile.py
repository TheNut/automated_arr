"""Read and update Docker Compose `.env` files without disturbing the user's own lines."""

from __future__ import annotations

import re
from pathlib import Path

_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")
_PLAIN_RE = re.compile(r"^[A-Za-z0-9_./:,@%+=-]*$")


def _decode(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("'"):
        match = re.match(r"'((?:\\'|[^'])*)'", raw)
        return match.group(1).replace("\\'", "'") if match else raw
    if raw.startswith('"'):
        match = re.match(r'"((?:\\.|[^"\\])*)"', raw)
        return re.sub(r"\\(.)", r"\1", match.group(1)) if match else raw
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def encode_env_value(value: str) -> str:
    """Quote a value so Compose takes it literally (`$`, `#` and spaces included)."""
    if "\n" in value or "\r" in value:
        raise ValueError("Values in .env files cannot contain line breaks.")
    if _PLAIN_RE.match(value):
        return value
    if "'" not in value and not value.endswith("\\"):
        return f"'{value}'"
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    return f'"{escaped}"'


def read_env_file(path: Path) -> dict[str, str]:
    """Return the variables set in a `.env` file (empty if it does not exist)."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _LINE_RE.match(line)
        if match:
            values[match.group(1)] = _decode(match.group(2))
    return values


def update_env_file(
    path: Path,
    updates: dict[str, str],
    *,
    remove: set[str] | None = None,
) -> None:
    """Set `updates` in a root-only (0600) `.env`, keeping every other line as it is."""
    current = read_env_file(path)
    pending = dict(updates)
    lines: list[str] = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            match = _LINE_RE.match(line)
            key = match.group(1) if match else None
            if key in updates:
                if key in pending:
                    value = pending.pop(key)
                    unchanged = current.get(key) == value
                    lines.append(line if unchanged else f"{key}={encode_env_value(value)}")
                continue
            if key and remove and key in remove:
                continue
            lines.append(line)
    lines.extend(f"{key}={encode_env_value(value)}" for key, value in pending.items())

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.touch(mode=0o600)
    tmp.chmod(0o600)
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(path)
