"""CI-only trial fixture. Fixed phases only; never emit secret-bearing exceptions."""

import asyncio
import base64
import json
import os
import secrets
import shlex
import sys
from pathlib import Path


def write(path, value, owner=None):
    target = Path(path)
    target.write_text(value)
    target.chmod(0o444 if owner is None else 0o400)
    if owner is not None:
        os.chown(target, owner, owner)


def prepare():
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    assert not Path("/tls/server.key").exists()
    password, cache_password = secrets.token_urlsafe(36), secrets.token_urlsafe(36)
    pem = serialization.Encoding.PEM
    signing = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def private(key):
        return key.private_bytes(
            pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()

    environment = {
        "API_DATABASE_URL": f"postgresql+asyncpg://trial:{password}@postgres/trial",
        "API_REDIS_URL": f"redis://default:{cache_password}@redis:6379/0",
        "API_AUTH_JWT_PRIVATE_KEY": private(signing),
        "API_AUTH_JWT_PUBLIC_KEYS": json.dumps(
            {
                "trial-ci": signing.public_key()
                .public_bytes(pem, serialization.PublicFormat.SubjectPublicKeyInfo)
                .decode()
            }
        ),
        "API_AUTH_JWT_ACTIVE_KID": "trial-ci",
        "API_AUTH_JWT_ISSUER": "trial-ci",
        "API_AUTH_JWT_AUDIENCE": "trial-ci",
        "API_AUTH_CSRF_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        "API_AUTH_ALLOWED_ORIGINS": '["https://trial.test:8443"]',
        "API_DATA_ENABLED": "true",
        "API_DATA_CLAIMS_ENABLED": "true",
        "API_DATA_ENCRYPTION_KEYS": json.dumps(
            {"trial-encryption": base64.b64encode(secrets.token_bytes(32)).decode()}
        ),
        "API_DATA_ACTIVE_ENCRYPTION_KEY_ID": "trial-encryption",
        "API_DATA_DEDUP_KEYS": json.dumps(
            {"trial-dedup": base64.b64encode(secrets.token_bytes(32)).decode()}
        ),
        "API_DATA_ACTIVE_DEDUP_KEY_ID": "trial-dedup",
    }
    write("/pg/password", password, 999)
    write(
        "/redis/redis.conf",
        "bind 0.0.0.0\nprotected-mode yes\nport 6379\ndir /data\n"
        'aclfile /run/trial/users.acl\nsave ""\nappendonly yes\n'
        'appendfsync everysec\nmaxmemory 64mb\nmaxmemory-policy noeviction\nlogfile ""\n',
    )
    write("/redis/users.acl", f"user default on >{cache_password} ~* &* +@all\n", 999)
    os.chown("/cache", 999, 999)
    admin_password = secrets.token_urlsafe(40)
    while "trial" in admin_password.casefold() or "api" in admin_password.casefold():
        admin_password = secrets.token_urlsafe(40)
    write(
        "/credentials/admin.json",
        json.dumps({"username": "trial_admin", "password": admin_password}),
        10001,
    )
    write("/credentials/receipt.json", "{}", 10001)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Disposable trial CI CA")])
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
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "trial.test")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(server_name)
        .issuer_name(name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("trial.test")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    write("/tls/server.crt", cert.public_bytes(pem).decode())
    write("/tls/ca.crt", ca.public_bytes(pem).decode())
    write("/tls/server.key", private(server_key), 101)
    write("/tls/site.conf", "server_name trial.test;\n")
    write("/nginx/nginx.conf", Path("/trial-source/nginx.conf").read_text())
    for key, value in environment.items():
        print(f"export {key}={shlex.quote(value)}")


def runtime():
    from test_trial_config import validate

    config = json.loads(os.environ["TRIAL_RENDERED"])
    validate(config)
    project = os.environ["TRIAL_PROJECT_NAME"]
    assert project.startswith("api-trial-ci-")
    for suffix in ("pg-config", "redis-config", "tls", "nginx", "credentials"):
        config["volumes"][suffix] = {"name": f"{project}-{suffix}", "external": True}
    for name, suffix in (("postgres", "pg-config"), ("redis", "redis-config"), ("frontend", "tls")):
        for mount in config["services"][name]["volumes"]:
            if mount["target"] == "/run/trial":
                mount.clear()
                mount.update(type="volume", source=suffix, target="/run/trial", read_only=True)
    for mount in config["services"]["frontend"]["volumes"]:
        if mount["target"] == "/etc/nginx/nginx.conf":
            mount.clear()
            mount.update(type="volume", source="nginx", target="/etc/nginx", read_only=True)
    ops = config["services"]["ops"]
    ops["image"] = os.environ["TRIAL_FIXTURE_IMAGE"]
    ops["environment"]["TRIAL_CI"] = "1"
    ops["volumes"] = [
        {"type": "volume", "source": "credentials", "target": "/ci/credentials"},
        {"type": "volume", "source": "tls", "target": "/ci/tls", "read_only": True},
    ]
    # Remote DinD cannot see job-host bind files. Only CI mount sources change;
    # application images, environments, networks, TLS and service commands stay.
    print(json.dumps(config))


async def dependencies(persist=False):
    import sqlalchemy as sa
    from redis.asyncio import Redis
    from redis.exceptions import AuthenticationError
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(
        os.environ["API_DATABASE_URL"], hide_parameters=True, connect_args={"timeout": 3}
    )
    client = Redis.from_url(os.environ["API_REDIS_URL"], socket_connect_timeout=3, socket_timeout=3)
    try:
        async with engine.connect() as connection:
            assert await connection.scalar(sa.text("SELECT 1")) == 1
            if persist:
                from api_platform.infrastructure.claim_schema import data_claim_requests
                from api_platform.infrastructure.data_schema import data_records

                assert (
                    await connection.scalar(sa.select(sa.func.count()).select_from(data_records))
                    == 1
                )
                assert (
                    await connection.scalar(
                        sa.select(sa.func.count()).select_from(data_claim_requests)
                    )
                    == 1
                )
        assert await client.ping()
        info = await client.info("persistence")
        assert info["aof_enabled"] == 1
        assert (await client.config_get("maxmemory-policy"))["maxmemory-policy"] == "noeviction"
        assert int((await client.config_get("maxmemory"))["maxmemory"]) == 64 * 1024 * 1024
        if persist:
            assert await client.get("trial:ci:persistence") == b"preserved"
        else:
            await client.set("trial:ci:persistence", "preserved")
            await asyncio.sleep(2)
        untrusted = Redis(host="redis", socket_timeout=3)
        try:
            try:
                await untrusted.ping()
            except AuthenticationError:
                pass
            else:
                raise AssertionError()
        finally:
            await untrusted.aclose()
    finally:
        await client.aclose()
        await engine.dispose()


def seed():
    from api_platform.bootstrap.initialize_admin import initialize

    account = json.loads(Path("/ci/credentials/admin.json").read_text())
    asyncio.run(initialize(account["username"], "Trial CI", account["password"]))


async def ready(persist=False):
    for attempt in range(20):
        try:
            await dependencies(persist)
            return
        except Exception:
            if attempt == 19:
                raise
            await asyncio.sleep(1)


def request_headers(path, csrf, token, origin_header=True, auth=True):
    headers = {"Content-Type": "application/json"}
    if origin_header:
        headers["Origin"] = "https://trial.test:8443"
    if path == "/auth/context":
        headers["X-CSRF-Bootstrap"] = "1"
    if csrf:
        headers["X-CSRF-Token"] = csrf
    cookie_actions = ("/auth/context", "/auth/login", "/auth/refresh", "/auth/logout")
    if token and auth and path not in cookie_actions:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def probe(persist=False):
    import http.cookiejar
    import socket
    import ssl
    import urllib.error
    import urllib.request
    from uuid import uuid4

    account = json.loads(Path("/ci/credentials/admin.json").read_text())
    context = ssl.create_default_context(cafile="/ci/tls/ca.crt")
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(jar),
        urllib.request.HTTPSHandler(context=context),
    )
    origin = "https://trial.test:8443"
    token = csrf = None
    step = 0

    def request(path, method="GET", body=None, expected=200, auth=True, origin_header=True):
        nonlocal step
        step += 1
        headers = request_headers(path, csrf, token, origin_header, auth)
        payload = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(origin + "/api/v1" + path, payload, headers, method=method)
        try:
            response = opener.open(req, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            if response.status != expected:
                print(
                    f"Trial HTTP assertion failed: step={step}; "
                    f"expected={expected}; actual={response.status}",
                    file=sys.stderr,
                )
            assert response.status == expected
            assert response.headers["Cache-Control"] == "no-store"
            return json.load(response)["data"]

    with opener.open(origin + "/login", timeout=10) as response:
        assert response.status == 200 and b'id="root"' in response.read()
    try:
        opener.open(
            urllib.request.Request(origin + "/", headers={"Host": "wrong.invalid"}), timeout=5
        )
    except urllib.error.HTTPError as response:
        assert response.code == 421
        response.close()
    else:
        raise AssertionError()
    for path, limit, error in (
        ("/data-records", 65536, "PAYLOAD_TOO_LARGE"),
        ("/data-claims", 16384, "REQUEST_TOO_LARGE"),
    ):
        try:
            opener.open(
                urllib.request.Request(
                    origin + "/api/v1" + path,
                    b"x" * (limit + 1),
                    {"Content-Type": "application/json"},
                ),
                timeout=10,
            )
        except urllib.error.HTTPError as response:
            assert response.code == 413 and response.headers["Cache-Control"] == "no-store"
            assert json.load(response)["data"]["error_code"] == error
            response.close()
        else:
            raise AssertionError()
    for path in ("/docs", "/redoc", "/openapi.json"):
        try:
            opener.open(origin + path, timeout=10)
        except urllib.error.HTTPError as response:
            assert response.code == 404
        else:
            # SPA fallback is acceptable for frontend paths; backend docs must
            # separately remain absent, checked below via direct internal HTTP.
            pass
    request("/auth/context", "POST", {}, expected=403, origin_header=False)
    csrf = request("/auth/context", "POST", {})["csrf_token"]
    access = request("/auth/login", "POST", account)
    token, csrf = access["access_token"], access["csrf_token"]
    assert any(cookie.secure and cookie.name == "__Host-api_refresh" for cookie in jar)
    request("/auth/reauthenticate", "POST", {"password": account["password"]})
    if not persist:
        typ = request(
            "/data-types",
            "POST",
            {
                "code": "trial_dataset",
                "name": "Trial CI",
                "definition": {
                    "mode": "fields",
                    "scope": "owner",
                    "pointers": ["/key"],
                    "projections": [],
                },
            },
            expected=201,
        )
        type_id = typ["id"]
        request(
            f"/data-types/{type_id}/status", "PUT", {"status": "active", "expected_revision": 1}
        )
        payload = {"key": "synthetic", "secret": secrets.token_urlsafe(24)}
        record = request(
            "/data-records",
            "POST",
            {"type_id": type_id, "submission_id": str(uuid4()), "payload": payload},
            expected=201,
        )
        request(
            "/data-records",
            "POST",
            {"type_id": type_id, "submission_id": str(uuid4()), "payload": payload},
            expected=409,
        )
        request(
            f"/data-publications/{record['id']}",
            "PUT",
            {"status": "published", "expected_revision": 0},
            expected=201,
        )
        request_id = str(uuid4())
        claim = request(
            "/data-claims", "POST", {"type_id": type_id, "request_id": request_id}, expected=201
        )
        receipt = {
            "claim": claim,
            "payload": payload,
            "type_id": type_id,
            "record_id": record["id"],
            "request_id": request_id,
        }
        target = Path("/ci/credentials/receipt.json")
        target.chmod(0o600)
        target.write_text(json.dumps(receipt))
        target.chmod(0o400)
    else:
        receipt = json.loads(Path("/ci/credentials/receipt.json").read_text())
        result = request("/data-claims?request_id=" + receipt["request_id"])
        assert result["total"] == 1 and result["items"][0]["id"] == receipt["claim"]["id"]
        assert request("/data-claims/" + receipt["claim"]["id"] + "/payload") == receipt["payload"]
    # No hostname/trust bypass. A wrong SNI must fail before HTTP.
    try:
        with socket.create_connection(("frontend", 8443), timeout=5) as raw:
            context.wrap_socket(raw, server_hostname="wrong.invalid")
    except ssl.SSLError:
        pass
    else:
        raise AssertionError()
    import http.client

    direct = http.client.HTTPConnection("backend", 8000, timeout=5)
    try:
        for path in ("/docs", "/redoc", "/openapi.json"):
            direct.request("GET", path)
            response = direct.getresponse()
            assert response.status == 404
            response.read()
    finally:
        direct.close()
    request("/auth/logout", "POST", {}, auth=False)


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) == 2 else ""
    try:
        assert os.environ.get("TRIAL_CI") == "1"
        if action == "prepare":
            prepare()
        elif action == "runtime":
            runtime()
        else:
            assert os.environ["API_DATABASE_URL"].split("@", 1)[1] == "postgres/trial"
            if action in ("ready", "ready-preserved"):
                asyncio.run(ready(action == "ready-preserved"))
                print(
                    "Trial preserved dependencies ready."
                    if action == "ready-preserved"
                    else "Trial authenticated dependencies ready."
                )
            elif action == "seed":
                seed()
            elif action in ("probe", "verify"):
                asyncio.run(dependencies(action == "verify"))
                probe(action == "verify")
                print(
                    "Trial persistence and TLS checks passed."
                    if action == "verify"
                    else "Trial authenticated data and claims checks passed."
                )
            else:
                raise AssertionError()
    except Exception:
        import traceback

        line = traceback.extract_tb(sys.exc_info()[2])[-1].lineno
        print(
            "Trial fixture failed in fixed phase: "
            + (
                action
                if action
                in ("prepare", "runtime", "ready", "ready-preserved", "seed", "probe", "verify")
                else "invalid"
            )
            + f"; line={line}",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
