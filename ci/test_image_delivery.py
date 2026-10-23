"""ADR-032 offline image guards, streaming pack and failure tests (stdlib only)."""

import base64
import gzip
import hashlib
import io
import json
import os
import re
import shlex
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
        "CI_JOB_NAME": "image_build",
        "CI_COMMIT_BRANCH": "main",
        "CI_COMMIT_REF_PROTECTED": "true",
    }.items():
        require(env.get(key) == value)
    require(env.get("CI_PIPELINE_SOURCE") in {"push", "web"})
    require(re.fullmatch(r"[0-9a-f]{40}", env.get("CI_COMMIT_SHA", "")) is not None)
    for key in ("CI_PIPELINE_ID", "CI_JOB_ID"):
        require(re.fullmatch(r"[1-9][0-9]*", env.get(key, "")) is not None)
    version = f"sha-{env['CI_COMMIT_SHA']}-p{env['CI_PIPELINE_ID']}-j{env['CI_JOB_ID']}"
    return {
        "schema_version": 2,
        "status": "complete",
        "source_commit": env["CI_COMMIT_SHA"],
        "pipeline_id": int(env["CI_PIPELINE_ID"]),
        "job_id": int(env["CI_JOB_ID"]),
        "platform": "linux/amd64",
        "version": version,
    }


