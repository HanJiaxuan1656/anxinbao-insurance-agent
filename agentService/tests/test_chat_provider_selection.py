"""节点级生成模型通道选择的离线测试。

覆盖两点：
1. build_chat_model 的 provider 入参优先于全局 CHAT_PROVIDER，None 时回退；
2. 五个调用点分别接入各自的节点级开关，没有串线。
"""

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.core import llm as llm_module

APP_ROOT = Path(__file__).resolve().parents[1]


def fake_settings(provider: str) -> SimpleNamespace:
    """构造只含模型字段的假配置，避免读取真实 .env。"""
    return SimpleNamespace(
        llm=SimpleNamespace(
            provider=provider,
            ollama_model="qwen3.8",
            ollama_base_url="http://127.0.0.1:11435",
            ollama_reasoning=False,
            dashscope_chat_model="deepseek-v4.1-flash",
            request_timeout_seconds=45.0,
            stream_chunk_timeout_seconds=25.0,
            max_retries=2,
        ),
        dashscope=SimpleNamespace(
            api_key="sk-test",
            base_url="https://example.invalid/v1",
        ),
    )


class BuildChatModelProviderTests(unittest.TestCase):
    def build_kwargs(
        self,
        provider: str | None,
        global_provider: str = "dashscope",
        max_tokens: int | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        stream_chunk_timeout: float | None = None,
    ) -> dict:
        with (
            patch.object(llm_module, "settings", fake_settings(global_provider)),
            patch.object(llm_module, "init_chat_model", return_value="MODEL") as init,
        ):
            result = llm_module.build_chat_model(
                provider,
                max_tokens=max_tokens,
                timeout=timeout,
                max_retries=max_retries,
                stream_chunk_timeout=stream_chunk_timeout,
            )
        self.assertEqual(result, "MODEL")
        return init.call_args.kwargs

    def test_explicit_provider_overrides_global(self):
        kwargs = self.build_kwargs("ollama", global_provider="dashscope")
        self.assertEqual(kwargs["model_provider"], "ollama")
        self.assertEqual(kwargs["model"], "qwen3.8")
        self.assertNotIn("extra_body", kwargs)

    def test_none_falls_back_to_global_dashscope(self):
        kwargs = self.build_kwargs(None, global_provider="dashscope")
        self.assertEqual(kwargs["model_provider"], "deepseek")
        self.assertEqual(kwargs["model"], "deepseek-v4.1-flash")
        self.assertEqual(kwargs["extra_body"], {"thinking": {"type": "disabled"}})

    def test_none_falls_back_to_global_ollama(self):
        kwargs = self.build_kwargs(None, global_provider="ollama")
        self.assertEqual(kwargs["model_provider"], "ollama")

    def test_empty_string_falls_back_to_global(self):
        # .env 里写成 "ROUTE_PROVIDER=" 时解析为空字符串，应等同留空跟随全局
        kwargs = self.build_kwargs("", global_provider="dashscope")
        self.assertEqual(kwargs["model_provider"], "deepseek")

    def test_invalid_provider_raises(self):
        with (
            patch.object(llm_module, "settings", fake_settings("dashscope")),
            patch.object(llm_module, "init_chat_model") as init,
        ):
            with self.assertRaises(ValueError):
                llm_module.build_chat_model("bad-provider")
        init.assert_not_called()

    def test_max_tokens_translated_by_channel(self):
        ollama = self.build_kwargs("ollama", max_tokens=65536)
        self.assertEqual(ollama["num_predict"], 65536)
        self.assertNotIn("max_tokens", ollama)

        dashscope = self.build_kwargs("dashscope", max_tokens=65536)
        self.assertEqual(dashscope["max_tokens"], 65536)
        self.assertNotIn("num_predict", dashscope)

    def test_timeout_and_retry_kwargs_match_each_provider(self):
        dashscope = self.build_kwargs("dashscope")
        self.assertEqual(dashscope["request_timeout"], 45.0)
        self.assertEqual(dashscope["stream_chunk_timeout"], 25.0)
        self.assertEqual(dashscope["max_retries"], 2)

        # 长超时（如离线条款整理）不再套用短 stream_chunk_timeout。
        long_job = self.build_kwargs("dashscope", timeout=900.0, max_retries=1)
        self.assertEqual(long_job["request_timeout"], 900.0)
        self.assertEqual(long_job["max_retries"], 1)
        self.assertNotIn("stream_chunk_timeout", long_job)

        ollama = self.build_kwargs("ollama", timeout=50.0)
        self.assertEqual(ollama["client_kwargs"], {"timeout": 50.0})
        self.assertEqual(ollama["async_client_kwargs"], {"timeout": 50.0})
        for ignored_key in ("timeout", "request_timeout", "max_retries"):
            self.assertNotIn(ignored_key, ollama)

    def test_real_client_instances_apply_timeout_and_retry(self):
        with patch.object(llm_module, "settings", fake_settings("dashscope")):
            ds_model = llm_module.build_chat_model("dashscope")
            ol_model = llm_module.build_chat_model("ollama", timeout=33.0)
        try:
            self.assertEqual(ds_model.request_timeout, 45.0)
            self.assertEqual(ds_model.stream_chunk_timeout, 25.0)
            self.assertEqual(ds_model.max_retries, 2)
            self.assertEqual(ol_model._client._client.timeout.read, 33.0)
            self.assertEqual(ol_model._async_client._client.timeout.read, 33.0)
        finally:
            for model in (ds_model, ol_model):
                sync_client = getattr(model, "root_client", None) or getattr(model, "_client", None)
                if sync_client is not None and hasattr(sync_client, "close"):
                    sync_client.close()


class NodeProviderWiringTests(unittest.TestCase):
    def first_build_chat_model_arg(self, relative_path: str) -> str | None:
        tree = ast.parse((APP_ROOT / relative_path).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "build_chat_model"
                and node.args
            ):
                return ast.unparse(node.args[0])
        return None

    def test_each_node_uses_its_own_switch(self):
        expected = {
            "app/agents/intent_router.py": "settings.llm.route_provider",
            "app/agents/insurance_advisor.py": "settings.llm.advisor_provider",
            "app/agents/chitchat.py": "settings.llm.chitchat_provider",
            "app/agents/claim_agent.py": "settings.llm.claim_provider",
            "app/agents/human_handoff.py": "settings.llm.handoff_provider",
            "app/rag/pipeline.py": "settings.llm.clause_provider",
        }
        for relative_path, switch in expected.items():
            with self.subTest(path=relative_path):
                self.assertEqual(
                    self.first_build_chat_model_arg(relative_path),
                    switch,
                )


if __name__ == "__main__":
    unittest.main()
