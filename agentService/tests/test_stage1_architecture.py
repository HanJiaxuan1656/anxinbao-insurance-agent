"""阶段一架构边界、统一异常响应与 CORS 配置的回归测试。"""

import ast
from pathlib import Path
import unittest

from fastapi.testclient import TestClient

from app.core.config import AppSettings
import app.main as app_main


APP_MODULES_DIR = Path(__file__).resolve().parents[1] / "app" / "modules"


class Stage1ArchitectureTests(unittest.TestCase):
    def test_modules_never_import_other_modules_repositories(self):
        violations: list[str] = []
        for py_file in APP_MODULES_DIR.rglob("*.py"):
            rel_parts = py_file.relative_to(APP_MODULES_DIR).parts
            current_module = rel_parts[0]
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    parts = node.module.split(".")
                    if (
                        len(parts) >= 4
                        and parts[0] == "app"
                        and parts[1] == "modules"
                        and parts[2] != current_module
                        and "repository" in parts[3:]
                    ):
                        violations.append(
                            f"{current_module}/{py_file.name}: imports {node.module}"
                        )
        self.assertEqual(violations, [], f"存在跨模块直接依赖 Repository：{violations}")

    def test_cors_origins_parses_comma_separated_env_values(self):
        parsed = AppSettings(
            CORS_ORIGINS="https://a.example.com, https://b.example.com "
        )
        self.assertEqual(
            parsed.cors_origins,
            ["https://a.example.com", "https://b.example.com"],
        )

    def test_http_and_validation_errors_return_unified_json_envelope(self):
        # 仅挂载路由/异常处理器验证响应格式，不触发真实数据库连接 lifespan
        client = TestClient(app_main.app, raise_server_exceptions=False)
        not_found = client.get("/api/v1/nonexistent-endpoint")
        self.assertEqual(not_found.status_code, 404)
        body = not_found.json()
        self.assertEqual(body["code"], "http_404")
        self.assertIn("message", body)
        self.assertIn("detail", body)

        invalid = client.post("/api/v1/auth/login", json={})
        self.assertEqual(invalid.status_code, 422)
        err_body = invalid.json()
        self.assertEqual(err_body["code"], "validation_error")
        self.assertEqual(err_body["message"], "请求参数校验失败")
        self.assertIsInstance(err_body["detail"], list)

    def test_routers_and_factories_use_unified_assembly(self):
        from types import SimpleNamespace
        from app.usecases import factories

        # 验证统一工厂能在无跨模块初始化环的情况下完成全部服务装配
        dummy_session = SimpleNamespace()
        claim_svc = factories.build_claim_service(dummy_session)
        self.assertIsNotNone(claim_svc.audit_service)
        self.assertIsNotNone(claim_svc.user_lookup)
        self.assertIsNotNone(claim_svc.policy_service.legacy_profile_lookup)

        checkout = factories.build_order_checkout_usecase(dummy_session)
        self.assertIs(checkout.plan_service.pricing_service, checkout.pricing_service)
        self.assertIs(checkout.policy_service.legacy_profile_lookup, checkout.plan_service)

        # 验证核心业务/工作台路由均委托给 factories，而非散落各自手工组装
        router_paths = list(APP_MODULES_DIR.rglob("*router.py"))
        self.assertGreaterEqual(len(router_paths), 10)
        for router_file in router_paths:
            source = router_file.read_text(encoding="utf-8")
            self.assertIn(
                "app.usecases.factories",
                source,
                f"路由 {router_file.relative_to(APP_MODULES_DIR)} 未统一委托 factories 装配服务",
            )


if __name__ == "__main__":
    unittest.main()
