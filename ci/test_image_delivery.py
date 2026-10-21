"""ADR-031 guards, streaming secret checks and failure protocol tests (stdlib only)."""

import base64
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path


def require(condition):
    if not condition:
        raise ValueError("Image delivery guard rejected input; values suppressed")


def context(env):
    require(__debug__)
    for key, value in {
        "CI": "true",
        "CI_PROJECT_ID": "4",
        "CI_PROJECT_PATH": "ancner/api",
        "CI_SERVER_HOST": "git.anid.cn",
        "CI_JOB_NAME": "image_delivery",
        "CI_COMMIT_BRANCH": "main",
        "CI_COMMIT_REF_PROTECTED": "true",
    }.items():
        require(env.get(key) == value)
    require(env.get("CI_PIPELINE_SOURCE") in {"push", "web"})
    require(re.fullmatch(r"[0-9a-f]{40}", env.get("CI_COMMIT_SHA", "")) is not None)
    for key in ("CI_PIPELINE_ID", "CI_JOB_ID"):
        require(re.fullmatch(r"[1-9][0-9]*", env.get(key, "")) is not None)
    registry = env.get("CI_REGISTRY", "")
    require(
        re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?(?::[0-9]{1,5})?", registry)
        is not None
    )
    if ":" in registry:
        require(1 <= int(registry.rsplit(":", 1)[1]) <= 65535)
    require(env.get("CI_REGISTRY_IMAGE") == registry + "/ancner/api")
    version = f"sha-{env['CI_COMMIT_SHA']}-p{env['CI_PIPELINE_ID']}-j{env['CI_JOB_ID']}"
    return {
        "schema_version": 1,
        "status": "complete",
        "source_commit": env["CI_COMMIT_SHA"],
        "pipeline_id": int(env["CI_PIPELINE_ID"]),
        "job_id": int(env["CI_JOB_ID"]),
        "platform": "linux/amd64",
        "version": version,
    }


def manifest(env):
    result = context(env)
    result["images"] = {}
    for service in ("backend", "frontend"):
        image_id = env.get(f"IMAGE_DELIVERY_{service.upper()}_ID", "")
        reference = env.get(f"IMAGE_DELIVERY_{service.upper()}_DIGEST", "")
        repository = env["CI_REGISTRY_IMAGE"] + "/" + service
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) is not None)
        require(reference.startswith(repository + "@"))
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", reference[len(repository) + 1 :]) is not None)
        result["images"][service] = {
            "tag": repository + ":" + result["version"],
            "reference": reference,
            "image_id": image_id,
        }
    require(result["images"]["backend"]["image_id"] != result["images"]["frontend"]["image_id"])
    return result


def scan_bytes(stream, needles):
    overlap = max(map(len, needles)) - 1
    tail = b""
    while chunk := stream.read(65536):
        data = tail + chunk
        require(not any(needle in data for needle in needles))
        tail = data[-overlap:] if overlap else b""


def scan_archive(source, env):
    values = [
        env.get("API_AUTH_JWT_PRIVATE_KEY", ""),
        env.get("API_AUTH_CSRF_KEY", ""),
        env.get("CI_REGISTRY_PASSWORD", ""),
    ]
    require(all(len(value) >= 20 for value in values))
    needles = [
        raw for value in values for raw in (value.encode(), json.dumps(value)[1:-1].encode())
    ]
    if env.get("CI_REGISTRY_USER"):
        needles.append(base64.b64encode(f"{env['CI_REGISTRY_USER']}:{values[2]}".encode()))
    files = set()
    saved_manifest = None
    with tarfile.open(fileobj=source, mode="r|*") as archive:
        for member in archive:
            require(not any(needle in member.name.encode() for needle in needles))
            if member.isdir():
                continue
            require(member.isfile() and member.name not in files)
            files.add(member.name)
            stream = archive.extractfile(member)
            require(stream is not None)
            if member.name == "manifest.json":
                require(member.size < 131072)
                data = stream.read()
                scan_bytes(io.BytesIO(data), needles)
                saved_manifest = json.loads(data)
            else:
                scan_bytes(stream, needles)
    # Consume tar padding as well so a successful reader cannot SIGPIPE docker save.
    while source.read(65536):
        pass
    require(isinstance(saved_manifest, list) and len(saved_manifest) == 2)
    for image in saved_manifest:
        require(isinstance(image, dict) and image.get("Config") in files)
        require(isinstance(image.get("Layers"), list) and len(image["Layers"]) > 0)
        require(all(layer in files for layer in image["Layers"]))
    # Detect producer truncation even if the tar stream happened to end cleanly.
    require(len(files) >= 4)


