"""Same-version stopped recovery rehearsal; private materials never become artifacts."""

import asyncio
import hashlib
import http.cookiejar
import json
import os
import secrets
import ssl
import subprocess
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4


def require(value):
    if not value:
        raise ValueError("Bundle recovery rejected; values suppressed")


def fixed_diagnostic(phase, returncode, stderr):
    require(
        phase
        in {
            "source-stop",
            "source-postgres",
            "database.dump",
            "roles.sql",
            "source-postgres-stop",
            "operation",
            "restore-sql",
        }
    )
    text = stderr.lower()
    return dict(
        phase=phase,
        exit_code=returncode,
        categories={
            name: pattern in text
            for name, pattern in {
                "flag": b"unknown flag",
                "option": b"unrecognized option",
                "permission": b"permission denied",
                "authentication": b"authentication failed",
                "missing_file": b"no such file",
                "stopped": b"not running",
                "connection": b"connection refused",
                "readonly": b"read-only file system",
                "exists": b"already exists",
                "dns": b"could not translate host name",
                "dependency": b"dependency",
                "disabled": b"disabled",
                "exited": b"exited",
                "unhealthy": b"unhealthy",
                "network": b"network",
                "mount": b"mount",
                "label": b"label",
                "runtime": b"oci runtime",
                "tty": b"tty",
            }.items()
        },
    )


def postgres_ready(records, project, image_id):
    require(len(records) == 1)
    item = records[0]
    require(item["Config"]["Labels"]["com.docker.compose.project"] == project)
    require(item["Config"]["Labels"]["com.docker.compose.service"] == "postgres")
    require(item["Image"] == image_id)
    state = item["State"]
    return (
        state["Running"]
        and state["Status"] == "running"
        and state.get("Health", {}).get("Status") == "healthy"
    )


