#!/usr/bin/env python3
"""Build a deterministic Blender Extension archive."""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import tomllib
import zipfile
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = REPO_ROOT / "src" / "sidebar_tab_glide"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "dist"
ROOT_FILES = ("LICENSE", "README.md")
EXCLUDED_DIRS = {"__pycache__"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo"}
VERSION_PATTERN = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?")
THREE_PART_VERSION_PATTERN = re.compile(r"\d+\.\d+\.\d+")
SHORT_GIT_SHA_PATTERN = re.compile(r"[0-9a-f]{8}")
ARCHIVE_TIMESTAMP_PATTERN = re.compile(r"\d{8}T\d{4}Z")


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


def blender_compatibility_tag(blender_version_min: str) -> str:
    if THREE_PART_VERSION_PATTERN.fullmatch(blender_version_min) is None:
        raise ValueError("blender_version_min must be a stable three-part version")
    major, minor, _patch = blender_version_min.split(".")
    return f"b{major}{minor}plus"


def current_build_timestamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%MZ")


def git_short_sha() -> str:
    completed = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "--short=8", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        details = completed.stderr.strip() or completed.stdout.strip()
        raise RuntimeError(f"Could not resolve build Git SHA: {details}")
    short_sha = completed.stdout.strip().lower()
    if SHORT_GIT_SHA_PATTERN.fullmatch(short_sha) is None:
        raise ValueError(f"Git SHA must contain eight hexadecimal characters: {short_sha}")
    return short_sha


def archive_filename(
    *,
    version: str,
    build_timestamp: str,
    git_sha: str,
    blender_version_min: str,
) -> str:
    if not version:
        raise ValueError("version must not be empty")
    if ARCHIVE_TIMESTAMP_PATTERN.fullmatch(build_timestamp) is None:
        raise ValueError("build_timestamp must use YYYYMMDDTHHMMZ UTC form")
    normalized_sha = git_sha.lower()
    if SHORT_GIT_SHA_PATTERN.fullmatch(normalized_sha) is None:
        raise ValueError("git_sha must contain exactly eight hexadecimal characters")
    compatibility = blender_compatibility_tag(blender_version_min)
    return f"stg{version}+{build_timestamp}_{normalized_sha}_{compatibility}.zip"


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
    output_path = args.output_dir.resolve() / archive_filename(
        version=version,
        build_timestamp=current_build_timestamp(),
        git_sha=git_short_sha(),
        blender_version_min=str(manifest["blender_version_min"]),
    )
    write_archive(output_path)
    print(output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
