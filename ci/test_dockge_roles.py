"""Real PostgreSQL role boundaries in this project's disposable backend CI service only."""

import asyncio
import importlib
import os
import runpy
import secrets
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import asyncpg
import httpx
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "deploy/bundle"))
control = importlib.import_module("control")
PREPARE = runpy.run_path(str(ROOT / "deploy/dockge/prepare.py"), run_name="library")


async def business_probe(password):
    from api_platform.bootstrap.app import create_app
    from api_platform.bootstrap.initialize_admin import initialize
    from api_platform.bootstrap.register_data_keys import register as register_data
    from api_platform.bootstrap.register_task_keys import register as register_tasks

    await initialize("dockge_role_ci", "Role CI", password)
    await register_data()
    await register_tasks()
    app = create_app()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://api.example.com"
        ) as client,
    ):
        token = csrf = None
        request_number = 0

        async def request(path, method="GET", data=None, status=200, machine=None):
            nonlocal request_number
            request_number += 1
            headers = {"Origin": "https://api.example.com", "Content-Type": "application/json"}
            if path == "/auth/context":
                headers["X-CSRF-Bootstrap"] = "1"
            if csrf:
                headers["X-CSRF-Token"] = csrf
            if machine or token:
                headers["Authorization"] = "Bearer " + (machine or token)
            reply = await client.request(method, "/api/v1" + path, json=data, headers=headers)
            if reply.status_code != status:
                print(
                    f"Dockge fixed HTTP step={request_number}; "
                    f"expected={status}; actual={reply.status_code}"
                )
                raise ValueError(
                    f"Fixed role HTTP phase refused: expected={status}; actual={reply.status_code}"
                )
            return reply.json()["data"]

        csrf = (await request("/auth/context", "POST", {}))["csrf_token"]
        login = await request(
            "/auth/login", "POST", {"username": "dockge_role_ci", "password": password}
        )
        token, csrf = login["access_token"], login["csrf_token"]
        await request("/auth/reauthenticate", "POST", {"password": password})
        typ = await request(
            "/data-types",
            "POST",
            {
                "code": "role_dataset",
                "name": "Role CI",
                "definition": {
                    "mode": "fields",
                    "scope": "owner",
                    "pointers": ["/key"],
                    "projections": [],
                },
            },
            201,
        )
        await request(
            f"/data-types/{typ['id']}/status", "PUT", {"status": "active", "expected_revision": 1}
        )
        payload = {"key": "synthetic", "secret": secrets.token_urlsafe(24)}
        record = await request(
            "/data-records",
            "POST",
            {
                "type_id": typ["id"],
                "submission_id": str(uuid4()),
                "payload": payload,
            },
            201,
        )
        await request(
            f"/data-publications/{record['id']}",
            "PUT",
            {"status": "published", "expected_revision": 0},
            201,
        )
        claim = await request(
            "/data-claims", "POST", {"type_id": typ["id"], "request_id": str(uuid4())}, 201
        )
        if await request(f"/data-claims/{claim['id']}/payload") != payload:
            raise ValueError("Fixed role claim content mismatch")
        device = await request("/devices", "POST", {"code": "role_device", "name": "Role CI"}, 201)
        machine = (
            await request(
                f"/users/{device['id']}/tokens",
                "POST",
                {
                    "name": "role-ci",
                    "scopes": [
                        "task.read",
                        "task.pull",
                        "task.execute",
                        "task.payload.read",
                        "device.heartbeat",
                    ],
                },
                201,
            )
        )["token"]
        await request("/device-heartbeats", "POST", {}, machine=machine)
        task = await request(
            "/device-tasks",
            "POST",
            {
                "task_id": str(uuid4()),
                "device_id": device["id"],
                "task_type": "role_work",
                "task_version": 1,
                "timeout_seconds": 300,
                "input": payload,
            },
            201,
        )
        await request("/device-task-pulls", "POST", {"pull_id": str(uuid4())}, 201, machine)
        delivered = await request("/device-tasks/" + task["id"])
        instance = str(uuid4())
        running = await request(
            f"/device-tasks/{task['id']}/starts",
            "POST",
            {
                "delivery_id": delivered["delivery_id"],
                "instance_id": instance,
                "expected_revision": delivered["revision"],
            },
            machine=machine,
        )
        result = await request(
            f"/device-tasks/{task['id']}/reports",
            "POST",
            {
                "delivery_id": delivered["delivery_id"],
                "instance_id": instance,
                "expected_revision": running["revision"],
                "report_id": str(uuid4()),
                "outcome": "succeeded",
                "result": {"synthetic": True},
            },
            machine=machine,
        )
        if result["status"] != "succeeded":
            raise ValueError("Fixed role task result mismatch")
    print(
        "Dockge ordinary role: admin/key registration, identity, encrypted data/claim, "
        "device/heartbeat/task HTTP passed."
    )


