#!/usr/bin/env python3
"""Package an Alfred workflow for ``setup-launcher``.

The workflow is a folder under this repo's ``alfred/``, or any folder given with ``--source``.

Writes ``<Name>.alfredworkflow`` to Google Drive ``Apps/Alfred/Workflows`` (or ``--out``),
versioned by a hash of its contents, so ``setup-launcher`` installs it wherever the
contents changed.
"""

from __future__ import annotations

import argparse
import hashlib
import plistlib
import struct
import sys
import zipfile
import zlib
from pathlib import Path
from typing import Any, cast

from dotfiles_scripts.setup_launcher import workflows_dir

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_ROOT = REPO_ROOT / "alfred"
EXCLUDED_PARTS = {"__pycache__", ".pytest_cache", ".DS_Store"}

ICON_SIZE = 128
# name -> (RGB, ring): a ring reads as "in progress", a filled dot as a resting state.
STATUS_ICONS: dict[str, tuple[tuple[int, int, int], bool]] = {
    "idle": ((52, 199, 89), False),
    "running": ((10, 132, 255), True),
    "waiting": ((255, 159, 10), False),
    "failed": ((255, 69, 58), False),
    "stopped": ((142, 142, 147), False),
    "snoozed": ((175, 82, 222), True),
}
WORKFLOW_ICON_COLOR = (88, 86, 214)


def png(width: int, height: int, rgba: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    rows = b"".join(b"\x00" + rgba[y * width * 4 : (y + 1) * width * 4] for y in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 9))
        + chunk(b"IEND", b"")
    )


def status_icon(color: tuple[int, int, int], ring: bool, size: int = ICON_SIZE) -> bytes:
    """An anti-aliased dot (or ring) that stays legible on light and dark backgrounds."""
    samples = 4
    center = size / 2
    outer = size * 0.34
    inner = size * 0.2 if ring else -1.0
    pixels = bytearray()
    for y in range(size):
        for x in range(size):
            covered = 0
            for sy in range(samples):
                for sx in range(samples):
                    dx = x + (sx + 0.5) / samples - center
                    dy = y + (sy + 0.5) / samples - center
                    distance = (dx * dx + dy * dy) ** 0.5
                    covered += inner <= distance <= outer
            alpha = round(255 * covered / (samples * samples))
            pixels += bytes((*color, alpha))
    return png(size, size, bytes(pixels))


def content_files(source: Path) -> list[Path]:
    return sorted(
        path
        for path in source.rglob("*")
        if path.is_file()
        and not EXCLUDED_PARTS.intersection(path.relative_to(source).parts)
        and path.suffix != ".pyc"
    )


def generated_icons() -> dict[str, bytes]:
    icons = {
        f"icons/{name}.png": status_icon(color, ring)
        for name, (color, ring) in STATUS_ICONS.items()
    }
    icons["icon.png"] = status_icon(WORKFLOW_ICON_COLOR, True, size=256)
    return icons


def build(source: Path, out_dir: Path) -> tuple[Path, str]:
    """Packages ``source`` into ``out_dir``; returns the archive and its version."""
    files = {str(p.relative_to(source)): p.read_bytes() for p in content_files(source)}
    if "info.plist" not in files:
        raise ValueError(f"{source} has no info.plist")
    files = {**generated_icons(), **files}
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(name.encode() + b"\0" + files[name] + b"\0")
    info = cast(dict[str, Any], plistlib.loads(files["info.plist"]))
    version = digest.hexdigest()[:12]
    info["version"] = version
    files["info.plist"] = plistlib.dumps(info)

    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{str(info['name']).replace(' ', '_')}.alfredworkflow"
    staging = target.with_name(f".{target.name}.partial")
    with zipfile.ZipFile(staging, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            entry = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            entry.external_attr = (0o755 if name.endswith(".py") else 0o644) << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, files[name])
    staging.replace(target)
    return target, version


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("workflow", nargs="?", help="Folder under alfred/, such as t3-threads")
    which.add_argument("--source", type=Path, help="Workflow folder anywhere else")
    parser.add_argument("--out", type=Path, help="Output folder (default: Google Drive)")
    args = parser.parse_args(argv)

    source = cast("Path | None", args.source) or WORKFLOWS_ROOT / str(args.workflow)
    if not (source / "info.plist").is_file():
        print(f"{source} has no info.plist", file=sys.stderr)
        return 1
    out_dir = cast("Path | None", args.out) or workflows_dir()
    if out_dir is None:
        print("No Google Drive Apps/Alfred/Workflows folder; pass --out", file=sys.stderr)
        return 1
    target, version = build(source, out_dir)
    print(f"Built {target} (version {version})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