def manifest(env, source):
    result = context(env)
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(65536):
        if size == 0:
            require(chunk.startswith(b"\x1f\x8b"))
        size += len(chunk)
        digest.update(chunk)
    require(size > 0)
    result["archive"] = {
        "filename": f"api-images-{result['version']}-linux-amd64.tar.gz",
        "format": "docker-save+gzip",
        "size_bytes": size,
        "sha256": digest.hexdigest(),
    }
    result["images"] = {}
    for service in ("backend", "frontend"):
        image_id = env.get(f"IMAGE_DELIVERY_{service.upper()}_ID", "")
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) is not None)
        result["images"][service] = {
            "tag": "api-platform/" + service + ":" + result["version"],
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


def scan_archive(source, env, expected_images=2):
    require(expected_images in (2, 3, 4))
    fields = (
        ("APPLIANCE_SETUP_CODE", "APPLIANCE_ADMIN_PASSWORD")
        if expected_images == 3
        else ("API_AUTH_JWT_PRIVATE_KEY", "API_AUTH_CSRF_KEY")
    )
    values = [env.get(key, "") for key in (*fields, "CI_JOB_TOKEN")]
    require(all(len(value) >= 20 for value in values))
    if expected_images == 3:
        values.extend(
            env[key] for key in ("API_AUTH_JWT_PRIVATE_KEY", "API_AUTH_CSRF_KEY") if env.get(key)
        )
    needles = [
        raw for value in values for raw in (value.encode(), json.dumps(value)[1:-1].encode())
    ]
    # Optional Registry variables are scanned if present, never required or used.
    password = env.get("CI_REGISTRY_PASSWORD", "")
    if password:
        needles.extend((password.encode(), json.dumps(password)[1:-1].encode()))
        if env.get("CI_REGISTRY_USER"):
            needles.append(base64.b64encode(f"{env['CI_REGISTRY_USER']}:{password}".encode()))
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
    require(isinstance(saved_manifest, list) and len(saved_manifest) == expected_images)
    for image in saved_manifest:
        require(isinstance(image, dict) and image.get("Config") in files)
        require(isinstance(image.get("Layers"), list) and len(image["Layers"]) > 0)
        require(all(layer in files for layer in image["Layers"]))
    # Detect producer truncation even if the tar stream happened to end cleanly.
    require(len(files) >= 4)


def pack_archive(source, destination, env, expected_images=2):
    # Every byte written is consumed by the same secret/structure validator.
    # On failure the orchestrator removes the incomplete file; no extraction.
    with gzip.GzipFile(
        filename="", fileobj=destination, mode="wb", mtime=0, compresslevel=6
    ) as compressed:

        class PackingReader:
            def read(self, size=-1):
                chunk = source.read(size)
                compressed.write(chunk)
                return chunk

        scan_archive(PackingReader(), env, expected_images)


def fixture_env():
    return {
        "CI": "true",
        "CI_PROJECT_ID": "4",
        "CI_PROJECT_PATH": "ancner/api",
        "CI_SERVER_HOST": "git.anid.cn",
        "CI_JOB_NAME": "image_build",
        "CI_COMMIT_BRANCH": "main",
        "CI_COMMIT_REF_PROTECTED": "true",
        "CI_PIPELINE_SOURCE": "push",
        "CI_COMMIT_SHA": "c" * 40,
        "CI_PIPELINE_ID": "500",
        "CI_JOB_ID": "900",
        "CI_JOB_TOKEN": "synthetic-job-token-never-report",
        "CI_REGISTRY": "registry.example.test:5050",
        "CI_REGISTRY_IMAGE": "registry.example.test:5050/ancner/api",
        "CI_REGISTRY_USER": "fixture-user",
        "CI_REGISTRY_PASSWORD": "synthetic-registry-password-never-report",
        "IMAGE_DELIVERY_BACKEND_ID": "sha256:" + "a" * 64,
        "IMAGE_DELIVERY_FRONTEND_ID": "sha256:" + "b" * 64,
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
    def test_pack_roundtrip_and_gzip_crc_detects_truncation(self):
        env = dict(
            fixture_env(),
            API_AUTH_JWT_PRIVATE_KEY="key" * 20,
            API_AUTH_CSRF_KEY="synthetic-csrf-key-material-only",
        )
        original = archive_fixture().read()
        output = io.BytesIO()
        pack_archive(io.BytesIO(original), output, env)
        packed = output.getvalue()
        self.assertEqual(gzip.decompress(packed), original)
        self.assertEqual(packed[4:8], b"\x00" * 4)
        with self.assertRaises((EOFError, OSError)):
            gzip.decompress(packed[:-5])
        with self.assertRaises(ValueError):
            pack_archive(archive_fixture(env["CI_JOB_TOKEN"].encode()), io.BytesIO(), env)
        with self.assertRaises(ValueError):
            pack_archive(archive_fixture(), io.BytesIO(), dict(env, CI_JOB_TOKEN=""))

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
        }.items():
            with self.subTest(key=key):
                with self.assertRaises(ValueError) as caught:
                    context(dict(fixture_env(), **{key: value}))
                self.assertNotIn(value, str(caught.exception))

    def test_manifest_binds_archive_hash_size_and_both_loaded_image_ids(self):
        env = fixture_env()
        env["UNRELATED_SECRET"] = "secret-not-to-serialize"
        archive = gzip.compress(archive_fixture().read(), mtime=0)
        result = manifest(env, io.BytesIO(archive))
        text = json.dumps(result)
        self.assertEqual(set(result["images"]), {"backend", "frontend"})
        self.assertNotIn(env["UNRELATED_SECRET"], text)
        self.assertNotIn(env["CI_REGISTRY_PASSWORD"], text)
        self.assertEqual(result["archive"]["sha256"], hashlib.sha256(archive).hexdigest())
        self.assertEqual(result["archive"]["size_bytes"], len(archive))
        self.assertEqual(result["archive"]["format"], "docker-save+gzip")
        self.assertEqual(set(result["images"]["backend"]), {"tag", "image_id"})

    def test_manifest_rejects_missing_swapped_or_invalid_image_evidence(self):
        for key, value in (
            ("IMAGE_DELIVERY_BACKEND_ID", ""),
            ("IMAGE_DELIVERY_FRONTEND_ID", "sha256:" + "a" * 64),
            ("IMAGE_DELIVERY_FRONTEND_ID", "sha256:invalid"),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                manifest(dict(fixture_env(), **{key: value}), io.BytesIO(b"\x1f\x8btest"))
        for invalid in (b"", b"plain tar is not a compressed archive"):
            with self.subTest(size=len(invalid)), self.assertRaises(ValueError):
                manifest(fixture_env(), io.BytesIO(invalid))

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
            env["CI_JOB_TOKEN"],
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
        block = text.split("\nimage_build:\n", 1)[1].split("\ncontainer_capability:", 1)[0]
        self.assertIn("stage: images", block)
        self.assertNotIn("needs:", block)
        self.assertIn("when: on_success", block)
        self.assertIn("allow_failure: false", block)
        self.assertIn("access: maintainer", block)
        self.assertIn("expire_in: 7 days", block)
        self.assertIn("output/*.tar.gz", block)
        self.assertIn("output/SHA256SUMS", block)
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
            mock_script = root / "mock_docker.py"
            mock_script.write_text(FAKE_DOCKER, encoding="utf-8")
            mock_script.chmod(0o600)
            self.assertEqual(mock_script.stat().st_mode & 0o111, 0)
            # Keep /tmp noexec: the existing interpreter reads this data file.
            # Only the fixture gains this function; production source is unchanged.
            adapter = (
                "docker() { "
                + shlex.quote(Path(sys.executable).as_posix())
                + " "
                + shlex.quote(mock_script.as_posix())
                + ' "$@"; }\n'
            )
            fixture_source = adapter + source
            (root / "ci/image-delivery.sh").write_text(
                fixture_source, encoding="utf-8", newline="\n"
            )
            (root / "ci/test_image_delivery.py").write_text("# fixture", encoding="utf-8")
            (root / "docs/image-delivery-usage.md").write_text("fixture guide", encoding="utf-8")
            (root / "ci/container-acceptance.sh").write_text(
                'test "$MOCK_FAILURE" != acceptance || exit 9\n'
                'printf "backend\\tsha256:%s\\nfrontend\\tsha256:%s\\n" '
                + "a" * 64
                + " "
                + "b" * 64
                + ' > "$CI_PROJECT_DIR/.cache/image-delivery-$CI_JOB_ID/handoff.tsv"\n'
                'test "$MOCK_FAILURE" != pack || exit 8\n'
                'printf "fixture compressed archive" > '
                '"$CI_PROJECT_DIR/.cache/image-delivery-$CI_JOB_ID/images.tmp"\n'
                "touch images-present\n",
                encoding="utf-8",
                newline="\n",
            )
            if failure == "acceptance-cleaned-tags":
                stub = root / "ci/container-acceptance.sh"
                stub.write_text(
                    stub.read_text(encoding="utf-8") + "rm -f images-present\n",
                    encoding="utf-8",
                    newline="\n",
                )
            shell = os.environ.get("IMAGE_DELIVERY_TEST_SHELL", "sh")
            mock_path = "/usr/bin:/bin" if os.name == "nt" else os.defpath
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
            output_dir = output.parent
            if result.returncode:
                self.assertFalse(output_dir.exists())
            else:
                self.assertEqual(len(list(output_dir.iterdir())), 4)
                self.assertEqual(len(list(output_dir.glob("*.tar.gz"))), 1)
            if env.get("CI_REGISTRY_PASSWORD"):
                self.assertNotIn(
                    env["CI_REGISTRY_PASSWORD"], result.stdout + result.stderr + commands
                )
            return result, output.exists(), commands

    def test_success_exports_and_reloads_before_completion_without_registry(self):
        removed = {key: "" for key in fixture_env() if key.startswith("CI_REGISTRY")}
        result, output, commands = self.exercise(mutations=removed)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(output)
        self.assertEqual(commands.count("image load"), 1)
        self.assertLess(commands.index("image load"), commands.index("manifest"))
        for forbidden in ("login", "push", "pull"):
            self.assertNotIn(forbidden, commands)

    def test_acceptance_failure_has_no_archive_completion(self):
        result, output, commands = self.exercise("acceptance")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output)
        self.assertNotIn("login", commands)
        self.assertNotIn("push", commands)

    def test_pack_failure_never_loads_or_completes(self):
        result, output, commands = self.exercise("pack")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output)
        self.assertNotIn("image load", commands)

    def test_load_failure_removes_archive_and_completion(self):
        result, output, commands = self.exercise("load")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output)
        self.assertIn("image load", commands)

    def test_loaded_id_mismatch_does_not_produce_completion(self):
        result, output, commands = self.exercise("mismatch")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output)
        self.assertNotIn("manifest", commands)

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

    def test_cleanup_failure_invalidates_completed_archive(self):
        result, output, _ = self.exercise("cleanup")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output)

    def test_acceptance_cleanup_may_remove_both_tags_before_handoff_is_consumed(self):
        result, output, commands = self.exercise("acceptance-cleaned-tags")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(output)
        self.assertLess(commands.index("image load"), commands.index("run "))


