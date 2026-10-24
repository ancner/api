"""Automatic deployment safety checks; Linux filesystem cases also run inside the image."""

import asyncio
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from starlette.responses import JSONResponse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "deploy"))
from appliance import configuration as config  # noqa: E402
from appliance import (  # noqa: E402
    initialization,
    setup_code,  # noqa: E402
    web,
)
from appliance import setup_service as setup  # noqa: E402
from appliance.storage import atomic, locked, parse_state, read  # noqa: E402
from appliance.web import Boundary  # noqa: E402

PUBLIC = {"origin": "https://api.test:8443", "proxies": ["127.0.0.1/32"], "features": []}


class FixtureProtocolTests(unittest.TestCase):
    def test_private_log_capture_never_echoes_codes_and_rejects_ambiguous_input(self):
        spec = importlib.util.spec_from_file_location(
            "automatic_capture", ROOT / "ci/appliance-fixture.py"
        )
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        code = "abcdefgh01234567" * 4
        line = (setup_code.PREFIX + code + "\n").encode()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(fixture, "DIRECTORY", Path(tmp)),
            patch.object(
                fixture, "atomic", side_effect=lambda p, v, owner: p.write_text(json.dumps(v))
            ),
        ):
            credentials = Path(tmp) / "appliance.json"
            credentials.write_text(
                json.dumps(
                    dict(username="synthetic", password="synthetic-password", setup_code="old")
                )
            )
            for _ in range(2):
                with (
                    patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO(line))),
                    patch("sys.stdout", io.StringIO()) as log,
                ):
                    fixture.capture_code()
                self.assertTrue(code not in log.getvalue(), "Capture echoed credential")
            self.assertTrue(
                json.loads(credentials.read_text())["setup_code"] == code, "Capture lost credential"
            )
            self.assertTrue(
                json.loads((Path(tmp) / "generated-codes.json").read_text()) == [code],
                "Capture duplicated history",
            )
            for raw in (b"", line + line, b"x" * 65537, b"API_INITIAL_SETUP_CODE=bad\n"):
                with (
                    patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO(raw))),
                    patch("sys.stdout", io.StringIO()) as log,
                    self.assertRaises(ValueError),
                ):
                    fixture.capture_code()
                self.assertTrue(code not in log.getvalue(), "Failure echoed credential")
            with (
                patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO(line))),
                self.assertRaises(ValueError),
            ):
                fixture.capture_code(absent=True)

    def test_automatic_administrator_fault_refuses_non_ci_execution_without_reading_secrets(self):
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "ci/automatic-code-checkpoint.py"),
                "crash",
                "AFTER_COMMIT",
            ],
            env=dict(os.environ, CI="false", PYTHONPATH=str(ROOT / "deploy")),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertEqual(
            result.stderr, "Automatic setup checkpoint refused; private values suppressed.\n"
        )

    def test_runtime_module_inventory_is_included_in_the_product_image(self):
        expected = {
            p.relative_to(ROOT).as_posix() for p in (ROOT / "deploy/appliance").glob("*.py")
        }
        copied = set()
        for line in (ROOT / "deploy/appliance.Dockerfile").read_text().splitlines():
            if line.startswith("COPY ") and line.endswith(" /opt/appliance/"):
                copied.update(part for part in line.split() if part.endswith(".py"))
        self.assertEqual(copied, expected)

    def test_hard_exit_helper_refuses_execution_outside_its_ci_context(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "ci/appliance-checkpoints.py"), "initialize", "READY"],
            env=dict(os.environ, CI="false", PYTHONPATH=str(ROOT / "deploy")),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertEqual(
            result.stderr, "Appliance checkpoint refused; private values suppressed.\n"
        )

    def test_full_fixture_flow_preserves_cookie_only_and_bearer_transport_contracts(self):
        spec = importlib.util.spec_from_file_location(
            "appliance_probe", ROOT / "ci/appliance-fixture.py"
        )
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        payload = None
        request_id = None
        records = 0
        cookie_calls = []
        bearer_calls = []
        pending = True

        def open_request(request, timeout):
            nonlocal payload, request_id, records, pending
            url = urlsplit(request.full_url)
            path = url.path.removeprefix("/api/v1")
            value = json.loads(request.data) if request.data else None
            cookie = path in {"/auth/context", "/auth/login", "/auth/refresh", "/auth/logout"}
            if cookie:
                self.assertIsNone(request.get_header("Authorization"), "Cookie action mixed Bearer")
                cookie_calls.append(path)
            elif path.startswith(("/data-", "/auth/reauthenticate")):
                self.assertEqual(request.get_header("Authorization"), "Bearer synthetic-access")
                bearer_calls.append(path)
            status, data = 200, {}
            if path == "/setup/status":
                data = {"state": "pending" if pending else "complete"}
            elif path == "/me":
                status = 503
            elif path == "/setup/administrator":
                if pending:
                    self.assertEqual(value["display_name"], "Appliance CI")
                    self.assertIsNone(request.get_header("Authorization"))
                    pending = False
                    data = {"state": "complete"}
                else:
                    status = 409
            elif path == "/auth/context":
                data = {"csrf_token": "synthetic-csrf"}
            elif path == "/auth/login":
                data = {"access_token": "synthetic-access", "csrf_token": "synthetic-csrf"}
            elif path == "/data-types":
                status, data = 201, {"id": "type"}
            elif path == "/data-records":
                records += 1
                if records == 1:
                    payload = value["payload"]
                    status, data = 201, {"id": "record"}
                else:
                    status = 409
            elif path == "/data-publications/record":
                status = 201
            elif path == "/data-claims" and request.get_method() == "POST":
                request_id = value["request_id"]
                status, data = 201, {"id": "claim"}
            elif path == "/data-claims/claim/payload":
                data = payload
            elif path == "/data-claims":
                self.assertEqual(url.query, "request_id=" + request_id)
                data = {"items": [{"id": "claim"}]}
            else:
                self.assertIn(
                    path, {"/auth/reauthenticate", "/auth/logout", "/data-types/type/status"}
                )
            response = io.BytesIO(json.dumps({"data": data}).encode())
            response.status = status
            response.headers = {"Cache-Control": "no-store"}
            return response

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(fixture, "DIRECTORY", Path(tmp)),
            patch.object(fixture.ssl, "create_default_context", return_value=None),
            patch.object(
                fixture.urllib.request,
                "build_opener",
                return_value=SimpleNamespace(open=open_request),
            ),
            patch.object(fixture, "atomic", side_effect=lambda p, v: p.write_text(json.dumps(v))),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            (Path(tmp) / "appliance.json").write_text(
                json.dumps(
                    {
                        "username": "synthetic",
                        "password": "synthetic-password",
                        "setup_code": "synthetic-code",
                    }
                )
            )
            fixture.protocol(False, setup=True)
            fixture.protocol(True)
            pending = True
            fixture.protocol(False, True)
        self.assertEqual(cookie_calls.count("/auth/logout"), 2)
        self.assertEqual(bearer_calls.count("/auth/reauthenticate"), 2)
        self.assertEqual(records, 2)


