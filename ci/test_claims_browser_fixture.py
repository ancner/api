"""Protect the original data facts and secret-free diagnostics in appended claims tests."""

import importlib.util
import json
import unittest
from pathlib import Path
from uuid import UUID

from api_platform.infrastructure.passwords import Argon2Passwords, PasswordWorker

spec = importlib.util.spec_from_file_location(
    "claims_browser_fixture", Path(__file__).with_name("claims-browser-fixture.py")
)
assert spec is not None and spec.loader is not None
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class ClaimsBrowserFixtureTests(unittest.IsolatedAsyncioTestCase):
    def test_all_original_columns_affect_the_hash_but_key_order_does_not(self) -> None:
        original = {"id": "synthetic-id", "ciphertext": b"synthetic-secret", "revision": 1}
        value = fixture.digest(original)
        self.assertEqual(value, fixture.digest(dict(reversed(list(original.items())))))
        self.assertEqual(len(value), 64)
        self.assertNotIn("synthetic", value)
        for key in original:
            self.assertNotEqual(value, fixture.digest({**original, key: "changed"}))

    async def test_separate_claim_members_match_real_password_and_identity_policy(self) -> None:
        written = {}

        def write(path, value, *, owner=None):
            written[path] = (value, owner)

        fixture.prepare(write)
        members = json.loads(written["/credentials/claims-members.json"][0])
        self.assertEqual(set(members), {"user", "api_user"})
        self.assertEqual(written["/auth/claims-baseline.json"], ("{}", 10001))
        worker = PasswordWorker()
        try:
            passwords = Argon2Passwords(worker)
            for member in members.values():
                self.assertEqual(UUID(member["id"]).version, 4)
                self.assertNotIn("data_", member["username"])
                hashed = await passwords.hash(member["password"], member["username"])
                self.assertTrue(await passwords.verify(member["password"], hashed))
        finally:
            await worker.aclose()


if __name__ == "__main__":
    unittest.main()
