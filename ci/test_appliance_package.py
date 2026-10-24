"""Three-image exact-byte delivery evidence and secret/structure rejection."""

import base64
import gzip
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path

from test_image_delivery import fixture_env, pack_archive, scan_archive

spec = importlib.util.spec_from_file_location(
    "appliance_package", Path(__file__).with_name("appliance-package.py")
)
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)


def archive(secret=b"safe"):
    target = io.BytesIO()
    records = [dict(Config=name + ".json", Layers=["layer.tar"]) for name in package.SERVICES]
    content = {name + ".json": b"{}" for name in package.SERVICES}
    content.update(
        {"layer.tar": b"x" * 65530 + secret, "manifest.json": json.dumps(records).encode()}
    )
    with tarfile.open(fileobj=target, mode="w") as output:
        for name, value in content.items():
            member = tarfile.TarInfo(name)
            member.size = len(value)
            output.addfile(member, io.BytesIO(value))
    target.seek(0)
    return target


def environment():
    return dict(
        fixture_env(),
        APPLIANCE_SETUP_CODE="synthetic-independent-setup-code-material",
        APPLIANCE_ADMIN_PASSWORD="synthetic-independent-admin-password-material",
    )


def record():
    return package.release(
        environment(),
        "\n".join(
            name + "\tsha256:" + letter * 64
            for name, letter in zip(package.SERVICES, "abc", strict=True)
        ),
    )


