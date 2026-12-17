"""Check repository boundaries without importing application dependencies."""
from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
import json
import posixpath
import subprocess
import sys
import re

TEXT_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".cjs", ".mjs", ".json", ".yaml", ".yml", ".md", ".mdc", ".rst", ".txt", ".css", ".toml"}


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    rule: str
    message: str


TEST_FILE_LINE_CEILING = 2500
# Existing larger test modules keep 50 lines of headroom for focused fixes; split them by
# domain rather than raising these caps.
TEST_FILE_LINE_BASELINE = {
    "tests/test_bambu_3mf_writer_unit.py": 3157,
    "tests/test_converter_preview_unit.py": 3373,
    "tests/test_converter_recipe_override_unit.py": 3116,
    "tests/test_converter_replace_integration_unit.py": 2565,
    "tests/test_five_color_api_unit.py": 3259,
    "tests/test_material_sync_api_unit.py": 3849,
    "tests/test_pipeline_step_modules_unit.py": 2858,
    "tests/test_vector_engine_fixes_unit.py": 3735,
    "tests/test_vector_matched_rgb_overrides_unit.py": 2559,
}
# raising=False hides a renamed or misspelled target, so it is kept only where the
# attribute is genuinely absent: a platform-only constant, a PyInstaller flag or a builtin shadow.
RAISING_FALSE_ALLOWLIST = {
    ("tests/test_material_library_validation_unit.py", "CREATE_NO_WINDOW"),
    ("tests/test_resource_paths_unit.py", "_MEIPASS"),
    ("tests/test_source_dependencies_unit.py", "frozen"),
    ("tests/test_task_parallelism_runtime_unit.py", "open"),
}
SEEDED_RANDOM_CONSTRUCTORS = {"default_rng", "RandomState", "Random"}
NUMPY_RANDOM_TYPES = {"Generator", "SeedSequence", "BitGenerator", "PCG64", "PCG64DXSM", "Philox", "SFC64", "MT19937"}
APPLICATION_PACKAGES = {"api", "core", "utils"}
DICT_MUTATORS = {"update", "setdefault", "pop", "popitem", "clear", "__setitem__", "__delitem__"}


def check_test_hygiene(path: str, tree: ast.Module, line_count: int) -> list[Violation]:
    """Reject import-time state, unseeded randomness, hidden skips and unbounded test modules."""
    failures = []
    if PurePosixPath(path).name.startswith("test_"):
        ceiling = TEST_FILE_LINE_BASELINE.get(path, TEST_FILE_LINE_CEILING)
        if line_count > ceiling:
            failures.append(Violation(path, ceiling + 1, "test_file_size",
                                      f"Test modules stay within {ceiling} lines; split this one by domain with shared helpers."))
    module_scope = [tree]
    while module_scope:
        for node in ast.iter_child_nodes(module_scope.pop()):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            module_scope.append(node)
            target = node.func if isinstance(node, ast.Call) else None
            targets = node.targets if isinstance(node, (ast.Assign, ast.Delete)) else [node.target] if isinstance(node, ast.AugAssign) else []
            if isinstance(target, ast.Attribute) and target.attr in DICT_MUTATORS:
                targets = [target.value]
            if any(isinstance(sub, ast.Attribute) and sub.attr == "dependency_overrides"
                   for item in targets for sub in ast.walk(item)):
                failures.append(Violation(path, node.lineno, "test_import_state",
                                          "Install app.dependency_overrides in a fixture that restores them."))
            if isinstance(target, ast.Name) and target.id in {"setup_module", "teardown_module"}:
                failures.append(Violation(path, node.lineno, "test_import_state",
                                          "Let pytest call module setup; use a fixture for shared state."))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            parts = ast.unparse(func).split(".")
            unseeded = parts[-1] in SEEDED_RANDOM_CONSTRUCTORS and not node.args and not node.keywords
            legacy = (len(parts) >= 3 and parts[-3] in {"np", "numpy"} and parts[-2] == "random"
                      and parts[-1] not in SEEDED_RANDOM_CONSTRUCTORS | NUMPY_RANDOM_TYPES)
            if unseeded or legacy or parts[-1] == "urandom":
                failures.append(Violation(path, node.lineno, "unseeded_random",
                                          "Use a seeded generator, such as np.random.default_rng(0), so failures reproduce."))
            if isinstance(func, ast.Attribute) and func.attr == "setattr" and any(
                keyword.arg == "raising" and isinstance(keyword.value, ast.Constant) and keyword.value.value is False
                for keyword in node.keywords
            ):
                literal = [arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else None
                           for arg in node.args]
                # setattr("pkg.mod.attr", value) names a dotted path; setattr(obj, "attr", value) a name.
                if len(literal) == 2 and literal[0] is not None:
                    attribute = literal[0].rsplit(".", 1)[-1]
                else:
                    attribute = literal[1] if len(literal) >= 3 and literal[1] is not None else ""
                if (path, attribute) not in RAISING_FALSE_ALLOWLIST:
                    failures.append(Violation(path, node.lineno, "monkeypatch_raising_false",
                                              "Patch an existing attribute; raising=False hides renamed targets."))
        elif isinstance(node, ast.Try):
            modules = [alias.name for item in node.body if isinstance(item, ast.Import) for alias in item.names]
            modules += [item.module or "" for item in node.body if isinstance(item, ast.ImportFrom) and not item.level]
            if not any(module.split(".")[0] in APPLICATION_PACKAGES for module in modules):
                continue
            for handler in node.handlers:
                caught = ast.unparse(handler.type) if handler.type is not None else ""
                skips = any(isinstance(call, ast.Call) and ast.unparse(call.func).split(".")[-1] == "skip"
                            for call in ast.walk(handler))
                if skips and ("ImportError" in caught or "ModuleNotFoundError" in caught):
                    failures.append(Violation(path, node.lineno, "application_import_skip",
                                              "Import application code directly; a broken import must fail, not skip."))
    return failures


