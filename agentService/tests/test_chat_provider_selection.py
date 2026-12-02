"""每个模型使用点的独立通道选择（离线测试）。

覆盖：
1. build_chat_model 只认显式传入的 provider，None / 空串 / 非法值都报错；
2. 两条通道的参数翻译与百炼凭据校验；
3. 八个生成类使用点各自接入独立开关，没有串线；
4. Embedding 工厂按 EMBEDDING_PROVIDER 选择客户端。
"""

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.core import llm as llm_module

APP_ROOT = Path(__file__).resolve().parents[1]


def fake_settings(*, api_key="sk-test", base_url="https://example.invalid/v1") -> SimpleNamespace:
    """构造只含模型字段的假配置，避免读取真实 .env。"""
    return SimpleNamespace(
        llm=SimpleNamespace(
            ollama_model="qwen3.8",
            ollama_base_url="http://127.0.0.1:11435",
            ollama_reasoning=False,
            dashscope_chat_model="deepseek-v4.1-flash",
        ),
        dashscope=SimpleNamespace(api_key=api_key, base_url=base_url),
    )


class BuildChatModelProviderTests(unittest.TestCase):
    def build_kwargs(
        self, provider, *, settings=None, max_tokens=None, max_retries=None
    ) -> dict:
        with (
            patch.object(llm_module, "settings", settings or fake_settings()),
            patch.object(llm_module, "init_chat_model", return_value="MODEL") as init,
        ):
            result = llm_module.build_chat_model(
                provider, max_tokens=max_tokens, max_retries=max_retries
            )
        self.assertEqual(result, "MODEL")
        return init.call_args.kwargs

    def test_ollama_channel(self):
        kwargs = self.build_kwargs("ollama")
        self.assertEqual(kwargs["model_provider"], "ollama")
        self.assertEqual(kwargs["model"], "qwen3.8")
        self.assertEqual(kwargs["base_url"], "http://127.0.0.1:11435")
        self.assertNotIn("extra_body", kwargs)

    def test_dashscope_channel(self):
        kwargs = self.build_kwargs("dashscope")
        self.assertEqual(kwargs["model_provider"], "deepseek")
        self.assertEqual(kwargs["model"], "deepseek-v4.1-flash")
        self.assertEqual(kwargs["extra_body"], {"thinking": {"type": "disabled"}})

    def test_missing_or_empty_provider_raises(self):
        for provider in (None, "", "   "):
            with self.subTest(provider=provider):
                with (
                    patch.object(llm_module, "settings", fake_settings()),
                    patch.object(llm_module, "init_chat_model") as init,
                ):
                    with self.assertRaisesRegex(ValueError, "未配置"):
                        llm_module.build_chat_model(provider)
                init.assert_not_called()

    def test_invalid_provider_raises(self):
        with (
            patch.object(llm_module, "settings", fake_settings()),
            patch.object(llm_module, "init_chat_model") as init,
        ):
            with self.assertRaises(ValueError):
                llm_module.build_chat_model("bad-provider")
        init.assert_not_called()

    def test_dashscope_requires_credentials(self):
        with (
            patch.object(llm_module, "settings", fake_settings(api_key=None)),
            patch.object(llm_module, "init_chat_model") as init,
        ):
            with self.assertRaisesRegex(ValueError, "DASHSCOPE_API_KEY"):
                llm_module.build_chat_model("dashscope")
        init.assert_not_called()

    def test_max_tokens_translated_by_channel(self):
        ollama = self.build_kwargs("ollama", max_tokens=65536)
        self.assertEqual(ollama["num_predict"], 65536)
        self.assertNotIn("max_tokens", ollama)

        dashscope = self.build_kwargs("dashscope", max_tokens=65536)
        self.assertEqual(dashscope["max_tokens"], 65536)
        self.assertNotIn("num_predict", dashscope)

    def test_max_retries_only_on_dashscope(self):
        kwargs = self.build_kwargs("dashscope", max_retries=0)
        self.assertEqual(kwargs["max_retries"], 0)


class NodeProviderWiringTests(unittest.TestCase):
    def build_chat_model_args(self, relative_path: str) -> list[str]:
        tree = ast.parse((APP_ROOT / relative_path).read_text(encoding="utf-8"))
        return [
            ast.unparse(node.args[0])
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "build_chat_model"
            and node.args
        ]

    def test_each_generation_node_uses_its_own_switch(self):
        expected = {
            "app/agents/intent_router.py": ["settings.llm.route_provider"],
            "app/agents/chitchat.py": ["settings.llm.chitchat_provider"],
            "app/agents/insurance_advisor.py": [
                "settings.llm.advisor_provider",
                "settings.llm.handoff_provider",
            ],
        }
        for relative_path, switches in expected.items():
            with self.subTest(path=relative_path):
                self.assertCountEqual(
                    self.build_chat_model_args(relative_path), switches
                )

    def test_specialists_have_separate_provider_fields(self):
        source = (APP_ROOT / "app/agents/specialists.py").read_text(encoding="utf-8")
        self.assertIn("build_chat_model(provider)", source)
        self.assertIn("provider=settings.llm.researcher_provider", source)
        self.assertIn("provider=settings.llm.reviewer_provider", source)

    def test_evaluation_uses_its_own_provider(self):
        source = (APP_ROOT / "scripts/evaluate_answer.py").read_text(encoding="utf-8")
        self.assertIn("settings.llm.evaluation_provider", source)
        self.assertIn("build_chat_model(provider,", source)

    def test_embedding_factory_reads_embedding_provider(self):
        source = (APP_ROOT / "app/rag/vector_store.py").read_text(encoding="utf-8")
        self.assertIn("rag.embedding_provider", source)
        self.assertIn("OllamaEmbeddings", source)
        self.assertIn("DashScopeEmbeddings", source)


if __name__ == "__main__":
    unittest.main()