class ConfigurationTests(unittest.TestCase):
    def test_corrupt_or_ambiguous_control_states_cannot_be_repaired_as_new(self):
        for value in (
            {"phase": "READY", "consumed": "false"},
            {"phase": "READY", "consumed": False},
            {"phase": "SETUP_PENDING", "consumed": True},
            {"phase": "NEW", "consumed": False},
            {"phase": "READY", "consumed": True, "extra": 1},
        ):
            with self.subTest(phase=value["phase"]), self.assertRaises(ValueError):
                parse_state(json.dumps(value))

    def test_remote_filesystems_are_rejected_before_creating_material(self):
        root = "1 0 0:1 / / rw - overlay overlay rw\n"
        config.verify_filesystem("/data", root)
        for kind in ("nfs", "nfs4", "cifs", "9p", "fuse.sshfs", "ceph"):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                config.verify_filesystem("/data", root + f"2 1 0:2 / /data rw - {kind} remote rw\n")

    def test_strict_origin_proxies_and_feature_dependencies(self):
        base = dict(API_PUBLIC_ORIGIN=PUBLIC["origin"])
        self.assertEqual(config.public_settings(base), PUBLIC)
        for key, bad in (
            ("API_PUBLIC_ORIGIN", "http://api.test"),
            ("API_PUBLIC_ORIGIN", "https://user@api.test"),
            ("API_PUBLIC_ORIGIN", "https://api.test/"),
            ("API_PUBLIC_ORIGIN", "https://api.test?secret=1"),
            ("API_TRUSTED_PROXIES", "0.0.0.0/0"),
            ("API_TRUSTED_PROXIES", "127.0.0.1/24"),
            ("API_FEATURES", "claims"),
            ("API_FEATURES", "tasks"),
            ("API_FEATURES", "data,data"),
            ("API_FEATURES", "unknown"),
        ):
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                config.public_settings(dict(base, **{key: bad}))

    def test_generated_instances_have_distinct_material_and_no_plain_setup_code(self):
        code = "test-only-" + "0123456789abcdefghijklmnopqrstuv"
        first = config.material(PUBLIC, config.setup_digest(code))
        second = config.material(PUBLIC, config.setup_digest(code))
        self.assertNotIn(code, json.dumps(first))
        self.assertNotEqual(first["installation_id"], second["installation_id"])
        for key in first["files"]:
            if key.endswith(("password", "environment.json", "database_url")):
                self.assertNotEqual(first["files"][key], second["files"][key])
        values = json.loads(first["files"]["config/app/environment.json"])
        config.validate_environment(values)
        self.assertEqual(values["API_ENVIRONMENT"], "production")
        self.assertEqual(values["API_DATA_ENABLED"], "false")
        self.assertNotIn("api_migrator", values["API_DATABASE_URL"])
        self.assertNotIn("api_bootstrap", values["API_DATABASE_URL"])
        for bad in ("short", "a" * 64, "REPLACE_WITH_PRIVATE_RANDOM_SETUP_CODE"):
            with self.assertRaises(ValueError):
                config.setup_digest(bad)


class BoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        async def echo(scope, receive, send):
            await JSONResponse({"scheme": scope["scheme"], "client": scope["client"][0]})(
                scope, receive, send
            )

        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=Boundary(echo, PUBLIC), client=("127.0.0.1", 100)),
            base_url=PUBLIC["origin"],
            headers={"X-Forwarded-Proto": "https", "Origin": PUBLIC["origin"]},
        )

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_forwarded_scheme_and_rightmost_untrusted_client(self):
        response = await self.client.get(
            "/api/v1/me", headers={"X-Forwarded-For": "1.2.3.4, 10.1.2.3"}
        )
        self.assertEqual(response.json(), {"scheme": "https", "client": "10.1.2.3"})

    async def test_spoofed_host_origin_proto_and_duplicate_headers_are_denied(self):
        for headers in (
            {"Host": "evil.test"},
            {"Origin": "https://evil.test"},
            {"X-Forwarded-Proto": "http"},
            [("Origin", PUBLIC["origin"]), ("Origin", PUBLIC["origin"])],
            [("X-Forwarded-For", "1.2.3.4"), ("X-Forwarded-For", "2.3.4.5")],
        ):
            response = await self.client.get("/api/v1/me", headers=headers)
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_streamed_request_limits_apply_before_routing(self):
        for path, limit, code in (
            ("/api/v1/setup/administrator", 16384, "REQUEST_TOO_LARGE"),
            ("/api/v1/devices", 16384, "REQUEST_TOO_LARGE"),
            ("/api/v1/data-records", 65536, "PAYLOAD_TOO_LARGE"),
            ("/api/v1/auth/login", 1048576, "REQUEST_TOO_LARGE"),
        ):

            async def chunks(size=limit):
                yield b"x" * size
                yield b"x"

            response = await self.client.post(path, content=chunks())
            self.assertEqual(response.status_code, 413)
            self.assertEqual(response.json()["data"]["error_code"], code)


class PortOnlyBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_origin_peer_and_request_context_are_isolated(self):
        async def echo(scope, receive, send):
            await JSONResponse(
                {
                    "origin": scope.get("api_platform.verified_origin"),
                    "peer": scope["client"][0],
                    "forwarded": [
                        k.decode()
                        for k, _ in scope["headers"]
                        if k.lower().startswith(b"x-forwarded")
                    ],
                }
            )(scope, receive, send)

        app = Boundary(echo, {"policy": "request_host", "features": []})
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app, client=("10.1.2.3", 100)),
            base_url="http://api.test:8080",
        ) as client:
            results = await asyncio.gather(
                *[
                    client.post(
                        "/api/v1/auth/context",
                        json={},
                        headers={
                            "Host": host,
                            "Origin": origin,
                            "X-Forwarded-For": "8.8.8.8",
                            "X-Forwarded-Proto": "https",
                        },
                    )
                    for host, origin in [
                        ("api.test:8080", "http://api.test:8080"),
                        ("OTHER.test:443", "https://other.test"),
                        ("[::1]:80", "http://[::1]"),
                    ]
                ]
            )
            for response in results:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["peer"], "10.1.2.3")
                self.assertEqual(response.json()["forwarded"], [])
            for host, origin in [
                ("api.test:8080", "http://api.test"),
                ("api.test", "null"),
                ("api.test", "http://api.test/"),
                ("api.test", "http://api.test@evil.test"),
                ("api.test,evil.test", "http://api.test"),
                ("api.test:0", "http://api.test"),
            ]:
                response = await client.post(
                    "/api/v1/auth/context", json={}, headers={"Host": host, "Origin": origin}
                )
                self.assertEqual(response.status_code, 403)

    def test_port_only_material_has_no_network_binding_and_retains_private_keys(self):
        parameters = config.public_settings({"API_FEATURES": "data,claims"})
        self.assertEqual(parameters, {"policy": "request_host", "features": ["data", "claims"]})
        value = config.material(parameters, "synthetic")
        self.assertEqual(value["format"], 2)
        self.assertNotIn("origin", value["parameters"])
        self.assertNotIn("proxies", value["parameters"])
        config.validate_environment(json.loads(value["files"]["config/app/environment.json"]))


class SetupHttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_setup_validation_does_not_echo_inputs_and_uninitialized_business_is_closed(self):
        values = json.loads(
            config.material(PUBLIC, "test-only")["files"]["config/app/environment.json"]
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, values, clear=True),
            patch.object(web, "load", return_value=(values, PUBLIC)),
            patch.object(web, "read", return_value=b'{"phase":"SETUP_PENDING","consumed":false}'),
        ):
            (Path(tmp) / "index.html").write_text("<html>test-only</html>")
            application = web.create_app(Path(tmp), Path(tmp))
            probe = AsyncMock()
            application.app.state.setup = SimpleNamespace(
                status=AsyncMock(return_value="pending"),
                dependency_ready=probe,
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application, client=("127.0.0.1", 100)),
                base_url=PUBLIC["origin"],
                headers={"X-Forwarded-Proto": "https", "Origin": PUBLIC["origin"]},
            ) as client:
                body = {"setup_code": "test-only-secret", "password": "test-only-password"}
                reply = await client.post("/api/v1/setup/administrator", json=body)
                self.assertEqual(reply.status_code, 422)
                self.assertEqual(reply.json()["data"]["error_code"], "SETUP_INVALID_INPUT")
                self.assertNotIn("test-only-secret", reply.text)
                self.assertNotIn("test-only-password", reply.text)
                self.assertEqual(reply.headers["cache-control"], "no-store")
                reply = await client.post(
                    "/api/v1/setup/administrator", json=body, headers={"Origin": ""}
                )
                self.assertEqual(reply.status_code, 403)
                reply = await client.get("/api/v1/me")
                self.assertEqual(reply.status_code, 503)
                self.assertEqual(reply.json()["data"]["error_code"], "SETUP_REQUIRED")
                for path in ("/", "/setup", "/users/test-only", "/data-types"):
                    reply = await client.get(path)
                    self.assertEqual(reply.status_code, 200, path)
                    self.assertEqual(reply.text, "<html>test-only</html>")
                    self.assertEqual(reply.headers["cache-control"], "no-cache")
                for path in ("/docs", "/openapi.json", "/config/private", "/.env"):
                    self.assertEqual((await client.get(path)).status_code, 404)
                self.assertEqual((await client.get("/healthz")).status_code, 200)
                probe.side_effect = ConnectionError("test-only dependency failure")
                self.assertEqual((await client.get("/healthz")).status_code, 503)