@unittest.skipUnless(
    os.environ.get("CI") == "true"
    and os.environ.get("CI_PROJECT_ID") == "4"
    and os.environ.get("CI_JOB_NAME") == "backend_check",
    "Real role checks require the project's isolated PostgreSQL CI service",
)
class RoleIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_migration_business_and_denied_privileges(self):
        phase = "guard"
        cluster = database = app = migrator = None
        owned_database = owned_roles = False
        name = "dockge_roles_ci_" + uuid4().hex
        try:
            url = make_url(os.environ["TEST_DATABASE_URL"])
            self.assertEqual(
                (url.host, url.database, url.username), ("test-postgres", "api_ci", "api_ci")
            )
            self.assertTrue(os.environ["TEST_REDIS_URL"].endswith("/15"))
            kwargs = dict(
                host=url.host,
                port=url.port or 5432,
                user=url.username,
                password=url.password,
                timeout=5,
            )
            cluster = await asyncpg.connect(**kwargs, database=url.database)
            self.assertEqual(
                await cluster.fetchval(
                    "SELECT count(*) FROM pg_roles WHERE rolname=ANY($1)",
                    ["bundle", "api_migrator"],
                ),
                0,
            )
            await cluster.execute("CREATE DATABASE " + name)
            owned_database = True
            database = await asyncpg.connect(**kwargs, database=name)
            phase = "roles"
            application_password, migration_password = (
                secrets.token_urlsafe(48),
                secrets.token_urlsafe(48),
            )
            await database.execute(
                PREPARE["role_sql"](application_password, migration_password, name)
            )
            owned_roles = True
            values, _, _ = PREPARE["environment"](
                control,
                dict(
                    project="api",
                    hostname="api.example.com",
                    port=443,
                    features=["data", "claims", "devices", "presence", "tasks"],
                ),
            )
            migration_url = url.set(
                username="api_migrator", password=migration_password, database=name
            ).render_as_string(hide_password=False)
            application_url = url.set(
                username="bundle", password=application_password, database=name
            ).render_as_string(hide_password=False)
            environment = dict(os.environ, **values)
            environment["API_REDIS_URL"] = os.environ["TEST_REDIS_URL"]
            environment["API_DATABASE_URL"] = migration_url
            phase = "migration"
            reply = await asyncio.to_thread(
                subprocess.run,
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                cwd=ROOT / "backend",
                env=environment,
                capture_output=True,
                timeout=120,
                check=False,
            )
            self.assertEqual(reply.returncode, 0)
            app = await asyncpg.connect(
                **dict(kwargs, user="bundle", password=application_password), database=name
            )
            migrator = await asyncpg.connect(
                **dict(kwargs, user="api_migrator", password=migration_password), database=name
            )
            self.assertEqual(
                await app.fetchval("SELECT version_num FROM alembic_version"), "0012_route_states_lease"
            )
            flags = await database.fetch(
                "SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls "
                "FROM pg_roles WHERE rolname=ANY($1)",
                ["bundle", "api_migrator"],
            )
            self.assertEqual(len(flags), 2)
            self.assertTrue(all(not any(row.values()) for row in flags))
            self.assertFalse(
                await app.fetchval("SELECT pg_has_role('bundle','api_migrator','MEMBER')")
            )
            tables = await database.fetch(
                "SELECT tablename FROM pg_tables WHERE schemaname='public'"
            )
            self.assertTrue(tables)
            for row in tables:
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    self.assertTrue(
                        await app.fetchval(
                            "SELECT has_table_privilege('bundle',$1,$2)",
                            "public." + row["tablename"],
                            privilege,
                        )
                    )
            phase = "default-grants"
            await migrator.execute(
                "CREATE TABLE public.role_probe(id bigserial PRIMARY KEY, value integer NOT NULL)"
            )
            identifier = await app.fetchval(
                "INSERT INTO public.role_probe(value) VALUES(1) RETURNING id"
            )
            async with app.transaction():
                self.assertEqual(
                    await app.fetchval("SELECT id FROM public.role_probe FOR UPDATE SKIP LOCKED"),
                    identifier,
                )
                await app.execute("UPDATE public.role_probe SET value=2")
            self.assertFalse(
                await app.fetchval(
                    "SELECT has_table_privilege('bundle','public.role_probe',"
                    "'SELECT WITH GRANT OPTION')"
                )
            )
            phase = "denied"
            for statement in (
                "CREATE TABLE public.forbidden(id integer)",
                "CREATE TEMP TABLE forbidden(id integer)",
                "TRUNCATE public.role_probe",
                "DROP TABLE public.role_probe",
                "CREATE DATABASE dockge_role_forbidden",
                "CREATE ROLE dockge_role_forbidden",
                "ALTER ROLE bundle SUPERUSER",
                "GRANT api_migrator TO bundle",
            ):
                try:
                    await app.execute(statement)
                except asyncpg.InsufficientPrivilegeError:
                    pass
                else:
                    raise ValueError("A forbidden role operation was accepted")
            self.assertEqual(await app.fetchval("SELECT value FROM public.role_probe"), 2)
            await app.execute("DELETE FROM public.role_probe")
            phase = "business"
            environment["API_DATABASE_URL"] = application_url
            with patch.dict(os.environ, environment, clear=True):
                await business_probe(secrets.token_urlsafe(24) + "Aa1!")
            print(
                "Dockge real PostgreSQL migration/default grants/row locks "
                "and eight denied DDL/role operations passed."
            )
        except Exception as error:
            state = getattr(error, "sqlstate", None)
            raise AssertionError(
                f"Dockge role integration failed: phase={phase}; sqlstate={state}"
            ) from None
        finally:
            for connection in (app, migrator, database):
                if connection is not None:
                    await connection.close()
            if cluster is not None:
                if owned_database:
                    await cluster.execute("DROP DATABASE " + name + " WITH (FORCE)")
                if owned_roles:
                    await cluster.execute("DROP ROLE bundle, api_migrator")
                await cluster.close()


if __name__ == "__main__":
    unittest.main()
