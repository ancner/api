"""Only the short-lived preparation container can generate deployment material."""

import hashlib
import ipaddress
import json
import os
import secrets
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from appliance import setup_code
from appliance.storage import atomic, locked, read, require

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bundle"))
import control  # noqa: E402
import runtime as legacy  # noqa: E402

DIRECTORIES = {
    "config": 0,
    "config/app": 10001,
    "config/migration": 10001,
    "config/postgres": 999,
    "config/postgres/init": 999,
    "config/redis": 999,
    "control": 10001,
    "postgresql": 999,
    "redis": 999,
    "files": 10001,
    "backups": 10001,
    "restore": 10001,
    "restore/incoming": 10001,
    "restore/work": 10001,
}


def public_settings(environ: Mapping[str, str]) -> dict[str, Any]:
    network: dict[str, Any] = {"policy": "request_host"}
    if "API_PUBLIC_ORIGIN" in environ or "API_TRUSTED_PROXIES" in environ:
        origin = environ.get("API_PUBLIC_ORIGIN", "")
        parsed = urlsplit(origin)
        require(parsed.scheme == "https" and parsed.hostname and not parsed.username)
        require(
            not parsed.password and not parsed.path and not parsed.query and not parsed.fragment
        )
        require(origin.isascii() and not any(ord(c) <= 32 for c in origin))
        require(parsed.port is None or 1 <= parsed.port <= 65535)
        require(origin == "https://" + parsed.netloc and parsed.netloc == parsed.netloc.lower())
        proxies = environ.get("API_TRUSTED_PROXIES", "127.0.0.1/32").split(",")
        require(1 <= len(proxies) <= 16)
        networks = [ipaddress.ip_network(value, strict=True) for value in proxies]
        require(all(network.prefixlen > 0 for network in networks))
        network = {"origin": origin, "proxies": [str(n) for n in networks]}
    raw = environ.get("API_FEATURES", "")
    features = raw.split(",") if raw else []
    require(len(features) == len(set(features)))
    require(set(features) <= {"data", "claims", "devices", "presence", "tasks"})
    require("claims" not in features or "data" in features)
    require(not {"presence", "tasks"}.intersection(features) or "devices" in features)
    return dict(network, features=features)


def setup_digest(code: str) -> str:
    require(32 <= len(code) <= 256 and len(set(code)) >= 12)
    require(code.isascii() and not any(ord(c) <= 32 for c in code))
    require(
        not any(word in code.lower() for word in ("replace", "change_me", "example", "placeholder"))
    )
    return hashlib.sha256(code.encode()).hexdigest()


def verify_filesystem(path: str, mounts: str) -> None:
    # Atomic replacement, UID permissions and process locks require a local filesystem.
    candidates = []
    for line in mounts.splitlines():
        before, separator, after = line.partition(" - ")
        require(separator and len(before.split()) >= 5 and after.split())
        point = before.split()[4]
        for encoded, decoded in (("\\040", " "), ("\\011", "\t"), ("\\134", "\\")):
            point = point.replace(encoded, decoded)
        if path == point or path.startswith(point.rstrip("/") + "/"):
            candidates.append((len(point), after.split()[0]))
    require(candidates)
    filesystem = max(candidates)[1]
    require(filesystem not in {"nfs", "nfs4", "cifs", "smb3", "9p", "ceph", "afs", "lustre"})
    require(not filesystem.startswith(("fuse.sshfs", "fuse.rclone", "fuse.glusterfs")))


def role_sql(application: str, migration: str) -> str:
    import re

    require(application != migration)
    require(all(re.fullmatch(r"[A-Za-z0-9_-]{64}", p) for p in (application, migration)))
    return f"""BEGIN;
CREATE ROLE api_migrator LOGIN PASSWORD '{migration}'
NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE bundle LOGIN PASSWORD '{application}'
NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER DATABASE bundle OWNER TO api_migrator;
REVOKE ALL ON DATABASE bundle FROM PUBLIC;
GRANT CONNECT ON DATABASE bundle TO bundle;
ALTER SCHEMA public OWNER TO api_migrator;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO bundle;
ALTER DEFAULT PRIVILEGES FOR ROLE api_migrator IN SCHEMA public
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO bundle;
ALTER DEFAULT PRIVILEGES FOR ROLE api_migrator IN SCHEMA public
GRANT USAGE, SELECT ON SEQUENCES TO bundle;
COMMIT;
"""


