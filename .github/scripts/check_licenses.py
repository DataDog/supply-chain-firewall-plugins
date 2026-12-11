#!/usr/bin/env python3
# Unless explicitly stated otherwise all files in this repository are licensed
# under the Apache License 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2026-present Datadog, Inc.

"""Validate Datadog OSPO files, third-party licenses, source headers, and public-repo hygiene."""

from __future__ import annotations

import csv
import json
import re
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

REQUIRED_OSPO_FILES = (
    "LICENSE",
    "NOTICE",
    "LICENSE-3rdparty.csv",
    "README.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    ".github/CODEOWNERS",
)

PERMISSIVE_LICENSES = frozenset(
    {
        "Apache-2.0",
        "MIT",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "ISC",
        "0BSD",
        "Python-2.0",
        "MPL-2.0",
    }
)

SOURCE_EXTENSIONS = frozenset({".py", ".cjs", ".js", ".sh"})
EXCLUDED_DIRS = frozenset({".git", "dist", "build", "node_modules", ".venv", "__pycache__"})

HEADER_MARKERS = (
    "Unless explicitly stated otherwise all files in this repository are licensed",
    "under the Apache License 2.0.",
    "This product includes software developed at Datadog (https://www.datadoghq.com/).",
    "Datadog, Inc.",
)

# Constructed via concatenation so this validator contains no raw internal strings.
FORBIDDEN_INTERNAL_STRINGS = (
    "datadoghq" + ".atlassian.net",
    "dd" + "build.io",
    "mosaic" + ".us1",
    "dd-" + "source",
    ".data" + "dog/",
)

FORBIDDEN_ROOT_DIR = ".data" + "dog"
PEP508_NAME_RE = re.compile(r"^([A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?)")


