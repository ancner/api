"""Fixed synthetic protocol checks; never print credentials, bodies, SQL or exception text."""

import asyncio
import http.cookiejar
import json
import os
import re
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


def configuration(production=False):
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
    if production:
        environment = services["prepare"]["environment"]
        require(
            not {"API_PUBLIC_ORIGIN", "API_TRUSTED_PROXIES", "API_SETUP_CODE"}.intersection(
                environment
            )
        )
    base = services["prepare"]["volumes"][0]["source"]
    require(base.startswith("/"))
    require(base.endswith("/data") if production else base.endswith(("/_data", "/_data/data")))
    for service, targets in expected.items():
        mounts = services[service]["volumes"]
        require(len(mounts) == len(targets))
        for mount in mounts:
            require(mount["type"] == "bind" and mount["target"] in targets)
            require(mount["source"] == base + targets[mount["target"]])
            require(
                bool(mount.get("read_only", False))
                == (
                    mount["target"]
                    in {"/run/app", "/run/migration", "/run/private", "/docker-entrypoint-initdb.d"}
                )
            )
        require(not services[service].get("privileged", False))
        if service != "app" or not production:
            require(not services[service].get("ports"))
    for service in ("prepare", "initialize", "app"):
        definition = services[service]
        require(definition["image"] == services["app"]["image"])
        require(definition["pull_policy"] == "never" and definition["read_only"] is True)
        require(definition["user"] == ("0:0" if service == "prepare" else "10001:10001"))
        require(set(definition["cap_drop"]) == {"ALL"})
        require(
            set(definition.get("cap_add", []))
            == ({"CHOWN", "DAC_OVERRIDE"} if service == "prepare" else set())
        )
    require(services["prepare"]["network_mode"] == "none")
    for service in ("postgres", "redis", "initialize"):
        require(set(services[service]["networks"]) == {"data"})
    require(set(services["app"]["networks"]) == {"data", "edge"})
    if production:
        ports = services["app"]["ports"]
        require(len(ports) == 1)
        require(ports[0]["host_ip"] == "127.0.0.1" and ports[0]["target"] == 8000)
        require(str(ports[0]["published"]) == "8080")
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


def capture_code(absent=False):
    # Raw Docker logs only enter this bounded private reader, never CI stdout.
    raw = sys.stdin.buffer.read(65537)
    require(len(raw) <= 65536)
    codes = re.findall(rb"(?m)^API_INITIAL_SETUP_CODE=([A-Za-z0-9_-]{64})\r?$", raw)
    if absent:
        require(b"API_INITIAL_SETUP_CODE=" not in raw)
        print("Automatic setup logs contain no credential after consumption or unknown commit.")
        return
    require(len(codes) == 1 and raw.count(b"API_INITIAL_SETUP_CODE=") == 1)
    code = codes[0].decode()
    credentials = json.loads((DIRECTORY / "appliance.json").read_bytes())
    credentials["setup_code"] = code
    atomic(DIRECTORY / "appliance.json", credentials, 1000)
    history = DIRECTORY / "generated-codes.json"
    saved = json.loads(history.read_bytes()) if history.exists() else []
    require(isinstance(saved, list) and len(saved) < 8)
    require(
        all(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{64}", value) for value in saved)
    )
    if code not in saved:
        saved.append(code)
    atomic(history, saved, 1000)
    print("Automatic generated setup credential captured privately from initialization logs.")


def tls():
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    require(os.environ.get("CI") == "true" and os.environ.get("CI_PROJECT_ID") == "4")
    require(not Path("/tls/server.key").exists())
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Disposable appliance CI CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "api.test")]))
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("api.test")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    for path, content, owner, mode in (
        ("/tls/server.crt", cert.public_bytes(pem), 101, 0o444),
        (
            "/tls/server.key",
            key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
            101,
            0o400,
        ),
        ("/ca/browser-job.crt", ca.public_bytes(pem), 1000, 0o444),
    ):
        target = Path(path)
        require(not target.exists())
        target.write_bytes(content)
        target.chmod(mode)
        os.chown(target, owner, owner)
    for directory, owner in (("/tls", 101), ("/ca", 1000)):
        os.chmod(directory, 0o700)
        os.chown(directory, owner, owner)
    print("Appliance disposable trusted HTTPS material prepared outside release images.")


