"""Check device fixture isolation and credential policy without external services."""

import importlib.util
import json
import unittest
from pathlib import Path
from uuid import UUID

from api_platform.infrastructure.passwords import Argon2Passwords, PasswordWorker

spec = importlib.util.spec_from_file_location(
    "device_browser_fixture", Path(__file__).with_name("device-browser-fixture.py")
)
assert spec is not None and spec.loader is not None
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class DeviceBrowserFixtureTests(unittest.IsolatedAsyncioTestCase):
    def test_baseline_includes_all_existing_identity_data_claims_and_device_facts(self):
        names = [table.name for table in fixture.TABLES]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(
            {
                "users",
                "auth_sessions",
                "refresh_credentials",
                "api_tokens",
                "api_token_permissions",
                "security_audit_events",
                "data_key_bindings",
                "data_types",
                "data_records",
                "data_publications",
                "data_claim_requests",
                "devices",
                "roles",
                "permissions",
                "role_permissions",
            }
            <= set(names)
        )

    async def test_private_baseline_and_new_admin_match_existing_password_policy(self):
        written = {}

        def write(path, value, *, owner=None):
            written[path] = (value, owner)

        fixture.prepare(write)
        self.assertEqual(written["/auth/devices-baseline.json"], ("{}", 10001))
        member = json.loads(written["/credentials/devices-admin.json"][0])
        self.assertEqual(UUID(member["id"]).version, 4)
        self.assertEqual(member["username"], "device_browser_admin")
        worker = PasswordWorker()
        try:
            passwords = Argon2Passwords(worker)
            hashed = await passwords.hash(member["password"], member["username"])
            self.assertTrue(await passwords.verify(member["password"], hashed))
        finally:
            await worker.aclose()


if __name__ == "__main__":
    unittest.main()
