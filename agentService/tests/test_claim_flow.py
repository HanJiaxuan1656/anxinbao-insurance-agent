"""智能理赔对话工作流与理赔审核后台接口的离线回归测试。"""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from pydantic import ValidationError
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.agents.dependencies import agent_deps_scope
from app.agents import claim_agent, intent_router
from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.agents.workflows import claim as claim_workflow
from app.agents.workflows import routing
from app.agents.workflows.common import build_dialogue_context
from app.core.config import settings
from tests.helpers.sqlite_schema import create_sqlite_tables
from app.core.exceptions import ApplicationError
from app.modules.audit.models import AgentAuditLog
from app.modules.audit.service import AgentAuditService
from app.modules.auth.dependencies import (
    get_auth_session_factory,
    get_current_user_id,
)
from app.modules.auth.models import User
from app.modules.auth.security import create_access_token
from app.modules.chat import service as chat_service
from app.modules.claim import (
    ClaimConflictError,
    ClaimCreate,
    ClaimDraft,
    ClaimRead,
    PolicyNotClaimableError,
    format_claim_validation_error,
    merge_claim_payload,
)
from app.modules.claim.agent_router import (
    get_agent_audit_service,
    get_agent_claim_service,
    router as agent_claim_router,
)
from app.usecases.factories import build_claim_service
from app.modules.claim.agent_schemas import CLAIM_STATUSES, AgentClaimUpdate
from app.modules.claim.schemas import DirectClaimCreate
from app.modules.claim.service import ClaimRequestConflictError
from app.modules.claim.router import get_claim_service, router as user_claim_router
from app.modules.policy.service import PolicyNotFoundError


class AsyncSessionFacade:
    """将同步内存 SQLite 会话包装为异步接口供离线单测使用。"""

    def __init__(self, session: Session):
        self.session = session

    def add(self, value):
        self.session.add(value)

    def add_all(self, values):
        self.session.add_all(values)

    async def execute(self, statement):
        return self.session.execute(statement)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)

    async def flush(self):
        self.session.flush()

    async def refresh(self, instance):
        self.session.refresh(instance)

    async def commit(self):
        self.session.commit()

    async def rollback(self):
        self.session.rollback()

    @asynccontextmanager
    async def begin(self):
        try:
            yield self
            await self.commit()
        except BaseException:
            await self.rollback()
            raise


def valid_claim_payload(policy_id: UUID | None = None) -> dict:
    return {
        "policy_id": str(policy_id or uuid4()),
        "amount": "1200.00",
        "description": "急性阑尾炎住院治疗理赔申请",
    }


def claim_state(policy_id: UUID | None = None, **overrides) -> dict:
    payload = overrides.pop("pending_claim", valid_claim_payload(policy_id))
    draft_id = overrides.pop("pending_claim_draft_id", str(uuid4()))
    retry_count = overrides.pop("retry_claim_count", None)
    state: dict = {
        "pending_draft": (
            {"kind": "claim", "payload": payload, "draft_id": draft_id}
            if payload is not None
            else None
        ),
        "retry_state": (
            {"kind": "claim", "count": retry_count, "hint": None}
            if retry_count is not None
            else None
        ),
    }
    state.update(overrides)
    return state


def runtime(thread_id=None, user_id=7) -> SimpleNamespace:
    return SimpleNamespace(
        context=SimpleNamespace(user_id=user_id, thread_id=thread_id)
    )


def fake_claim_read(policy_id: UUID) -> ClaimRead:
    now = datetime.now(timezone.utc)
    return ClaimRead(
        id=uuid4(),
        policy_id=policy_id,
        policy_number="POL-2026-0001",
        product_id=6,
        product_name="众安尊享e生百万医疗险2026版",
        insurer="众安保险",
        claim_number="CLM-20261211-AAAABBBB",
        claim_type="medical",
        amount=Decimal("1200.00"),
        requested_amount=Decimal("1200.00"),
        description="急性阑尾炎住院治疗理赔申请",
        status="submitted",
        review_note=None,
        submitted_at=now,
        reviewed_at=None,
        updated_at=now,
    )


@asynccontextmanager
async def fake_session_factory():
    yield object()


