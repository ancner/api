"""Production mode, secret compatibility and fail-closed Dockge configuration checks."""

import importlib
import json
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_bundle_config import certificate, release_environment, release_fixture

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "deploy/bundle"))
control = importlib.import_module("control")
runtime = importlib.import_module("runtime")

PREPARE = runpy.run_path(str(ROOT / "deploy/dockge/prepare.py"), run_name="library")
RUN = runpy.run_path(str(ROOT / "deploy/dockge/run.py"), run_name="library")


class DockgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.values, _, _ = PREPARE["environment"](
            control,
            dict(
                project="api",
                hostname="api.example.com",
                port=443,
                features=["data", "claims", "devices", "presence", "tasks"],
            ),
        )

    def load(self, values):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(runtime, "read_private", return_value=json.dumps(values).encode()),
        ):
            return RUN["load"](runtime)

    def test_production_keys_pass_existing_settings_without_development_cookies(self):
        values = self.load(self.values)
        self.assertEqual(values["API_ENVIRONMENT"], "production")
        self.assertEqual(values["API_AUTH_ALLOWED_ORIGINS"], '["https://api.example.com"]')
        self.assertEqual(values["API_AUTH_DEVELOPMENT_COOKIE_INSECURE"], "false")
        self.assertEqual(runtime.FIXED["API_ENVIRONMENT"], "test")

    def test_refuses_test_environment_external_connections_and_missing_keys(self):
        for key, value in (
            ("API_ENVIRONMENT", "test"),
            ("API_AUTH_DEVELOPMENT_COOKIE_INSECURE", "true"),
            (
                "API_DATABASE_URL",
                self.values["API_DATABASE_URL"].replace("@postgres:", "@external:"),
            ),
            ("API_REDIS_URL", self.values["API_REDIS_URL"].replace("@redis:", "@external:")),
            ("API_AUTH_JWT_PRIVATE_KEY", "invalid"),
            ("API_AUTH_CSRF_KEY", "invalid"),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.load(dict(self.values, **{key: value}))
        missing = dict(self.values)
        del missing["API_DATA_ENCRYPTION_KEYS"]
        with self.assertRaises(ValueError):
            self.load(missing)

    def test_disabled_features_stay_disabled_and_nonstandard_origin_keeps_port(self):
        values, _, _ = PREPARE["environment"](
            control, dict(project="api", hostname="api.example.com", port=8443, features=[])
        )
        self.load(values)
        self.assertTrue(all(values[key] == "false" for key in runtime.FLAGS))
        self.assertEqual(values["API_AUTH_ALLOWED_ORIGINS"], '["https://api.example.com:8443"]')

    def test_only_migration_load_reads_the_separate_credential(self):
        url = "postgresql+asyncpg://api_migrator:separate@postgres:5432/bundle"
        for migration in (False, True):
            with (
                patch.dict(os.environ, {}, clear=True),
                patch.object(
                    runtime,
                    "read_private",
                    side_effect=[json.dumps(self.values).encode(), url.encode()],
                ) as read,
            ):
                RUN["load"](runtime, migration=migration)
                self.assertEqual(read.call_count, 2 if migration else 1)
                self.assertEqual(
                    os.environ["API_DATABASE_URL"],
                    url if migration else self.values["API_DATABASE_URL"],
                )
        for wrong in (
            None,
            url.replace("api_migrator", "api_bootstrap"),
            url.replace("@postgres:", "@outside:"),
        ):
            with (
                patch.dict(os.environ, {}, clear=True),
                patch.object(
                    runtime,
                    "read_private",
                    side_effect=[
                        json.dumps(self.values).encode(),
                        FileNotFoundError() if wrong is None else wrong.encode(),
                    ],
                ),
                self.assertRaises((ValueError, FileNotFoundError)),
            ):
                RUN["load"](runtime, migration=True)

    def test_role_sql_rejects_injection_and_does_not_grant_ddl_to_application(self):
        sql = PREPARE["role_sql"]("a" * 64, "b" * 64)
        self.assertIn("NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS", sql)
        self.assertIn("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO bundle", sql)
        self.assertNotIn("GRANT ALL", sql)
        for app, migration, database in (
            ("'bad", "b" * 64, "bundle"),
            ("a" * 64, "a" * 64, "bundle"),
            ("a" * 64, "b" * 64, "bad;DROP"),
        ):
            with self.assertRaises(ValueError):
                PREPARE["role_sql"](app, migration, database)

    def test_public_parameters_reject_invalid_features_hostname_and_port(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "public.env"
            path.write_text("API_HOSTNAME=api.example.com\nAPI_FEATURES=\n")
            self.assertEqual(PREPARE["public_settings"](path)["features"], [])
            for value in (
                "API_FEATURES=claims",
                "API_FEATURES=tasks",
                "API_FEATURES=data,data",
                "API_HOSTNAME=bad/name",
                "API_HTTPS_PORT=0",
                "API_FEATURES=unknown",
            ):
                path.write_text("API_HOSTNAME=api.example.com\n" + value + "\n")
                with self.subTest(value=value), self.assertRaises(ValueError):
                    PREPARE["public_settings"](path)


@unittest.skipUnless(
    os.name == "posix" and os.geteuid() == 0, "Real UID checks require Linux root CI"
)
class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root, self.data = self.base / "release", self.base / "data"
        self.root.mkdir(mode=0o700)
        self.data.mkdir(mode=0o700)
        tls = self.data / "tls"
        tls.mkdir(mode=0o700)
        cert, key = certificate("api.example.com")
        (tls / "server.crt").write_bytes(cert)
        (tls / "server.key").write_bytes(key)
        (tls / "server.key").chmod(0o600)
        record = release_fixture()
        text = release_environment(record)
        (self.root / "release.json").write_text(json.dumps(record))
        (self.root / "release.env").write_text(text)
        for name in ("nginx.conf", "mime.types"):
            (self.root / name).write_text("public fixture only\n")
        self.public = self.base / "public.env"
        self.public.write_text(text + "API_HOSTNAME=api.example.com\n")

    def prepare(self):
        PREPARE["prepare"](self.root, self.data, self.public)

    def test_real_preparation_preserves_uid_and_refuses_second_initialization(self):
        self.prepare()
        secret = self.data / "config/app/environment.json"
        original = secret.read_bytes()
        self.assertEqual(json.loads(original)["API_ENVIRONMENT"], "production")
        self.assertEqual(secret.stat().st_uid, 10001)
        self.assertEqual(secret.stat().st_mode & 0o777, 0o400)
        self.assertEqual((self.data / "redis").stat().st_uid, 999)
        migration = self.data / "config/migration/database_url"
        self.assertEqual(migration.stat().st_uid, 10001)
        self.assertEqual(migration.stat().st_mode & 0o777, 0o400)
        self.assertNotIn(migration.read_bytes().split(b":")[2].split(b"@")[0], original)
        self.assertNotIn((self.data / "config/postgres/password").read_bytes(), original)
        self.assertTrue((self.data / "config/postgres/init/00-roles.sql").is_file())
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(secret.read_bytes(), original)

    def test_existing_database_and_wrong_release_refuse_before_secret_creation(self):
        database = self.data / "postgresql"
        database.mkdir()
        (database / "existing").write_text("keep")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse((self.data / "config").exists())
        (database / "existing").unlink()
        self.public.write_text("API_HOSTNAME=api.example.com\nBACKEND_IMAGE=wrong\n")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse((self.data / "config").exists())


if __name__ == "__main__":
    unittest.main()
