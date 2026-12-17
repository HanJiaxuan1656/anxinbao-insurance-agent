"""Opt-in registration concurrency test using a disposable PostgreSQL schema."""

import asyncio
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.modules.auth.exceptions import UserAlreadyExistsError
from app.modules.auth.models import User
from app.modules.auth.schemas import RegisterRequest
from app.modules.auth.service import AuthService


TEST_URL = os.environ.get("HM_INSURANCE_TEST_POSTGRES_URL")


@unittest.skipUnless(TEST_URL, "Set HM_INSURANCE_TEST_POSTGRES_URL to an isolated PostgreSQL test database")
class RegistrationConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema = "auth_fix_" + uuid4().hex
        self.admin_engine = create_async_engine(TEST_URL)
        async with self.admin_engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{self.schema}"'))
        self.engine = create_async_engine(
            TEST_URL,
            connect_args={"server_settings": {"search_path": self.schema}},
        )
        async with self.engine.begin() as connection:
            await connection.run_sync(User.__table__.create)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self):
        await self.engine.dispose()
        async with self.admin_engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        await self.admin_engine.dispose()

    async def test_concurrent_crossed_identifiers_create_only_one_account(self):
        async def register(index):
            data = RegisterRequest(
                username="cross@example.com" if index % 2 == 0 else "second-owner",
                email="first@example.com" if index % 2 == 0 else "CROSS@EXAMPLE.COM",
                password="synthetic-test-password",
            )
            async with self.sessions() as session:
                try:
                    return await AuthService(session).register(data)
                except UserAlreadyExistsError:
                    return None

        with patch(
            "app.modules.auth.service.create_access_token",
            return_value=("synthetic-test-token", 3600),
        ):
            results = await asyncio.gather(*(register(index) for index in range(10)))
        winners = [result for result in results if result is not None]
        self.assertEqual(len(winners), 1)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(User)), 1)
            user = await AuthService(session).repository.find_by_account("cross@example.com")
            self.assertEqual(user.id, winners[0].user.id)


if __name__ == "__main__":
    unittest.main()