class ClaimGraphTests(unittest.IsolatedAsyncioTestCase):
    """父图中理赔校验、中断确认与草稿清理的行为测试。"""

    def test_route_after_claim_only_enters_validation_with_draft(self):
        self.assertEqual(
            claim_workflow.route_after_claim(
                {"pending_draft": {"kind": "claim", "payload": valid_claim_payload(), "draft_id": None}}
            ),
            "validate_claim",
        )
        self.assertEqual(claim_workflow.route_after_claim({"pending_draft": None}), END)
        self.assertEqual(claim_workflow.route_after_claim({}), END)

    async def test_validate_claim_without_draft_clears_fields(self):
        result = await claim_workflow.validate_claim_node(
            {"pending_draft": None}, runtime()
        )
        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, END)
        self.assertIsNone(result.update["pending_draft"])

    async def test_validate_claim_signs_draft_and_enriches_policy_metadata(self):
        policy_id = uuid4()
        enriched = ClaimDraft(
            policy_id=policy_id,
            amount=Decimal("1200.00"),
            description="急性阑尾炎住院治疗理赔申请",
            policy_number="POL-2026-0001",
            product_name="众安尊享e生百万医疗险2026版",
            insurer="众安保险",
            claim_type="medical",
        )
        mock_service = SimpleNamespace(
            validate_claim_draft=AsyncMock(return_value=enriched)
        )
        with agent_deps_scope(
            session_factory=fake_session_factory,
            claim_service_builder=lambda _session: mock_service,
        ):
            result = await claim_workflow.validate_claim_node(
                claim_state(policy_id), runtime(user_id=7)
            )

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "confirm_claim")
        draft = result.update["pending_draft"]
        self.assertEqual(draft["kind"], "claim")
        UUID(draft["draft_id"])
        self.assertEqual(draft["payload"]["policy_number"], "POL-2026-0001")
        self.assertEqual(
            draft["payload"]["product_name"], "众安尊享e生百万医疗险2026版"
        )
        self.assertIsNone(result.update["retry_state"])

    async def test_validate_claim_retries_with_internal_instruction_on_inactive_policy(self):
        mock_service = SimpleNamespace(
            validate_claim_draft=AsyncMock(side_effect=PolicyNotClaimableError())
        )
        with agent_deps_scope(
            session_factory=fake_session_factory,
            claim_service_builder=lambda _session: mock_service,
        ):
            result = await claim_workflow.validate_claim_node(
                claim_state(retry_claim_count=0), runtime(user_id=7)
            )

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "claim")
        self.assertIsNone(result.update["pending_draft"])
        self.assertNotIn("messages", result.update)
        retry = result.update["retry_state"]
        self.assertEqual(retry["kind"], "claim")
        self.assertEqual(retry["count"], 1)
        self.assertIn("list_my_policies", retry["hint"])

    async def test_validate_claim_stops_after_retry_limit(self):
        mock_service = SimpleNamespace(
            validate_claim_draft=AsyncMock(side_effect=PolicyNotFoundError())
        )
        with agent_deps_scope(
            session_factory=fake_session_factory,
            claim_service_builder=lambda _session: mock_service,
        ):
            result = await claim_workflow.validate_claim_node(
                claim_state(retry_claim_count=claim_workflow.MAX_CLAIM_RETRIES),
                runtime(user_id=7),
            )

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, END)
        self.assertIsNone(result.update["retry_state"])
        self.assertIn("暂未生成理赔申请草稿", result.update["messages"][0].text)

    async def test_confirm_claim_discard_skips_persistence(self):
        service_cls = Mock()
        with (
            patch.object(claim_workflow, "interrupt", return_value={"action": "discard"}),
            agent_deps_scope(claim_service_builder=service_cls),
        ):
            result = await claim_workflow.confirm_claim_node(
                claim_state(), runtime(thread_id=uuid4())
            )
        service_cls.assert_not_called()
        self.assertIsNone(result["pending_draft"])
        self.assertIsNone(result["retry_state"])
        self.assertIn("已取消本次理赔申请草稿", result["messages"][0].text)

    async def test_confirm_claim_approve_persists_with_edited_payload(self):
        policy_id = uuid4()
        thread_id = uuid4()
        draft_id = uuid4()
        created = fake_claim_read(policy_id)
        mock_service = SimpleNamespace(
            create_or_get_claim_from_draft=AsyncMock(return_value=created)
        )
        decision = {
            "action": "approve",
            "draft_id": str(draft_id),
            "payload": {
                "policy_id": str(policy_id),
                "amount": "1580.50",
                "description": "补充就诊医院与费用清单说明",
            },
        }
        with (
            patch.object(claim_workflow, "interrupt", return_value=decision) as mock_int,
            agent_deps_scope(
                session_factory=fake_session_factory,
                claim_service_builder=lambda _session: mock_service,
            ),
        ):
            result = await claim_workflow.confirm_claim_node(
                claim_state(policy_id, pending_claim_draft_id=str(draft_id)),
                runtime(thread_id=thread_id, user_id=9),
            )

        prompt_payload = mock_int.call_args.args[0]
        self.assertEqual(prompt_payload["interrupt_type"], "claim_confirm")
        self.assertEqual(prompt_payload["action"], ["approve", "discard"])
        kwargs = mock_service.create_or_get_claim_from_draft.await_args.kwargs
        self.assertEqual(kwargs["user_id"], 9)
        self.assertEqual(kwargs["thread_id"], thread_id)
        self.assertEqual(kwargs["draft_id"], draft_id)
        self.assertEqual(kwargs["data"].amount, Decimal("1580.50"))
        self.assertEqual(kwargs["data"].description, "补充就诊医院与费用清单说明")
        self.assertIn(created.claim_number, result["messages"][0].text)

    async def test_confirm_claim_conflict_returns_safe_message(self):
        mock_service = SimpleNamespace(
            create_or_get_claim_from_draft=AsyncMock(side_effect=ClaimConflictError())
        )
        with (
            patch.object(claim_workflow, "interrupt", return_value={"action": "approve"}),
            agent_deps_scope(
                session_factory=fake_session_factory,
                claim_service_builder=lambda _session: mock_service,
            ),
        ):
            result = await claim_workflow.confirm_claim_node(
                claim_state(), runtime(thread_id=uuid4())
            )
        self.assertIn("关联其他会话记录", result["messages"][0].text)

    async def test_replay_receipt_uses_persisted_status_and_distinguishes_content_conflict(self):
        record = fake_claim_read(uuid4()).model_copy(update={"status": "paid"})
        submit = AsyncMock(side_effect=[record, ClaimRequestConflictError()])
        with (
            patch.object(claim_workflow, "interrupt", return_value={"action": "approve"}),
            agent_deps_scope(
                session_factory=fake_session_factory,
                claim_service_builder=lambda _: SimpleNamespace(create_or_get_claim_from_draft=submit),
            ),
        ):
            state = claim_state(record.policy_id)
            ctx = runtime(thread_id=uuid4())
            replay = await claim_workflow.confirm_claim_node(state, ctx)
            conflict = await claim_workflow.confirm_claim_node(state, ctx)
        self.assertIn("当前状态：已赔付", replay["messages"][0].text)
        self.assertNotIn("等待审核", replay["messages"][0].text)
        self.assertIn("内容与原申请不同", conflict["messages"][0].text)
        self.assertNotIn("案件号", conflict["messages"][0].text)
        self.assertIsNone(conflict["pending_draft"])

    async def test_route_node_clears_stale_claim_draft(self):
        router = SimpleNamespace(
            route=AsyncMock(return_value="您好，请问需要什么帮助？")
        )
        command = await routing.route_node(
            {
                "messages": [HumanMessage(content="你好")],
                "active_workflow": "claim",
                "pending_draft": {
                    "kind": "claim",
                    "payload": valid_claim_payload(),
                    "draft_id": "stale",
                },
                "retry_state": {"kind": "claim", "count": 1, "hint": None},
            },
            router=router,
        )
        self.assertIsNone(command.update["pending_draft"])
        self.assertIsNone(command.update["retry_state"])


