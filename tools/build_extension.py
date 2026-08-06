#!/usr/bin/env python3
"""Build a deterministic Blender Extension archive."""

from __future__ import annotations

import argparse
import ast
import re
import tomllib
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = REPO_ROOT / "src" / "sidebar_tab_glide"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "dist"
ROOT_FILES = ("LICENSE", "README.md")
EXCLUDED_DIRS = {"__pycache__"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo"}
VERSION_PATTERN = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?")


def load_manifest() -> dict[str, object]:
    manifest_path = SOURCE_DIR / "blender_manifest.toml"
    with manifest_path.open("rb") as handle:
        manifest = tomllib.load(handle)

    for key in ("id", "version", "name", "blender_version_min"):
        if not manifest.get(key):
            raise ValueError(f"Manifest field is required: {key}")

    if manifest["id"] != SOURCE_DIR.name:
        raise ValueError("Manifest id must match the extension source directory")
    if not VERSION_PATTERN.fullmatch(str(manifest["version"])):
        raise ValueError(f"Unsupported manifest version: {manifest['version']}")
    return manifest


def validate_python_sources() -> None:
    for path in sorted(SOURCE_DIR.rglob("*.py")):
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def iter_archive_files():
    for path in sorted(SOURCE_DIR.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(SOURCE_DIR)
        if EXCLUDED_DIRS.intersection(relative.parts):
            continue
        if path.suffix.lower() in EXCLUDED_SUFFIXES:
            continue
        yield path, relative.as_posix()

    for filename in ROOT_FILES:
        path = REPO_ROOT / filename
        if not path.is_file():
            raise FileNotFoundError(f"Required release file is missing: {filename}")
        yield path, filename


def write_archive(output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for source_path, archive_path in iter_archive_files():
            info = zipfile.ZipInfo(archive_path, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, source_path.read_bytes())


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument(
        "--version",
        help="Require the manifest version to match this release version",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    manifest = load_manifest()
    version = str(manifest["version"])
    expected_version = args.version.removeprefix("v") if args.version else None
    if expected_version is not None and expected_version != version:
        raise ValueError(
            f"Release version {expected_version!r} does not match manifest {version!r}"
        )

    validate_python_sources()
    output_path = args.output_dir.resolve() / f"{manifest['id']}-{version}.zip"
    write_archive(output_path)
    print(output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
