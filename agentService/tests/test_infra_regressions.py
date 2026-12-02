"""Offline tests for coordination, atomic deletion and application cleanup."""

import asyncio
import copy
import os
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from psycopg import OperationalError

from app.infra import checkpointer, thread_coordination


class AdvisoryServer:
    def __init__(self):
        self.keys = set()
        self.connections = []

    async def connect(self, *args, **kwargs):
        connection = AdvisoryConnection(self)
        self.connections.append(connection)
        return connection


class AdvisoryConnection:
    def __init__(self, server):
        self.server = server
        self.key = None
        self.acquired = False
        self.closed = False

    async def execute(self, sql, params):
        if sql != "SELECT pg_try_advisory_lock(%s)":
            raise AssertionError(sql)
        key, = params
        self.acquired = key not in self.server.keys
        if self.acquired:
            self.key = key
            self.server.keys.add(key)
        return self

    async def fetchone(self):
        return (self.acquired,)

    async def close(self):
        if self.key is not None:
            self.server.keys.discard(self.key)
        self.closed = True


class CoordinationTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_thread_is_rejected_and_different_threads_can_run(self):
        server = AdvisoryServer()
        first, second = uuid4(), uuid4()
        with patch.object(thread_coordination.AsyncConnection, "connect", server.connect):
            async with thread_coordination.thread_operation(first):
                with self.assertRaises(thread_coordination.ThreadBusyError):
                    async with thread_coordination.thread_operation(first):
                        self.fail("overlapping request acquired the same lock")
                async with thread_coordination.thread_operation(second):
                    self.assertEqual(len(server.keys), 2)
            self.assertFalse(server.keys)
            async with thread_coordination.thread_operation(first):
                self.assertTrue(server.keys)
        self.assertTrue(all(connection.closed for connection in server.connections))

    async def test_cancellation_closes_lock_connection(self):
        server = AdvisoryServer()
        entered = asyncio.Event()

        async def run():
            async with thread_coordination.thread_operation(uuid4()):
                entered.set()
                await asyncio.Event().wait()

        with patch.object(thread_coordination.AsyncConnection, "connect", server.connect):
            task = asyncio.create_task(run())
            await entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(server.keys)
        self.assertTrue(server.connections[0].closed)

    async def test_connection_failure_becomes_service_unavailable(self):
        connect = AsyncMock(side_effect=OperationalError("offline connection failure"))
        with (
            patch.object(thread_coordination.AsyncConnection, "connect", connect),
            patch.object(thread_coordination, "logger"),
        ):
            with self.assertRaises(thread_coordination.ThreadCoordinationUnavailableError) as error:
                async with thread_coordination.thread_operation(uuid4()):
                    self.fail("unavailable coordination must not start a run")
        self.assertEqual(error.exception.status_code, 503)


class Transaction:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        self.snapshot = copy.deepcopy(self.connection.data)
        return self

    async def __aexit__(self, error_type, error, traceback):
        if error_type is not None or self.connection.fail_commit:
            self.connection.data.clear()
            self.connection.data.update(self.snapshot)
        if error_type is None and self.connection.fail_commit:
            raise RuntimeError("commit failed")
        return False


class Cursor:
    def __init__(self, connection):
        self.connection = connection
        self.row = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, sql, params):
        self.connection.statements.append(sql)
        if sql.startswith("SELECT id FROM chat_threads"):
            self.row = {"id": params[0]} if self.connection.owned else None
            return self
        if not sql.startswith("DELETE FROM "):
            raise AssertionError(sql)
        table = sql.split()[2]
        if self.connection.fail_table == table:
            raise RuntimeError("delete failed: " + table)
        self.connection.data[table] = []
        return self

    async def fetchone(self):
        return self.row


