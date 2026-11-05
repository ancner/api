"""Confined, explicit bundle provisioning. Run only in the supplied backend tool container."""

import base64
import hashlib
import ipaddress
import json
import os
import re
import secrets
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from runtime import (
    AUTH,
    FIXED,
    FLAGS,
    KEYS,
    TRUSTED_PROXIES,
    TRUSTED_PROXIES_KEY,
    read_private,
    require,
    validate,
)

IMAGES = {
    "backend": "api-platform/backend:",
    "frontend": "api-platform/frontend:",
    "postgres": "api-platform/postgres:",
    "redis": "api-platform/redis:",
}


def read_release(root):
    release = json.loads((root / "release.json").read_text())
    require(set(release) == {"source_commit", "version", "platform", "images"})
    require(re.fullmatch(r"[0-9a-f]{40}", release["source_commit"]))
    require(
        re.fullmatch(
            r"sha-" + release["source_commit"] + r"-p[1-9][0-9]*-j[1-9][0-9]*", release["version"]
        )
    )
    require(release["platform"] == "linux/amd64" and set(release["images"]) == set(IMAGES))
    for name, prefix in IMAGES.items():
        image = release["images"][name]
        require(set(image) == {"tag", "image_id"})
        expected = prefix + release["version"]
        require(image["tag"] == expected)
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", image["image_id"]))
    require(len({v["image_id"] for v in release["images"].values()}) == 4)
    expected = {
        f"{name.upper()}_{kind}={image[field]}"
        for name, image in release["images"].items()
        for kind, field in (("IMAGE", "tag"), ("ID", "image_id"))
    }
    require((root / "release.env").is_file())
    lines = (root / "release.env").read_text().splitlines()
    require(len(lines) == 8 and set(lines) == expected)
    return release


def parameters(values):
    require(set(values) == {"project", "hostname", "address", "port", "features", "state"})
    require(re.fullmatch(r"api-[a-z0-9][a-z0-9-]{0,39}", values["project"]))
    hostname = values["hostname"]
    require(len(hostname) <= 253 and "." in hostname)
    require(
        all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in hostname.split("."))
    )
    address = ipaddress.ip_address(values["address"])
    require(address.is_private and not (address.is_unspecified or address.is_multicast))
    require(type(values["port"]) is int and 1024 <= values["port"] <= 65535)
    require(isinstance(values["features"], list))
    require(set(values["features"]) <= {"data", "claims", "devices", "presence", "tasks"})
    require(len(set(values["features"])) == len(values["features"]))
    require("claims" not in values["features"] or "data" in values["features"])
    require(
        not {"presence", "tasks"}.intersection(values["features"])
        or "devices" in values["features"]
    )
    require(re.fullmatch(r"/[A-Za-z0-9_./-]+", values["state"]))
    require(".." not in values["state"].split("/") and values["state"] != "/")


def write_new(path, data, uid=0):
    require(not path.exists() and not path.is_symlink())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as target:
        target.write(data.encode() if isinstance(data, str) else data)
        target.flush()
        os.fsync(target.fileno())
        os.fchmod(target.fileno(), 0o400)
        os.fchown(target.fileno(), uid, uid)