def fixture_env():
    return {
        "CI": "true",
        "CI_PROJECT_ID": "4",
        "CI_PROJECT_PATH": "ancner/api",
        "CI_SERVER_HOST": "git.anid.cn",
        "CI_JOB_NAME": "image_delivery",
        "CI_COMMIT_BRANCH": "main",
        "CI_COMMIT_REF_PROTECTED": "true",
        "CI_PIPELINE_SOURCE": "push",
        "CI_COMMIT_SHA": "c" * 40,
        "CI_PIPELINE_ID": "500",
        "CI_JOB_ID": "900",
        "CI_REGISTRY": "registry.example.test:5050",
        "CI_REGISTRY_IMAGE": "registry.example.test:5050/ancner/api",
        "CI_REGISTRY_USER": "fixture-user",
        "CI_REGISTRY_PASSWORD": "synthetic-registry-password-never-report",
        "IMAGE_DELIVERY_BACKEND_ID": "sha256:" + "a" * 64,
        "IMAGE_DELIVERY_FRONTEND_ID": "sha256:" + "b" * 64,
        "IMAGE_DELIVERY_BACKEND_DIGEST": "registry.example.test:5050/ancner/api/backend@sha256:"
        + "d" * 64,
        "IMAGE_DELIVERY_FRONTEND_DIGEST": "registry.example.test:5050/ancner/api/frontend@sha256:"
        + "e" * 64,
    }


def archive_fixture(secret=b"safe"):
    output = io.BytesIO()
    saved = [
        {"Config": "backend.json", "Layers": ["layer.tar"]},
        {"Config": "frontend.json", "Layers": ["layer.tar"]},
    ]
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name, data in {
            "backend.json": b"{}",
            "frontend.json": b"{}",
            "layer.tar": b"x" * 65530 + secret,
            "manifest.json": json.dumps(saved).encode(),
        }.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    output.seek(0)
    return output


