# Unless explicitly stated otherwise all files in this repository are licensed
# under the Apache License 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2026-present Datadog, Inc.

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    import tomli as tomllib  # type: ignore[no-redef]


_POETRY_DIR = Path(__file__).resolve().parent.parent
_REPO_ROOT = _POETRY_DIR.parent.parent


class PackagingTests(unittest.TestCase):
    def _assert_wheel_contents(self, wheel_path: Path, expected_version: str) -> None:
        self.assertTrue(wheel_path.is_file(), f"wheel does not exist: {wheel_path}")
        self.assertEqual(wheel_path.name, f"datadog_scfw_poetry_plugin-{expected_version}-py3-none-any.whl")

        with zipfile.ZipFile(wheel_path) as archive:
            names = set(archive.namelist())
            self.assertIn("datadog_scfw_poetry_plugin/__init__.py", names)
            self.assertFalse(
                any(name.startswith("requests/") for name in names),
                "must not vendor third-party packages",
            )
            self.assertFalse(
                any("test_" in name or "sanitize_repository_url_cases.json" in name for name in names),
                "must not package tests or fixtures into the wheel",
            )

            dist_info = f"datadog_scfw_poetry_plugin-{expected_version}.dist-info"
            metadata_name = f"{dist_info}/METADATA"
            entry_points_name = f"{dist_info}/entry_points.txt"
            license_name = f"{dist_info}/licenses/LICENSE"
            notice_name = f"{dist_info}/licenses/NOTICE"

            self.assertIn(metadata_name, names)
            self.assertIn(entry_points_name, names)
            self.assertIn(license_name, names)
            self.assertIn(notice_name, names)

            metadata = archive.read(metadata_name).decode("utf-8")
            self.assertIn(f"Version: {expected_version}", metadata)
            self.assertIn("Requires-Python: >=3.9", metadata)

            entry_points = archive.read(entry_points_name).decode("utf-8")
            self.assertIn("[poetry.application.plugin]", entry_points)
            self.assertIn("datadog-scfw = datadog_scfw_poetry_plugin:Plugin", entry_points)

            self.assertEqual(archive.read(license_name), (_REPO_ROOT / "LICENSE").read_bytes())
            self.assertEqual(archive.read(notice_name), (_REPO_ROOT / "NOTICE").read_bytes())

    def test_pyproject_license_parity_and_wheel_build(self) -> None:
        pyproject_path = _POETRY_DIR / "pyproject.toml"
        module_path = _POETRY_DIR / "datadog_scfw_poetry_plugin" / "__init__.py"

        pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        project = pyproject["project"]
        self.assertEqual(project["name"], "datadog_scfw_poetry_plugin")
        version = project["version"]
        self.assertEqual(
            project["entry-points"]["poetry.application.plugin"],
            {"datadog-scfw": "datadog_scfw_poetry_plugin:Plugin"},
        )

        init_source = module_path.read_text(encoding="utf-8")
        self.assertIn(f'__version__ = "{version}"', init_source)

        self.assertEqual((_POETRY_DIR / "LICENSE").read_bytes(), (_REPO_ROOT / "LICENSE").read_bytes())
        self.assertEqual((_POETRY_DIR / "NOTICE").read_bytes(), (_REPO_ROOT / "NOTICE").read_bytes())

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_dir = tmp_path / "src"
            pkg_dir = src_dir / "datadog_scfw_poetry_plugin"
            pkg_dir.mkdir(parents=True)
            shutil.copy2(pyproject_path, src_dir / "pyproject.toml")
            shutil.copy2(_POETRY_DIR / "LICENSE", src_dir / "LICENSE")
            shutil.copy2(_POETRY_DIR / "NOTICE", src_dir / "NOTICE")
            shutil.copy2(module_path, pkg_dir / "__init__.py")

            out_dir = tmp_path / "dist"
            out_dir.mkdir()
            subprocess.run(
                [sys.executable, "-m", "build", "--wheel", "--outdir", str(out_dir), str(src_dir)],
                check=True,
                capture_output=True,
                text=True,
            )

            wheels = list(out_dir.glob("*.whl"))
            self.assertEqual(len(wheels), 1)
            self._assert_wheel_contents(wheels[0], version)


if __name__ == "__main__":
    unittest.main()
