"""Fixed synthetic protocol checks; never print credentials, bodies, SQL or exception text."""

import asyncio
import http.cookiejar
import json
import os
import secrets
import ssl
import sys
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

from appliance.storage import atomic, require

DIRECTORY = Path("/credentials")


def configuration():
    value = json.load(sys.stdin)
    expected = {
        "prepare": {"/data": ""},
        "postgres": {
            "/run/private": "/config/postgres",
            "/docker-entrypoint-initdb.d": "/config/postgres/init",
            "/var/lib/postgresql/data": "/postgresql",
        },
        "redis": {"/run/private": "/config/redis", "/data": "/redis"},
        "initialize": {
            "/run/app": "/config/app",
            "/run/migration": "/config/migration",
            "/run/control": "/control",
        },
        "app": {
            "/run/app": "/config/app",
            "/run/control": "/control",
            "/app/files": "/files",
        },
    }
    services = value["services"]
    require(set(services) == set(expected))
    base = services["prepare"]["volumes"][0]["source"]
    require(base.startswith("/") and base.endswith("/_data"))
    for service, targets in expected.items():
        mounts = services[service]["volumes"]
        require(len(mounts) == len(targets))
        for mount in mounts:
            require(mount["type"] == "bind" and mount["target"] in targets)
            require(mount["source"] == base + targets[mount["target"]])
    print("Appliance resolved bind sources and exact container targets passed.")


def seed():
    DIRECTORY.mkdir(exist_ok=True)
    os.chmod(DIRECTORY, 0o700)
    os.chown(DIRECTORY, 1000, 1000)
    password = secrets.token_urlsafe(32)
    while "api" in password.casefold():
        password = secrets.token_urlsafe(32)
    atomic(
        DIRECTORY / "appliance.json",
        {
            "username": "appliance_ci",
            "password": password,
            "setup_code": secrets.token_urlsafe(48),
        },
        1000,
    )


def protocol(restart, pending=False):
    credentials = json.loads((DIRECTORY / "appliance.json").read_bytes())
    context = ssl.create_default_context(cafile="/ca/browser-job.crt")
    client = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=context),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )
    token = csrf = None
    number = 0

    def request(path, method="GET", values=None, expected=200):
        nonlocal number
        number += 1
        headers = {"Origin": "https://api.test:8443", "Content-Type": "application/json"}
        if path == "/auth/context":
            headers["X-CSRF-Bootstrap"] = "1"
        if token and path not in {"/auth/context", "/auth/login", "/auth/refresh", "/auth/logout"}:
            headers["Authorization"] = "Bearer " + token
        if csrf:
            headers["X-CSRF-Token"] = csrf
        data = None if values is None else json.dumps(values).encode()
        try:
            response = client.open(
                urllib.request.Request(
                    "https://api.test:8443/api/v1" + path,
                    data=data,
                    headers=headers,
                    method=method,
                ),
                timeout=20,
            )
        except urllib.error.HTTPError as error:
            response = error
        if response.status != expected:
            raise ValueError(
                f"Appliance HTTP step={number} expected={expected} actual={response.status}"
            )
        require(response.headers.get("Cache-Control") == "no-store")
        return json.load(response)["data"]

    if pending:
        require(request("/setup/status")["state"] == "pending")
        request("/me", expected=503)
        print("Appliance HTTPS pending setup and closed business entry passed.")
        return
    require(request("/setup/status")["state"] == "complete")
    request(
        "/setup/administrator",
        "POST",
        {
            "setup_code": credentials["setup_code"],
            "username": "another_admin",
            "display_name": "No duplicate",
            "password": credentials["password"],
        },
        409,
    )
    csrf = request("/auth/context", "POST", {})["csrf_token"]
    login = request(
        "/auth/login",
        "POST",
        {
            "username": credentials["username"],
            "password": credentials["password"],
        },
    )
    token, csrf = login["access_token"], login["csrf_token"]
    request("/auth/reauthenticate", "POST", {"password": credentials["password"]})
    proof = DIRECTORY / "proof.json"
    if restart:
        record = json.loads(proof.read_bytes())
        require(request("/data-claims/" + record["claim_id"] + "/payload") == record["payload"])
        require(
            request("/data-claims?request_id=" + record["request_id"])["items"][0]["id"]
            == record["claim_id"]
        )
    else:
        typ = request(
            "/data-types",
            "POST",
            {
                "code": "appliance_data",
                "name": "Appliance CI",
                "definition": {
                    "mode": "fields",
                    "scope": "owner",
                    "pointers": ["/key"],
                    "projections": [],
                },
            },
            201,
        )
        request(
            "/data-types/" + typ["id"] + "/status",
            "PUT",
            {"status": "active", "expected_revision": 1},
        )
        payload = {"key": "synthetic", "secret": secrets.token_urlsafe(24)}
        record = request(
            "/data-records",
            "POST",
            {
                "type_id": typ["id"],
                "submission_id": str(uuid4()),
                "payload": payload,
            },
            201,
        )
        request(
            "/data-records",
            "POST",
            {
                "type_id": typ["id"],
                "submission_id": str(uuid4()),
                "payload": payload,
            },
            409,
        )
        request(
            "/data-publications/" + record["id"],
            "PUT",
            {"status": "published", "expected_revision": 0},
            201,
        )
        request_id = str(uuid4())
        claim = request(
            "/data-claims", "POST", {"type_id": typ["id"], "request_id": request_id}, 201
        )
        require(request("/data-claims/" + claim["id"] + "/payload") == payload)
        atomic(proof, {"claim_id": claim["id"], "request_id": request_id, "payload": payload})
    request("/auth/logout", "POST", {})
    print("Appliance HTTPS protocol and permanent claim persistence passed.")


async def sql():
    import sqlalchemy as sa
    from appliance.configuration import load

    from api_platform.bootstrap.resources import open_resources
    from api_platform.bootstrap.settings import Settings

    load()
    async with open_resources(Settings()) as resources, resources.sessions() as session:
        row = (
            await session.execute(
                sa.text(
                    "SELECT current_user, rolsuper, rolcreatedb, rolcreaterole, "
                    "rolreplication, rolbypassrls "
                    "FROM pg_roles WHERE rolname=current_user"
                )
            )
        ).one()
        require(tuple(row) == ("bundle", False, False, False, False, False))
        require(await session.scalar(sa.text("SELECT count(*) FROM users")) == 1)
        require(await session.scalar(sa.text("SELECT count(*) FROM data_claim_requests")) == 1)
        require(not await asyncio.to_thread(Path("/run/migration").exists))
        require(not await asyncio.to_thread(Path("/run/private").exists))
    print("Appliance ordinary database role and single administrator/claim facts passed.")


if __name__ == "__main__":
    try:
        action = sys.argv[1]
        if action == "seed":
            seed()
        elif action == "config":
            configuration()
        elif action in {"verify", "restart", "pending"}:
            protocol(action == "restart", action == "pending")
        elif action == "sql":
            asyncio.run(sql())
        else:
            raise ValueError("Fixed fixture action rejected")
    except Exception as error:
        # Values from remote exceptions must not enter job logs.
        if isinstance(error, ValueError) and str(error).startswith("Appliance HTTP step="):
            print(str(error), file=sys.stderr)
        else:
            frames = [
                str(frame.lineno)
                for frame in traceback.extract_tb(error.__traceback__)
                if Path(frame.filename).name == "appliance-fixture.py"
            ]
            print(
                "Appliance fixed fixture failed; source lines="
                + ",".join(frames[-3:])
                + "; private details suppressed.",
                file=sys.stderr,
            )
        raise SystemExit(1) from None