def iter_repo_files() -> list[Path]:
    files: list[Path] = []
    for path in sorted(REPO_ROOT.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(REPO_ROOT).parts
        if any(part in EXCLUDED_DIRS or part.endswith(".egg-info") for part in rel_parts):
            continue
        files.append(path)
    return files


def check_required_files(errors: list[str]) -> None:
    for rel_path in REQUIRED_OSPO_FILES:
        full_path = REPO_ROOT / rel_path
        if not full_path.is_file():
            errors.append(f"Missing required OSPO file: {rel_path}")
        elif full_path.stat().st_size == 0:
            errors.append(f"Required OSPO file is empty: {rel_path}")

    for filename in ("LICENSE", "NOTICE"):
        root_file = REPO_ROOT / filename
        poetry_file = REPO_ROOT / "plugins/poetry" / filename
        if not poetry_file.is_file():
            errors.append(f"Missing packaged Poetry license file: plugins/poetry/{filename}")
        elif root_file.is_file() and poetry_file.read_bytes() != root_file.read_bytes():
            errors.append(f"plugins/poetry/{filename} differs from repository root {filename}")


def check_third_party_csv(errors: list[str]) -> set[str]:
    csv_path = REPO_ROOT / "LICENSE-3rdparty.csv"
    components: set[str] = set()
    if not csv_path.is_file():
        return components

    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        try:
            header = next(reader)
        except StopIteration:
            errors.append("LICENSE-3rdparty.csv is missing its header row")
            return components

        expected_header = ["Component", "Origin", "License", "Copyright"]
        if header != expected_header:
            errors.append(
                f"LICENSE-3rdparty.csv header mismatch: got {header!r}, expected {expected_header!r}"
            )

        for line_num, row in enumerate(reader, start=2):
            if not any(cell.strip() for cell in row):
                continue
            if len(row) != 4:
                errors.append(f"LICENSE-3rdparty.csv line {line_num}: expected 4 columns, got {len(row)}")
                continue
            component, origin, lic, copyright_notice = (cell.strip() for cell in row)
            if not component or not origin or not lic or not copyright_notice:
                errors.append(f"LICENSE-3rdparty.csv line {line_num}: all four columns must be non-empty")
            if lic not in PERMISSIVE_LICENSES:
                errors.append(
                    f"LICENSE-3rdparty.csv line {line_num}: license {lic!r} for {component!r} "
                    f"is not in the permissive allowlist"
                )
            components.add(component.lower())

    return components


def _extract_pep508_name(requirement: str) -> str:
    stripped = requirement.strip()
    match = PEP508_NAME_RE.match(stripped)
    return match.group(1) if match else stripped


def check_plugin_manifests(known_components: set[str], errors: list[str]) -> None:
    pyproject_path = REPO_ROOT / "plugins/poetry/pyproject.toml"
    if not pyproject_path.is_file():
        errors.append("Missing Poetry manifest: plugins/poetry/pyproject.toml")
    else:
        with pyproject_path.open("rb") as handle:
            data = tomllib.load(handle)
        project = data.get("project", {})
        lic = project.get("license")
        lic_value = lic.get("text") if isinstance(lic, dict) else lic
        if lic_value != "Apache-2.0":
            errors.append(
                f"plugins/poetry/pyproject.toml: expected license 'Apache-2.0', got {lic!r}"
            )
        for dep in project.get("dependencies", []):
            dep_name = _extract_pep508_name(dep)
            if dep_name.lower() not in known_components:
                errors.append(
                    f"plugins/poetry/pyproject.toml: runtime dependency {dep_name!r} "
                    f"must be listed in LICENSE-3rdparty.csv"
                )
        for group, deps in (project.get("optional-dependencies") or {}).items():
            for dep in deps:
                dep_name = _extract_pep508_name(dep)
                if dep_name.lower() not in known_components:
                    errors.append(
                        f"plugins/poetry/pyproject.toml: optional dependency {dep_name!r} "
                        f"(group {group!r}) must be listed in LICENSE-3rdparty.csv"
                    )

    for rel_path in ("plugins/yarn/package.json", "plugins/pnpm/package.json"):
        pkg_path = REPO_ROOT / rel_path
        if not pkg_path.is_file():
            errors.append(f"Missing Node manifest: {rel_path}")
            continue
        data = json.loads(pkg_path.read_text(encoding="utf-8"))
        if data.get("license") != "Apache-2.0":
            errors.append(f"{rel_path}: expected license 'Apache-2.0', got {data.get('license')!r}")
        for field_name, label in (
            ("dependencies", "runtime dependency"),
            ("optionalDependencies", "optional dependency"),
        ):
            for dep_name in (data.get(field_name) or {}).keys():
                if dep_name.lower() not in known_components:
                    errors.append(
                        f"{rel_path}: {label} {dep_name!r} must be listed in LICENSE-3rdparty.csv"
                    )


def check_source_headers(repo_files: list[Path], errors: list[str]) -> None:
    for path in repo_files:
        if path.suffix not in SOURCE_EXTENSIONS:
            continue
        rel = path.relative_to(REPO_ROOT)
        lines = path.read_text(encoding="utf-8").splitlines()[:10]
        header_block = "\n".join(lines)
        for marker in HEADER_MARKERS:
            if marker not in header_block:
                errors.append(f"{rel}: missing Datadog Apache-2.0 license header ({marker!r})")
                break


def check_internal_references(repo_files: list[Path], errors: list[str]) -> None:
    if (REPO_ROOT / FORBIDDEN_ROOT_DIR).exists():
        errors.append(f"Forbidden internal directory exists: {FORBIDDEN_ROOT_DIR}")

    for path in repo_files:
        rel = path.relative_to(REPO_ROOT)
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        lower_text = text.lower()
        for forbidden in FORBIDDEN_INTERNAL_STRINGS:
            if forbidden.lower() in lower_text:
                errors.append(f"{rel}: contains forbidden internal reference {forbidden!r}")


def main() -> int:
    errors: list[str] = []
    repo_files = iter_repo_files()

    check_required_files(errors)
    known_components = check_third_party_csv(errors)
    check_plugin_manifests(known_components, errors)
    check_source_headers(repo_files, errors)
    check_internal_references(repo_files, errors)

    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1

    print(f"OSPO and license checks passed ({len(repo_files)} repository files checked).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