class SetupTests(unittest.IsolatedAsyncioTestCase):
    async def test_cleanup_waits_for_database_confirmation_and_failure_does_not_reopen_setup(self):
        with (
            patch.object(setup, "cleanup", return_value=False) as cleanup,
            patch.object(setup, "locked", side_effect=lambda *args: nullcontext()),
        ):
            self.assertEqual(await self.service.status(), "pending")
            cleanup.assert_not_called()
            self.initialized = True
            self.state = {"phase": "READY", "consumed": True}
            self.assertEqual(await self.service.status(), "complete")
            cleanup.assert_called_once()
            self.initialized = False
            with self.assertRaises(ValueError):
                await self.service.status()
            self.assertEqual(cleanup.call_count, 1)

    async def asyncSetUp(self):
        self.state = {"phase": "SETUP_PENDING", "consumed": False}
        self.initialized = False
        self.code = "test-only-0123456789abcdefghijklmnopqrstuv"
        public = dict(
            installation_id="test-only", setup_hash=hashlib.sha256(self.code.encode()).hexdigest()
        )

        def private_read(path, owner):
            return json.dumps(public if str(path).endswith("public.json") else self.state).encode()

        def state_write(path, value):
            self.state = value

        self.patches = [
            patch.object(setup, "read", private_read),
            patch.object(setup, "atomic", state_write),
        ]
        for context in self.patches:
            context.start()
        self.directory = tempfile.TemporaryDirectory()
        self.service = setup.SetupService(
            SimpleNamespace(
                redis=SimpleNamespace(eval=AsyncMock(return_value=1)),
                bootstrap_work=object(),
                identity=SimpleNamespace(passwords=object()),
            ),
            Path(self.directory.name),
        )

        async def initialized():
            return self.initialized

        self.service.database_initialized = initialized

    async def asyncTearDown(self):
        for context in reversed(self.patches):
            context.stop()
        self.directory.cleanup()

    async def test_completed_readiness_never_becomes_initializing_on_read_lock_contention(self):
        self.state = {"phase": "READY", "consumed": True}
        self.service.database_initialized = AsyncMock(
            side_effect=[True, False, ConnectionError("synthetic database unavailable")]
        )
        with (
            patch.object(setup, "locked", side_effect=BlockingIOError) as lock,
            patch.object(setup, "atomic") as write,
        ):
            self.assertEqual(await self.service.status(), "complete")
            with self.assertRaises(ValueError):
                await self.service.status()
            with self.assertRaises(ConnectionError):
                await self.service.status()
            lock.assert_not_called()
            write.assert_not_called()
        self.assertEqual(self.service.database_initialized.await_count, 3)

    @unittest.skipUnless(os.name == "posix", "Linux flock required; CI executes this case")
    async def test_lost_commit_is_reconciled_without_repeating_administrator_creation(self):
        async def commit_then_disconnect(*args, **kwargs):
            self.initialized = True
            raise ConnectionError("synthetic unknown commit")

        with patch.object(
            setup, "initialize_administrator", AsyncMock(side_effect=commit_then_disconnect)
        ) as create:
            with self.assertRaises(ConnectionError):
                await self.service.create(self.code, "admin", "Admin", "test-only-password")
            self.assertEqual(self.state["phase"], "CREATING_ADMIN")
            self.assertEqual(await self.service.status(), "complete")
            with self.assertRaises(setup.SetupFailure) as error:
                await self.service.create(self.code, "admin", "Admin", "test-only-password")
            self.assertEqual(error.exception.status, 409)
            self.assertEqual(create.await_count, 1)

    @unittest.skipUnless(os.name == "posix", "Linux flock required; CI executes this case")
    async def test_parallel_setup_cannot_enter_second_creation_and_wrong_code_is_throttled(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def wait(*args, **kwargs):
            started.set()
            await release.wait()
            self.initialized = True

        with patch.object(setup, "initialize_administrator", AsyncMock(side_effect=wait)) as create:
            task = asyncio.create_task(
                self.service.create(self.code, "admin", "Admin", "test-only-password")
            )
            await started.wait()
            self.assertEqual(await self.service.status(), "initializing")
            with self.assertRaises(setup.SetupFailure) as error:
                await self.service.create(self.code, "admin", "Admin", "test-only-password")
            self.assertEqual(error.exception.code, "SETUP_IN_PROGRESS")
            release.set()
            await task
            self.assertEqual(create.await_count, 1)
        self.initialized = False
        self.state = {"phase": "SETUP_PENDING", "consumed": False}
        with self.assertRaises(setup.SetupFailure) as error:
            await self.service.create("wrong-code", "admin", "Admin", "test-only-password")
        self.assertEqual(error.exception.status, 403)
        self.service.resources.redis.eval.return_value = 6
        with self.assertRaises(setup.SetupFailure) as error:
            await self.service.create(self.code, "admin", "Admin", "test-only-password")
        self.assertEqual(error.exception.status, 429)


class InitializationTests(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_admin_commit_reconciles_without_migration_or_key_writes(self):
        state = {"phase": "CREATING_ADMIN", "consumed": False}
        writes = []

        @asynccontextmanager
        async def resources(settings):
            yield object()

        with (
            patch.object(initialization, "load", return_value=({}, {})),
            patch.object(initialization, "locked", side_effect=lambda *args: nullcontext()),
            patch.object(initialization, "read", return_value=json.dumps(state).encode()),
            patch.object(
                initialization, "atomic", side_effect=lambda path, value: writes.append(value)
            ),
            patch.object(initialization, "schema_state", AsyncMock(return_value=("0006", True))),
            patch.object(initialization, "Settings", return_value=object()),
            patch("api_platform.bootstrap.auth_resources.open_app_resources", resources),
            patch("api_platform.bootstrap.register_data_keys.register", AsyncMock()) as data,
            patch("api_platform.bootstrap.register_task_keys.register", AsyncMock()) as tasks,
            patch.object(initialization.subprocess, "run") as migrate,
        ):
            await initialization.initialize(Path("unused"))
            self.assertEqual(writes, [{"phase": "READY", "consumed": True}])
            data.assert_not_called()
            tasks.assert_not_called()
            migrate.assert_not_called()

    async def test_ready_marker_cannot_reinitialize_a_cleared_database(self):
        state = {"phase": "READY", "consumed": True}
        with (
            patch.object(initialization, "load", return_value=({}, {})),
            patch.object(initialization, "locked", side_effect=lambda *args: nullcontext()),
            patch.object(initialization, "read", return_value=json.dumps(state).encode()),
            patch.object(initialization, "schema_state", AsyncMock(return_value=(None, False))),
            patch.object(initialization.subprocess, "run") as migrate,
        ):
            with self.assertRaises(ValueError):
                await initialization.initialize(Path("unused"))
            migrate.assert_not_called()


@unittest.skipUnless(
    os.name == "posix" and os.geteuid() == 0, "Linux root prepare only; disposable CI"
)
class PrivateFilesystemTests(unittest.TestCase):
    def test_automatic_code_is_bound_reused_not_in_bootstrap_and_removed_only_after_ready(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            root = Path(tmp)
            log = io.StringIO()
            with patch("sys.stdout", log):
                config.prepare(root)
            directory = root / "control"
            public = json.loads(read(directory / "public.json", 10001))
            original = setup_code.read_code(directory)
            self.assertEqual(public["setup_source"], setup_code.SOURCE)
            self.assertEqual(public["installation_id"], original["installation_id"])
            self.assertTrue(
                setup_code.PREFIX + original["code"] in log.getvalue(), "Delivery missing"
            )
            bootstrap = read(root / "config/bootstrap.json", 0)
            self.assertTrue(original["code"].encode() not in bootstrap, "Private code in bootstrap")
            with patch("sys.stdout", io.StringIO()):
                config.prepare(root)
            self.assertTrue(
                read(root / "config/bootstrap.json", 0) == bootstrap, "Bootstrap changed"
            )
            self.assertTrue(setup_code.read_code(directory) == original, "Credential changed")
            self.assertEqual((directory / ".setup.lock").stat().st_uid, 10001)
            with (
                locked(directory, ".setup.lock", owner=10001),
                patch("sys.stdout", io.StringIO()) as busy,
            ):
                config.prepare(root)
            self.assertTrue(setup_code.PREFIX not in busy.getvalue(), "Unexpected setup delivery")
            for phase in ("CREATING_ADMIN", "READY"):
                atomic(
                    directory / "state.json", {"phase": phase, "consumed": phase == "READY"}, 10001
                )
                with patch("sys.stdout", io.StringIO()) as quiet:
                    config.prepare(root)
                self.assertTrue(
                    setup_code.PREFIX not in quiet.getvalue(), "Unexpected setup delivery"
                )
            self.assertTrue(setup_code.cleanup(directory, public))
            self.assertFalse((directory / setup_code.FILENAME).exists())
            self.assertTrue(setup_code.cleanup(directory, public))
            with patch("sys.stdout", io.StringIO()):
                config.prepare(root)
            self.assertTrue(
                read(root / "config/bootstrap.json", 0) == bootstrap, "Bootstrap changed"
            )

    def test_automatic_code_commit_interruption_resumes_without_new_code_or_logging(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            root = Path(tmp)
            with (
                patch.object(config, "material", side_effect=OSError("synthetic interruption")),
                patch("sys.stdout", io.StringIO()) as log,
            ):
                with self.assertRaises(OSError):
                    config.prepare(root)
            original = setup_code.read_code(root / "control")
            self.assertTrue(setup_code.PREFIX not in log.getvalue(), "Unexpected setup delivery")
            self.assertFalse((root / "config/bootstrap.json").exists())
            with patch("sys.stdout", io.StringIO()):
                config.prepare(root)
            self.assertTrue(
                setup_code.read_code(root / "control") == original, "Credential changed"
            )
            (root / "control" / setup_code.FILENAME).unlink()
            with self.assertRaises(FileNotFoundError), patch("sys.stdout", io.StringIO()) as log:
                config.prepare(root)
            self.assertTrue(setup_code.PREFIX not in log.getvalue(), "Unexpected setup delivery")

    def test_automatic_private_code_refuses_bad_shape_permissions_links_and_binding(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            root = Path(tmp)
            with patch("sys.stdout", io.StringIO()):
                config.prepare(root)
            directory, path = root / "control", root / "control" / setup_code.FILENAME
            original = setup_code.read_code(directory)
            public = json.loads(read(directory / "public.json", 10001))
            for invalid in (
                dict(original, extra=1),
                dict(original, version=True),
                dict(original, code="x" * 64),
                dict(original, installation_id=str(uuid4())),
                dict(original, code="a" * 1024),
            ):
                atomic(path, invalid, 10001)
                with self.assertRaises(ValueError):
                    setup_code.bound_code(directory, public)
            atomic(path, original, 10001)
            os.chmod(path, 0o600)
            with self.assertRaises(ValueError):
                setup_code.read_code(directory)
            os.chmod(path, 0o400)
            os.link(path, directory / "linked")
            with self.assertRaises(ValueError):
                setup_code.read_code(directory)
            (directory / "linked").unlink()
            path.unlink()
            path.symlink_to(directory / "public.json")
            with self.assertRaises(OSError):
                setup_code.read_code(directory)
            path.unlink()
            os.mkfifo(path, 0o600)
            with self.assertRaises(ValueError):
                setup_code.read_code(directory)
            path.unlink()
            atomic(path, original, 10001)
            os.chmod(path, 0o600)
            path.write_text('{"version":1,"version":1}')
            os.chmod(path, 0o400)
            with self.assertRaises(ValueError):
                setup_code.read_code(directory)

    def test_explicit_empty_code_does_not_opt_into_automatic_generation(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"API_SETUP_CODE": ""}, clear=True),
        ):
            with self.assertRaises(ValueError), patch("sys.stdout", io.StringIO()) as log:
                config.prepare(Path(tmp))
            self.assertFalse((Path(tmp) / "control" / setup_code.FILENAME).exists())
            self.assertTrue(setup_code.PREFIX not in log.getvalue(), "Unexpected setup delivery")

    def test_real_process_exits_before_after_code_binding_and_delivery_preserve_identity(self):
        program = """
import builtins, os, signal, sys
from pathlib import Path
from appliance import configuration as c, setup_code as s
stage=sys.argv[2]
save=s.atomic
bind=c.atomic
def stop(): os.kill(os.getpid(), signal.SIGKILL)
def write_code(*args):
    if stage=="BEFORE_SAVE": stop()
    save(*args)
    if stage=="AFTER_SAVE": stop()
def write_bound(*args):
    bind(*args)
    if str(args[0]).endswith("bootstrap.json") and stage=="AFTER_BIND": stop()
def deliver(*args, **kwargs):
    builtins.print(*args, **kwargs)
    if args and str(args[0]).startswith(s.PREFIX) and stage=="AFTER_LOG": stop()
s.atomic=write_code
c.atomic=write_bound
s.print=deliver
c.prepare(Path(sys.argv[1]))
"""
        for stage in ("BEFORE_SAVE", "AFTER_SAVE", "AFTER_BIND", "AFTER_LOG"):
            with (
                self.subTest(stage=stage),
                tempfile.TemporaryDirectory() as tmp,
                patch.dict(os.environ, {}, clear=True),
            ):
                root = Path(tmp)
                result = subprocess.run(
                    [sys.executable, "-c", program, tmp, stage],
                    env=dict(os.environ, PYTHONPATH=str(ROOT / "deploy")),
                    capture_output=True,
                    timeout=20,
                    check=False,
                )
                self.assertEqual(result.returncode, -9, "Hard exit checkpoint not reached")
                original = (
                    setup_code.read_code(root / "control") if stage != "BEFORE_SAVE" else None
                )
                bootstrap_path = root / "config/bootstrap.json"
                snapshot = read(bootstrap_path, 0) if bootstrap_path.exists() else None
                if stage != "AFTER_LOG":
                    self.assertTrue(
                        setup_code.PREFIX.encode() not in result.stdout, "Unbound delivery"
                    )
                with patch("sys.stdout", io.StringIO()):
                    config.prepare(root)
                if original is not None:
                    self.assertTrue(
                        setup_code.read_code(root / "control") == original,
                        "Credential changed after exit",
                    )
                if snapshot is not None:
                    self.assertTrue(
                        read(bootstrap_path, 0) == snapshot, "Bootstrap changed after exit"
                    )

    def test_precreated_operator_owned_root_is_adopted_without_recursive_changes(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                {
                    "API_PUBLIC_ORIGIN": PUBLIC["origin"],
                    "API_SETUP_CODE": "test-only-0123456789abcdefghijklmnopqrstuv",
                },
                clear=True,
            ),
        ):
            root = Path(tmp)
            os.chown(root, 1000, 1000)
            config.prepare(root)
            self.assertEqual(root.stat().st_uid, 0)
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)
            self.assertEqual((root / "config/app/environment.json").stat().st_uid, 10001)

    def test_interrupted_file_population_resumes_with_the_exact_original_material(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                {
                    "API_PUBLIC_ORIGIN": PUBLIC["origin"],
                    "API_SETUP_CODE": "test-only-0123456789abcdefghijklmnopqrstuv",
                },
                clear=True,
            ),
        ):
            root = Path(tmp)
            original = config.control.write_new
            counter = 0

            def interrupted(*args):
                nonlocal counter
                counter += 1
                if counter == 3:
                    raise OSError("synthetic process interruption before file creation")
                return original(*args)

            with patch.object(config.control, "write_new", interrupted), self.assertRaises(OSError):
                config.prepare(root)
            snapshot = read(root / "config/bootstrap.json", 0)
            config.prepare(root)
            self.assertEqual(read(root / "config/bootstrap.json", 0), snapshot)
            generated = json.loads(snapshot)
            for path, value in generated["files"].items():
                self.assertEqual(read(root / path), value.encode())

    def test_restart_preserves_material_and_rejects_links_or_corrupted_secrets(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                {
                    "API_PUBLIC_ORIGIN": PUBLIC["origin"],
                    "API_SETUP_CODE": "test-only-0123456789abcdefghijklmnopqrstuv",
                },
                clear=True,
            ),
        ):
            root = Path(tmp)
            config.prepare(root)
            snapshot = read(root / "config/bootstrap.json", 0)
            config.prepare(root)
            self.assertEqual(read(root / "config/bootstrap.json", 0), snapshot)
            secret = root / "config/app/environment.json"
            os.chown(secret, 0, 0)
            os.chmod(secret, 0o600)
            secret.write_text("{}")
            with self.assertRaises(ValueError):
                config.prepare(root)

    def test_nonempty_unowned_target_and_symlink_are_refused(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                {
                    "API_PUBLIC_ORIGIN": PUBLIC["origin"],
                    "API_SETUP_CODE": "test-only-0123456789abcdefghijklmnopqrstuv",
                },
                clear=True,
            ),
        ):
            root = Path(tmp)
            (root / "postgresql").mkdir()
            (root / "postgresql/PG_VERSION").write_text("17")
            with self.assertRaises(ValueError):
                config.prepare(root)
            (root / "postgresql/PG_VERSION").unlink()
            (root / "postgresql").rmdir()
            (root / "postgresql").symlink_to(root / "config", target_is_directory=True)
            with self.assertRaises(ValueError):
                config.prepare(root)

    def test_private_files_reject_hardlinks_and_lock_competition(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            atomic(root / "private", {"test": True}, 0)
            os.link(root / "private", root / "linked")
            with self.assertRaises(ValueError):
                read(root / "private", 0)
            with locked(root), self.assertRaises(BlockingIOError), locked(root):
                pass
            os.mkfifo(root / "pipe", 0o600)
            with self.assertRaises(ValueError):
                read(root / "pipe", 0)


if __name__ == "__main__":
    unittest.main()