class Client:
    def __init__(self, account):
        self.account = account
        self.csrf = self.token = None
        self.step = 0
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            urllib.request.HTTPSHandler(
                context=ssl.create_default_context(cafile="/ci/tls/ca.crt")
            ),
        )

    def request(self, path, method="GET", data=None, expected=200, cookie=False, token=None):
        self.step += 1
        headers = {"Content-Type": "application/json", "Origin": "https://trial.test:8443"}
        if path == "/auth/context":
            headers["X-CSRF-Bootstrap"] = "1"
        if self.csrf:
            headers["X-CSRF-Token"] = self.csrf
        if not cookie and (token or self.token):
            headers["Authorization"] = "Bearer " + (token or self.token)
        request = urllib.request.Request(
            "https://trial.test:8443/api/v1" + path,
            None if data is None else json.dumps(data).encode(),
            headers,
            method=method,
        )
        try:
            response = self.opener.open(request, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            if response.status != expected:
                print(
                    f"Bundle recovery HTTP rejected: step={self.step}; "
                    f"expected={expected}; actual={response.status}"
                )
            require(response.status == expected and response.headers["Cache-Control"] == "no-store")
            return json.load(response)["data"]

    def login(self):
        self.csrf = self.request("/auth/context", "POST", {}, cookie=True)["csrf_token"]
        reply = self.request("/auth/login", "POST", self.account, cookie=True)
        self.token, self.csrf = reply["access_token"], reply["csrf_token"]

    def refresh(self):
        # Refresh rotates the access/refresh credentials, not the session CSRF token.
        self.token = self.request("/auth/refresh", "POST", {}, cookie=True)["access_token"]


async def snapshot():
    import runtime

    return await runtime.snapshot()


def verify_files(backup):
    manifest = json.loads((backup / "checksums.json").read_bytes())
    actual = {
        str(p.relative_to(backup)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in backup.rglob("*")
        if p.is_file() and p.name != "checksums.json"
    }
    require(manifest == actual)


def run(project, root, parent, state, controller):
    import control

    os.umask(0o077)
    account = json.loads(Path("/ci/credentials/admin.json").read_bytes())
    client, revoked = Client(account), Client(account)
    revoked.login()
    revoked.request("/auth/logout", "POST", {}, cookie=True)
    revoked.request("/me", expected=401)
    client.login()
    from api_platform.bootstrap.auth_settings import AuthSettings
    from api_platform.bootstrap.settings import Settings

    verifier = AuthSettings(environment=Settings().environment).access_tokens()
    active_identity = verifier.verify(client.token)
    client.request("/auth/reauthenticate", "POST", {"password": account["password"]})
    device = client.request(
        "/devices", "POST", {"code": "recovery_device", "name": "Recovery CI"}, 201
    )
    token = client.request(
        f"/users/{device['id']}/tokens",
        "POST",
        {
            "name": "recovery",
            "scopes": ["task.read", "task.payload.read", "task.pull", "task.execute"],
        },
        201,
    )["token"]
    payload = {"secret": secrets.token_urlsafe(32)}
    task = client.request(
        "/device-tasks",
        "POST",
        {
            "task_id": str(uuid4()),
            "device_id": device["id"],
            "task_type": "recovery_work",
            "task_version": 1,
            "timeout_seconds": 300,
            "input": payload,
        },
        201,
    )
    pull_id = str(uuid4())
    pulled = client.request("/device-task-pulls", "POST", {"pull_id": pull_id}, 201, token=token)
    before_task = client.request("/device-tasks/" + task["id"])
    require(before_task["delivery_id"] is not None and pulled)
    print("Bundle recovery existing HTTP task delivery and active/revoked sessions prepared.")

    def command(args, source=None, output=None, failure=False, phase="operation", timeout=240):
        result = subprocess.run(
            args,
            input=source,
            stdout=output or subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
        require(account["password"].encode() not in result.stderr)
        valid = (result.returncode != 0) if failure else (result.returncode == 0)
        if not valid:
            print(
                "Bundle recovery fixed diagnostic: "
                + json.dumps(fixed_diagnostic(phase, result.returncode, result.stderr))
            )
        require(valid)
        return result.stdout

    def compose(owner, location, *args, **kwargs):
        return command(
            [
                "docker",
                "compose",
                "-p",
                owner,
                "--project-directory",
                str(location),
                "-f",
                str(location / "compose.json"),
                *args,
            ],
            **kwargs,
        )

    release = control.read_release(root)

    def start_postgres(owner, location):
        compose(owner, location, "up", "-d", "--no-deps", "postgres", phase="source-postgres")
        identifier = compose(owner, location, "ps", "-a", "-q", "postgres").decode().strip()
        require(identifier and all(c in "0123456789abcdef" for c in identifier))
        details = json.loads(command(["docker", "inspect", identifier], timeout=10))
        try:
            postgres_ready(details, owner, release["images"]["postgres"]["image_id"])
        except ValueError:
            item = details[0] if len(details) == 1 else {}
            labels = item.get("Config", {}).get("Labels", {})
            print(
                "Bundle PG identity rejected: "
                + json.dumps(
                    dict(
                        count=len(details),
                        project_matches=labels.get("com.docker.compose.project") == owner,
                        service_matches=labels.get("com.docker.compose.service") == "postgres",
                        image_matches=item.get("Image")
                        == release["images"]["postgres"]["image_id"],
                    )
                )
            )
            raise
        command(["docker", "start", identifier], phase="source-postgres")
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            details = json.loads(command(["docker", "inspect", identifier], timeout=10))
            if postgres_ready(details, owner, release["images"]["postgres"]["image_id"]):
                print("Bundle exact PG container image, project and health verified.")
                return
            time.sleep(1)
        state = details[0]["State"]
        print(
            "Bundle PG health deadline exceeded: "
            + json.dumps(
                dict(
                    running=bool(state["Running"]),
                    oom=bool(state["OOMKilled"]),
                    exit_code=state["ExitCode"],
                    health=state.get("Health", {}).get("Status")
                    in ("healthy", "starting", "unhealthy"),
                )
            )
        )
        require(False)

    backup = parent / "backup"
    backup.mkdir(mode=0o700)
    # Exact native stop, then PG only for an authenticated consistent dump; no app writers.
    command(["sh", str(root / "apictl"), "stop", str(state)], phase="source-stop")
    start_postgres(project, state)
    require(
        command(
            [
                "docker",
                "ps",
                "--filter",
                "label=com.docker.compose.project=" + project,
                "--format",
                '{{.Label "com.docker.compose.service"}}',
            ]
        ).strip()
        == b"postgres"
    )
    before = asyncio.run(snapshot())
    pg = 'export PGPASSWORD="$(cat /run/bundle/password)"; exec '
    for filename, program in (
        (
            "database.dump",
            "pg_dump -h 127.0.0.1 -U bundle -d bundle -Fc --no-owner --no-privileges",
        ),
        ("roles.sql", "pg_dumpall -h 127.0.0.1 -U bundle --roles-only --no-role-passwords"),
    ):
        with (backup / filename).open("xb") as output:
            compose(
                project,
                state,
                "exec",
                "-T",
                "postgres",
                "sh",
                "-ec",
                pg + program,
                output=output,
                phase=filename,
            )
    compose(project, state, "stop", "--timeout", "30", "postgres", phase="source-postgres-stop")
    control.copy_state(state, backup / "state", root)
    backend, redis = (release["images"][k]["tag"] for k in ("backend", "redis"))
    with (backup / "cache.tar").open("xb") as output:
        command(
            [
                "docker",
                "run",
                "--rm",
                "--pull",
                "never",
                "--network",
                "none",
                "--log-driver",
                "none",
                "--read-only",
                "-v",
                project + "-cache:/cache:ro",
                "--entrypoint",
                "tar",
                redis,
                "-cpf",
                "-",
                "-C",
                "/cache",
                ".",
            ],
            output=output,
        )
    with tarfile.open(backup / "cache.tar") as archive:
        for item in archive:
            require(
                (item.isdir() or item.isfile())
                and not Path(item.name).is_absolute()
                and ".." not in Path(item.name).parts
            )
    checksums = {
        str(p.relative_to(backup)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in backup.rglob("*")
        if p.is_file()
    }
    (backup / "checksums.json").write_text(json.dumps(checksums))
    verify_files(backup)
    command(["sh", str(root / "apictl"), "start", str(backup / "state")], failure=True)
    verify_files(backup)
    print("Bundle archived configuration activation refused before any source restart.")
    print(
        "Bundle recovery stopped authenticated PG dump, role metadata, "
        "Redis AOF and all keys backed up."
    )

    restore_parent = parent / "restore-target"
    restore_parent.mkdir(mode=0o700)
    target, restored = project + "-restore", restore_parent / "state"
    params = dict(project=target, state=str(restored))
    command(
        [
            "docker",
            "create",
            "--name",
            target + "-init-guard",
            "--pull",
            "never",
            "--network",
            "none",
            "--read-only",
            "--label",
            "com.docker.compose.project=",
            "--label",
            "com.docker.compose.service=__bundle_restore_guard",
            "--entrypoint",
            "python",
            backend,
            "-c",
            "raise SystemExit(0)",
        ]
    )
    require(
        not command(
            ["docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=" + target]
        ).strip()
    )
    # Fail before mutation on checksum drift, missing keys, and an existing target.
    original = (backup / "checksums.json").read_bytes()
    (backup / "checksums.json").write_text("{}")
    try:
        try:
            verify_files(backup)
        except ValueError:
            pass
        else:
            require(False)
    finally:
        (backup / "checksums.json").write_bytes(original)
    key = backup / "state/app/environment.json"
    key.rename(key.with_name("missing.json"))
    try:
        try:
            control.copy_state(backup / "state", restored, root, params)
        except (ValueError, OSError):
            pass
        else:
            require(False)
        require(not restored.exists())
    finally:
        key.with_name("missing.json").rename(key)
    verify_files(backup)
    control.copy_state(backup / "state", restored, root, params)
    try:
        control.copy_state(backup / "state", restored, root, params)
    except ValueError:
        pass
    else:
        require(False)
    for name in control.check(state, root, True)["files"]:
        require((state / name).read_bytes() == (restored / name).read_bytes())
    for suffix in ("database", "cache"):
        command(["docker", "volume", "inspect", target + "-" + suffix], failure=True)
    command(
        [
            "docker",
            "volume",
            "create",
            "--label",
            "com.docker.compose.project=" + target,
            target + "-cache",
        ]
    )
    command(
        [
            "docker",
            "run",
            "--rm",
            "--pull",
            "never",
            "--network",
            "none",
            "--log-driver",
            "none",
            "--read-only",
            "--user",
            "0:0",
            "-v",
            target + "-cache:/cache",
            "--entrypoint",
            "python",
            backend,
            "-c",
            'import os; assert not os.listdir("/cache"); os.chown("/cache",999,999)',
        ]
    )
    with (backup / "cache.tar").open("rb") as source:
        # Popen stdin is a file, so cache bytes never pass through logs or application env.
        result = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "--pull",
                "never",
                "--network",
                "none",
                "--log-driver",
                "none",
                "--read-only",
                "--user",
                "0:0",
                "-v",
                target + "-cache:/cache",
                "--entrypoint",
                "tar",
                redis,
                "-xpf",
                "-",
                "-C",
                "/cache",
            ],
            stdin=source,
            capture_output=True,
            timeout=120,
            check=False,
        )
        require(result.returncode == 0)
    start_postgres(target, restored)
    # SQL must be empty before restore; no migration/seed is allowed on this target.
    empty = compose(
        target,
        restored,
        "exec",
        "-T",
        "postgres",
        "sh",
        "-ec",
        pg
        + "psql -h 127.0.0.1 -U bundle -d bundle -Atc "
        + "\"SELECT count(*) FROM pg_tables WHERE schemaname='public'\"",
    )
    require(empty.strip() == b"0")
    with (backup / "database.dump").open("rb") as source:
        result = subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                target,
                "--project-directory",
                str(restored),
                "-f",
                str(restored / "compose.json"),
                "exec",
                "-T",
                "postgres",
                "sh",
                "-ec",
                pg
                + "pg_restore -h 127.0.0.1 -U bundle -d bundle --no-owner --no-privileges "
                + "--exit-on-error --single-transaction",
            ],
            stdin=source,
            capture_output=True,
            timeout=120,
            check=False,
        )
        require(result.returncode == 0)
    for network in ("edge", "data"):
        command(["docker", "network", "disconnect", project + "-" + network, controller])
    command(["docker", "network", "connect", target + "-data", controller])
    require(asyncio.run(snapshot()) == before)
    print(
        "Bundle recovery all original SQL table hashes and counts match before application startup."
    )
    command(["sh", str(root / "apictl"), "start", str(restored)])
    command(["docker", "network", "connect", target + "-edge", controller])
    client.refresh()
    restored_identity = verifier.verify(client.token)
    require(
        restored_identity.user_id == active_identity.user_id
        and restored_identity.session_id == active_identity.session_id
    )
    client.request("/me")
    verifier.verify(revoked.token)  # Still signature/time valid: rejection must reflect revocation.
    revoked.request("/me", expected=401)
    after_task = client.request("/device-tasks/" + task["id"])
    for field in ("id", "device_id", "delivery_id", "revision", "status"):
        require(after_task[field] == before_task[field])
    require(
        client.request("/device-tasks/" + task["id"] + "/payload?kind=input")["payload"] == payload
    )
    require(client.request("/device-task-pulls/" + pull_id, token=token) == pulled)
    old = __import__("runpy").run_path("/trial-fixture.py", run_name="library")
    asyncio.run(old["dependencies"](True))
    old["probe"](True)
    source_ids = (
        command(["docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=" + project])
        .decode()
        .splitlines()
    )
    require(source_ids)
    require(
        all(
            not item["State"]["Running"]
            for item in json.loads(
                subprocess.check_output(["docker", "inspect", *source_ids], timeout=30)
            )
        )
    )
    verify_files(backup)
    command(["docker", "rm", target + "-init-guard"])
    print(
        "Bundle recovery original permanent receipt, encrypted task delivery, "
        "active refresh and revoked session passed; source remains stopped."
    )
