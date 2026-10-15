"""Exercise disposable identity seeding with real password policy, without a database."""

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from api_platform.domain.identity import InvalidPassword
from api_platform.infrastructure.passwords import Argon2Passwords, PasswordWorker

spec = importlib.util.spec_from_file_location(
    "data_browser_fixture", Path(__file__).with_name("data-browser-fixture.py")
)
assert spec is not None and spec.loader is not None
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class DataBrowserSeedTests(unittest.IsolatedAsyncioTestCase):
    async def test_password_policy_uses_the_seeded_username(self) -> None:
        engine = MagicMock()
        engine.dispose = AsyncMock()
        with (
            patch.dict("os.environ", {"API_DATABASE_URL": "unused-test-fixture"}),
            patch.object(fixture, "create_async_engine", return_value=engine),
            self.assertRaises(InvalidPassword),
        ):
            await fixture.seed_members(
                {
                    "user": {
                        "id": str(uuid4()),
                        "username": "test_member",
                        "password": "Long-test_member-Password-47!",
                    }
                }
            )
        engine.begin.assert_not_called()
        engine.dispose.assert_awaited_once()

    async def test_real_password_adapter_and_machine_without_password(self) -> None:
        members = {
            role: {
                "id": str(uuid4()),
                "username": f"test_{role}",
                "password": "Synthetic-Fixture-Secret-47!",
            }
            for role in ("user", "admin", "api_user")
        }
        connection = MagicMock()
        connection.scalar = AsyncMock(return_value=uuid4())
        connection.execute = AsyncMock()
        engine = MagicMock()
        engine.begin.return_value.__aenter__ = AsyncMock(return_value=connection)
        engine.begin.return_value.__aexit__ = AsyncMock(return_value=False)
        engine.dispose = AsyncMock()
        with (
            patch.dict("os.environ", {"API_DATABASE_URL": "unused-test-fixture"}),
            patch.object(fixture, "create_async_engine", return_value=engine),
        ):
            await fixture.seed_members(members)
        rows = [call.args[0].compile().params for call in connection.execute.call_args_list]
        self.assertEqual(len(rows), 3)
        worker = PasswordWorker()
        try:
            passwords = Argon2Passwords(worker)
            for row in rows:
                if row["principal_type"] == "machine":
                    self.assertIsNone(row["password_hash"])
                    self.assertFalse(row["must_change_password"])
                else:
                    self.assertTrue(row["password_hash"].startswith("$argon2id$"))
                    self.assertTrue(
                        await passwords.verify("Synthetic-Fixture-Secret-47!", row["password_hash"])
                    )
        finally:
            await worker.aclose()
        engine.dispose.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
