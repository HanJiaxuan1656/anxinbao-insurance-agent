"""架构分层与代码边界静态回归校验。"""

from __future__ import annotations

import ast
from pathlib import Path
import unittest
from unittest.mock import patch

from app.core.config import AppSettings, DatabaseSettings
from app.infra import checkpointer, thread_coordination

APP_ROOT = Path(__file__).resolve().parents[1] / "app"


def _collect_top_level_imports() -> dict[str, set[str]]:
    edges: dict[str, set[str]] = {}
    for py_file in APP_ROOT.rglob("*.py"):
        rel = py_file.relative_to(APP_ROOT).as_posix()
        mod = "app." + rel[:-3].replace("/", ".")
        if mod.endswith(".__init__"):
            mod = mod[:-9]
        tree = ast.parse(py_file.read_text(encoding="utf-8-sig"))
        deps: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                if node.level:
                    parts = mod.split(".")
                    base = (
                        parts[: len(parts) - node.level + 1]
                        if py_file.name == "__init__.py"
                        else parts[: len(parts) - node.level]
                    )
                    target = ".".join(base + ([node.module] if node.module else []))
                else:
                    target = node.module or ""
                if target.startswith("app."):
                    deps.add(target)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("app."):
                        deps.add(alias.name)
        edges[mod] = deps
    return edges


class ArchitectureBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.edges = _collect_top_level_imports()

    def test_no_file_level_import_cycles(self) -> None:
        index: dict[str, int] = {}
        low: dict[str, int] = {}
        stack: list[str] = []
        on_stack: set[str] = set()
        cycles: list[list[str]] = []
        counter = [0]

        def strongconnect(node: str) -> None:
            index[node] = low[node] = counter[0]
            counter[0] += 1
            stack.append(node)
            on_stack.add(node)
            for nxt in self.edges.get(node, ()):
                if nxt not in self.edges:
                    continue
                if nxt not in index:
                    strongconnect(nxt)
                    low[node] = min(low[node], low[nxt])
                elif nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if low[node] == index[node]:
                scc: list[str] = []
                while True:
                    member = stack.pop()
                    on_stack.remove(member)
                    scc.append(member)
                    if member == node:
                        break
                if len(scc) > 1:
                    cycles.append(sorted(scc))

        for mod in sorted(self.edges):
            if mod not in index:
                strongconnect(mod)

        self.assertEqual(cycles, [], f"发现顶层循环导入: {cycles}")

    def test_product_does_not_depend_on_pricing(self) -> None:
        violations = [
            (mod, dep)
            for mod, deps in self.edges.items()
            if mod.startswith("app.modules.product")
            for dep in deps
            if dep.startswith("app.modules.pricing")
        ]
        self.assertEqual(violations, [])

    def test_auth_does_not_depend_on_audit(self) -> None:
        violations = [
            (mod, dep)
            for mod, deps in self.edges.items()
            if mod.startswith("app.modules.auth")
            for dep in deps
            if dep.startswith("app.modules.audit")
        ]
        self.assertEqual(violations, [])

    def test_domain_modules_do_not_import_agents_except_chat_entrypoint(self) -> None:
        violations = [
            (mod, dep)
            for mod, deps in self.edges.items()
            if mod.startswith("app.modules.")
            and not mod.startswith("app.modules.chat.")
            for dep in deps
            if dep.startswith("app.agents")
        ]
        self.assertEqual(violations, [])

    def test_no_test_stub_default_branches_in_agents_or_coordination(self) -> None:
        targets = list((APP_ROOT / "agents").rglob("*.py")) + [
            APP_ROOT / "infra" / "thread_coordination.py"
        ]
        violations: list[str] = []
        for py_file in targets:
            if py_file.name == "dependencies.py":
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8-sig"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and (
                    node.id.startswith("_DEFAULT_") or node.id.startswith("_BUILTIN_")
                ):
                    violations.append(f"{py_file.relative_to(APP_ROOT)}:{node.lineno}:{node.id}")
                if isinstance(node, ast.alias) and node.name == "AsyncSessionFactory":
                    violations.append(f"{py_file.relative_to(APP_ROOT)}:{node.lineno}:AsyncSessionFactory")
        self.assertEqual(violations, [])

    def test_safe_defaults_and_independent_coordination_pool_limit(self) -> None:
        import os

        # 排除本地 .env 与当前进程环境变量，确保代码默认值关闭调试模式。
        env_without_debug = {k: v for k, v in os.environ.items() if k != "APP_DEBUG"}
        with patch.dict(os.environ, env_without_debug, clear=True):
            app_defaults = AppSettings(_env_file=None)
        self.assertFalse(app_defaults.debug)

        db_defaults = DatabaseSettings(_env_file=None, DB_POOL_SIZE=20, DB_MAX_OVERFLOW=20)
        self.assertEqual(db_defaults.coordination_pool_size, 16)
        self.assertEqual(db_defaults.checkpoint_pool_min_size, 1)
        self.assertEqual(db_defaults.checkpoint_pool_max_size, 5)
        with patch.object(thread_coordination, "settings") as fake_settings:
            fake_settings.db = db_defaults
            self.assertEqual(thread_coordination._coordination_limit(), 16)

    def test_checkpointer_pool_is_lazy(self) -> None:
        self.assertIsNone(checkpointer.checkpoint_pool)


if __name__ == "__main__":
    unittest.main()
