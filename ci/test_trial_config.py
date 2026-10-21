"""Trial configuration guard and mutation tests; never print rendered secrets."""

import asyncio
import contextlib
import copy
import io
import ipaddress
import json
import os
import runpy
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit


def validate(config):
    if not __debug__:
        raise ValueError("Optimized Python cannot run the trial guard")
    services = config["services"]
    assert set(services) == {"postgres", "redis", "backend", "frontend", "ops"}
    assert config["networks"]["data"]["internal"] is True
    assert set(services["frontend"]["networks"]) == {"edge"}
    for name in ("postgres", "redis"):
        assert set(services[name]["networks"]) == {"data"}
    for name, service in services.items():
        assert not service.get("privileged", False)
        assert not service.get("network_mode")
        assert not any("docker.sock" in v["target"] for v in service.get("volumes", []))
        if name != "frontend":
            assert not service.get("ports")
    ports = services["frontend"]["ports"]
    assert len(ports) == 1 and ports[0]["target"] == 8443
    address = ipaddress.ip_address(ports[0]["host_ip"])
    assert address.is_private and not (address.is_unspecified or address.is_multicast)
    assert 1 <= int(ports[0]["published"]) <= 65535
    aliases = services["frontend"]["networks"]["edge"]["aliases"]
    for name in ("backend", "ops"):
        service = services[name]
        assert service["user"] == "10001:10001" and service["read_only"] is True
        assert set(service["networks"]) == {"edge", "data"}
        env = service["environment"]
        assert env["API_ENVIRONMENT"] == "test"
        assert env["API_AUTH_DEVELOPMENT_COOKIE_INSECURE"] == "false"
        for flag in (
            "API_DEVICES_ENABLED",
            "API_DEVICE_PRESENCE_ENABLED",
            "API_DEVICE_TASKS_ENABLED",
        ):
            assert env[flag] == "false"
        assert env["API_DATA_ENABLED"] in ("true", "false")
        assert env["API_DATA_CLAIMS_ENABLED"] in ("true", "false")
        if env["API_DATA_CLAIMS_ENABLED"] == "true":
            assert env["API_DATA_ENABLED"] == "true"
        for key in (
            "API_AUTH_JWT_PRIVATE_KEY",
            "API_AUTH_JWT_PUBLIC_KEYS",
            "API_AUTH_JWT_ACTIVE_KID",
            "API_AUTH_JWT_ISSUER",
            "API_AUTH_JWT_AUDIENCE",
            "API_AUTH_CSRF_KEY",
        ):
            assert env[key]
        (origin,) = json.loads(env["API_AUTH_ALLOWED_ORIGINS"])
        parsed = urlsplit(origin)
        assert parsed.scheme == "https" and parsed.hostname in aliases
        assert (parsed.port or 443) == int(ports[0]["published"])
        assert not (
            parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
        )
        database = urlsplit(env["API_DATABASE_URL"])
        cache = urlsplit(env["API_REDIS_URL"])
        assert database.scheme == "postgresql+asyncpg" and database.hostname == "postgres"
        assert database.path == "/trial" and database.username == "trial" and database.password
        assert cache.scheme == "redis" and cache.hostname == "redis" and cache.password
        if env["API_DATA_ENABLED"] == "true":
            for key in (
                "API_DATA_ENCRYPTION_KEYS",
                "API_DATA_ACTIVE_ENCRYPTION_KEY_ID",
                "API_DATA_DEDUP_KEYS",
                "API_DATA_ACTIVE_DEDUP_KEY_ID",
            ):
                assert env[key]
    assert services["ops"]["profiles"] == ["ops"]
    assert services["ops"]["restart"] == "no"
    assert services["frontend"]["user"] == "101:101"
    assert services["frontend"]["read_only"] is True
    for name in ("backend", "frontend"):
        image = services[name]["image"]
        assert (":" in image or "@sha256:" in image) and not image.endswith(":latest")
    for name in ("postgres", "redis", "frontend"):
        for volume in services[name]["volumes"]:
            if volume["target"] in ("/run/trial", "/etc/nginx/nginx.conf"):
                assert volume["read_only"] is True


class GuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rendered = __import__("os").environ.get("TRIAL_RENDERED")
        if rendered:
            cls.baseline = json.loads(rendered)
            return
        # Local mutation tests have no Docker/YAML dependency. CI supplies the
        # actual Compose rendering, so these checks also run against real input.
        env = {
            "API_ENVIRONMENT": "test",
            "API_AUTH_DEVELOPMENT_COOKIE_INSECURE": "false",
            "API_AUTH_ALLOWED_ORIGINS": '["https://trial.test:8443"]',
            "API_DATABASE_URL": "postgresql+asyncpg://trial:synthetic@postgres/trial",
            "API_REDIS_URL": "redis://default:synthetic@redis/0",
        }
        for flag in (
            "API_DATA_ENABLED",
            "API_DATA_CLAIMS_ENABLED",
            "API_DEVICES_ENABLED",
            "API_DEVICE_PRESENCE_ENABLED",
            "API_DEVICE_TASKS_ENABLED",
        ):
            env[flag] = "false"
        for key in (
            "API_AUTH_JWT_PRIVATE_KEY",
            "API_AUTH_JWT_PUBLIC_KEYS",
            "API_AUTH_JWT_ACTIVE_KID",
            "API_AUTH_JWT_ISSUER",
            "API_AUTH_JWT_AUDIENCE",
            "API_AUTH_CSRF_KEY",
        ):
            env[key] = "synthetic-not-a-real-key"
        app = {
            "environment": env,
            "user": "10001:10001",
            "read_only": True,
            "networks": {"edge": {}, "data": {}},
            "image": "fixture:fixed",
        }
        cls.baseline = {
            "networks": {"edge": {}, "data": {"internal": True}},
            "services": {
                "backend": copy.deepcopy(app),
                "ops": {**copy.deepcopy(app), "profiles": ["ops"], "restart": "no"},
                "frontend": {
                    "image": "fixture:fixed",
                    "user": "101:101",
                    "read_only": True,
                    "networks": {"edge": {"aliases": ["trial.test"]}},
                    "ports": [{"host_ip": "127.0.0.1", "target": 8443, "published": "8443"}],
                    "volumes": [{"target": "/run/trial", "read_only": True}],
                },
                "postgres": {
                    "networks": {"data": {}},
                    "volumes": [{"target": "/run/trial", "read_only": True}],
                },
                "redis": {
                    "networks": {"data": {}},
                    "volumes": [{"target": "/run/trial", "read_only": True}],
                },
            },
        }

    def test_valid(self):
        validate(self.baseline)

    def test_default_feature_gates(self):
        for name in ("backend", "ops"):
            env = self.baseline["services"][name]["environment"]
            for key in (
                "API_DATA_ENABLED",
                "API_DATA_CLAIMS_ENABLED",
                "API_DEVICES_ENABLED",
                "API_DEVICE_PRESENCE_ENABLED",
                "API_DEVICE_TASKS_ENABLED",
            ):
                self.assertEqual(env[key], "false")

    def test_rejects_network_and_secret_mutations(self):
        mutations = [
            lambda c: c["services"]["postgres"].update(ports=[{"target": 5432}]),
            lambda c: c["services"]["redis"].update(networks={"edge": {}}),
            lambda c: c["networks"]["data"].update(internal=False),
            lambda c: c["services"]["frontend"]["ports"][0].update(host_ip="0.0.0.0"),
            lambda c: c["services"]["frontend"]["ports"][0].update(host_ip="8.8.8.8"),
            lambda c: c["services"]["backend"].update(privileged=True),
            lambda c: c["services"]["backend"].update(read_only=False),
            lambda c: c["services"]["ops"].update(profiles=[]),
            lambda c: c["services"]["backend"]["environment"].update(API_AUTH_CSRF_KEY=""),
            lambda c: c["services"]["backend"]["environment"].update(
                API_AUTH_ALLOWED_ORIGINS='["http://trial.test:8443"]'
            ),
            lambda c: c["services"]["backend"]["environment"].update(
                API_DATABASE_URL="postgresql+asyncpg://x:x@other/trial"
            ),
            lambda c: c["services"]["backend"]["environment"].update(
                API_REDIS_URL="redis://redis/0"
            ),
            lambda c: c["services"]["backend"]["environment"].update(
                API_DEVICE_TASKS_ENABLED="true"
            ),
            lambda c: c["services"]["frontend"]["volumes"][0].update(read_only=False),
        ]
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                config = copy.deepcopy(self.baseline)
                mutate(config)
                with self.assertRaises((AssertionError, ValueError, KeyError)):
                    validate(config)

    def test_remote_dind_substitution_preserves_service_contract(self):
        fixture = runpy.run_path(
            str(Path(__file__).with_name("trial-fixture.py")), run_name="library"
        )
        original = copy.deepcopy(self.baseline)
        original.setdefault("volumes", {})
        output = io.StringIO()
        with patch.dict(
            os.environ,
            {
                "TRIAL_RENDERED": json.dumps(original),
                "TRIAL_PROJECT_NAME": "api-trial-ci-unit",
                "TRIAL_FIXTURE_IMAGE": "fixture:private",
            },
        ):
            with contextlib.redirect_stdout(output):
                fixture["runtime"]()
        result = json.loads(output.getvalue())
        for name in original["services"]:
            for key in ("environment", "networks", "command", "ports", "user", "read_only"):
                if key == "environment":
                    expected = original["services"][name].get(key)
                    if name == "ops":
                        expected = {**expected, "TRIAL_CI": "1"}
                    self.assertTrue(
                        result["services"][name].get(key) == expected,
                        "Environment contract changed",
                    )
                else:
                    self.assertEqual(
                        result["services"][name].get(key), original["services"][name].get(key)
                    )
        self.assertEqual(
            result["services"]["backend"]["image"], original["services"]["backend"]["image"]
        )
        self.assertEqual(
            result["services"]["frontend"]["image"], original["services"]["frontend"]["image"]
        )

    def test_fixture_refuses_non_ci_execution(self):
        environment = dict(os.environ)
        environment.pop("TRIAL_CI", None)
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("trial-fixture.py")), "prepare"],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("fixed phase: prepare", result.stderr)

    def test_cookie_actions_do_not_mix_bearer_and_cookie_credentials(self):
        fixture = runpy.run_path(
            str(Path(__file__).with_name("trial-fixture.py")), run_name="library"
        )
        headers = fixture["request_headers"]
        for path in ("/auth/context", "/auth/login", "/auth/refresh", "/auth/logout"):
            value = headers(path, "csrf-fixture", "bearer-fixture")
            self.assertNotIn("Authorization", value)
            self.assertEqual(value["X-CSRF-Token"], "csrf-fixture")
        for path in ("/auth/reauthenticate", "/data-records"):
            self.assertEqual(
                headers(path, "csrf-fixture", "bearer-fixture")["Authorization"],
                "Bearer bearer-fixture",
            )

    def test_preserved_readiness_does_not_reset_durable_evidence(self):
        fixture = runpy.run_path(
            str(Path(__file__).with_name("trial-fixture.py")), run_name="library"
        )
        operation = AsyncMock()
        with patch.dict(fixture["ready"].__globals__, {"dependencies": operation}):
            asyncio.run(fixture["ready"](True))
        operation.assert_awaited_once_with(True)

    def test_environment_comparison_failure_does_not_expand_secret_dictionary(self):
        changed = copy.deepcopy(self.baseline)
        secret = "synthetic-secret-do-not-expand"
        changed["services"]["backend"]["environment"]["API_AUTH_JWT_PRIVATE_KEY"] = secret

        def fake_runtime():
            print(json.dumps(changed))

        result = unittest.TestResult()
        with patch("runpy.run_path", return_value={"runtime": fake_runtime}):
            GuardTests("test_remote_dind_substitution_preserves_service_contract").run(result)
        self.assertEqual(len(result.failures), 1)
        diagnostics = "\n".join(text for _, text in result.failures)
        self.assertTrue(secret not in diagnostics, "Secret appeared in failure diagnostics")

    def test_preflight_never_prints_rejected_secret_values(self):
        config = copy.deepcopy(self.baseline)
        secret = "synthetic-private-value-never-report"
        config["services"]["backend"]["environment"]["API_DATABASE_URL"] = secret
        result = subprocess.run(
            [sys.executable, __file__, "--validate"],
            input=json.dumps(config),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(secret, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    if sys.argv[1:] == ["--validate"]:
        try:
            validate(json.load(sys.stdin))
        except Exception:
            print("Trial preflight rejected configuration; values suppressed.", file=sys.stderr)
            raise SystemExit(1) from None
        print("Trial rendered configuration guard passed.")
    else:
        unittest.main()
