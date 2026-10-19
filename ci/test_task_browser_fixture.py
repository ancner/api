"""Guard all-field task baselines and secret-free persistent evidence."""

import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from api_platform.infrastructure.identity_schema import metadata

spec = importlib.util.spec_from_file_location(
    "task_browser_fixture", Path(__file__).with_name("task-browser-fixture.py")
)
assert spec is not None and spec.loader is not None
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class TaskFixtureTests(unittest.IsolatedAsyncioTestCase):
    def test_baseline_covers_all_twenty_tables_without_duplicates(self):
        names = [t.name for t in fixture.TABLES]
        self.assertEqual(len(names), 20)
        self.assertEqual(len(set(names)), len(names))
        self.assertEqual(set(names), set(metadata.tables))

    def test_prepare_does_not_write_task_keys_or_extra_credentials(self):
        written = {}

        def write(path, value, *, owner=None):
            written[path] = (value, owner)

        fixture.prepare(write)
        self.assertEqual(written, {"/auth/tasks-baseline.json": ("{}", 10001)})

    async def test_every_field_is_hashed_and_a_changed_fact_changes_the_baseline(self):
        rows = MagicMock()
        rows.mappings.return_value = [{"secret": "fixture-only", "revision": 1}]
        conn = MagicMock(execute=AsyncMock(return_value=rows))
        original = await fixture.snapshot(conn)
        self.assertNotIn("fixture-only", json.dumps(original))
        rows.mappings.return_value = [{"secret": "fixture-only", "revision": 2}]
        changed = await fixture.snapshot(conn)
        self.assertNotEqual(original, changed)
        self.assertEqual(set(original), set(metadata.tables))


if __name__ == "__main__":
    unittest.main()
