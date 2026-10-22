"""Linux shell lifecycle checks using a Docker protocol mock, never a real daemon."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_bundle_config import TOOLS, release_fixture


@unittest.skipUnless(os.name == "posix", "Linux shell lifecycle checked in isolated container")
class LifecycleTests(unittest.TestCase):
    def exercise(self, failure="", action="start"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state"
            state.mkdir(mode=0o700)
            release = release_fixture()
            (root / "release.json").write_text(json.dumps(release))
            lines = [
                f"{name.upper()}_{kind}={image[field]}"
                for name, image in release["images"].items()
                for kind, field in (("IMAGE", "tag"), ("ID", "image_id"))
            ]
            (root / "release.env").write_text("\n".join(lines) + "\n")
            import hashlib

            (root / "SHA256SUMS").write_text(
                hashlib.sha256((root / "release.json").read_bytes()).hexdigest()
                + "  release.json\n"
            )
            mock = root / "mock.py"
            mock.write_text(
                """import json,os,sys
from pathlib import Path
a=sys.argv[1:]; root=Path(__file__).parent
with (root/'calls').open('a') as f: f.write(json.dumps(a)+'\\n')
failure=os.environ.get('BUNDLE_TEST_FAILURE','')
if a[:2]==['compose','version']: pass
elif a[:1]==['info']: print('linux/amd64')
elif a[:2]==['image','inspect']:
    release=json.loads((root/'release.json').read_text())
    image=next(v for v in release['images'].values() if v['tag']==a[-1])
    print(image['image_id'] if a[3]=='{{.Id}}' else 'linux/amd64')
elif '/bundle/control.py' in a:
    action=a[-1]
    if failure=='metadata' and action=='ready': sys.exit(41)
    if action=='project': print('api-bundle-fixture')
    if action=='render': print('{}')
elif a[:1]==['compose'] and a[-2:]==['ops','verified'] and failure=='dependency': sys.exit(42)
""",
                encoding="utf-8",
            )
            prefix = (
                "docker() { "
                + shlex.quote(sys.executable)
                + " "
                + shlex.quote(str(mock))
                + ' "$@"; }\n'
            )
            source = (TOOLS / "apictl").read_text()
            script = root / "apictl"
            script.write_text(source.replace("set -eu\n", "set -eu\n" + prefix, 1))
            result = subprocess.run(
                ["sh", str(script), action, str(state)],
                env=dict(
                    os.environ,
                    BUNDLE_TEST_FAILURE=failure,
                    COMPOSE_PROJECT_NAME="unexpected-project",
                ),
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            calls = [json.loads(s) for s in (root / "calls").read_text().splitlines()]
            self.assertFalse((state / ".lock").exists())
            return result, calls

    def test_daily_start_never_loads_regenerates_migrates_or_creates_admin(self):
        result, calls = self.exercise()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(a[-2:] == ["ops", "https"] for a in calls))
        self.assertFalse(
            any(
                "migrate" in a or "admin" in a or "create" in a or "mark-ready" in a or "load" in a
                for a in calls
            )
        )

    def test_missing_or_mismatched_metadata_prevents_any_compose_start(self):
        result, calls = self.exercise("metadata")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(a[:1] == ["compose"] and "up" in a for a in calls))

    def test_dependency_failure_stops_before_application_start(self):
        result, calls = self.exercise("dependency")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(any(a[-2:] == ["postgres", "redis"] for a in calls))
        self.assertFalse(any(a[-2:] == ["backend", "frontend"] for a in calls))

    def test_inherited_compose_project_cannot_override_checked_state(self):
        result, calls = self.exercise()
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = [a for a in calls if a[:1] == ["compose"] and a[1:2] != ["version"]]
        self.assertTrue(actual)
        self.assertTrue(all(a[1:3] == ["-p", "api-bundle-fixture"] for a in actual))


if __name__ == "__main__":
    unittest.main()