class TransactionalConnection:
    def __init__(self):
        self.data = {
            "chat_threads": ["metadata"],
            "checkpoints": ["history"],
            "checkpoint_blobs": ["blob"],
            "checkpoint_writes": ["write"],
        }
        self.statements = []
        self.owned = True
        self.fail_commit = False
        self.fail_table = None

    def transaction(self):
        return Transaction(self)

    def cursor(self, **kwargs):
        return Cursor(self)

    async def execute(self, sql, params):
        return await Cursor(self).execute(sql, params)

    @asynccontextmanager
    async def pipeline(self):
        yield


class Pool:
    def __init__(self, connection):
        self.conn = connection

    @asynccontextmanager
    async def connection(self):
        yield self.conn


@asynccontextmanager
async def saver_connection(connection):
    # Only replace the transport; exercise the installed Saver's real DELETE API.
    yield connection


class AtomicDeletionTests(unittest.IsolatedAsyncioTestCase):
    async def delete(self, connection):
        with (
            patch.object(checkpointer, "checkpoint_pool", Pool(connection)),
            patch("langgraph.checkpoint.postgres._ainternal.get_connection", saver_connection),
        ):
            return await checkpointer.delete_thread_atomically(
                uuid4(), 1, SimpleNamespace(serde=None)
            )

    async def test_success_deletes_metadata_and_all_saver_data(self):
        connection = TransactionalConnection()
        self.assertTrue(await self.delete(connection))
        self.assertTrue(all(not rows for rows in connection.data.values()))
        self.assertIn("FOR UPDATE", connection.statements[0])

    async def test_any_delete_or_commit_failure_restores_both_histories(self):
        for failure in ("checkpoint_blobs", "chat_threads", "commit"):
            with self.subTest(failure=failure):
                connection = TransactionalConnection()
                before = copy.deepcopy(connection.data)
                connection.fail_commit = failure == "commit"
                connection.fail_table = None if failure == "commit" else failure
                with self.assertRaises(RuntimeError):
                    await self.delete(connection)
                self.assertEqual(connection.data, before)

    async def test_missing_or_other_user_thread_does_not_delete_history(self):
        connection = TransactionalConnection()
        connection.owned = False
        before = copy.deepcopy(connection.data)
        self.assertFalse(await self.delete(connection))
        self.assertEqual(connection.data, before)
        self.assertEqual(len(connection.statements), 1)


class PoolConfigurationTests(unittest.TestCase):
    def test_nondefault_pool_timeout_reaches_engine(self):
        environment = os.environ.copy()
        environment["DB_POOL_TIMEOUT"] = "1"
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "from app.infra.database import engine; assert engine.pool.timeout() == 1"],
            cwd=Path(__file__).resolve().parents[1], env=environment,
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class ApplicationLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, *, fail_start=False, fail_close=False):
        from fastapi import FastAPI
        from app import main

        events = []

        def action(name, *, fail=False):
            async def run():
                events.append(name)
                if fail:
                    raise RuntimeError(name)
                return object()
            return run

        def create_agent(saver, *, resources=None):
            events.append("agent_init")
            self.assertIsNotNone(resources)
            return object()

        with (
            patch("app.infra.database.check_database", action("database_check")),
            patch("app.infra.database.close_database", action("database_close")),
            patch.object(main, "init_checkpointer", action("checkpoint_init")),
            patch.object(main, "close_checkpointer", action("checkpoint_close")),
            patch("app.rag.init_rag", action("rag_init", fail=fail_start)),
            patch("app.rag.close_rag", action("rag_close", fail=fail_close)),
            patch.object(main, "init_insurance_orchestrator", create_agent),
            patch.object(main, "logger"),
        ):
            try:
                async with main.lifespan(FastAPI()):
                    events.append("running")
            except RuntimeError:
                if not (fail_start or fail_close):
                    raise
            else:
                if fail_start or fail_close:
                    self.fail("injected lifecycle error was lost")
        return events

    async def test_normal_shutdown_closes_all_resources_in_reverse_order(self):
        events = await self.exercise()
        self.assertEqual(events, [
            "database_check", "checkpoint_init", "rag_init", "agent_init",
            "running", "rag_close", "checkpoint_close", "database_close",
        ])

    async def test_partial_startup_failure_closes_all_acquired_resources(self):
        events = await self.exercise(fail_start=True)
        self.assertNotIn("running", events)
        self.assertNotIn("agent_init", events)
        self.assertEqual(events[-3:], ["rag_close", "checkpoint_close", "database_close"])

    async def test_one_cleanup_failure_does_not_skip_other_resources(self):
        events = await self.exercise(fail_close=True)
        self.assertIn("running", events)
        self.assertEqual(events[-3:], ["rag_close", "checkpoint_close", "database_close"])


class AgentResourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_model_clients_close_after_normal_use_and_build_failure(self):
        from app.agents import insurance_advisor, specialists

        for fail_build in (False, True):
            with self.subTest(fail_build=fail_build):
                closed = []

                def new_model(name):
                    async def close_async():
                        closed.append(f"{name}:async")

                    return SimpleNamespace(
                        root_client=SimpleNamespace(close=lambda: closed.append(f"{name}:sync")),
                        root_async_client=SimpleNamespace(close=close_async),
                    )

                fake_node = lambda state: state
                with (
                    patch.object(insurance_advisor, "build_chat_model", return_value=new_model("advisor")),
                    patch.object(specialists, "build_chat_model", side_effect=[new_model("researcher"), new_model("reviewer")]),
                    patch.object(specialists, "create_agent", return_value=fake_node),
                    patch.object(insurance_advisor, "create_agent",
                                 side_effect=RuntimeError("build failed") if fail_build else None),
                    patch.object(insurance_advisor, "logger"),
                ):
                    try:
                        async with AsyncExitStack() as resources:
                            insurance_advisor.init_insurance_advisor(resources=resources)
                    except RuntimeError:
                        if not fail_build:
                            raise
                    else:
                        self.assertFalse(fail_build)
                self.assertEqual(closed, [
                    "reviewer:async", "reviewer:sync",
                    "researcher:async", "researcher:sync",
                    "advisor:async", "advisor:sync",
                ])

    async def test_orchestrator_closes_route_chitchat_and_advisor_clients(self):
        from app.agents import chitchat, insurance_advisor, intent_router, orchestrator, specialists

        closed = []

        def new_model(name):
            async def close_async():
                closed.append(f"{name}:async")

            model = SimpleNamespace(
                root_client=SimpleNamespace(close=lambda: closed.append(f"{name}:sync")),
                root_async_client=SimpleNamespace(close=close_async),
            )
            model.with_structured_output = lambda *args, **kwargs: model
            return model

        fake_node = lambda state: state
        with (
            patch.object(intent_router, "build_chat_model", return_value=new_model("route")),
            patch.object(chitchat, "build_chat_model", return_value=new_model("chitchat")),
            patch.object(insurance_advisor, "build_chat_model", side_effect=[new_model("advisor"), new_model("handoff")]),
            patch.object(specialists, "build_chat_model", side_effect=[new_model("researcher"), new_model("reviewer")]),
            patch.object(specialists, "create_agent", return_value=fake_node),
            patch.object(insurance_advisor, "create_agent", return_value=fake_node),
            patch.object(chitchat.ChitchatAgent, "build", return_value=fake_node),
            patch.object(orchestrator.StateGraph, "compile", return_value=object()),
            patch.object(insurance_advisor, "logger"),
        ):
            async with AsyncExitStack() as resources:
                orchestrator.init_insurance_orchestrator(
                    checkpointer=object(),
                    resources=resources,
                )

        self.assertEqual(
            set(closed),
            {
                "route:sync", "route:async",
                "chitchat:sync", "chitchat:async",
                "advisor:sync", "advisor:async",
                "handoff:sync", "handoff:async",
                "researcher:sync", "researcher:async",
                "reviewer:sync", "reviewer:async",
            },
        )
        self.assertEqual(len(closed), 12, "each of six model clients must be closed exactly once")


if __name__ == "__main__":
    unittest.main()