class DeliveryTests(unittest.TestCase):
    def test_context_binds_protected_main_project_and_valid_unique_version(self):
        env = fixture_env()
        self.assertTrue(context(env)["version"].endswith("-p500-j900"))
        changed = dict(env, CI_JOB_ID="901")
        self.assertNotEqual(context(env)["version"], context(changed)["version"])
        self.assertEqual(context(dict(env, CI_PIPELINE_SOURCE="web"))["platform"], "linux/amd64")

    def test_rejects_scope_target_and_version_mutations_without_values(self):
        for key, value in {
            "CI": "false",
            "CI_PROJECT_ID": "5",
            "CI_PROJECT_PATH": "other/project",
            "CI_SERVER_HOST": "other.invalid",
            "CI_JOB_NAME": "frontend_check",
            "CI_COMMIT_BRANCH": "other",
            "CI_COMMIT_REF_PROTECTED": "false",
            "CI_PIPELINE_SOURCE": "merge_request_event",
            "CI_COMMIT_SHA": "latest",
            "CI_PIPELINE_ID": "../",
            "CI_JOB_ID": "0",
            "CI_REGISTRY": "https://registry.invalid",
            "CI_REGISTRY_IMAGE": "other.invalid/ancner/api",
        }.items():
            with self.subTest(key=key):
                with self.assertRaises(ValueError) as caught:
                    context(dict(fixture_env(), **{key: value}))
                self.assertNotIn(value, str(caught.exception))

    def test_manifest_is_whitelisted_and_uses_digest_not_mutable_tag(self):
        env = fixture_env()
        env["UNRELATED_SECRET"] = "secret-not-to-serialize"
        result = manifest(env)
        text = json.dumps(result)
        self.assertEqual(set(result["images"]), {"backend", "frontend"})
        self.assertNotIn(env["UNRELATED_SECRET"], text)
        self.assertNotIn(env["CI_REGISTRY_PASSWORD"], text)
        self.assertTrue(result["images"]["backend"]["reference"].endswith("d" * 64))

    def test_manifest_rejects_missing_swapped_or_invalid_image_evidence(self):
        for key, value in {
            "IMAGE_DELIVERY_BACKEND_ID": "",
            "IMAGE_DELIVERY_FRONTEND_ID": "sha256:" + "a" * 64,
            "IMAGE_DELIVERY_BACKEND_DIGEST": fixture_env()["IMAGE_DELIVERY_FRONTEND_DIGEST"],
            "IMAGE_DELIVERY_FRONTEND_DIGEST": (
                "registry.example.test:5050/ancner/api/frontend:latest"
            ),
        }.items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                manifest(dict(fixture_env(), **{key: value}))

    def test_streaming_secret_scan_detects_cross_chunk_and_escaped_pem(self):
        env = dict(
            fixture_env(),
            API_AUTH_JWT_PRIVATE_KEY="synthetic-private-key\n" * 20,
            API_AUTH_CSRF_KEY="synthetic-csrf-key-material-only",
        )
        scan_archive(archive_fixture(), env)
        for value in (
            env["API_AUTH_JWT_PRIVATE_KEY"],
            json.dumps(env["API_AUTH_JWT_PRIVATE_KEY"])[1:-1],
            env["API_AUTH_CSRF_KEY"],
            env["CI_REGISTRY_PASSWORD"],
            base64.b64encode(
                f"{env['CI_REGISTRY_USER']}:{env['CI_REGISTRY_PASSWORD']}".encode()
            ).decode(),
        ):
            with self.subTest(kind=len(value)), self.assertRaises(ValueError) as caught:
                scan_archive(archive_fixture(value.encode()), env)
            self.assertNotIn(value, str(caught.exception))

    def test_empty_truncated_or_missing_secret_scan_evidence_rejected(self):
        with self.assertRaises((ValueError, tarfile.TarError)):
            scan_archive(io.BytesIO(b""), fixture_env())
        env = dict(fixture_env(), API_AUTH_JWT_PRIVATE_KEY="key" * 20, API_AUTH_CSRF_KEY="key" * 10)
        with self.assertRaises((ValueError, tarfile.TarError)):
            scan_archive(io.BytesIO(archive_fixture().read()[:300]), env)

    def test_ci_definition_has_final_success_barrier_and_restricted_artifacts(self):
        # Source is provided by the CI orchestrator; no repository bind into DinD.
        root = Path(__file__).resolve().parent.parent
        path = root / ".gitlab-ci.yml"
        text = os.environ.get("IMAGE_DELIVERY_CI_SOURCE")
        if text is None and path.exists():
            text = path.read_text(encoding="utf-8")
        if text is None:
            self.fail("CI source unavailable for delivery gate verification")
        block = text.split("\nimage_delivery:\n", 1)[1].split("\ncontainer_capability:", 1)[0]
        self.assertIn("stage: images", block)
        self.assertNotIn("needs:", block)
        self.assertIn("when: on_success", block)
        self.assertIn("allow_failure: false", block)
        self.assertIn("access: maintainer", block)
        self.assertIn("expire_in: 7 days", block)
        self.assertIn('CI_COMMIT_REF_PROTECTED == "true"', block)