def check_changed_annotations(path: str, before: str, after: str) -> list[Violation]:
    if Path(path).parts[0] not in {"api", "core"} or not path.endswith(".py"):
        return []

    def functions(source: str) -> dict[tuple[str, ...], tuple[ast.FunctionDef | ast.AsyncFunctionDef, bool]]:
        result = {}
        counts: dict[tuple[str, ...], int] = {}

        def visit(parent: ast.AST, scope: tuple[str, ...], class_scope: bool = False) -> None:
            for child in ast.iter_child_nodes(parent):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    name_key = (*scope, child.name)
                    counts[name_key] = counts.get(name_key, 0) + 1
                    key = (*scope, f"{child.name}#{counts[name_key]}")
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        static = any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in child.decorator_list)
                        result[key] = child, class_scope and not static
                    visit(child, key, isinstance(child, ast.ClassDef))
                else:
                    # Conditional definitions retain their containing lexical scope.
                    visit(child, scope, class_scope)

        visit(ast.parse(source.removeprefix("\ufeff")), ())
        return result

    # Invalid current Python is reported by check_file; invalid base is a setup error.
    old = functions(before)
    try:
        current = functions(after)
    except SyntaxError:
        return []
    failures = []
    for key, (node, method) in current.items():
        if key in old and ast.dump(old[key][0], include_attributes=False) == ast.dump(node, include_attributes=False):
            continue
        positional = [*node.args.posonlyargs, *node.args.args]
        parameters = [*positional, *node.args.kwonlyargs]
        parameters.extend(arg for arg in (node.args.vararg, node.args.kwarg) if arg is not None)
        missing = [arg.arg for arg in parameters if arg.annotation is None and not (
            method and positional and arg is positional[0] and arg.arg in {"self", "cls"}
        )]
        if node.returns is None:
            missing.append("return")
        if missing:
            failures.append(Violation(path, node.lineno, "changed_function_annotations", f"Changed function {node.name} needs annotations for: {', '.join(missing)}"))
    return failures