def landing():
    context = ssl.create_default_context(cafile="/ca/browser-job.crt")
    with urllib.request.urlopen(
        urllib.request.Request(
            "https://api.test:8443/", headers={"Origin": "https://api.test:8443"}
        ),
        context=context,
        timeout=20,
    ) as response:
        require(response.status == 200)
        require(response.headers.get("Content-Type", "").startswith("text/html"))
        require(response.headers.get("Cache-Control") == "no-cache")
        body = response.read(1048577)
        require(len(body) <= 1048576 and b"/assets/" in body)
    print("Appliance root HTTPS landing and compiled SPA passed.")


def protocol(restart, pending=False, setup=False, shared=False, delivered=False):
    credentials = json.loads((DIRECTORY / "appliance.json").read_bytes())
    context = ssl.create_default_context(cafile="/ca/browser-job.crt")
    client = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=context),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )
    token = csrf = None
    refresh = prelogin = None
    origin = "http://api.test:8080" if shared else "https://api.test:8443"
    number = 0

    def request(path, method="GET", values=None, expected=200):
        nonlocal number, refresh, prelogin
        number += 1
        headers = {"Origin": origin, "Content-Type": "application/json"}
        if shared and path in {
            "/auth/context",
            "/auth/login",
            "/auth/refresh",
            "/auth/logout",
            "/auth/reauthenticate",
        }:
            headers["X-Session-Transport"] = "shared"
            if path == "/auth/login" and prelogin:
                headers["X-Prelogin-Token"] = prelogin
            elif refresh:
                headers["X-Refresh-Token"] = refresh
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
                    origin + "/api/v1" + path,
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
        result = json.load(response)["data"]
        if shared:
            require(not response.headers.get("Set-Cookie"))
            if "prelogin_token" in result:
                prelogin = result["prelogin_token"]
            if "refresh_token" in result:
                refresh = result["refresh_token"]
        return result

    if pending:
        require(request("/setup/status")["state"] == "pending")
        request("/me", expected=503)
        print("Appliance HTTPS pending setup and closed business entry passed.")
        return
    if setup:
        require(request("/setup/status")["state"] == "pending")
        request("/me", expected=503)
        require(
            request("/setup/administrator", "POST", dict(credentials, display_name="Appliance CI"))[
                "state"
            ]
            == "complete"
        )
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
    if shared:
        token = request("/auth/refresh", "POST", {})["access_token"]
    request("/auth/reauthenticate", "POST", {"password": credentials["password"]})
    proof = DIRECTORY / ("proof-shared.json" if shared and not delivered else "proof.json")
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
    print(
        "Appliance "
        + ("HTTP shared" if shared else "HTTPS")
        + " protocol and permanent claim persistence passed."
    )


async def sql():
    import sqlalchemy as sa
    from appliance.configuration import load
    from appliance.setup_service import SetupService
    from appliance.storage import locked

    from api_platform.bootstrap.resources import open_resources
    from api_platform.bootstrap.settings import Settings

    _, public = load()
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
        if public.get("setup_source") == "generated_v1":
            require(not await asyncio.to_thread(Path("/run/control/setup-code.json").exists))
        with locked(Path("/run/control"), ".setup.lock"):
            require(await SetupService(resources).status() == "complete")
    print("Appliance ordinary database role and single administrator/claim facts passed.")
    print("Appliance real database completed status passed while setup writer lock was held.")


if __name__ == "__main__":
    try:
        action = sys.argv[1]
        if action == "seed":
            seed()
        elif action == "tls":
            tls()
        elif action in {"capture-code", "no-code-log"}:
            capture_code(action == "no-code-log")
        elif action in {"config", "config-production"}:
            configuration(action == "config-production")
        elif action in {"verify", "restart", "pending", "first"}:
            landing()
            protocol(action == "restart", action == "pending", action == "first")
        elif action in {"shared-verify", "shared-restart"}:
            protocol(action == "shared-restart", shared=True)
        elif action in {"delivered-first", "delivered-restart", "delivered-verify"}:
            protocol(
                action == "delivered-restart",
                setup=action == "delivered-first",
                shared=True,
                delivered=True,
            )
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