def material(
    parameters: dict[str, Any], digest: str, installation_id: str | None = None
) -> dict[str, Any]:
    values, application, cache = control.generated_environment(
        dict(
            project="appliance",
            hostname="configuration.invalid",
            port=443,
            features=parameters["features"],
        )
    )
    # The appliance has its own forwarded-header boundary (web.py); trusting private ranges in
    # the application too would let a LAN client forge its address: drop the bundle-only key.
    values.pop(control.TRUSTED_PROXIES_KEY, None)
    values.update(
        API_ENVIRONMENT="production",
        API_AUTH_JWT_ISSUER="api-appliance",
        API_AUTH_ALLOWED_ORIGINS=json.dumps(
            [parameters.get("origin", "https://request-host.invalid")]
        ),
    )
    # Existing strict validators remain the authority for keys, origins and dependency flags.
    validate_environment(values)
    bootstrap, migration = secrets.token_urlsafe(48), secrets.token_urlsafe(48)
    require(len({bootstrap, migration, application}) == 3)
    return {
        "format": 2 if parameters.get("policy") == "request_host" else 1,
        "installation_id": installation_id or str(uuid4()),
        "parameters": parameters,
        "setup_hash": digest,
        "files": {
            "config/app/environment.json": json.dumps(values),
            "config/postgres/password": bootstrap,
            "config/postgres/init/00-roles.sql": role_sql(application, migration),
            "config/migration/database_url": f"postgresql+asyncpg://api_migrator:{migration}@postgres:5432/bundle",
            "config/redis/password": cache,
            "config/redis/users.acl": f"user default on >{cache} ~* &* +@all\n",
            "config/redis/redis.conf": "bind 0.0.0.0\nprotected-mode yes\nport 6379\ndir /data\n"
            'aclfile /run/private/users.acl\nsave ""\nappendonly yes\n'
            "appendfsync everysec\nmaxmemory 64mb\nmaxmemory-policy noeviction\n",
        },
    }


def validate_environment(values: dict[str, str]) -> None:
    from api_platform.bootstrap.auth_settings import AuthSettings
    from api_platform.bootstrap.data_settings import DataSettings
    from api_platform.bootstrap.settings import Settings
    from api_platform.bootstrap.task_settings import TaskSettings

    require(
        set(values)
        == set(legacy.FIXED)
        | set(legacy.FLAGS + legacy.AUTH + legacy.KEYS)
        | {"API_DATABASE_URL", "API_REDIS_URL"}
    )
    require(all(isinstance(value, str) for value in values.values()))
    require(values["API_ENVIRONMENT"] == "production")
    legacy.validate(dict(values, API_ENVIRONMENT="test"))
    previous = {k: v for k, v in os.environ.items() if k.startswith("API_")}
    try:
        for key in previous:
            del os.environ[key]
        os.environ.update(values)
        settings = Settings()
        auth = AuthSettings(environment=settings.environment)
        auth.access_tokens()
        auth.csrf_bytes()
        if DataSettings().enabled:
            DataSettings().key_ring()
        if settings.device_tasks_enabled:
            TaskSettings().key_ring()
    finally:
        for key in list(os.environ):
            if key.startswith("API_"):
                del os.environ[key]
        os.environ.update(previous)