def check_file(path: str, data: bytes) -> list[Violation]:
    name = Path(path)
    failures: list[Violation] = []
    if name.parts[0] in {"frontend", "electron"} and name.name in {"package-lock.json", "npm-shrinkwrap.json", "yarn.lock"}:
        failures.append(Violation(path, 1, "pnpm_lockfile", "Use the pinned pnpm package manager and lockfile."))
    if name.parts[0] == "machine_registry" and name.suffix.lower() == ".stl":
        failures.append(Violation(path, 1, "native_bed_reference_only", "Registry entries reference installed slicer bed filenames; do not bundle STL models here."))
    if (name.suffix == ".json" and name.parts[0] == "printer_profiles") or (
        name.parts[0] == "machine_registry" and "metadata_templates" in name.parts
    ):
        failures.append(Violation(path, 1, "native_configuration_owner", "Native project configurations belong to FatCat, not copied picker templates."))
    if name.suffix not in TEXT_SUFFIXES:
        return failures
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        failures.append(Violation(path, data[:exc.start].count(b"\n") + 1, "utf8_text", "Save source text as UTF-8."))
        return failures
    if name.suffix != ".py":
        return failures
    try:
        tree = ast.parse(source.removeprefix("\ufeff"), filename=path)
    except SyntaxError as exc:
        failures.append(Violation(path, exc.lineno or 1, "python_syntax", "Python source must parse."))
        return failures
    if name.parts[0] == "tests":
        failures.extend(check_test_hygiene(path, tree, source.count("\n") + (not source.endswith("\n"))))
    print_names = {"print"}
    builtin_names = {"builtins"}
    for node in ast.walk(tree):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
            builtin_names.update(alias.asname or alias.name for alias in node.names if alias.name == "builtins")
        elif isinstance(node, ast.ImportFrom):
            modules = [node.module or ""] if not node.level else []
            if node.module == "builtins":
                print_names.update(alias.asname or alias.name for alias in node.names if alias.name == "print")
        if name.parts[0] == "core" and any(module.split(".")[0] in {"fastapi", "starlette"} for module in modules):
            failures.append(Violation(path, node.lineno, "core_http_boundary", "Raise domain errors in core; translate HTTP errors at API boundaries."))
    if path == "core/zip_budget.py":
        for cls in tree.body:
            if not isinstance(cls, ast.ClassDef) or cls.name != "ZipBudget":
                continue
            for method in cls.body:
                if not isinstance(method, ast.FunctionDef) or method.name != "preflight":
                    continue
                for loop, following in zip(method.body, method.body[1:]):
                    if not isinstance(loop, ast.For) or loop.orelse or not loop.body:
                        continue
                    if any(isinstance(node, (ast.Break, ast.Continue)) for node in ast.walk(loop)):
                        continue
                    last = loop.body[-1]
                    if not isinstance(last, ast.Expr) or not isinstance(last.value, ast.Call):
                        continue
                    call = last.value
                    if (ast.dump(call.func) == ast.dump(ast.parse("self._check_expanded_size", mode="eval").body)
                            and len(call.args) == 1 and isinstance(call.args[0], ast.Name) and not call.keywords
                            and ast.dump(last) == ast.dump(following)):
                        failures.append(Violation(path, following.lineno, "repeated_zip_validation",
                                                  "Do not repeat the final ZIP budget check after the loop; guard empty-input validation separately."))
    if name.parts[0] == "api":
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            direct = isinstance(func, ast.Name) and func.id in print_names
            qualified = isinstance(func, ast.Attribute) and func.attr == "print" and isinstance(func.value, ast.Name) and func.value.id in builtin_names
            if direct or qualified:
                failures.append(Violation(path, node.lineno, "api_structured_logging", "Use structured logging for API and worker diagnostics."))
            for keyword in node.keywords:
                if keyword.arg != "extra" or not isinstance(keyword.value, ast.Dict):
                    continue
                for key, value in zip(keyword.value.keys, keyword.value.values):
                    if (isinstance(key, ast.Constant) and key.value == "event"
                            and isinstance(value, ast.Constant) and isinstance(value.value, str)
                            and re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*", value.value) is None):
                        failures.append(Violation(path, value.lineno, "event_snake_case", "Literal structured event names use lower snake_case."))
    return failures


def check_repository(root: Path, paths: list[str]) -> list[Violation]:
    return [failure for path in paths for failure in check_file(path, (root / path).read_bytes())]


def check_registry_assets(contents: dict[str, bytes], symlinks: dict[str, str] | None = None) -> list[Violation]:
    path = "machine_registry/registry.json"
    if path not in contents:
        return []
    failures = []
    def resolved_asset(asset: str) -> bool:
        target = f"machine_registry/{asset}"
        seen = set()
        while target in (symlinks or {}):
            if target in seen:
                return False
            seen.add(target)
            link = symlinks[target]
            target = posixpath.normpath(posixpath.join(posixpath.dirname(target), link))
        return target.startswith("machine_registry/") and target in contents
    try:
        registry = json.loads(contents[path])
        for slicer in registry["slicers"]:
            rows = [(row, "thumbnail") for row in slicer.get("machines", [])]
            rows.extend((row, "image") for row in slicer.get("build_plates", []))
            for row, key in rows:
                asset = row[key]
                if (not isinstance(asset, str) or not asset
                        or PurePosixPath(asset).is_absolute() or PureWindowsPath(asset).drive
                        or "\\" in asset or ".." in PurePosixPath(asset).parts
                        or not resolved_asset(asset)):
                    failures.append(Violation(path, 1, "registry_asset_path", f"{key} must name an existing relative registry asset: {asset!r}"))
            for machine in slicer.get("machines", []):
                bed = machine.get("bed_model")
                if bed and (not isinstance(bed, str) or "/" in bed or "\\" in bed or PureWindowsPath(bed).drive):
                    failures.append(Violation(path, 1, "native_bed_filename", "Native bed models must be upstream filenames, not paths."))
                for nozzle in machine.get("nozzles", []):
                    if "template" in nozzle:
                        failures.append(Violation(path, 1, "native_configuration_owner", "Picker nozzle entries must not carry a native project template path."))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        failures.append(Violation(path, 1, "registry_shape", f"Cannot validate registry assets: {exc}"))
    return failures


def renamed_paths(root: Path, base: str, head: str | None = None) -> dict[str, str]:
    fields = subprocess.check_output(
        ["git", "diff", "--find-renames", "--name-status", "-z", base, *([head] if head else []), "--"],
        cwd=root,
    ).decode("utf-8").split("\0")
    result = {}
    index = 0
    while index < len(fields) and fields[index]:
        status, old_path = fields[index:index + 2]
        index += 2
        if status.startswith(("R", "C")):
            new_path = fields[index]
            index += 1
            if status.startswith("R"):
                result[new_path] = old_path
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="HEAD", help="Compare functions against this commit; defaults to HEAD for local edits")
    parser.add_argument("--head", help="Inspect this committed tree instead of the current working tree")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1], help="Repository to inspect; permits a trusted evaluator to inspect a candidate")
    args = parser.parse_args()
    root = args.root.resolve()
    base = subprocess.check_output(["git", "rev-parse", "--verify", f"{args.base}^{{commit}}"], cwd=root, text=True).strip()
    base_paths = set(subprocess.check_output(["git", "ls-tree", "-rz", "--name-only", base], cwd=root).decode("utf-8").split("\0"))
    if args.head:
        head = subprocess.check_output(["git", "rev-parse", "--verify", f"{args.head}^{{commit}}"], cwd=root, text=True).strip()
        files = sorted(filter(None, subprocess.check_output(["git", "ls-tree", "-rz", "--name-only", head], cwd=root).decode("utf-8").split("\0")))
        contents = {path: subprocess.check_output(["git", "show", f"{head}:{path}"], cwd=root) for path in files}
    else:
        paths = subprocess.check_output(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root).decode("utf-8").split("\0")
        files = sorted({path for path in paths if path and (root / path).is_file()})
        contents = {path: (root / path).read_bytes() for path in files}
    if args.head:
        entries = subprocess.check_output(["git", "ls-tree", "-rz", head], cwd=root).split(b"\0")
        symlink_paths = {entry.split(b"\t", 1)[1].decode() for entry in entries if entry.startswith(b"120000 ")}
        symlinks = {path: contents[path].decode("utf-8") for path in symlink_paths}
    else:
        symlinks = {path: str((root / path).readlink()) for path in files if (root / path).is_symlink()}
    renames = renamed_paths(root, base, args.head)
    failures = check_registry_assets(contents, symlinks)
    for path, data in contents.items():
        failures.extend(check_file(path, data))
        if Path(path).parts[0] in {"api", "core"} and path.endswith(".py"):
            old_path = renames.get(path, path)
            before = subprocess.check_output(["git", "show", f"{base}:{old_path}"], cwd=root).decode("utf-8") if old_path in base_paths else ""
            try:
                after = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
            failures.extend(check_changed_annotations(path, before, after))
    for failure in failures:
        print(f"{failure.path}:{failure.line}: {failure.rule}: {failure.message}")
    print(f"Repository static boundaries: {len(files)} files, {len(failures)} violations")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