def generated_environment(values):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = serialization.Encoding.PEM
    kid = "bundle-" + secrets.token_hex(12)
    environment = dict(FIXED, **{TRUSTED_PROXIES_KEY: TRUSTED_PROXIES})
    environment.update(dict.fromkeys(KEYS, ""))
    environment.update({key: "false" for key in FLAGS})
    for feature, key in zip(("data", "claims", "devices", "presence", "tasks"), FLAGS, strict=True):
        environment[key] = "true" if feature in values["features"] else "false"
    pg_password, redis_password = secrets.token_urlsafe(48), secrets.token_urlsafe(48)
    origin = "https://" + values["hostname"] + ":" + str(values["port"])
    environment.update(
        {
            "API_DATABASE_URL": "postgresql+asyncpg://bundle:"
            + quote(pg_password, safe="")
            + "@postgres:5432/bundle",
            "API_REDIS_URL": "redis://default:" + quote(redis_password, safe="") + "@redis:6379/0",
            AUTH[0]: private_key.private_bytes(
                pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ).decode(),
            AUTH[1]: json.dumps(
                {
                    kid: private_key.public_key()
                    .public_bytes(pem, serialization.PublicFormat.SubjectPublicKeyInfo)
                    .decode()
                }
            ),
            AUTH[2]: kid,
            AUTH[3]: "api-bundle:" + values["project"],
            AUTH[4]: "api-platform",
            AUTH[5]: base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
            AUTH[6]: json.dumps([origin]),
        }
    )
    for enabled, key, active in (
        ("data", KEYS[0], KEYS[1]),
        ("data", KEYS[2], KEYS[3]),
        ("tasks", KEYS[4], KEYS[5]),
    ):
        if enabled in values["features"]:
            identity = "bundle-" + secrets.token_hex(12)
            environment[key] = json.dumps(
                {identity: base64.b64encode(secrets.token_bytes(32)).decode()}
            )
            environment[active] = identity
    validate(environment)
    return environment, pg_password, redis_password


def validate_tls(hostname, cert_bytes, key_bytes, ca_bytes):
    cert = x509.load_pem_x509_certificate(cert_bytes)
    private = serialization.load_pem_private_key(key_bytes, password=None)
    require(
        (isinstance(private, rsa.RSAPrivateKey) and private.key_size >= 2048)
        or (isinstance(private, ec.EllipticCurvePrivateKey) and private.key_size >= 256)
    )
    require(cert.not_valid_before_utc <= datetime.now(UTC) < cert.not_valid_after_utc)
    require(
        hostname
        in cert.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value.get_values_for_type(x509.DNSName)
    )
    encoding, fmt = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    require(
        cert.public_key().public_bytes(encoding, fmt)
        == private.public_key().public_bytes(encoding, fmt)
    )
    # Trust is checked by an actual HTTPS request; a matching certificate alone is insufficient.
    if ca_bytes:
        x509.load_pem_x509_certificate(ca_bytes)


def render(root, values, release, ci_volume=None):
    config = json.loads((root / "compose.json").read_text())
    config["name"] = values["project"]
    for network in ("edge", "data"):
        config["networks"][network]["name"] = values["project"] + "-" + network
    for name, service in config["services"].items():
        service["image"] = release["images"]["backend" if name == "ops" else name]["tag"]
        service["pull_policy"] = "never"
        for mount in service.get("volumes", []):
            token = mount["source"]
            if token.startswith("@"):
                subpath = token[1:]
                if ci_volume:
                    mount.update(
                        type="volume",
                        source="configuration",
                        volume={"subpath": subpath, "nocopy": True},
                    )
                    mount.pop("bind", None)
                else:
                    mount["source"] = values["state"] + "/" + subpath
    frontend = config["services"]["frontend"]
    frontend["ports"][0].update(host_ip=values["address"], published=str(values["port"]))
    frontend["networks"] = {"edge": {"aliases": [values["hostname"]]}}
    for name in ("database", "cache"):
        config["volumes"][name]["name"] = values["project"] + "-" + name
    if ci_volume:
        require(ci_volume == values["project"] + "-configuration")
        config["volumes"]["configuration"] = {"external": True, "name": ci_volume}
    return config


def ci_volume(values):
    name = os.environ.get("BUNDLE_CI_CONFIG_VOLUME")
    if name:
        require(os.environ.get("CI") == "true" and os.environ.get("CI_PROJECT_ID") == "4")
        require(os.environ.get("CI_SERVER_HOST") == "git.anid.cn")
        require(values["project"].startswith("api-bundle-ci-"))
        require(name == values["project"] + "-configuration")
    return name