FAKE_DOCKER = r"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
state = Path("images-present")
loaded = Path("loaded")
with Path("commands").open("a") as stream:
    stream.write(" ".join(args[:2]) + "\n")
if args[0] == "info":
    if "SecurityOptions" in args[-1]: print('["rootless"]')
    elif os.environ["MOCK_FAILURE"] == "arm64": print("linux/aarch64")
    elif os.environ["MOCK_FAILURE"] == "amd64": print("linux/amd64")
    else: print("linux/x86_64")
elif args[0] == "run":
    sys.stdin.buffer.read()
    if "IMAGE_DELIVERY_ACTION=manifest" in args:
        with Path("commands").open("a") as stream: stream.write("manifest\n")
        print(json.dumps({"status": "complete"}))
elif args[:2] == ["image", "load"]:
    sys.stdin.buffer.read()
    if os.environ["MOCK_FAILURE"] == "load": sys.exit(5)
    state.touch()
    loaded.touch()
elif args[:2] == ["image", "rm"]:
    if any(ref.startswith("api-platform/") for ref in args[2:]):
        state.unlink(missing_ok=True)
elif args[:2] == ["image", "inspect"]:
    if not state.exists(): sys.exit(1)
    if "--format" not in args: sys.exit(0)
    if ".Os" in args[-2]: print("linux/amd64")
    else:
        letter = "a" if "/backend" in args[-1] else "b"
        if loaded.exists() and os.environ["MOCK_FAILURE"] == "mismatch": letter = "f"
        print("sha256:" + letter * 64)
elif args[0] == "ps" and os.environ["MOCK_FAILURE"] == "cleanup":
    print("synthetic-leftover-container")
"""


if __name__ == "__main__":
    action = os.environ.get("IMAGE_DELIVERY_ACTION", "")
    if not action:
        unittest.main()
    else:
        try:
            if action == "validate":
                context(os.environ)
            elif action == "pack":
                pack_archive(
                    sys.stdin.buffer,
                    sys.stdout.buffer,
                    os.environ,
                    int(os.environ.get("IMAGE_DELIVERY_EXPECTED_IMAGES", "2")),
                )
            elif action == "scan":
                scan_archive(sys.stdin.buffer, os.environ)
            elif action == "manifest":
                print(json.dumps(manifest(os.environ, sys.stdin.buffer), indent=2))
            else:
                require(False)
        except Exception:
            print(
                "Image delivery guard failed; values and internal diagnostics suppressed.",
                file=sys.stderr,
            )
            raise SystemExit(1) from None
