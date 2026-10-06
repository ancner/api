import ast
from pathlib import Path


def test_inward_dependency_boundaries() -> None:
    root = Path(__file__).parents[1] / "src" / "api_platform"
    forbidden = {
        "application": (
            "fastapi",
            "sqlalchemy",
            "redis",
            "api_platform.infrastructure",
            "api_platform.bootstrap",
        ),
        "domain": (
            "fastapi",
            "sqlalchemy",
            "redis",
            "api_platform.presentation",
            "api_platform.infrastructure",
            "api_platform.bootstrap",
        ),
        "presentation": ("sqlalchemy", "redis", "api_platform.infrastructure"),
        "infrastructure": ("fastapi", "api_platform.presentation", "api_platform.bootstrap"),
    }
    violations = []
    for layer, prefixes in forbidden.items():
        for source in (root / layer).rglob("*.py"):
            for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
                imports = []
                if isinstance(node, ast.ImportFrom):
                    imports = [node.module or ""]
                elif isinstance(node, ast.Import):
                    imports = [entry.name for entry in node.names]
                for module in imports:
                    if any(
                        module == prefix or module.startswith(prefix + ".") for prefix in prefixes
                    ):
                        violations.append(f"{source.name}: {module}")
    assert violations == []