def preflight(root, values, input_root=None):
    parameters(values)
    release = read_release(root)
    input_root = input_root or Path("/input")
    for name in ("server.crt", "server.key", "ca.crt"):
        path = input_root / name
        if path.exists():
            require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= 1024**2)
    cert_bytes = (input_root / "server.crt").read_bytes()
    require((input_root / "server.key").stat().st_mode & 0o077 == 0)
    key_bytes = (input_root / "server.key").read_bytes()
    ca_bytes = (input_root / "ca.crt").read_bytes() if (input_root / "ca.crt").exists() else b""
    validate_tls(values["hostname"], cert_bytes, key_bytes, ca_bytes)
    return release, cert_bytes, key_bytes, ca_bytes


def create(state, root, values, input_root=None):
    release, cert_bytes, key_bytes, ca_bytes = preflight(root, values, input_root)
    require(not state.is_symlink() and state.is_dir())
    require(not any(p.name not in (".lock", "compose.json") for p in state.iterdir()))
    public = state / "compose.json"
    require(not public.is_symlink() and (not public.exists() or public.stat().st_size == 0))
    volume = ci_volume(values)
    environment, pg_password, cache_password = generated_environment(values)
    for directory, uid in (
        ("app", 10001),
        ("postgres", 999),
        ("redis", 999),
        ("tls", 101),
        ("tools", 10001),
        ("nginx", 101),
    ):
        path = state / directory
        path.mkdir(mode=0o700)
        os.chown(path, uid, uid)
    files = {
        "app/environment.json": (json.dumps(environment), 10001),
        "postgres/password": (pg_password, 999),
        "redis/redis.conf": (
            "bind 0.0.0.0\nprotected-mode yes\nport 6379\ndir /data\n"
            'aclfile /run/bundle/users.acl\nsave ""\nappendonly yes\n'
            "appendfsync everysec\nmaxmemory 64mb\nmaxmemory-policy noeviction\n",
            999,
        ),
        "redis/users.acl": (f"user default on >{cache_password} ~* &* +@all\n", 999),
        "tls/server.crt": (cert_bytes, 101),
        "tls/server.key": (key_bytes, 101),
        "tls/site.conf": ("server_name " + values["hostname"] + ";\n", 101),
        "tools/runtime.py": ((root / "runtime.py").read_bytes(), 10001),
        "nginx/nginx.conf": ((root / "nginx.conf").read_bytes(), 101),
        "nginx/mime.types": ((root / "mime.types").read_bytes(), 101),
    }
    if ca_bytes:
        files["app/ca.crt"] = (ca_bytes, 10001)
    for name, (data, uid) in files.items():
        write_new(state / name, data, uid)
    metadata = {
        "parameters": values,
        "release": release,
        "phase": "configured",
        "files": {
            name: hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()
            for name, (data, _) in files.items()
        },
    }
    write_new(state / "control.json", json.dumps(metadata))
    return render(root, values, release, volume)


def check(state, root, ready=False):
    metadata = json.loads(read_private(state / "control.json"))
    parameters(metadata["parameters"])
    require(metadata["release"] == read_release(root))
    require(metadata["phase"] in (("ready",) if ready else ("configured", "ready")))
    for name, digest in metadata["files"].items():
        require(re.fullmatch(r"(?:app|postgres|redis|tls|tools|nginx)/[a-z_.]+", name))
        require(not (state / name).parent.is_symlink())
        require(
            hashlib.sha256(read_private(state / name, (0, 101, 999, 10001))).hexdigest() == digest
        )
    validate(json.loads(read_private(state / "app/environment.json")))
    return metadata