@unittest.skipIf(
    os.name == "nt" and not os.environ.get("IMAGE_DELIVERY_TEST_SHELL"),
    "POSIX failure protocol requires the existing Git Bash or isolated Linux job",
)
class ShellProtocolTests(unittest.TestCase):
    def exercise(self, failure="", mutations=None):
        source = os.environ.get("IMAGE_DELIVERY_SHELL_SOURCE")
        if source is None:
            source = Path(__file__).with_name("image-delivery.sh").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.resolve().relative_to(Path(tempfile.gettempdir()).resolve())
            (root / "ci").mkdir()
            (root / "docs").mkdir()
            (root / ".gitlab-ci.yml").write_text("# isolated fixture CI source\n", encoding="utf-8")
            (root / "ci/image-delivery.sh").write_text(source, encoding="utf-8", newline="\n")
            (root / "ci/test_image_delivery.py").write_text("# fixture", encoding="utf-8")
            (root / "docs/image-delivery-usage.md").write_text("fixture guide", encoding="utf-8")
            (root / "ci/container-acceptance.sh").write_text(
                'test "$MOCK_FAILURE" != acceptance || exit 9\n'
                'printf "backend\\tsha256:%s\\nfrontend\\tsha256:%s\\n" '
                + "a" * 64
                + " "
                + "b" * 64
                + ' > "$CI_PROJECT_DIR/.cache/image-delivery-$CI_JOB_ID/handoff.tsv"\n',
                encoding="utf-8",
                newline="\n",
            )
            fake = root / "docker"
            shell = os.environ.get("IMAGE_DELIVERY_TEST_SHELL", "sh")
            if os.name == "nt":
                (root / "mock_docker.py").write_text(FAKE_DOCKER, encoding="utf-8")
                fake.write_text(
                    f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" '
                    f'"{(root / "mock_docker.py").as_posix()}" "$@"\n',
                    encoding="utf-8",
                    newline="\n",
                )
                mock_path = "/" + root.drive[0].lower() + root.as_posix()[2:] + ":/usr/bin:/bin"
            else:
                fake.write_text("#!" + sys.executable + "\n" + FAKE_DOCKER, encoding="utf-8")
                mock_path = str(root) + os.pathsep + os.defpath
            fake.chmod(0o700)
            env = dict(
                fixture_env(),
                PATH=mock_path,
                HOME=str(root),
                CI_PROJECT_DIR=root.as_posix(),
                DOCKER_HOST="tcp://docker:2376",
                DOCKER_TLS_VERIFY="1",
                MOCK_FAILURE=failure,
            )
            if mutations:
                env.update(mutations)
            result = subprocess.run(
                [shell, "ci/image-delivery.sh"],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            output = root / ".cache/image-delivery-900/output/manifest.json"
            auth = root / ".cache/image-delivery-900/docker-config"
            commands = (
                (root / "commands").read_text(encoding="utf-8")
                if (root / "commands").exists()
                else ""
            )
            self.assertFalse(auth.exists())
            if env.get("CI_REGISTRY_PASSWORD"):
                self.assertNotIn(
                    env["CI_REGISTRY_PASSWORD"], result.stdout + result.stderr + commands
                )
            return result, output.exists(), commands

    def test_success_publishes_both_and_checks_digest_before_manifest(self):
        result, output, commands = self.exercise()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(output)
        self.assertEqual(commands.count("push "), 2)
        self.assertEqual(commands.count("pull "), 2)
        self.assertLess(commands.index("pull "), commands.index("manifest"))

    def test_acceptance_failure_never_logs_in_or_pushes(self):
        result, output, commands = self.exercise("acceptance")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output)
        self.assertNotIn("login", commands)
        self.assertNotIn("push", commands)

    def test_login_failure_never_pushes_or_completes(self):
        result, output, commands = self.exercise("login")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output)
        self.assertIn("login ", commands)
        self.assertNotIn("push", commands)

    def test_partial_remote_push_does_not_produce_completion_or_delete_remote(self):
        result, output, commands = self.exercise("frontend")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output)
        self.assertEqual(commands.count("push "), 2)
        self.assertNotIn("delete", commands)

    def test_pulled_id_mismatch_does_not_produce_completion(self):
        result, output, commands = self.exercise("mismatch")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output)
        self.assertEqual(commands.count("push "), 1)
        self.assertEqual(commands.count("pull "), 1)

    def test_missing_registry_address_is_identified_without_pushing(self):
        result, output, commands = self.exercise(mutations={"CI_REGISTRY": ""})
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output)
        self.assertIn("preflight failed: registry_address; values suppressed", result.stderr)
        self.assertNotIn("push", commands)

    def test_missing_registry_password_is_identified_without_values(self):
        result, output, commands = self.exercise(mutations={"CI_REGISTRY_PASSWORD": ""})
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output)
        self.assertIn("preflight failed: registry_password; values suppressed", result.stderr)
        self.assertNotIn("login", commands)

    def test_unprotected_context_is_identified_before_docker(self):
        result, output, commands = self.exercise(mutations={"CI_COMMIT_REF_PROTECTED": "false"})
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output)
        self.assertIn("preflight failed: ci_context; values suppressed", result.stderr)
        self.assertEqual(commands, "")

    def test_unsupported_platform_is_identified_without_publishing(self):
        result, output, commands = self.exercise("arm64")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output)
        self.assertIn("preflight failed: runtime_platform; values suppressed", result.stderr)
        self.assertNotIn("push", commands)

    def test_equivalent_amd64_engine_name_remains_same_supported_platform(self):
        result, output, _ = self.exercise("amd64")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(output)


