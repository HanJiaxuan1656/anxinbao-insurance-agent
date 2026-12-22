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
                return SimpleNamespace(available=AsyncMock(return_value=True))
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
            patch.object(main.settings.dashscope, "api_key", "test"),
            patch.object(main, "logger"),
        ):
            try:
                async with main.lifespan(FastAPI()):
                    events.append("running")
                    await asyncio.sleep(0.01)
            except RuntimeError:
                if not (fail_start or fail_close):
                    raise
            else:
                if fail_close:
                    self.fail("injected lifecycle error was lost")
        return events

    async def test_normal_shutdown_closes_all_resources_in_reverse_order(self):
        events = await self.exercise()
        self.assertEqual(events, [
            "database_check", "running", "checkpoint_init", "agent_init",
            "rag_init", "rag_close", "checkpoint_close", "database_close",
        ])

    async def test_partial_startup_failure_closes_all_acquired_resources(self):
        events = await self.exercise(fail_start=True)
        self.assertIn("running", events)
        self.assertIn("agent_init", events)
        self.assertEqual(events[-3:], ["rag_close", "checkpoint_close", "database_close"])

    async def test_one_cleanup_failure_does_not_skip_other_resources(self):
        events = await self.exercise(fail_close=True)
        self.assertIn("running", events)
        self.assertEqual(events[-3:], ["rag_close", "checkpoint_close", "database_close"])


class AgentResourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_model_clients_close_after_normal_use_and_build_failure(self):
        from app.agents import insurance_advisor

        for fail_build in (False, True):
            with self.subTest(fail_build=fail_build):
                closed = []

                async def close_async():
                    closed.append("async")

                model = SimpleNamespace(
                    root_client=SimpleNamespace(close=lambda: closed.append("sync")),
                    root_async_client=SimpleNamespace(close=close_async),
                )
                with (
                    patch.object(insurance_advisor, "build_chat_model", return_value=model),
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
                self.assertEqual(closed, ["async", "sync"])

    async def test_orchestrator_closes_all_subgraph_clients(self):
        from app.agents import (
            chitchat,
            claim_agent,
            human_handoff,
            insurance_advisor,
            intent_router,
            orchestrator,
        )

        closed = []

        def new_model(name):
            async def close_async():
                closed.append(f"{name}:async")

            model = SimpleNamespace(
                root_client=SimpleNamespace(close=lambda: closed.append(f"{name}:sync")),
                root_async_client=SimpleNamespace(close=close_async),
            )
            model.with_structured_output = lambda *args, **kwargs: model
            # 转人工子图会 bind_tools，其余子图只用 with_structured_output / astream
            model.bind_tools = lambda *args, **kwargs: model
            return model

        fake_node = lambda state: state
        with (
            patch.object(intent_router, "build_chat_model", return_value=new_model("route")),
            patch.object(chitchat, "build_chat_model", return_value=new_model("chitchat")),
            patch.object(insurance_advisor, "build_chat_model", return_value=new_model("advisor")),
            patch.object(claim_agent, "build_chat_model", return_value=new_model("claim")),
            patch.object(human_handoff, "build_chat_model", return_value=new_model("handoff")),
            patch.object(insurance_advisor, "create_agent", return_value=fake_node),
            patch.object(chitchat.ChitchatAgent, "build", return_value=fake_node),
            patch.object(claim_agent, "create_agent", return_value=fake_node),
            patch.object(human_handoff, "create_agent", return_value=fake_node),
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
                "claim:sync", "claim:async",
                "handoff:sync", "handoff:async",
            },
        )


class CoordinationPoolRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_pooled_thread_operation_reuses_pool_and_explicitly_unlocks(self):
        created_pools = []

        class PooledConnection:
            def __init__(self):
                self.executed = []
                self.closed = False
                self.fail_unlock = False

            async def execute(self, sql, params):
                self.executed.append((sql, params))
                if "pg_advisory_unlock" in sql and self.fail_unlock:
                    raise RuntimeError("unlock error")
                return SimpleNamespace(fetchone=AsyncMock(return_value=(True,)))

            async def close(self):
                self.closed = True

        class FakePool:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                self.closed = False
                self.opened = False
                self.waited = False
                self.conn = PooledConnection()
                created_pools.append(self)

            async def open(self):
                self.opened = True

            async def wait(self):
                self.waited = True

            async def close(self):
                self.closed = True

            @asynccontextmanager
            async def connection(self, timeout=None):
                yield self.conn

        from unittest.mock import AsyncMock

        tid = uuid4()
        try:
            with patch.object(thread_coordination, "AsyncConnectionPool", FakePool):
                async with thread_coordination.thread_operation(tid):
                    pass
                async with thread_coordination.thread_operation(tid):
                    pass

                self.assertEqual(len(created_pools), 1)
                pool = created_pools[0]
                self.assertTrue(pool.opened and pool.waited)
                unlocks = [
                    sql for sql, _ in pool.conn.executed if "pg_advisory_unlock" in sql
                ]
                self.assertEqual(len(unlocks), 2)
                self.assertFalse(pool.conn.closed)

                # 解锁异常时必须主动销毁坏连接，避免带锁连接回池。
                pool.conn.fail_unlock = True
                with patch.object(thread_coordination, "logger"):
                    async with thread_coordination.thread_operation(tid):
                        pass
                self.assertTrue(pool.conn.closed)

                await thread_coordination.close_coordination_pool()
                self.assertTrue(pool.closed)
        finally:
            await thread_coordination.close_coordination_pool()


class ObservabilityRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_tracing_propagates_safe_request_id_and_rejects_unsafe(self):
        from app.core.tracing import RequestTracing

        captured_headers: list[list[tuple[bytes, bytes]]] = []

        async def downstream(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.end", "body": b"ok"})

        async def send(msg):
            if msg["type"] == "http.response.start":
                captured_headers.append(msg["headers"])

        mw = RequestTracing(downstream)
        with patch("app.core.tracing.logger"):
            await mw(
                {"type": "http", "headers": [(b"x-request-id", b"req-trace_01")]},
                None,
                send,
            )
            await mw(
                {"type": "http", "headers": [(b"x-request-id", b"bad\r\nid spaces")]},
                None,
                send,
            )

        self.assertEqual(dict(captured_headers[0])[b"x-request-id"], b"req-trace_01")
        generated = dict(captured_headers[1])[b"x-request-id"].decode()
        self.assertEqual(len(generated), 32)
        self.assertNotIn("bad", generated)

    def test_tool_timing_records_ttft_and_token_usage(self):
        from app.core.tracing import ToolTiming

        timing = ToolTiming()
        run_id = uuid4()
        logged: list[tuple[str, dict]] = []

        fake_logger = SimpleNamespace(
            info=lambda event, **kw: logged.append((event, kw)),
            warning=lambda *a, **kw: None,
        )
        with patch("app.core.tracing.logger", fake_logger):
            timing.on_chat_model_start({}, [], run_id=run_id)
            timing.on_llm_new_token("你", run_id=run_id)
            timing.on_llm_end(
                SimpleNamespace(
                    llm_output={
                        "token_usage": {
                            "prompt_tokens": 120,
                            "completion_tokens": 35,
                        }
                    }
                ),
                run_id=run_id,
            )

        self.assertEqual(len(logged), 1)
        event, kwargs = logged[0]
        self.assertEqual(event, "agent_llm")
        self.assertIsNotNone(kwargs["ttft_ms"])
        self.assertGreaterEqual(kwargs["ttft_ms"], 0.0)
        self.assertEqual(kwargs["input_tokens"], 120)
        self.assertEqual(kwargs["output_tokens"], 35)
        self.assertEqual(timing.llm_starts, {})

    def test_logging_redacts_sensitive_keys_and_outputs_json_in_production_mode(self):
        import io
        import json
        from contextlib import redirect_stdout
        from app.core.logging import _redact_sensitive, configure_logging, get_logger

        redacted = _redact_sensitive(
            None,
            "info",
            {
                "event": "auth_attempt",
                "password": "secret",
                "X-Agent-Key": "k-123",
                "username": "alice",
            },
        )
        self.assertEqual(redacted["password"], "[REDACTED]")
        self.assertEqual(redacted["X-Agent-Key"], "[REDACTED]")
        self.assertEqual(redacted["username"], "alice")

        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                configure_logging("INFO", json_logs=True)
                get_logger("test.obs").info(
                    "prod_event",
                    access_token="raw-jwt",
                    user_id=7,
                )
        finally:
            configure_logging("INFO", json_logs=False)

        payload = json.loads(buf.getvalue().strip().splitlines()[-1])
        self.assertEqual(payload["event"], "prod_event")
        self.assertEqual(payload["access_token"], "[REDACTED]")
        self.assertEqual(payload["user_id"], 7)
        self.assertIn("timestamp", payload)


if __name__ == "__main__":
    unittest.main()
