"""Positive and negative fixtures for the repository's static boundaries."""
from __future__ import annotations

import tempfile
import unittest
import json
import subprocess
import sys
from pathlib import Path

from scripts.repo_architecture_check import (
    TEST_FILE_LINE_BASELINE, TEST_FILE_LINE_CEILING, check_changed_annotations, check_file, check_registry_assets,
    check_repository,
)


class RepositoryRuleTests(unittest.TestCase):
    def test_git_rename_preserves_annotation_baseline_and_rejects_changes(self) -> None:
        checker = Path(__file__).resolve().parents[1] / "scripts/repo_architecture_check.py"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def git(*args: str) -> str:
                return subprocess.check_output(["git", *args], cwd=root, text=True).strip()
            git("init", "-b", "main")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            (root / "core").mkdir()
            source = "# retained context\n" * 20 + "def legacy(value):\n    return value\n"
            (root / "core/old name.py").write_text(source)
            git("add", ".")
            git("commit", "-qm", "test: baseline")
            base = git("rev-parse", "HEAD")
            git("mv", "core/old name.py", "core/new name.py")
            def check(committed: bool) -> subprocess.CompletedProcess[str]:
                return subprocess.run([sys.executable, str(checker), "--root", str(root), "--base", base,
                                       *(["--head", "HEAD"] if committed else [])], capture_output=True, text=True)
            self.assertEqual(check(False).returncode, 0)
            git("commit", "-qm", "test: rename")
            self.assertEqual(check(True).returncode, 0)
            for changed in (source.replace("return value", "return value + 1"), source + "def added(other):\n    return other\n"):
                (root / "core/new name.py").write_text(changed)
                git("add", ".")
                git("commit", "-qm", "test: changed function")
                result = check(True)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("changed_function_annotations", result.stdout)

    def test_registry_assets_are_existing_relative_paths(self) -> None:
        def fixture(asset: str, nozzle: dict | None = None) -> dict[str, bytes]:
            registry = {"slicers": [{"machines": [{"thumbnail": asset, "nozzles": [nozzle or {}]}], "build_plates": [{"image": "plates/bed.png"}]}]}
            return {"machine_registry/registry.json": json.dumps(registry).encode(),
                    "machine_registry/images/device.png": b"image", "machine_registry/plates/bed.png": b"plate"}
        self.assertEqual(check_registry_assets(fixture("images/device.png")), [])
        for asset in ("", "../images/device.png", "/images/device.png", "C:/images/device.png", "images\\device.png", "missing.png"):
            self.assertIn("registry_asset_path", [v.rule for v in check_registry_assets(fixture(asset))])
        for payload in (b"not json", b"{}", b'{"slicers":[null]}', b'{"slicers":[{"machines":[null]}]}'):
            self.assertIn("registry_shape", [v.rule for v in check_registry_assets({"machine_registry/registry.json": payload})])
        self.assertIn("native_configuration_owner", [v.rule for v in check_registry_assets(fixture("images/device.png", {"template": "old.json"}))])

    def test_registry_asset_symlinks_cannot_escape(self) -> None:
        contents = {"machine_registry/registry.json": b'{"slicers":[{"machines":[{"thumbnail":"link.png"}]}]}',
                    "machine_registry/link.png": b"link", "machine_registry/real.png": b"image"}
        self.assertEqual(check_registry_assets(contents, {"machine_registry/link.png": "real.png"}), [])
        for target in ("../../secret.png", "/tmp/secret.png", "link.png"):
            self.assertIn("registry_asset_path", [v.rule for v in check_registry_assets(contents, {"machine_registry/link.png": target})])

    def test_bed_model_is_an_upstream_filename(self) -> None:
        for name, valid in [("Bed.STL", True), ("", True), ("../bed.stl", False), ("C:/bed.stl", False), ("dir\\bed.stl", False)]:
            contents = {"machine_registry/registry.json": json.dumps({"slicers": [{"machines": [{"bed_model": name, "thumbnail": "a.png"}]}]}).encode(), "machine_registry/a.png": b"image"}
            self.assertEqual(not check_registry_assets(contents), valid)

    def test_native_configuration_snapshots_are_not_picker_data(self) -> None:
        for path in ("printer_profiles/old.json", "machine_registry/slicers/example/metadata_templates/old.json"):
            self.assertIn("native_configuration_owner", [v.rule for v in check_file(path, b"{}")])
        self.assertEqual(check_file("machine_registry/registry.json", b"{}"), [])

    def test_native_bed_models_remain_external_references(self) -> None:
        self.assertEqual(check_file("machine_registry/registry.json", b'{"bed_model":"native.stl"}'), [])
        self.assertEqual(check_file("tests/fixtures/model.stl", b"solid fixture"), [])
        for path in ("machine_registry/bed.stl", "machine_registry/vendor/Bed.STL"):
            failures = check_file(path, b"solid native")
            self.assertEqual([failure.rule for failure in failures], ["native_bed_reference_only"])

    def test_untouched_legacy_function_is_not_retroactively_rejected(self) -> None:
        legacy = "def old(value):\n    return value\n"
        self.assertEqual(check_changed_annotations("core/example.py", legacy, legacy), [])
        self.assertEqual(check_changed_annotations("core/example.py", legacy, "# new comment\n" + legacy), [])

    def test_new_or_changed_function_requires_all_parameter_kinds_and_return(self) -> None:
        for source in (
            "def new(value):\n    return value\n",
            "async def new(value: int):\n    return value\n",
            "def new(a: int, /, *args, flag: bool = False, **kwargs) -> int:\n    return a\n",
            "def new(*, value) -> int:\n    return value\n",
        ):
            with self.subTest(source=source):
                failures = check_changed_annotations("api/example.py", "", source)
                self.assertTrue(failures)
                self.assertTrue(all(v.rule == "changed_function_annotations" for v in failures))
        old = "def old(value):\n    return value\n"
        new = "def old(value):\n    return value + 1\n"
        self.assertTrue(check_changed_annotations("core/example.py", old, new))
        self.assertEqual(check_changed_annotations("scripts/example.py", old, new), [])

    def test_annotated_methods_and_nested_functions_are_accepted(self) -> None:
        source = '''class Example:
    def method(self, x: int, /, *args: str, flag: bool = False, **kwargs: object) -> int:
        def nested(value: int) -> int:
            return value
        return nested(x)
    @classmethod
    def build(cls) -> "Example":
        return cls()
'''
        self.assertEqual(check_changed_annotations("core/example.py", "", source), [])

    def test_self_name_is_not_an_exemption_outside_instance_methods(self) -> None:
        for source in (
            "def f(self) -> int:\n    return 1\n",
            "class C:\n    @staticmethod\n    def f(self) -> int:\n        return 1\n",
            "class C:\n    def f(self) -> int:\n        def nested(cls) -> int:\n            return 1\n        return 1\n",
        ):
            with self.subTest(source=source):
                self.assertTrue(check_changed_annotations("api/example.py", "", source))

    def test_duplicate_names_and_decorator_changes_cannot_hide_new_functions(self) -> None:
        before = "def f(x):\n    return x\n"
        self.assertTrue(check_changed_annotations("api/example.py", before, before + before))
        self.assertTrue(check_changed_annotations("api/example.py", before, "@decorate\n" + before))
        self.assertEqual(check_changed_annotations("api/example.py", before, ""), [])
        conditional = "if enabled:\n    def f(x):\n        return x\n"
        added = "if enabled:\n    def f(x):\n        return x + 1\n" + conditional
        self.assertTrue(check_changed_annotations("api/example.py", conditional, added))

    def test_core_accepts_domain_errors_and_shared_diagnostics(self) -> None:
        source = b'from core.errors import CoreValidationError\nfrom api.structured_logging import get_logger\nraise CoreValidationError("bad", "invalid")\n'
        self.assertEqual(check_file("core/example.py", source), [])

    def test_core_rejects_http_framework_imports_including_aliases(self) -> None:
        for source in (
            "from fastapi import HTTPException as Problem",
            "import fastapi as web",
            "from starlette.exceptions import HTTPException",
            "def run():\n    from fastapi.exceptions import HTTPException",
        ):
            with self.subTest(source=source):
                self.assertIn("core_http_boundary", [v.rule for v in check_file("core/example.py", source.encode())])
        self.assertEqual(check_file("api/example.py", b"from fastapi import HTTPException"), [])

    def test_api_rejects_business_print_and_builtin_aliases(self) -> None:
        for source in (
            'print("finished")',
            'from builtins import print as emit\nemit("finished")',
            'import builtins as b\nb.print("finished")',
        ):
            with self.subTest(source=source):
                self.assertIn("api_structured_logging", [v.rule for v in check_file("api/example.py", source.encode())])
        self.assertEqual(check_file("api/example.py", b'logger.info("done", extra={"event": "done"})'), [])
        self.assertEqual(check_file("scripts/example.py", b'print("cli result")'), [])
        self.assertEqual(check_file("api/example.py", b'# print("comment")\ntext = "print is a word"'), [])

    def test_conflicting_package_manager_locks_are_rejected(self) -> None:
        for root in ("frontend", "electron"):
            for name in ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock"):
                self.assertIn("pnpm_lockfile", [v.rule for v in check_file(f"{root}/{name}", b"{}")])
            self.assertEqual(check_file(f"{root}/pnpm-lock.yaml", b"lockfileVersion: '9.0'"), [])

    def test_literal_event_names_use_snake_case(self) -> None:
        for event in ("generation_done", "s01_init", "done"):
            self.assertEqual(check_file("api/example.py", f'log.info("status", extra={{"event": "{event}"}})'.encode()), [])
        for event in ("GenerationDone", "generation-done", "done ", "", "generation__done"):
            failures = check_file("api/example.py", f'log.info("status", extra={{"event": "{event}"}})'.encode())
            self.assertEqual([v.rule for v in failures], ["event_snake_case"])

    def test_source_text_must_be_utf8_and_python_must_parse(self) -> None:
        self.assertIn("utf8_text", [v.rule for v in check_file("core/example.py", b"#\xff")])
        self.assertIn("python_syntax", [v.rule for v in check_file("core/example.py", b"def broken(")])
        self.assertEqual(check_file("core/example.py", "# 中文\n".encode()), [])
        self.assertEqual(check_file("core/example.py", b"\xef\xbb\xbf# valid UTF-8 BOM\n"), [])
        self.assertEqual(check_file("assets/image.png", b"\xff"), [])

    def test_zip_validation_does_not_repeat_the_final_nonempty_check(self) -> None:
        source = """class ZipBudget:
    def preflight(self, entries):
        total = self.expanded_bytes
        for member in entries:
            total += member.file_size
            self._check_expanded_size(total)
        self._check_expanded_size(total)
"""
        self.assertEqual([v.rule for v in check_file("core/zip_budget.py", source.encode())],
                         ["repeated_zip_validation"])
        for valid in (
            source.rsplit("        self._check_expanded_size(total)", 1)[0],
            source.rsplit("        self._check_expanded_size(total)", 1)[0]
            + "        if not entries:\n            self._check_expanded_size(total)\n",
            source.rsplit("        self._check_expanded_size(total)", 1)[0]
            + "        self._check_expanded_size(total + reserved)\n",
            source.replace("            total += member.file_size", "            if stop:\n                break\n            total += member.file_size"),
            source.replace("self._check_expanded_size(total)", "self.emit(total)"),
        ):
            with self.subTest(source=valid):
                self.assertEqual(check_file("core/zip_budget.py", valid.encode()), [])
        self.assertEqual(check_file("core/other.py", source.encode()), [])

    def rules(self, source: str, path: str = "tests/test_example_unit.py") -> list[str]:
        return [v.rule for v in check_file(path, source.encode())]

    def test_tests_do_not_change_app_state_at_import(self) -> None:
        for source in ("app.dependency_overrides[get_store] = lambda: store\n",
                       "app.dependency_overrides.update({get_store: store})\n",
                       "class TestX:\n    app.dependency_overrides[get_store] = store\n",
                       "if True:\n    setup_module(None)\n"):
            with self.subTest(source=source):
                self.assertEqual(self.rules(source), ["test_import_state"])
        self.assertEqual(self.rules("_saved_dependency_overrides = {}\n_saved_dependency_overrides.update(x)\n"
                                    "saved = dict(app.dependency_overrides)\n"
                                    "def fixture():\n    app.dependency_overrides[get_store] = store\n"
                                    "def setup_module(module):\n    pass\n"), [])

    def test_tests_use_seeded_randomness(self) -> None:
        for call in ("np.random.rand(3)", "numpy.random.seed(0)", "os.urandom(8)", "np.random.default_rng()",
                     "default_rng()", "random.Random()", "np.random.RandomState()"):
            with self.subTest(call=call):
                self.assertEqual(self.rules(f"value = {call}\n"), ["unseeded_random"])
        self.assertEqual(self.rules("rng = np.random.default_rng(0)\nvalue = rng.random(3)\n"
                                    "other = random.Random(7).random()\nseed = np.random.SeedSequence(1)\n"), [])

    def test_application_imports_fail_instead_of_skipping(self) -> None:
        source = "try:\n    from core.converter import run\nexcept {error}:\n    pytest.skip('missing', allow_module_level=True)\n"
        for error in ("ImportError", "ModuleNotFoundError", "(ImportError, OSError)"):
            self.assertEqual(self.rules(source.format(error=error)), ["application_import_skip"])
        self.assertEqual(self.rules(source.replace("core.converter", "sqlalchemy").format(error="ImportError")), [])
        self.assertEqual(self.rules(source.format(error="ImportError").replace("pytest.skip", "raise RuntimeError")), [])

    def test_monkeypatch_raising_false_needs_an_allowlisted_absent_attribute(self) -> None:
        for call in ("monkeypatch.setattr(module, 'LIMIT', 1, raising=False)",
                     "monkeypatch.setattr('core.module.LIMIT', 1, raising=False)",
                     "monkeypatch.setattr(module, name, 1, raising=False)"):
            self.assertEqual(self.rules(call + "\n"), ["monkeypatch_raising_false"])
        self.assertEqual(self.rules("monkeypatch.setattr(module, 'LIMIT', 1)\n"), [])
        for call in ("monkeypatch.setattr(sys, 'frozen', True, raising=False)",
                     "monkeypatch.setattr('sys.frozen', 'macosx_app', raising=False)"):
            self.assertEqual(self.rules(call + "\n", "tests/test_source_dependencies_unit.py"), [])
        self.assertEqual(self.rules("monkeypatch.setattr('sys.other', 'frozen', raising=False)\n",
                                    "tests/test_source_dependencies_unit.py"), ["monkeypatch_raising_false"])

    def test_test_modules_stay_below_the_line_ceiling(self) -> None:
        self.assertEqual(self.rules("x = 1\n" * TEST_FILE_LINE_CEILING), [])
        self.assertEqual(self.rules("x = 1\n" * (TEST_FILE_LINE_CEILING + 1)), ["test_file_size"])
        self.assertEqual(self.rules("x = 1\n" * (TEST_FILE_LINE_CEILING + 1), "tests/helpers_example.py"), [])
        path, baseline = next(iter(TEST_FILE_LINE_BASELINE.items()))
        self.assertEqual(self.rules("x = 1\n" * baseline, path), [])
        self.assertEqual(self.rules("x = 1\n" * (baseline + 1), path), ["test_file_size"])

    def test_repository_scan_reads_violating_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "core").mkdir()
            (root / "core" / "example.py").write_text("from fastapi import HTTPException", encoding="utf-8")
            failures = check_repository(root, ["core/example.py"])
            self.assertEqual([(v.path, v.line, v.rule) for v in failures], [("core/example.py", 1, "core_http_boundary")])


if __name__ == "__main__":
    unittest.main()
