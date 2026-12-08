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
