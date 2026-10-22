"""Disposable Linux PTY controller for the exact delivered apictl, not an installer shortcut."""

import asyncio
import hashlib
import json
import os
import pty
import runpy
import secrets
import select
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path


def require(condition):
    if not condition:
        raise ValueError("Bundle installer check rejected; values suppressed")


def guard():
    require(os.environ.get("CI") == "true" and os.environ.get("CI_PROJECT_ID") == "4")
    require(os.environ.get("CI_SERVER_HOST") == "git.anid.cn")
    require(os.environ.get("BUNDLE_PROJECT", "").startswith("api-bundle-install-ci-"))
    require(
        os.environ.get("DOCKER_TLS_VERIFY") == "1"
        and os.environ.get("DOCKER_HOST") == "tcp://docker:2376"
    )


def prepare():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    root = Path("/materials")
    require(not any(root.iterdir()))
    for name in ("tls", "credentials"):
        (root / name).mkdir(mode=0o700)
    pem = serialization.Encoding.PEM
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Disposable bundle CI CA")])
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
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "trial.test")]))
        .issuer_name(name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("trial.test")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    password = secrets.token_urlsafe(48)
    while "trial" in password.casefold() or "api" in password.casefold():
        password = secrets.token_urlsafe(48)
    materials = {
        "tls/server.crt": cert.public_bytes(pem),
        "tls/ca.crt": ca.public_bytes(pem),
        "tls/server.key": server_key.private_bytes(
            pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
        "credentials/admin.json": json.dumps(
            dict(username="trial_admin", password=password)
        ).encode(),
        "credentials/receipt.json": b"{}",
    }
    for name, value in materials.items():
        fd = os.open(root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
        with os.fdopen(fd, "wb") as target:
            target.write(value)


def drive(command, answers, password):
    child, master = pty.fork()
    if child == 0:
        try:
            os.execvpe(command[0], command, dict(os.environ))
        except Exception:
            os._exit(127)
    buffer, cursor, step = b"", 0, 0
    end = time.monotonic() + 480
    status = None
    try:
        while time.monotonic() < end:
            readable, _, _ = select.select([master], [], [], 1)
            if readable:
                try:
                    data = os.read(master, 16384)
                except OSError:
                    data = b""
                buffer += data
                require(len(buffer) <= 2 * 1024**2 and password.encode() not in buffer)
                while step < len(answers):
                    prompt, answer = answers[step]
                    index = buffer.find(prompt.encode(), cursor)
                    if index < 0:
                        break
                    cursor = index + len(prompt)
                    os.write(master, answer.encode() + b"\n")
                    step += 1
            finished, candidate = os.waitpid(child, os.WNOHANG)
            if finished:
                status = candidate
                while select.select([master], [], [], 0)[0]:
                    try:
                        tail = os.read(master, 16384)
                    except OSError:
                        break
                    if not tail:
                        break
                    buffer += tail
                require(len(buffer) <= 2 * 1024**2 and password.encode() not in buffer)
                break
        if status is None or os.waitstatus_to_exitcode(status) != 0:
            print(
                "Bundle installer fixed diagnostic: "
                + json.dumps(
                    {
                        "prompts_completed": step,
                        "exit_code": None if status is None else os.waitstatus_to_exitcode(status),
                        "permission_error": b"Permission denied" in buffer,
                        "tls_error": b"certificate" in buffer,
                        "endpoint_error": b"Cannot connect" in buffer,
                        "configuration_rejected": b"Bundle provisioning rejected" in buffer,
                    }
                )
            )
        require(status is not None and os.waitstatus_to_exitcode(status) == 0)
        require(step == len(answers))
    finally:
        if status is None:
            try:
                os.killpg(child, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(child, 0)
        os.close(master)
    print("Bundle actual installer initialization and hidden password terminal check passed.")


def run():
    project = os.environ["BUNDLE_PROJECT"]
    root = Path(os.environ["BUNDLE_PACKAGE_ROOT"])
    parent = Path(os.environ["BUNDLE_STATE_PARENT"])
    materials = Path(os.environ["BUNDLE_MATERIALS_ROOT"])
    state = parent / "state"
    require(root.is_dir() and parent.is_dir() and not state.exists())
    account = json.loads((materials / "credentials/admin.json").read_bytes())
    answers = [
        ("Confirm NEW: ", "NEW"),
        ("Project (api-...): ", project),
        ("HTTPS hostname: ", "trial.test"),
        ("Private bind address: ", "127.0.0.1"),
        ("HTTPS port (1024-65535): ", "8443"),
        (
            "Features (comma-separated data,claims,devices,presence,tasks; blank means none): ",
            "data, claims, devices, presence, tasks",
        ),
        ("Full certificate chain absolute file: ", str(materials / "tls/server.crt")),
        ("TLS private key absolute file: ", str(materials / "tls/server.key")),
        ("CA bundle absolute file (blank for system trust): ", str(materials / "tls/ca.crt")),
        ("Administrator username: ", account["username"]),
        ("Display name: ", "Bundle CI"),
        ("Password: ", account["password"]),
        ("Confirm password: ", account["password"]),
    ]
    drive(["sh", str(root / "apictl"), "init", str(state)], answers, account["password"])
    names = (
        subprocess.check_output(
            [
                "docker",
                "ps",
                "-q",
                "--filter",
                "label=com.docker.compose.project=" + project,
            ],
            timeout=30,
        )
        .decode()
        .splitlines()
    )
    require(len(names) == 4)
    details = json.loads(subprocess.check_output(["docker", "inspect", *names], timeout=30))
    services = {v["Config"]["Labels"]["com.docker.compose.service"]: v for v in details}
    require(set(services) == {"backend", "frontend", "postgres", "redis"})
    for name, container in services.items():
        if name != "frontend":
            require(not container["HostConfig"]["PortBindings"])
        if name in ("backend", "frontend"):
            require(container["HostConfig"]["ReadonlyRootfs"])
            require(
                container["Config"]["User"] == ("10001:10001" if name == "backend" else "101:101")
            )
    require(len(services["frontend"]["NetworkSettings"]["Networks"]) == 1)
    print(
        "Bundle actual project isolation, non-root users and internal-only dependency ports passed."
    )

    def quiet(command, phase, timeout=240):
        result = subprocess.run(command, capture_output=True, check=False, timeout=timeout)
        require(account["password"].encode() not in result.stdout + result.stderr)
        require(result.returncode == 0)
        print("Bundle actual installer phase passed: " + phase)

    for network in ("edge", "data"):
        quiet(
            [
                "docker",
                "network",
                "connect",
                project + "-" + network,
                os.environ["BUNDLE_CONTROLLER_NAME"],
            ],
            "client-network-" + network,
        )
    sys.path.insert(0, str(root))
    runtime = runpy.run_path(str(root / "runtime.py"), run_name="library")
    runtime["load"](state / "app/environment.json")

    async def versions():
        import sqlalchemy as sa

        from api_platform.bootstrap.resources import open_resources
        from api_platform.bootstrap.settings import Settings

        async with open_resources(Settings()) as resources:
            async with resources.sessions() as session:
                version = await session.scalar(sa.text("SHOW server_version"))
                require(version.split()[0] == "17.11")
            require((await resources.redis.info("server"))["redis_version"] == "7.4.7")

    asyncio.run(versions())
    print("Bundle running PostgreSQL 17.11 and Redis 7.4.7 versions authenticated and verified.")
    original = runpy.run_path("/trial-fixture.py", run_name="library")
    asyncio.run(original["dependencies"](False))
    original["probe"](False)
    before = hashlib.sha256((state / "app/environment.json").read_bytes()).digest()
    private = state / "app/environment.json"
    private.rename(state / "app/unavailable.json")
    try:
        denied = subprocess.run(
            ["sh", str(root / "apictl"), "start", str(state)],
            capture_output=True,
            timeout=120,
            check=False,
        )
        require(denied.returncode != 0 and not private.exists())
        require(account["password"].encode() not in denied.stdout + denied.stderr)
    finally:
        (state / "app/unavailable.json").rename(private)
    print("Bundle actual missing-secret refusal preserved existing platform state.")
    for action in ("check", "stop", "start", "check"):
        quiet(["sh", str(root / "apictl"), action, str(state)], action)
    require(hashlib.sha256((state / "app/environment.json").read_bytes()).digest() == before)
    asyncio.run(original["dependencies"](True))
    original["probe"](True)
    print("Bundle exact delivered bytes, no-pull lifecycle and original encrypted receipt passed.")
    recovery = runpy.run_path("/bundle-recovery-probe.py", run_name="library")
    recovery["run"](project, root, parent, state, os.environ["BUNDLE_CONTROLLER_NAME"])


if __name__ == "__main__":
    try:
        guard()
        action = sys.argv[1:]
        require(action in (["prepare"], ["run"]))
        prepare() if action == ["prepare"] else run()
    except (Exception, KeyboardInterrupt):
        import traceback

        line = traceback.extract_tb(sys.exc_info()[2])[-1].lineno
        print(
            f"Bundle real installer check failed; line={line}; output suppressed.", file=sys.stderr
        )
        raise SystemExit(1) from None
