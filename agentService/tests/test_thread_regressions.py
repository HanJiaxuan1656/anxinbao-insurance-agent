import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common.schemas import PaginationParams
from app.modules.auth.dependencies import get_current_user_id
from app.modules.chat_thread.exceptions import ChatThreadNotFoundError
from app.modules.chat_thread.models import ChatThread
from app.modules.chat_thread.router import get_service, router
from app.modules.chat_thread.service import ChatThreadService


class ThreadServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.held = set()

        @asynccontextmanager
        async def operation(thread_id):
            self.assertNotIn(thread_id, self.held)
            self.held.add(thread_id)
            try:
                yield
            finally:
                self.held.remove(thread_id)

        patcher = patch("app.modules.chat_thread.service.thread_operation", operation)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.atomic_delete = AsyncMock(return_value=True)
        patcher = patch(
            "app.modules.chat_thread.service.delete_thread_atomically",
            self.atomic_delete,
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.thread_id = uuid4()
        self.checkpointer = SimpleNamespace(adelete_thread=AsyncMock())
        self.session = SimpleNamespace(begin=AsyncMock())
        self.service = ChatThreadService(
            self.session, SimpleNamespace(checkpointer=self.checkpointer)
        )
        self.service.repository = SimpleNamespace(
            find_owned=AsyncMock(), delete=AsyncMock()
        )

    async def test_delete_uses_atomic_helper_without_separate_orm_delete(self):
        async def checked_delete(*args):
            self.assertIn(self.thread_id, self.held)
            return True

        self.atomic_delete.side_effect = checked_delete
        await self.service.delete(self.thread_id, 7)
        self.atomic_delete.assert_awaited_once_with(
            self.thread_id, 7, self.checkpointer
        )
        self.session.begin.assert_not_called()
        self.service.repository.delete.assert_not_awaited()
        self.checkpointer.adelete_thread.assert_not_awaited()
        self.assertFalse(self.held)

    async def test_atomic_delete_not_found_is_404_and_releases_lock(self):
        self.atomic_delete.return_value = False
        with self.assertRaises(ChatThreadNotFoundError) as raised:
            await self.service.delete(self.thread_id, 7)
        self.assertEqual(raised.exception.status_code, 404)
        self.assertFalse(self.held)

    async def test_atomic_delete_failure_propagates_without_nonatomic_fallback(self):
        self.atomic_delete.side_effect = RuntimeError("transaction rolled back")
        with self.assertRaisesRegex(RuntimeError, "transaction rolled back"):
            await self.service.delete(self.thread_id, 7)
        self.service.repository.delete.assert_not_awaited()
        self.checkpointer.adelete_thread.assert_not_awaited()
        self.assertFalse(self.held)

    async def test_rename_holds_operation_for_whole_transaction(self):
        thread = SimpleNamespace(title="before")
        self.service.repository.find_owned.return_value = thread

        @asynccontextmanager
        async def transaction():
            self.assertIn(self.thread_id, self.held)
            yield
            self.assertIn(self.thread_id, self.held)

        self.session.begin = transaction
        self.session.flush = AsyncMock()
        self.session.refresh = AsyncMock()
        result = await self.service.rename(self.thread_id, 7, "after")
        self.assertIs(result, thread)
        self.assertEqual(thread.title, "after")
        self.session.flush.assert_awaited_once()
        self.session.refresh.assert_awaited_once_with(thread)
        self.assertFalse(self.held)

    async def test_rename_missing_thread_releases_lock(self):
        self.service.repository.find_owned.return_value = None

        @asynccontextmanager
        async def transaction():
            yield

        self.session.begin = transaction
        with self.assertRaises(ChatThreadNotFoundError):
            await self.service.rename(self.thread_id, 7, "after")
        self.assertFalse(self.held)

    async def test_get_history_skips_tool_call_messages_and_returns_interrupt(self):
        from langchain_core.messages import AIMessage, HumanMessage

        self.service.repository.find_owned.return_value = SimpleNamespace(id=self.thread_id)
        snapshot = SimpleNamespace(
            values={
                "messages": [
                    HumanMessage(content="查等待期"),
                    AIMessage(
                        id="ai-tool",
                        content="我先为您查一下条款。",
                        tool_calls=[{"name": "query_product_clause", "args": {}, "id": "call-1"}],
                    ),
                    AIMessage(id="ai-final", content="等待期为180天。[ref-001]"),
                ],
                "additional_info": {"ai-final": {"ref-001": {"content": "等待期180日"}}},
            },
            interrupts=(SimpleNamespace(value={"confirm_info": "确认保存？", "plan": {}}),),
            tasks=(),
        )
        self.service.agent.aget_state = AsyncMock(return_value=snapshot)
        history = await self.service.get_history(self.thread_id, 7)
        self.assertEqual([m.role for m in history.messages], ["user", "assistant"])
        self.assertEqual(history.messages[1].content, "等待期为180天。[ref-001]")
        self.assertIn("ref-001", history.messages[1].additional_info)
        self.assertEqual(history.interrupt["confirm_info"], "确认保存？")

    async def test_get_history_filters_internal_instruction_human_messages(self):
        from langchain_core.messages import AIMessage, HumanMessage

        self.service.repository.find_owned.return_value = SimpleNamespace(id=self.thread_id)
        snapshot = SimpleNamespace(
            values={
                "messages": [
                    HumanMessage(content="帮我推荐保险"),
                    HumanMessage(
                        content="请实际调用 query_candidate_products 查询候选产品。",
                        additional_kwargs={"internal_instruction": True},
                    ),
                    AIMessage(id="ai-1", content="已为您重新生成方案。"),
                ],
                "additional_info": {},
            },
            interrupts=(),
            tasks=(),
        )
        self.service.agent.aget_state = AsyncMock(return_value=snapshot)
        history = await self.service.get_history(self.thread_id, 7)
        self.assertEqual([(m.role, m.content) for m in history.messages], [
            ("user", "帮我推荐保险"),
            ("assistant", "已为您重新生成方案。"),
        ])

    async def test_list_by_user_paged_serializes_orm_chat_thread(self):
        now = datetime.now(timezone.utc)
        orm_thread = ChatThread(
            id=self.thread_id,
            user_id=7,
            title="医疗险咨询",
            created_at=now,
            updated_at=now,
        )
        self.service.repository.list_by_user_paged = AsyncMock(
            return_value=([orm_thread], 1)
        )

        page_result = await self.service.list_by_user_paged(
            7, PaginationParams(page=1, page_size=20)
        )

        self.service.repository.list_by_user_paged.assert_awaited_once_with(
            7, PaginationParams(page=1, page_size=20)
        )
        self.assertEqual(page_result.total, 1)
        self.assertEqual(len(page_result.items), 1)
        self.assertEqual(page_result.items[0].id, self.thread_id)
        self.assertEqual(page_result.items[0].title, "医疗险咨询")


class ThreadHttpValidationTests(unittest.TestCase):
    def setUp(self):
        self.thread_id = uuid4()
        now = datetime.now(timezone.utc)

        async def result(user_id, title):
            return {
                "id": self.thread_id, "title": title,
                "created_at": now, "updated_at": now,
            }

        async def renamed(thread_id, user_id, title):
            return await result(user_id, title)

        self.service = SimpleNamespace(
            add=AsyncMock(side_effect=result),
            rename=AsyncMock(side_effect=renamed),
            list_by_user_paged=AsyncMock(),
        )
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_service] = lambda: self.service
        app.dependency_overrides[get_current_user_id] = lambda: 7
        self.client = self.enterContext(TestClient(app))

    def test_nonstring_empty_and_overlong_titles_are_422(self):
        for title in [None, 123, True, [], {}, "", "  ", "x" * 201]:
            with self.subTest(title=title):
                response = self.client.post(
                    "/api/v1/chat-threads",
                    json={"title": title},
                )
                self.assertEqual(response.status_code, 422)
        self.service.add.assert_not_awaited()

    def test_title_is_trimmed_before_length_validation(self):
        title = "x" * 200
        response = self.client.post(
            "/api/v1/chat-threads",
            json={"title": " " * 50 + title + " " * 50},
        )
        self.assertEqual(response.status_code, 200)
        self.service.add.assert_awaited_once_with(7, title)

    def test_rename_invalid_uuid_is_422_before_service(self):
        response = self.client.patch(
            "/api/v1/chat-threads/not-a-uuid",
            json={"title": "new"},
        )
        self.assertEqual(response.status_code, 422)
        self.service.rename.assert_not_awaited()

    def test_rename_valid_uuid_and_trimmed_title(self):
        response = self.client.patch(
            f"/api/v1/chat-threads/{self.thread_id}",
            json={"title": " new "},
        )
        self.assertEqual(response.status_code, 200)
        self.service.rename.assert_awaited_once_with(self.thread_id, 7, "new")
        self.assertIsInstance(self.service.rename.await_args.args[0], UUID)

    def test_list_chat_threads_paged_returns_serialized_orm_items(self):
        now = datetime.now(timezone.utc)
        orm_thread = ChatThread(
            id=self.thread_id,
            user_id=7,
            title="分页会话",
            created_at=now,
            updated_at=now,
        )
        session = SimpleNamespace()
        agent = SimpleNamespace(checkpointer=SimpleNamespace())
        real_service = ChatThreadService(session, agent)
        real_service.repository = SimpleNamespace(
            list_by_user_paged=AsyncMock(return_value=([orm_thread], 1))
        )
        self.client.app.dependency_overrides[get_service] = lambda: real_service

        response = self.client.get("/api/v1/chat-threads/page?page=1&page_size=20")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["page"], 1)
        self.assertEqual(payload["page_size"], 20)
        self.assertEqual(len(payload["items"]), 1)
        self.assertEqual(payload["items"][0]["id"], str(self.thread_id))
        self.assertEqual(payload["items"][0]["title"], "分页会话")

    def test_chat_thread_get_service_works_when_ai_paused_or_missing(self):
        from app.core.capabilities import capabilities

        req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(agent=None, checkpointer=None)))
        with patch.object(capabilities, "retry_at", 10**12):
            svc_offline = get_service(req, self.service)
            self.assertIsNone(svc_offline.agent)
            self.assertIsNone(svc_offline.checkpointer)

        saver = SimpleNamespace()
        req_paused = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(agent=SimpleNamespace(checkpointer=saver), checkpointer=saver))
        )
        with patch.object(capabilities, "retry_at", 10**12):
            svc_paused = get_service(req_paused, self.service)
            self.assertIs(svc_paused.checkpointer, saver)


class ThreadOfflineResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def test_delete_and_get_history_succeed_without_agent_when_checkpointer_is_none(self):
        thread_id = uuid4()
        session = SimpleNamespace()
        svc = ChatThreadService(session, agent=None, checkpointer=None)
        fake_thread = SimpleNamespace(id=thread_id)
        svc.repository = SimpleNamespace(
            find_owned=AsyncMock(return_value=fake_thread),
            delete=AsyncMock(),
        )

        class _Tx:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        @asynccontextmanager
        async def op(_tid):
            yield

        session.commit = AsyncMock()
        session.rollback = AsyncMock()
        with patch("app.modules.chat_thread.service.thread_operation", op):
            history = await svc.get_history(thread_id, 7)
            self.assertEqual(history.messages, [])
            self.assertIsNone(history.interrupt)
            await svc.delete(thread_id, 7)
        svc.repository.delete.assert_awaited_once_with(fake_thread)