class ClaimContractTests(unittest.TestCase):
    """SSE 中断识别、理赔载荷校验与意图路由契约测试。"""

    @staticmethod
    def interrupt_of(value) -> SimpleNamespace:
        return SimpleNamespace(value=value)

    def test_extract_interrupt_type_handles_claim_confirm(self):
        self.assertEqual(
            chat_service._extract_interrupt_type({"interrupt_type": "claim_confirm"}),
            "claim_confirm",
        )
        self.assertEqual(
            chat_service._extract_interrupt_type({"claim": {}}), "claim_confirm"
        )

    def test_decision_message_text_covers_claim_confirm(self):
        self.assertEqual(
            chat_service._decision_message_text("claim_confirm", {"action": "approve"}),
            "确认提交理赔申请",
        )
        self.assertIn(
            "取消本次理赔申请",
            chat_service._decision_message_text("claim_confirm", {"action": "discard"}),
        )

    def test_validate_decision_payload_rejects_invalid_claim_override(self):
        interrupt = self.interrupt_of(
            {"interrupt_type": "claim_confirm", "claim": valid_claim_payload()}
        )
        with self.assertRaises(chat_service.InvalidClaimPayloadError):
            chat_service.ChatService._validate_decision_payload(
                (interrupt,),
                {"action": "approve", "payload": {"amount": "-10", "description": "a"}},
            )
        chat_service.ChatService._validate_decision_payload(
            (interrupt,),
            {"action": "approve", "payload": {"amount": "800", "description": "急诊住院费用理赔"}},
        )

    def test_merge_claim_payload_ignores_readonly_display_fields(self):
        policy_id = uuid4()
        merged = merge_claim_payload(
            {
                **valid_claim_payload(policy_id),
                "policy_number": "POL-FAKE",
                "product_name": "伪造产品",
            },
            {
                "amount": "",
                "description": "  住院发票理赔申请  ",
                "policy_number": "POL-SPOOF",
            },
        )
        self.assertEqual(merged.policy_id, policy_id)
        self.assertIsNone(merged.amount)
        self.assertEqual(merged.description, "住院发票理赔申请")
        self.assertFalse(hasattr(merged, "policy_number"))

    def test_validation_error_uses_chinese_labels(self):
        with self.assertRaises(ValidationError) as caught:
            merge_claim_payload({"policy_id": "not-uuid", "description": "x"}, None)
        text = format_claim_validation_error(caught.exception)
        self.assertIn("关联保单格式无效", text)
        self.assertIn("出险及理赔说明至少需要 2 个字", text)

    def test_intent_router_declares_claim_multiturn_continuation(self):
        self.assertIn("claim", intent_router.SYSTEM_PROMPT)
        self.assertIn("上轮对话工作流", intent_router.SYSTEM_PROMPT)