def copy_state(source, destination, root, target=None):
    """Copy a checked stopped state; never generate keys or adopt an existing target."""
    require(os.name == "posix" and os.geteuid() == 0)
    require(source.is_dir() and not source.is_symlink() and not (source / ".lock").exists())
    require(source.is_absolute() and source.resolve() == source)
    require(source.stat().st_mode & 0o077 == 0)
    metadata = check(source, root, ready=True)
    owners = {"app": 10001, "postgres": 999, "redis": 999, "tls": 101, "tools": 10001, "nginx": 101}
    expected = {
        "app/environment.json",
        "postgres/password",
        "redis/redis.conf",
        "redis/users.acl",
        "tls/server.crt",
        "tls/server.key",
        "tls/site.conf",
        "tools/runtime.py",
        "nginx/nginx.conf",
        "nginx/mime.types",
    }
    if "app/ca.crt" in metadata["files"]:
        expected.add("app/ca.crt")
    require(set(metadata["files"]) == expected)
    require({p.name for p in source.iterdir()} <= set(owners) | {"control.json", "compose.json"})
    values = dict(metadata["parameters"])
    if target is not None:
        require(set(target) == {"project", "state"})
        require(target["project"] != values["project"] and target["state"] != values["state"])
        values.update(target)
        parameters(values)
    # All validation, including exact inventory and TLS, precedes destination creation.
    content = {}
    for directory, uid in owners.items():
        parent = source / directory
        require(parent.is_dir() and not parent.is_symlink() and parent.stat().st_mode & 0o077 == 0)
        require(
            {directory + "/" + p.name for p in parent.iterdir()}
            == {name for name in expected if name.startswith(directory + "/")}
        )
        for name in sorted(expected):
            if name.startswith(directory + "/"):
                require((source / name).stat().st_uid == uid)
                content[name] = read_private(source / name, (uid,))
    validate_tls(
        values["hostname"],
        content["tls/server.crt"],
        content["tls/server.key"],
        content.get("app/ca.crt"),
    )
    require(not destination.exists() and not destination.is_symlink())
    require(destination.parent.is_dir() and not destination.parent.is_symlink())
    require(destination.is_absolute() and destination.parent.resolve() == destination.parent)
    require(destination.parent.stat().st_mode & 0o077 == 0)
    destination.mkdir(mode=0o700)
    for directory, uid in owners.items():
        (destination / directory).mkdir(mode=0o700)
        os.chown(destination / directory, uid, uid)
    for name, value in content.items():
        write_new(destination / name, value, owners[name.split("/")[0]])
    metadata["parameters"] = values
    write_new(destination / "control.json", json.dumps(metadata))
    topology = render(root, values, metadata["release"])
    write_new(destination / "compose.json", json.dumps(topology))
    check(destination, root, ready=True)


def main(args):
    require(
        len(args) == 1
        and args[0]
        in (
            "preflight",
            "create",
            "check",
            "ready",
            "project",
            "mark-ready",
            "render",
            "backup-state",
            "restore-state",
        )
    )
    action = args[0]
    state, root = Path("/state"), Path("/bundle")
    if action in ("backup-state", "restore-state"):
        if action == "backup-state":
            copy_state(state, Path("/backup/state"), root)
        else:
            copy_state(Path("/backup/state"), Path("/target/state"), root, json.load(sys.stdin))
        print("Bundle stopped configuration copy verified; original secrets preserved.")
        return
    if action == "preflight":
        preflight(root, json.load(sys.stdin))
        print("Bundle public configuration and TLS preflight passed.")
        return
    if action == "create":
        print(json.dumps(create(state, root, json.load(sys.stdin))))
        return
    metadata = check(state, root, action == "ready")
    require(metadata["parameters"]["state"] == os.environ.get("BUNDLE_STATE"))
    if action == "project":
        print(metadata["parameters"]["project"])
    elif action == "mark-ready":
        require(metadata["phase"] == "configured")
        metadata["phase"] = "ready"
        write_new(state / "control.next", json.dumps(metadata))
        os.replace(state / "control.next", state / "control.json")
    elif action == "render":
        print(
            json.dumps(
                render(
                    root,
                    metadata["parameters"],
                    metadata["release"],
                    ci_volume(metadata["parameters"]),
                )
            )
        )


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (Exception, KeyboardInterrupt):
        print(
            "Bundle provisioning rejected; values suppressed; preserve partial state.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
