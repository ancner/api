"""Verify completeness and secrecy of the appended telemetry baseline."""

import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from api_platform.infrastructure.identity_schema import metadata

spec = importlib.util.spec_from_file_location(
    "presence_browser_fixture", Path(__file__).with_name("presence-browser-fixture.py")
)
assert spec is not None and spec.loader is not None
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class PresenceFixtureTests(unittest.IsolatedAsyncioTestCase):
    def test_baseline_covers_every_existing_table_including_guard_and_presence(self):
        names = [table.name for table in fixture.TABLES]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), set(metadata.tables))
        self.assertIn("identity_guard", names)
        self.assertIn("device_presence", names)

    def test_prepare_only_creates_the_private_baseline_without_credentials(self):
        written = {}

        def write(path, value, *, owner=None):
            written[path] = (value, owner)

        fixture.prepare(write)
        self.assertEqual(written, {"/auth/presence-baseline.json": ("{}", 10001)})

    async def test_baseline_hashes_all_fields_without_persisting_raw_values(self):
        rows = MagicMock()
        rows.mappings.return_value = [{"credential": "synthetic-secret", "revision": 1}]
        connection = MagicMock(execute=AsyncMock(return_value=rows))
        before = await fixture.snapshot(connection)
        self.assertNotIn("synthetic-secret", json.dumps(before))
        rows.mappings.return_value = [{"credential": "synthetic-secret", "revision": 2}]
        after = await fixture.snapshot(connection)
        self.assertNotEqual(before, after)
        self.assertEqual(set(before), set(metadata.tables))


if __name__ == "__main__":
    unittest.main()
