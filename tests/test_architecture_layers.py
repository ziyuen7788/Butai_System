import ast
import pathlib

FORBIDDEN_SERVICE_IMPORTS = {"discord", "asyncpg", "redis", "aiohttp"}

def test_services_layer_has_no_forbidden_io_or_discord_imports():
    """確保 services/ 純邏輯層嚴格遵守分層規則，不匯入 Discord、資料庫或網路套件"""
    violations: list[str] = []
    for path in sorted(pathlib.Path("services").glob("*.py")):
        if path.name.startswith("_"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_pkg = alias.name.split(".")[0]
                    if top_pkg in FORBIDDEN_SERVICE_IMPORTS:
                        violations.append(f"{path}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_pkg = node.module.split(".")[0]
                if top_pkg in FORBIDDEN_SERVICE_IMPORTS:
                    violations.append(f"{path}:{node.lineno} from {node.module} import ...")

    assert not violations, f"services/ 層發現違反分層純淨度的匯入: {violations}"