class ClaimAgentTests(unittest.IsolatedAsyncioTestCase):
    """智能理赔子图消息清洗、工具轮次熔断与图运行测试。"""

    def test_dialogue_filter_keeps_prior_plain_text_and_current_claim_tools(self):
        messages = [
            HumanMessage(content="帮我推荐医疗险"),
            AIMessage(
                content="",
                tool_calls=[{"name": "query_candidate_products", "args": {}, "id": "old-1"}],
            ),
            ToolMessage(content="[]", tool_call_id="old-1", name="query_candidate_products"),
            HumanMessage(content="内部纠偏", additional_kwargs={"internal_instruction": True}),
            AIMessage(content="推荐众安尊享e生。[ref-001][ref-008]"),
            HumanMessage(content="我要办理住院理赔"),
            AIMessage(
                content="",
                tool_calls=[{"name": "list_my_policies", "args": {}, "id": "cur-1"}],
            ),
            ToolMessage(content="[]", tool_call_id="cur-1", name="list_my_policies"),
        ]
        filtered = build_dialogue_context(
            messages,
            allowed_tool_names=claim_agent._CLAIM_TOOL_NAMES,
            strip_refs=True,
        )
        self.assertEqual(
            [type(m).__name__ for m in filtered],
            ["HumanMessage", "AIMessage", "HumanMessage", "AIMessage", "ToolMessage"],
        )
        self.assertEqual(filtered[1].content, "推荐众安尊享e生。")
        # 原始 State 消息仍保留完整角标，只对喂给模型的历史副本剥离旧引用编号。
        self.assertEqual(messages[4].content, "推荐众安尊享e生。[ref-001][ref-008]")
        self.assertEqual(filtered[2].content, "我要办理住院理赔")

    def test_claim_prompt_and_tool_enforce_fresh_retrieval_and_uuid_policy_id(self):
        from app.agents.tools import (
            list_my_claims,
            list_my_policies,
            save_claim_draft,
        )

        self.assertIn("重新调用 query_product_clause", claim_agent.SYSTEM_PROMPT)
        self.assertIn("resolve_product_by_name", claim_agent._CLAIM_TOOL_NAMES)
        self.assertIn("resolve_product_by_name", claim_agent.SYSTEM_PROMPT)
        self.assertIn("严禁输出任何 [ref-xxx] 标记", claim_agent.SYSTEM_PROMPT)
        self.assertIn("UUID 格式 id", claim_agent.SYSTEM_PROMPT)
        self.assertIn("UUID 格式 id", save_claim_draft.description or "")
        self.assertTrue(callable(save_claim_draft.handle_validation_error))
        self.assertTrue(save_claim_draft.handle_tool_error)
        self.assertTrue(callable(list_my_policies.handle_validation_error))
        self.assertTrue(callable(list_my_claims.handle_validation_error))

    async def test_save_claim_draft_returns_friendly_validation_error_on_non_uuid(self):
        from app.agents.tools import save_claim_draft

        result = await save_claim_draft.ainvoke(
            {
                "type": "tool_call",
                "name": save_claim_draft.name,
                "id": "bad-claim-id",
                "args": {
                    "claim": {
                        "policy_id": "POL-2026-0001",
                        "description": "住院治疗",
                    }
                },
            }
        )
        self.assertEqual(result.status, "error")
        self.assertIn("工具参数无效，请修正后重试", result.content)
        self.assertIn("policy_id", result.content)

    async def test_handle_claim_stops_after_max_tool_rounds(self):
        class FakeModel:
            def __init__(self):
                self.calls = 0

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                self.calls += 1
                return AIMessage(content="不应继续调用")

        fake_model = FakeModel()
        with patch.object(claim_agent, "build_chat_model", return_value=fake_model):
            graph = claim_agent.init_claim_agent()

        repeated_tools = []
        for idx in range(claim_agent.MAX_CLAIM_TOOL_ROUNDS):
            repeated_tools.append(
                AIMessage(
                    content="",
                    tool_calls=[{"name": "list_my_policies", "args": {}, "id": f"tc-{idx}"}],
                )
            )
            repeated_tools.append(
                ToolMessage(content="[]", tool_call_id=f"tc-{idx}", name="list_my_policies")
            )

        result = await graph.ainvoke(
            {"messages": [HumanMessage(content="理赔"), *repeated_tools]},
            context=InsuranceAgentContext(user_id=7, thread_id=uuid4()),
        )
        self.assertEqual(fake_model.calls, 0)
        self.assertFalse(result["messages"][-1].tool_calls)
        self.assertIn("理赔记录", result["messages"][-1].text)

    async def test_subgraph_executes_save_claim_draft_and_exits(self):
        policy_id = uuid4()

        class FakeModel:
            def __init__(self):
                self.calls = 0

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                self.calls += 1
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "save_claim_draft",
                            "args": {
                                "claim": {
                                    "policy_id": str(policy_id),
                                    "amount": 900,
                                    "description": "门急诊意外受伤治疗",
                                }
                            },
                            "id": "tc-claim-1",
                        }
                    ],
                )

        fake_model = FakeModel()
        with patch.object(claim_agent, "build_chat_model", return_value=fake_model):
            subgraph = claim_agent.init_claim_agent()
            parent = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
            parent.add_node("claim", subgraph)
            parent.add_edge(START, "claim")
            parent.add_edge("claim", END)
            graph = parent.compile(checkpointer=InMemorySaver())

        output = await graph.ainvoke(
            {"messages": [HumanMessage(content="我要报案理赔")]},
            {"configurable": {"thread_id": str(uuid4())}},
            context=InsuranceAgentContext(user_id=7, thread_id=uuid4()),
        )
        self.assertEqual(fake_model.calls, 1)
        self.assertEqual(output["pending_draft"]["kind"], "claim")
        self.assertEqual(output["pending_draft"]["payload"]["policy_id"], str(policy_id))
        self.assertEqual(output["pending_draft"]["payload"]["description"], "门急诊意外受伤治疗")

    async def test_handle_claim_strips_english_preamble_from_tool_call_message(self):
        class PreambleModel:
            def __init__(self):
                self.calls = 0

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return AIMessage(
                        content="I'll check your policies now",
                        tool_calls=[
                            {
                                "name": "list_my_policies",
                                "args": {},
                                "id": "tc-policies",
                            }
                        ],
                    )
                return AIMessage(content="未查询到您的保单。")

        fake_policy_svc = SimpleNamespace(
            list_policies_paged=AsyncMock(return_value=SimpleNamespace(items=[], total_pages=1))
        )
        with (
            patch.object(claim_agent, "build_chat_model", return_value=PreambleModel()),
            agent_deps_scope(
                session_factory=fake_session_factory,
                policy_service_builder=lambda _session: fake_policy_svc,
            ),
        ):
            graph = claim_agent.init_claim_agent()
            result = await graph.ainvoke(
                {"messages": [HumanMessage(content="查我的保单")]},
                context=InsuranceAgentContext(user_id=7, thread_id=uuid4()),
            )
        msg = next(m for m in result["messages"] if isinstance(m, AIMessage) and m.tool_calls)
        self.assertTrue(msg.tool_calls)
        self.assertEqual(msg.content, "")

        cleaned = build_dialogue_context(
            [
                HumanMessage(content="查我的保单"),
                AIMessage(
                    content="I'll check your policies now",
                    tool_calls=[{"name": "list_my_policies", "args": {}, "id": "tc-1"}],
                ),
                ToolMessage(content="[]", tool_call_id="tc-1", name="list_my_policies"),
            ],
            allowed_tool_names=claim_agent._CLAIM_TOOL_NAMES,
            strip_refs=True,
        )
        self.assertEqual(cleaned[1].content, "")


