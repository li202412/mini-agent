import ast
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

FORBIDDEN_IMPORTS = {
    "mini_agent": {"rich", "httpx", "mini_ai", "mini_coding"},
    "mini_ai": {"rich", "mini_coding"},
}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.add(node.module.split(".")[0])
    return modules


def test_package_import_boundaries() -> None:
    violations: list[str] = []
    for package, forbidden in FORBIDDEN_IMPORTS.items():
        for file in sorted((SRC / package).rglob("*.py")):
            for module in sorted(_imported_modules(file) & forbidden):
                violations.append(f"{file.relative_to(SRC)} imports {module}")
    assert violations == []


def test_mini_agent_depends_only_on_the_standard_library() -> None:
    allowed = set(sys.stdlib_module_names) | {"mini_agent"}
    violations: list[str] = []
    for file in sorted((SRC / "mini_agent").rglob("*.py")):
        for module in sorted(_imported_modules(file) - allowed):
            violations.append(f"{file.relative_to(SRC)} imports {module}")
    assert violations == []