class PackageTests(unittest.TestCase):
    def test_actual_cli_preserves_yaml_bytes_and_refuses_wrong_ci_scope(self):
        def run(action, content, extra=None):
            result = subprocess.run(
                [sys.executable, str(Path(__file__).with_name("appliance-package.py"))],
                input=content,
                capture_output=True,
                env=dict(
                    os.environ,
                    **dict(environment(), APPLIANCE_PACKAGE_ACTION=action, **(extra or {})),
                ),
                timeout=10,
                check=False,
            )
            return result

        rows = "\n".join(
            name + "\t" + value["image_id"] for name, value in record()["images"].items()
        )
        actual = run("release", rows.encode())
        self.assertEqual(actual.returncode, 0)
        release_text = actual.stdout.decode()
        template = (
            "# 部署\n./data:/data\npull_policy: never\n"
            + "\n".join(f"api-platform/{name}:RELEASE_TAG" for name in package.SERVICES)
            + "\n"
        )
        actual = run("compose", template.encode())
        self.assertEqual(actual.returncode, 0)
        yaml = actual.stdout
        packed = gzip.compress(archive().read(), mtime=0)
        self.assertEqual(run("verify", packed).returncode, 0)
        self.assertEqual(run("verify-text", b"public release metadata").returncode, 0)
        leaked = environment()["APPLIANCE_SETUP_CODE"].encode()
        for action, content in (
            ("verify", gzip.compress(archive(leaked).read(), mtime=0)),
            ("verify-text", leaked),
        ):
            rejected = run(action, content)
            self.assertEqual(rejected.returncode, 1)
            self.assertEqual(rejected.stdout, b"")
        actual = run(
            "manifest",
            packed,
            {
                "APPLIANCE_RELEASE": release_text,
                "APPLIANCE_COMPOSE_BASE64": base64.b64encode(yaml).decode(),
            },
        )
        self.assertEqual(actual.returncode, 0)
        manifest_text = actual.stdout
        value = json.loads(manifest_text)
        self.assertEqual(value["compose"]["size_bytes"], len(yaml))
        self.assertEqual(value["compose"]["sha256"], hashlib.sha256(yaml).hexdigest())
        actual = run("readme", manifest_text)
        self.assertEqual(actual.returncode, 0)
        self.assertIn(value["archive"]["filename"].encode(), actual.stdout)
        rejected = run("release", rows.encode(), {"CI_PROJECT_ID": "5"})
        self.assertEqual(rejected.returncode, 1)
        self.assertEqual(rejected.stdout, b"")
        self.assertEqual(
            rejected.stderr,
            ("Appliance package rejected; private values suppressed." + os.linesep).encode(),
        )

    def test_metadata_binds_three_unique_images_archive_and_exact_compose_bytes(self):
        env = dict(environment(), UNRELATED_SECRET="never-serialize-this")
        template = "\n".join(f"api-platform/{name}:RELEASE_TAG" for name in package.SERVICES)
        template += "\n./data:/data\npull_policy: never\n"
        yaml = package.compose(env, template)
        source = gzip.compress(archive().read(), mtime=0)
        result = package.manifest(env, record(), io.BytesIO(source), yaml)
        self.assertEqual(result["schema_version"], 4)
        self.assertEqual(result["layout"], "dockge-auto-v3")
        self.assertEqual(set(result["images"]), set(package.SERVICES))
        self.assertEqual(result["archive"]["format"], "docker-save+gzip")
        self.assertEqual(result["archive"]["sha256"], hashlib.sha256(source).hexdigest())
        self.assertEqual(result["archive"]["size_bytes"], len(source))
        self.assertEqual(result["compose"]["sha256"], hashlib.sha256(yaml.encode()).hexdigest())
        self.assertEqual(result["compose"]["size_bytes"], len(yaml.encode()))
        self.assertNotIn(env["UNRELATED_SECRET"], json.dumps(result))
        self.assertIn(result["archive"]["filename"], package.readme(env, result))

    def test_mixed_releases_duplicate_ids_and_template_drift_are_rejected(self):
        value = record()
        for key, change in (
            ("version", "other"),
            ("source_commit", "d" * 40),
            ("schema_version", 3),
            ("layout", "dockge-auto-v1"),
            ("layout", "dockge-auto-v2"),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                package.checked(environment(), dict(value, **{key: change}))
        duplicate = "\n".join(name + "\tsha256:" + "a" * 64 for name in package.SERVICES)
        with self.assertRaises(ValueError):
            package.release(environment(), duplicate)
        valid_template = "\n".join(f"api-platform/{name}:RELEASE_TAG" for name in package.SERVICES)
        valid_template += "\n./data:/data\npull_policy: never\n"
        for invalid in (
            "",
            "api-platform/app:latest",
            "api-platform/app:RELEASE_TAG\n" * 2,
            valid_template + "API_PUBLIC_ORIGIN: https://api.test\n",
            valid_template + "API_TRUSTED_PROXIES: 127.0.0.1\n",
            valid_template + "API_SETUP_CODE: synthetic\n",
        ):
            with self.subTest(size=len(invalid)), self.assertRaises(ValueError):
                package.compose(environment(), invalid)
        with self.assertRaises(ValueError):
            package.manifest(environment(), value, io.BytesIO(b"plain"), value["version"] * 3)
        with self.assertRaises(ValueError):
            package.manifest(environment(), value, io.BytesIO(b"\x1f\x8b"), "mixed-version")

    def test_direct_docker_save_roundtrip_and_cross_chunk_secret_rejection(self):
        env = environment()
        original = archive().read()
        output = io.BytesIO()
        pack_archive(io.BytesIO(original), output, env, 3)
        self.assertEqual(gzip.decompress(output.getvalue()), original)
        self.assertEqual(output.getvalue()[4:8], b"\x00" * 4)
        for key in ("APPLIANCE_SETUP_CODE", "APPLIANCE_ADMIN_PASSWORD", "CI_JOB_TOKEN"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                pack_archive(archive(env[key].encode()), io.BytesIO(), env, 3)
            with self.subTest(missing=key), self.assertRaises(ValueError):
                pack_archive(archive(), io.BytesIO(), dict(env, **{key: ""}), 3)
        with self.assertRaises((ValueError, tarfile.TarError)):
            scan_archive(io.BytesIO(original[:300]), env, 3)
        with self.assertRaises(ValueError):
            scan_archive(archive(), env, 2)


if __name__ == "__main__":
    unittest.main()