class AgentClaimApiTests(unittest.TestCase):
    """独立理赔审核工作台接口与对话幂等落库的离线测试。"""

    def setUp(self):
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def enable_fk(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        self.owner = 11
        self.other_user = 22
        self.owner_policy_id = uuid4()
        self.other_policy_id = uuid4()

        with self.engine.begin() as connection:
            create_sqlite_tables(
                connection,
                tables=("users", "products", "policies", "claims", "agent_audit_logs"),
            )

            connection.execute(
                text("""
                    INSERT INTO users (id, username, email, password_hash, display_name, status)
                    VALUES
                        (:owner, 'alice', 'alice@example.com', 'hash', '林小安', 'active'),
                        (:other, 'bob', 'bob@example.com', 'hash', '陈大山', 'active')
                """),
                {"owner": self.owner, "other": self.other_user},
            )
            connection.execute(
                text("""
                    INSERT INTO products (id, name, clause_name, category, insurer, min_premium, status)
                    VALUES
                        (1, '尊享医疗险', 'med.pdf', 'medical', '安康保险', 350.00, 'active'),
                        (2, '全能意外险', 'acc.pdf', 'accident', '平安财险', 136.00, 'active')
                """)
            )
            connection.execute(
                text("""
                    INSERT INTO policies
                        (id, user_id, product_id, policy_number, status, effective_at, expires_at, premium_amount)
                    VALUES
                        (:p1, :owner, 1, 'POL-OWNER-001', 'active', datetime('now','-1 year'), datetime('now','+1 year'), 350.00),
                        (:p2, :other, 2, 'POL-OTHER-002', 'active', datetime('now','-1 year'), datetime('now','+1 year'), 136.00)
                """),
                {
                    "p1": self.owner_policy_id.hex,
                    "p2": self.other_policy_id.hex,
                    "owner": self.owner,
                    "other": self.other_user,
                },
            )

        self.session = AsyncSessionFacade(
            Session(self.engine, expire_on_commit=False)
        )
        self.service = build_claim_service(self.session)
        self.key = "test-agent-secret"
        self.key_patcher = patch.object(settings.agent, "ticket_key", self.key)
        self.key_patcher.start()
        self.addCleanup(self.key_patcher.stop)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.session.session.close)

    def make_app(self, include_user_router: bool = False) -> FastAPI:
        app = FastAPI()
        app.include_router(agent_claim_router)
        if include_user_router:
            app.include_router(user_claim_router)

        @app.exception_handler(ApplicationError)
        async def handle_error(request, exc):
            return JSONResponse(
                status_code=exc.status_code,
                content={"code": exc.code, "message": exc.message},
            )

        @asynccontextmanager
        async def auth_session_factory():
            yield self.session

        app.dependency_overrides[get_agent_claim_service] = lambda: self.service
        app.dependency_overrides[get_agent_audit_service] = lambda: AgentAuditService(self.session)
        app.dependency_overrides[get_auth_session_factory] = lambda: auth_session_factory
        if include_user_router:
            app.dependency_overrides[get_claim_service] = lambda: self.service
            app.dependency_overrides[get_current_user_id] = lambda: self.owner
        return app

    def headers(self, key: str | None = None) -> dict[str, str]:
        return {"X-Agent-Key": key} if key is not None else {}

    def create_sample_claim(
        self,
        user_id: int,
        policy_id: UUID,
        amount: str | None = "1200.00",
    ) -> ClaimRead:
        return asyncio.run(
            self.service.create_claim(
                user_id,
                DirectClaimCreate(
                    client_request_id=uuid4(),
                    policy_id=policy_id,
                    amount=Decimal(amount) if amount is not None else None,
                    description="住院费用理赔报案",
                ),
            )
        )

    def test_cancelled_claim_creation_rolls_back_before_reusing_session(self):
        with patch.object(self.session, "commit", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                self.create_sample_claim(self.owner, self.owner_policy_id)
        self.assertFalse(self.session.session.in_transaction())
        self.assertEqual(asyncio.run(self.service.list_claims(self.owner)), [])

    def test_idempotent_draft_creation_and_conflict_protection(self):
        thread_id = uuid4()
        draft_id = uuid4()
        data = ClaimCreate(
            policy_id=self.owner_policy_id,
            amount=Decimal("680.00"),
            description="门诊意外治疗报案",
        )
        first = asyncio.run(
            self.service.create_or_get_claim_from_draft(
                user_id=self.owner, thread_id=thread_id, draft_id=draft_id, data=data
            )
        )
        second = asyncio.run(
            self.service.create_or_get_claim_from_draft(
                user_id=self.owner, thread_id=thread_id, draft_id=draft_id, data=data
            )
        )
        self.assertEqual(first.id, second.id)
        self.assertEqual(first.claim_number, second.claim_number)

        with self.assertRaises(ClaimConflictError):
            asyncio.run(
                self.service.create_or_get_claim_from_draft(
                    user_id=self.other_user,
                    thread_id=thread_id,
                    draft_id=draft_id,
                    data=data,
                )
            )

    def test_draft_replay_compares_original_request_including_legacy_and_race(self):
        key = dict(user_id=self.owner, thread_id=uuid4(), draft_id=uuid4())
        instant = datetime.now(timezone.utc).replace(microsecond=0)

        def submit(**changes):
            payload = dict(policy_id=self.owner_policy_id, description="意外摔伤", amount="100", incident_at=instant)
            data = ClaimCreate(**(payload | changes))
            return asyncio.run(self.service.create_or_get_claim_from_draft(**key, data=data))

        first = submit()
        session = self.session.session
        self.assertTrue(session.scalar(text("SELECT request_fingerprint FROM claims")))
        for legacy in (False, True):
            if legacy:
                session.execute(text("UPDATE claims SET request_fingerprint=NULL, approved_amount=80, status='paid'"))
                session.commit()
            same = submit(amount="100.00", incident_at=instant.astimezone(timezone(timedelta(hours=8))),
                          description=" 意外摔伤 ")
            self.assertEqual(same.id, first.id)
            for field in (dict(amount="200"), dict(amount=None), dict(incident_at=None),
                          dict(description="不同的出险说明"), dict(policy_id=self.other_policy_id)):
                with self.subTest(legacy=legacy, field=field), self.assertRaises(ClaimRequestConflictError):
                    submit(**field)
        # 模拟两次查询之间另一个请求已提交，触发唯一索引后仍需校验内容。
        repo = self.service.repository
        existing = asyncio.run(repo.find_by_idempotency(key["thread_id"], key["draft_id"]))
        with patch.object(repo, "find_by_idempotency", side_effect=[None, existing]), self.assertRaises(ClaimRequestConflictError):
            submit(amount="200")
        self.assertEqual(len(asyncio.run(self.service.list_claims(self.owner))), 1)

    def test_missing_wrong_or_unconfigured_key_is_rejected(self):
        app = self.make_app()
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/v1/agent/claims").status_code, 401)
            self.assertEqual(
                client.get("/api/v1/agent/claims", headers=self.headers("bad")).status_code,
                401,
            )
        with patch.object(settings.agent, "ticket_key", None):
            with TestClient(app) as client:
                self.assertEqual(
                    client.get("/api/v1/agent/claims", headers=self.headers(self.key)).status_code,
                    503,
                )

    def current_version(self, claim):
        return asyncio.run(self.service.get_claim(self.owner, claim.id)).updated_at.isoformat()

    def test_lists_all_users_claims_and_filters_by_status(self):
        claim_a = self.create_sample_claim(self.owner, self.owner_policy_id)
        self.create_sample_claim(self.other_user, self.other_policy_id)
        app = self.make_app()
        with TestClient(app) as client:
            headers = self.headers(self.key)
            all_rows = client.get("/api/v1/agent/claims", headers=headers)
            self.assertEqual(all_rows.status_code, 200)
            self.assertEqual(len(all_rows.json()), 2)
            self.assertEqual(
                {row["username"] for row in all_rows.json()}, {"alice", "bob"}
            )

            patched = client.patch(
                f"/api/v1/agent/claims/{claim_a.id}",
                headers=headers,
                json={"expected_updated_at": self.current_version(claim_a), "status": "reviewing", "review_note": "已受理核查病历"},
            )
            self.assertEqual(patched.status_code, 200)

            filtered = client.get("/api/v1/agent/claims?status=reviewing", headers=headers)
            self.assertEqual(filtered.status_code, 200)
            self.assertEqual(len(filtered.json()), 1)
            self.assertEqual(filtered.json()[0]["id"], str(claim_a.id))
            self.assertEqual(
                client.get("/api/v1/agent/claims?status=bogus", headers=headers).status_code,
                422,
            )

        openapi_params = app.openapi()["paths"]["/api/v1/agent/claims"]["get"]["parameters"]
        status_param = next(item for item in openapi_params if item["name"] == "status")
        enum_values = status_param["schema"]["anyOf"][0]["enum"]
        self.assertEqual(enum_values, list(CLAIM_STATUSES))

    def test_approval_requires_its_own_amount_and_payment_preserves_both(self):
        claim = self.create_sample_claim(self.owner, self.owner_policy_id, amount="1200.00")
        url = f"/api/v1/agent/claims/{claim.id}"
        with TestClient(self.make_app(include_user_router=True)) as client:
            def review(status, **fields):
                return client.patch(url, headers=self.headers(self.key), json={"expected_updated_at": self.current_version(claim), "status": status, **fields})

            self.assertEqual(review("reviewing").status_code, 200)
            for fields in ({}, {"amount": None}, {"approved_amount": ""}):
                missing = review("approved", **fields)
                self.assertEqual(missing.status_code, 422, missing.text)
                self.assertEqual(missing.json()["code"], "CLAIM_AMOUNT_REQUIRED")
            approved = review("approved", approved_amount="860.50")
            self.assertEqual(approved.status_code, 200, approved.text)
            self.assertEqual(approved.json()["requested_amount"], "1200.00")
            self.assertEqual(approved.json()["approved_amount"], "860.50")
            self.assertEqual(review("paid", amount="860.51").status_code, 422)
            self.assertEqual(review("paid").status_code, 200)
            for route in ("/api/v1/claims/page", "/api/v1/agent/claims/page"):
                row = client.get(route, headers=self.headers(self.key)).json()["items"][0]
                self.assertEqual(row["status"], "paid")
                self.assertEqual(row["requested_amount"], "1200.00")
                self.assertEqual(row["approved_amount"], "860.50")
                self.assertEqual(row["amount"], "860.50")

    def test_returning_to_review_requires_a_new_decision_even_for_zero(self):
        claim = self.create_sample_claim(self.owner, self.owner_policy_id)
        url = f"/api/v1/agent/claims/{claim.id}"
        with TestClient(self.make_app()) as client:
            def update(**fields):
                return client.patch(url, headers=self.headers(self.key), json=dict(fields, expected_updated_at=self.current_version(claim)))

            self.assertEqual(update(status="approved", amount=900).status_code, 200)
            reopened = update(status="reviewing").json()
            self.assertIsNone(reopened.get("approved_amount"))
            self.assertEqual(update(status="approved").status_code, 422)
            zero = update(status="approved", amount=0).json()
            self.assertEqual(zero["approved_amount"], "0.00")
            self.assertEqual(zero["requested_amount"], "1200.00")

    def test_concurrent_payout_survives_an_older_review_after_version_check(self):
        claim = self.create_sample_claim(self.owner, self.owner_policy_id)
        asyncio.run(self.service.update_claim(claim.id, AgentClaimUpdate(expected_updated_at=self.current_version(claim), status="approved", approved_amount="1000")))
        read = self.service.repository.find_any_by_id

        async def read_then_pay(claim_id):
            original = await read(claim_id)
            with Session(self.engine, expire_on_commit=False) as other:
                paid = await build_claim_service(AsyncSessionFacade(other)).update_claim(
                    claim_id, AgentClaimUpdate(expected_updated_at=original.updated_at, status="paid", amount="1000", review_note="赔付完成")
                )
                self.assertEqual(paid.status, "paid")
            return original

        with (
            patch.object(self.service.repository, "find_any_by_id", read_then_pay),
            TestClient(self.make_app(include_user_router=True)) as client,
        ):
            response = client.patch(
                f"/api/v1/agent/claims/{claim.id}", headers=self.headers(self.key),
                json={"expected_updated_at": self.current_version(claim), "status": "reviewing", "amount": "300", "review_note": "过时的审核"},
            )
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(response.json()["code"], "CLAIM_REVIEW_CONFLICT")
            current = client.get(f"/api/v1/claims/{claim.id}").json()
            self.assertEqual(current["status"], "paid")
            self.assertEqual(current["amount"], "1000.00")
            self.assertEqual(current["review_note"], "赔付完成")

    def test_older_workbench_form_cannot_overwrite_a_same_status_review(self):
        claim = self.create_sample_claim(self.owner, self.owner_policy_id)
        url = f"/api/v1/agent/claims/{claim.id}"
        with TestClient(self.make_app()) as client:
            headers = self.headers(self.key)
            self.assertEqual(client.patch(url, headers=headers, json={"status": "reviewing"}).status_code, 422)
            first = client.patch(url, headers=headers, json={"expected_updated_at": self.current_version(claim), "status": "reviewing"}).json()
            payload = {"status": "reviewing", "expected_updated_at": first["updated_at"]}
            saved = client.patch(url, headers=headers, json={**payload, "review_note": "已核对材料"})
            self.assertEqual(saved.status_code, 200, saved.text)
            stale = client.patch(url, headers=headers, json={**payload, "review_note": "旧窗口"})
            self.assertEqual(stale.status_code, 409, stale.text)
            self.assertEqual(stale.json()["code"], "CLAIM_REVIEW_CONFLICT")
            current = client.get("/api/v1/agent/claims", headers=headers).json()[0]
            self.assertEqual(current["review_note"], "已核对材料")
            self.assertEqual(current["updated_at"], saved.json()["updated_at"])

    def test_claim_review_transitions_validation_and_user_visibility(self):
        claim = self.create_sample_claim(self.owner, self.owner_policy_id, amount=None)
        app = self.make_app(include_user_router=True)
        with TestClient(app) as client:
            headers = self.headers(self.key)

            # 驳回未填说明 -> 422
            self.assertEqual(
                client.patch(
                    f"/api/v1/agent/claims/{claim.id}",
                    headers=headers,
                    json={"expected_updated_at": self.current_version(claim), "status": "rejected", "review_note": "   "},
                ).status_code,
                422,
            )

            # 缺金额直接通过 -> 422
            no_amount = client.patch(
                f"/api/v1/agent/claims/{claim.id}",
                headers=headers,
                json={"expected_updated_at": self.current_version(claim), "status": "approved", "review_note": "拟通过"},
            )
            self.assertEqual(no_amount.status_code, 422)
            self.assertEqual(no_amount.json()["code"], "CLAIM_AMOUNT_REQUIRED")

            # 不可直接跳到 paid -> 409
            bad_jump = client.patch(
                f"/api/v1/agent/claims/{claim.id}",
                headers=headers,
                json={"expected_updated_at": self.current_version(claim), "status": "paid", "amount": 800},
            )
            self.assertEqual(bad_jump.status_code, 409)
            self.assertEqual(bad_jump.json()["code"], "INVALID_CLAIM_TRANSITION")

            # 先驳回 -> 允许打回 reviewing -> approved -> paid
            self.assertEqual(
                client.patch(
                    f"/api/v1/agent/claims/{claim.id}",
                    headers=headers,
                    json={"expected_updated_at": self.current_version(claim), "status": "rejected", "review_note": "缺少住院发票原件"},
                ).status_code,
                200,
            )
            self.assertEqual(
                client.patch(
                    f"/api/v1/agent/claims/{claim.id}",
                    headers=headers,
                    json={"expected_updated_at": self.current_version(claim), "status": "reviewing", "review_note": "用户已补交发票，重审中"},
                ).status_code,
                200,
            )
            approved = client.patch(
                f"/api/v1/agent/claims/{claim.id}",
                headers=headers,
                json={"expected_updated_at": self.current_version(claim), "status": "approved", "amount": 980.5, "review_note": "核定赔付 980.50 元"},
            )
            self.assertEqual(approved.status_code, 200)
            self.assertEqual(approved.json()["amount"], "980.50")

            paid = client.patch(
                f"/api/v1/agent/claims/{claim.id}",
                headers=headers,
                json={"expected_updated_at": self.current_version(claim), "status": "paid", "review_note": "已完成打款"},
            )
            self.assertEqual(paid.status_code, 200)
            self.assertIsNotNone(paid.json()["reviewed_at"])

            # 终态 paid 不可再更改
            reopen = client.patch(
                f"/api/v1/agent/claims/{claim.id}",
                headers=headers,
                json={"expected_updated_at": self.current_version(claim), "status": "reviewing"},
            )
            self.assertEqual(reopen.status_code, 409)

            # 未知案件 404
            missing = client.patch(
                f"/api/v1/agent/claims/{uuid4()}",
                headers=headers,
                json={"expected_updated_at": self.current_version(claim), "status": "reviewing"},
            )
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.json()["code"], "AGENT_CLAIM_NOT_FOUND")

            # 用户侧可见审核备注与审核时间
            user_claims = client.get("/api/v1/claims").json()
            self.assertEqual(user_claims[0]["status"], "paid")
            self.assertEqual(user_claims[0]["amount"], "980.50")
            self.assertEqual(user_claims[0]["review_note"], "已完成打款")
            self.assertIsNotNone(user_claims[0]["reviewed_at"])

            # 审计流水记录了完整的审核状态机流转
            logs = client.get(f"/api/v1/agent/claims/{claim.id}/audit-logs", headers=headers)
            self.assertEqual(logs.status_code, 200, logs.text)
            self.assertEqual(
                [item["after_state"]["status"] for item in logs.json()],
                ["paid", "approved", "reviewing", "rejected"],
            )

    def test_rbac_bearer_jwt_and_claim_audit_operator(self):
        with self.engine.begin() as connection:
            connection.execute(
                text("""
                    INSERT INTO users (id, username, email, password_hash, display_name, role, status)
                    VALUES
                        (101, 'normal_user', 'nu@example.com', 'hash', '普通用户', 'user', 'active'),
                        (102, 'claim_auditor', 'ca@example.com', 'hash', '核赔员小李', 'admin', 'active')
                """)
            )
        user_token, _ = create_access_token(101)
        admin_token, _ = create_access_token(102)
        claim = self.create_sample_claim(self.owner, self.owner_policy_id)
        with TestClient(self.make_app()) as client:
            self.assertEqual(
                client.get("/api/v1/agent/claims", headers={"Authorization": f"Bearer {user_token}"}).status_code,
                403,
            )
            with patch.object(settings.agent, "ticket_key", None):
                res = client.patch(
                    f"/api/v1/agent/claims/{claim.id}",
                    headers={"Authorization": f"Bearer {admin_token}"},
                    json={"expected_updated_at": self.current_version(claim), "status": "reviewing"},
                )
                self.assertEqual(res.status_code, 200, res.text)
                logs = client.get(
                    f"/api/v1/agent/claims/{claim.id}/audit-logs",
                    headers={"Authorization": f"Bearer {admin_token}"},
                )
                self.assertEqual(logs.status_code, 200)
                self.assertEqual(logs.json()[0]["operator_id"], 102)
                self.assertEqual(logs.json()[0]["operator_name"], "核赔员小李")

    def test_audit_logs_keep_deterministic_reverse_order_when_created_at_collides(self):
        from datetime import datetime, timezone

        claim = self.create_sample_claim(self.owner, self.owner_policy_id, amount=None)
        fixed_ts = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
        app = self.make_app()
        with TestClient(app) as client:
            headers = self.headers(self.key)
            # 冻结 AgentAuditLog.created_at 为同一秒时间戳，验证 UUIDv7 + id.desc() 稳定排序
            with patch(
                "app.modules.audit.models.datetime",
                SimpleNamespace(now=lambda tz=None: fixed_ts),
            ):
                steps = [
                    {"status": "rejected", "review_note": "材料不全"},
                    {"status": "reviewing", "review_note": "重审中"},
                    {"status": "approved", "amount": 500, "review_note": "核定赔付"},
                    {"status": "paid", "review_note": "已打款"},
                ]
                for step in steps:
                    res = client.patch(
                        f"/api/v1/agent/claims/{claim.id}",
                        headers=headers,
                        json={"expected_updated_at": self.current_version(claim), **step},
                    )
                    self.assertEqual(res.status_code, 200, res.text)

            logs = client.get(f"/api/v1/agent/claims/{claim.id}/audit-logs", headers=headers)
            self.assertEqual(logs.status_code, 200)
            items = logs.json()
            self.assertEqual(
                [item["after_state"]["status"] for item in items],
                ["paid", "approved", "reviewing", "rejected"],
            )
            self.assertEqual(len({item["created_at"] for item in items}), 1)
            self.assertEqual(
                items,
                sorted(items, key=lambda item: item["id"], reverse=True),
            )


if __name__ == "__main__":
    unittest.main()