def prepare(root: Path = Path("/data")) -> None:
    require(os.name == "posix" and os.geteuid() == 0)
    os.umask(0o077)
    require(root.is_dir() and not root.is_symlink())
    verify_filesystem(root.resolve().as_posix(), Path("/proc/self/mountinfo").read_text())
    require({p.name for p in root.iterdir()} <= {n.split("/")[0] for n in DIRECTORIES})
    parameters = public_settings(os.environ)
    # Check every parent before touching it; refuse links even in Docker-precreated directories.
    for name in DIRECTORIES:
        path = root / name
        require(not path.is_symlink() and (not path.exists() or path.is_dir()))
    config = root / "config"
    config.mkdir(mode=0o700, exist_ok=True)
    with locked(config):
        bootstrap = config / "bootstrap.json"
        if not bootstrap.exists():
            generated = (
                "API_SETUP_CODE" not in os.environ and parameters.get("policy") == "request_host"
            )
            for path in root.rglob("*"):
                require(not path.is_symlink())
                special = path == config / ".lock" or (
                    generated and path == root / "control" / setup_code.FILENAME
                )
                require(path.is_dir() or special)
                require(special or str(path.relative_to(root)) in DIRECTORIES)
            if generated:
                directory = root / "control"
                directory.mkdir(mode=0o700, exist_ok=True)
                os.chown(directory, 0, 0)
                os.chmod(directory, 0o700)
                os.chown(directory, 10001, 10001)
                credential = setup_code.create_or_recover(directory)
                value = material(
                    parameters, setup_digest(credential["code"]), credential["installation_id"]
                )
                value["setup_source"] = setup_code.SOURCE
            else:
                value = material(parameters, setup_digest(os.environ.get("API_SETUP_CODE", "")))
            atomic(bootstrap, value, 0)
        value = json.loads(read(bootstrap, 0))
        require("setup_source" not in value or value["setup_source"] == setup_code.SOURCE)
        require("setup_source" not in value or parameters.get("policy") == "request_host")
        require(value["format"] == (2 if parameters.get("policy") == "request_host" else 1))
        require(value["parameters"] == parameters)
        require(
            set(value["files"])
            == {
                "config/app/environment.json",
                "config/postgres/password",
                "config/postgres/init/00-roles.sql",
                "config/migration/database_url",
                "config/redis/password",
                "config/redis/users.acl",
                "config/redis/redis.conf",
            }
        )
        validate_environment(json.loads(value["files"]["config/app/environment.json"]))
        os.chown(root, 0, 0)
        os.chmod(root, 0o700)
        for name, owner in DIRECTORIES.items():
            path = root / name
            path.mkdir(mode=0o700, exist_ok=True)
            # CHOWN + DAC_OVERRIDE suffice; do not require FOWNER on subsequent boots.
            os.chown(path, 0, 0)
            os.chmod(path, 0o700)
            os.chown(path, owner, owner)
        for name, content in value["files"].items():
            path = root / name
            owner = DIRECTORIES[str(Path(name).parent).replace("\\", "/")]
            if path.exists():
                require(read(path, owner) == content.encode())
            else:
                control.write_new(path, content, owner)
        public = root / "control/public.json"
        details = dict(
            parameters, installation_id=value["installation_id"], setup_hash=value["setup_hash"]
        )
        if "setup_source" in value:
            details["setup_source"] = value["setup_source"]
        if public.exists():
            require(json.loads(read(public, 10001)) == details)
        else:
            atomic(public, details, 10001)
        state = root / "control/state.json"
        if not state.exists():
            atomic(state, {"phase": "CONFIGURED", "consumed": False}, 10001)
        setup_code.deliver(root / "control", details)
    print("Automatic deployment configuration verified; private material suppressed.")


def load(
    app: Path = Path("/run/app"),
    control_root: Path = Path("/run/control"),
    migration: bool = False,
) -> tuple[dict[str, str], dict[str, Any]]:
    values: dict[str, str] = json.loads(read(app / "environment.json", 10001))
    validate_environment(values)
    public: dict[str, Any] = json.loads(read(control_root / "public.json", 10001))
    setup_code.validate_pending(control_root, public)
    require(
        values["API_AUTH_ALLOWED_ORIGINS"]
        == json.dumps([public.get("origin", "https://request-host.invalid")])
    )
    for key in list(os.environ):
        if key.startswith("API_"):
            del os.environ[key]
    os.environ.update(values)
    if migration:
        raw = read("/run/migration/database_url", 10001).decode()
        parsed = urlsplit(raw)
        require(parsed.scheme == "postgresql+asyncpg" and parsed.username == "api_migrator")
        require(parsed.hostname == "postgres" and parsed.port == 5432 and parsed.path == "/bundle")
        require(parsed.password and not parsed.query and not parsed.fragment and raw == raw.strip())
        os.environ["API_DATABASE_URL"] = raw
    return values, public
