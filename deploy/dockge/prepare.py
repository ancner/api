"""One-time, offline production configuration creation inside the supplied backend image."""

import json
import os
import re
import secrets
import sys
from pathlib import Path

sys.path.insert(0, "/stack/release")


def public_settings(path):
    from dotenv import dotenv_values

    values = dotenv_values(path, interpolate=False)
    hostname = values.get("API_HOSTNAME", "")
    if not hostname or len(hostname) > 253 or "." not in hostname:
        raise ValueError()
    if not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x) for x in hostname.split(".")
    ):
        raise ValueError()
    port = int(values.get("API_HTTPS_PORT") or "443")
    if not 1 <= port <= 65535:
        raise ValueError()
    features = (values.get("API_FEATURES") or "").split(",")
    features = [] if features == [""] else features
    if len(features) != len(set(features)) or not set(features) <= {
        "data",
        "claims",
        "devices",
        "presence",
        "tasks",
    }:
        raise ValueError()
    if ("claims" in features and "data" not in features) or (
        {"presence", "tasks"}.intersection(features) and "devices" not in features
    ):
        raise ValueError()
    return dict(project="api", hostname=hostname, port=port, features=features)


def environment(control, values):
    # Reuse the accepted generator; production mode and canonical HTTPS Origin are explicit.
    config, postgres, redis = control.generated_environment(values)
    config["API_ENVIRONMENT"] = "production"
    config["API_AUTH_JWT_ISSUER"] = "api-dockge"
    suffix = "" if values["port"] == 443 else ":" + str(values["port"])
    config["API_AUTH_ALLOWED_ORIGINS"] = json.dumps(["https://" + values["hostname"] + suffix])
    return config, postgres, redis


def role_sql(application_password, migration_password, database="bundle"):
    """Only generated URL-safe passwords and a validated identifier enter this private SQL."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", database):
        raise ValueError()
    if application_password == migration_password or not all(
        re.fullmatch(r"[A-Za-z0-9_-]{64}", value)
        for value in (application_password, migration_password)
    ):
        raise ValueError()
    return f"""BEGIN;
CREATE ROLE api_migrator LOGIN PASSWORD '{migration_password}'
NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE bundle LOGIN PASSWORD '{application_password}'
NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER DATABASE {database} OWNER TO api_migrator;
REVOKE ALL ON DATABASE {database} FROM PUBLIC;
GRANT CONNECT ON DATABASE {database} TO bundle;
ALTER SCHEMA public OWNER TO api_migrator;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO bundle;
ALTER DEFAULT PRIVILEGES FOR ROLE api_migrator IN SCHEMA public
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO bundle;
ALTER DEFAULT PRIVILEGES FOR ROLE api_migrator IN SCHEMA public
GRANT USAGE, SELECT ON SEQUENCES TO bundle;
COMMIT;
"""


def prepare(root=Path("/stack/release"), data=Path("/data"), public_file=Path("/stack/.env")):
    import control

    control.require(os.name == "posix" and os.geteuid() == 0)
    os.umask(0o077)
    control.require(data.is_dir() and not data.is_symlink() and data.stat().st_mode & 0o077 == 0)
    control.require({p.name for p in data.iterdir()} <= {"tls", "postgresql", "redis"})
    control.require(not (data / "config").exists())
    for name in ("postgresql", "redis"):
        directory = data / name
        control.require(not directory.is_symlink())
        control.require(
            not directory.exists() or (directory.is_dir() and not any(directory.iterdir()))
        )
    values = public_settings(public_file)
    release = control.read_release(root)
    from dotenv import dotenv_values

    public = dotenv_values(public_file, interpolate=False)
    control.require(
        all(
            public.get(name.upper() + "_IMAGE") == image["tag"]
            for name, image in release["images"].items()
        )
    )
    tls = data / "tls"
    control.require(tls.is_dir() and not tls.is_symlink())
    control.require({p.name for p in tls.iterdir()} <= {"server.crt", "server.key", "ca.crt"})
    control.require(not any(p.is_symlink() for p in tls.iterdir()))
    materials = {}
    for name in ("server.crt", "server.key", "ca.crt"):
        path = tls / name
        if path.exists():
            control.require(
                path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 1024**2
            )
            materials[name] = path.read_bytes()
    control.require((tls / "server.key").stat().st_mode & 0o077 == 0)
    control.validate_tls(
        values["hostname"],
        materials["server.crt"],
        materials["server.key"],
        materials.get("ca.crt"),
    )
    config, pg_password, redis_password = environment(control, values)
    bootstrap_password, migration_password = secrets.token_urlsafe(48), secrets.token_urlsafe(48)
    control.require(len({pg_password, bootstrap_password, migration_password}) == 3)
    directory = data / "config"
    directory.mkdir(mode=0o700)
    for name, owner in (
        ("app", 10001),
        ("migration", 10001),
        ("postgres", 999),
        ("postgres/init", 999),
        ("redis", 999),
        ("nginx", 101),
    ):
        (directory / name).mkdir(mode=0o700)
        os.chown(directory / name, owner, owner)
    for name in ("postgresql", "redis"):
        (data / name).mkdir(mode=0o700, exist_ok=True)
        (data / name).chmod(0o700)
        os.chown(data / name, 999, 999)
    files = {
        "app/environment.json": (json.dumps(config), 10001),
        "postgres/password": (bootstrap_password, 999),
        "postgres/init/00-roles.sql": (role_sql(pg_password, migration_password), 999),
        "migration/database_url": (
            f"postgresql+asyncpg://api_migrator:{migration_password}@postgres:5432/bundle",
            10001,
        ),
        "redis/password": (redis_password, 999),
        "redis/users.acl": (f"user default on >{redis_password} ~* &* +@all\n", 999),
        "redis/redis.conf": (
            "bind 0.0.0.0\nprotected-mode yes\nport 6379\ndir /data\n"
            'aclfile /run/bundle/users.acl\nsave ""\nappendonly yes\n'
            "appendfsync everysec\nmaxmemory 64mb\nmaxmemory-policy noeviction\n",
            999,
        ),
        "nginx/nginx.conf": ((root / "nginx.conf").read_bytes(), 101),
        "nginx/mime.types": ((root / "mime.types").read_bytes(), 101),
    }
    if "ca.crt" in materials:
        files["app/ca.crt"] = (materials["ca.crt"], 10001)
    for name, (content, owner) in files.items():
        control.write_new(directory / name, content, owner)
    os.chmod(tls, 0o700)
    os.chown(tls, 101, 101)
    for name in materials:
        os.chmod(tls / name, 0o400)
        os.chown(tls / name, 101, 101)
    control.write_new(tls / "site.conf", "server_name " + values["hostname"] + ";\n", 101)
    print("Production configuration created once; no database migration or administrator created.")


if __name__ == "__main__":
    try:
        prepare()
    except (Exception, KeyboardInterrupt):
        print(
            "Preparation refused; preserve existing files and inspect privately.", file=sys.stderr
        )
        raise SystemExit(1) from None