FAKE_DOCKER = r"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path("commands").open("a") as stream:
    stream.write(" ".join(args[:2]) + "\n")
if args[0] == "info":
    if "SecurityOptions" in args[-1]: print('["rootless"]')
    elif os.environ["MOCK_FAILURE"] == "arm64": print("linux/aarch64")
    elif os.environ["MOCK_FAILURE"] == "amd64": print("linux/amd64")
    else: print("linux/x86_64")
elif args[0] == "run":
    sys.stdin.read()
    if "IMAGE_DELIVERY_ACTION=manifest" in args:
        with Path("commands").open("a") as stream: stream.write("manifest\n")
        print(json.dumps({"status": "complete"}))
elif args[0] == "login":
    if sys.stdin.read() != os.environ["CI_REGISTRY_PASSWORD"]: sys.exit(2)
    Path(os.environ["DOCKER_CONFIG"], "config.json").write_text("synthetic auth")
    if os.environ["MOCK_FAILURE"] == "login": sys.exit(4)
elif args[0] == "push":
    if "/frontend:" in args[-1] and os.environ["MOCK_FAILURE"] == "frontend": sys.exit(5)
elif args[:2] == ["image", "inspect"]:
    if "--format" not in args: sys.exit(1)
    ref = args[-1]
    if "RepoDigests" in args[-2]:
        print(ref.rsplit(":", 1)[0] + "@sha256:" + ("d" if "/backend:" in ref else "e") * 64)
    else:
        letter = "a" if "/backend" in ref else "b"
        if "@" in ref and os.environ["MOCK_FAILURE"] == "mismatch": letter = "f"
        print("sha256:" + letter * 64)
"""


if __name__ == "__main__":
    action = os.environ.get("IMAGE_DELIVERY_ACTION", "")
    if not action:
        unittest.main()
    else:
        try:
            if action == "validate":
                context(os.environ)
            elif action == "scan":
                scan_archive(sys.stdin.buffer, os.environ)
            elif action == "manifest":
                print(json.dumps(manifest(os.environ), indent=2))
            else:
                require(False)
        except Exception:
            print(
                "Image delivery guard failed; values and internal diagnostics suppressed.",
                file=sys.stderr,
            )
            raise SystemExit(1) from None
