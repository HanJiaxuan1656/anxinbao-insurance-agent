import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.chat_thread.exceptions import ChatThreadNotFoundError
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
        )
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_service] = lambda: self.service
        self.client = self.enterContext(TestClient(app))

    def test_nonstring_empty_and_overlong_titles_are_422(self):
        for title in [None, 123, True, [], {}, "", "  ", "x" * 201]:
            with self.subTest(title=title):
                response = self.client.post(
                    "/api/v1/chat-threads",
                    headers={"x-user-id": "7"}, json={"title": title},
                )
                self.assertEqual(response.status_code, 422)
        self.service.add.assert_not_awaited()

    def test_title_is_trimmed_before_length_validation(self):
        title = "x" * 200
        response = self.client.post(
            "/api/v1/chat-threads", headers={"x-user-id": "7"},
            json={"title": " " * 50 + title + " " * 50},
        )
        self.assertEqual(response.status_code, 200)
        self.service.add.assert_awaited_once_with(7, title)

    def test_rename_invalid_uuid_is_422_before_service(self):
        response = self.client.patch(
            "/api/v1/chat-threads/not-a-uuid",
            headers={"x-user-id": "7"}, json={"title": "new"},
        )
        self.assertEqual(response.status_code, 422)
        self.service.rename.assert_not_awaited()

    def test_rename_valid_uuid_and_trimmed_title(self):
        response = self.client.patch(
            f"/api/v1/chat-threads/{self.thread_id}",
            headers={"x-user-id": "7"}, json={"title": " new "},
        )
        self.assertEqual(response.status_code, 200)
        self.service.rename.assert_awaited_once_with(self.thread_id, 7, "new")
        self.assertIsInstance(self.service.rename.await_args.args[0], UUID)
