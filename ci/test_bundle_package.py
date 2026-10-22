"""Four-image archive, public-only bundle and metadata failure checks; no Docker dependency."""

import copy
import gzip
import hashlib
import io
import json
import runpy
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from test_bundle_config import release_fixture
from test_image_delivery import fixture_env, scan_archive

LIB = runpy.run_path(str(Path(__file__).with_name("bundle-package.py")), run_name="library")


def archive_fixture(mutation=None):
    files = {name: b"public fixture bytes" for name in LIB["PUBLIC"]}
    files["release.json"] = json.dumps(release_fixture()).encode()
    files["SHA256SUMS"] = b"synthetic checksum list"
    if mutation:
        mutation(files)
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for name, content in sorted(files.items()):
            item = tarfile.TarInfo(name)
            item.mode = 0o755 if name == "apictl" else 0o644
            item.size = len(content)
            archive.addfile(item, io.BytesIO(content))
    stream.seek(0)
    return stream


class PackageTests(unittest.TestCase):
    def test_restored_session_refresh_preserves_csrf_and_accepts_token_only_response(self):
        probe = runpy.run_path(
            str(Path(__file__).with_name("bundle-recovery-probe.py")), run_name="library"
        )
        client = object.__new__(probe["Client"])
        client.csrf, client.token = "existing-session-csrf", "old-access"
        client.request = Mock(return_value={"access_token": "refreshed-access"})
        client.refresh()
        client.request.assert_called_once_with("/auth/refresh", "POST", {}, cookie=True)
        self.assertEqual(client.token, "refreshed-access")
        self.assertEqual(client.csrf, "existing-session-csrf")

    def test_maintenance_health_requires_exact_pg_identity_and_actual_health(self):
        probe = runpy.run_path(
            str(Path(__file__).with_name("bundle-recovery-probe.py")), run_name="library"
        )
        item = dict(
            Config=dict(
                Labels={
                    "com.docker.compose.project": "api-maintenance",
                    "com.docker.compose.service": "postgres",
                }
            ),
            Image="sha256:fixture",
            State=dict(Running=True, Status="running", Health=dict(Status="healthy")),
        )
        self.assertTrue(probe["postgres_ready"]([item], "api-maintenance", "sha256:fixture"))
        for key, value in (
            ("Running", False),
            ("Status", "exited"),
            ("Health", dict(Status="starting")),
            ("Health", {}),
        ):
            changed = copy.deepcopy(item)
            changed["State"][key] = value
            self.assertFalse(
                probe["postgres_ready"]([changed], "api-maintenance", "sha256:fixture")
            )
        for project, image in (("api-other", "sha256:fixture"), ("api-maintenance", "wrong")):
            with self.assertRaises(ValueError):
                probe["postgres_ready"]([item], project, image)
        with self.assertRaises(ValueError):
            probe["postgres_ready"]([item, item], "api-maintenance", "sha256:fixture")

    def test_recovery_diagnostics_expose_only_fixed_categories(self):
        probe = runpy.run_path(
            str(Path(__file__).with_name("bundle-recovery-probe.py")), run_name="library"
        )
        secret = b"never-print-this-fixture-secret"
        value = probe["fixed_diagnostic"]("database.dump", 1, b"Permission denied " + secret)
        self.assertTrue(value["categories"]["permission"])
        self.assertNotIn(secret.decode(), json.dumps(value))
        with self.assertRaises(ValueError):
            probe["fixed_diagnostic"](secret.decode(), 1, secret)

    def test_release_requires_exact_four_distinct_ids_and_binds_job_version(self):
        record = release_fixture()
        handoff = "\n".join(k + "\t" + v["image_id"] for k, v in record["images"].items())
        self.assertTrue(LIB["release"](fixture_env(), handoff) == record)
        for value in (
            handoff + "\nbackend\t" + "sha256:" + "a" * 64,
            handoff.replace("postgres\t", "unknown\t"),
            "\n".join(handoff.splitlines()[:-1]),
        ):
            with self.assertRaises(ValueError):
                LIB["release"](fixture_env(), value)

    def test_context_and_manifest_reject_unprotected_scope_and_wrong_source(self):
        for env in (
            dict(fixture_env(), CI_COMMIT_REF_PROTECTED="false"),
            dict(fixture_env(), CI_JOB_NAME="frontend_check"),
        ):
            with self.assertRaises(ValueError):
                LIB["context"](env)
        record = release_fixture()
        record["source_commit"] = "d" * 40
        with self.assertRaises(ValueError):
            LIB["manifest"](fixture_env(), record, io.BytesIO(gzip.compress(b"fixture")))

    def test_public_archive_roundtrip_and_bounded_manifest_hash(self):
        output = io.BytesIO()
        LIB["pack"](archive_fixture(), output, fixture_env())
        data = output.getvalue()
        result = LIB["manifest"](fixture_env(), release_fixture(), io.BytesIO(data))
        self.assertEqual(result["schema_version"], 3)
        self.assertEqual(result["archive"]["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(result["archive"]["size_bytes"], len(data))
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "release"
            LIB["extract"](io.BytesIO(data), destination)
            self.assertEqual({p.name for p in destination.iterdir()}, LIB["PUBLIC"])
            with self.assertRaises(ValueError):
                LIB["extract"](io.BytesIO(data), destination)

    def test_pack_rejects_runtime_secret_paths_missing_files_and_modified_release(self):
        def wrong_release(files):
            value = json.loads(files["release.json"])
            value["images"]["backend"]["unrelated_secret"] = "synthetic-secret"
            files["release.json"] = json.dumps(value).encode()

        for mutation in (
            lambda f: f.update({"environment.json": b"synthetic-secret"}),
            lambda f: f.pop("runtime.py"),
            lambda f: f.update({"../escape": b"escape"}),
            wrong_release,
        ):
            with self.assertRaises(ValueError):
                LIB["pack"](archive_fixture(mutation), io.BytesIO(), fixture_env())

    def test_archive_rejects_links_duplicates_and_writable_executables(self):
        for kind in ("symlink", "hardlink", "duplicate", "writable"):
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode="w") as archive:
                item = tarfile.TarInfo("apictl")
                item.mode, item.size = (0o777 if kind == "writable" else 0o755), 1
                if kind in ("symlink", "hardlink"):
                    item.type = tarfile.SYMTYPE if kind == "symlink" else tarfile.LNKTYPE
                    item.linkname = "/outside"
                    archive.addfile(item)
                else:
                    archive.addfile(item, io.BytesIO(b"x"))
                    archive.addfile(copy.copy(item), io.BytesIO(b"y"))
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                LIB["pack"](io.BytesIO(stream.getvalue()), io.BytesIO(), fixture_env())

    def test_four_saved_images_scan_keeps_legacy_two_image_contract(self):
        env = dict(
            fixture_env(),
            API_AUTH_JWT_PRIVATE_KEY="synthetic-private-value" * 4,
            API_AUTH_CSRF_KEY="synthetic-independent-csrf-value",
        )
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as archive:
            manifest = [{"Config": f"{i}.json", "Layers": ["layer.tar"]} for i in range(4)]
            files = {f"{i}.json": b"{}" for i in range(4)}
            files.update(
                {
                    "layer.tar": b"saved image fixture",
                    "manifest.json": json.dumps(manifest).encode(),
                }
            )
            for name, content in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
        data = stream.getvalue()
        scan_archive(io.BytesIO(data), env, 4)
        for expected in (2, 3):
            with self.assertRaises(ValueError):
                scan_archive(io.BytesIO(data), env, expected)

    def test_manifest_rejects_uncompressed_bytes_and_extra_metadata(self):
        with self.assertRaises(ValueError):
            LIB["manifest"](fixture_env(), release_fixture(), io.BytesIO(b"not gzip"))
        record = release_fixture()
        record["unrelated"] = "synthetic-secret"
        with self.assertRaises(ValueError):
            LIB["manifest"](fixture_env(), record, io.BytesIO(gzip.compress(b"fixture")))

    def test_bundled_instructions_pin_sources_and_use_live_status_without_broken_relative_links(
        self,
    ):
        text = (
            "[plan](../../docs/self-contained-deployment-plan.md) [status](../../PROJECT_STATUS.md)"
        )
        result = LIB["readme"](dict(fixture_env(), BUNDLE_README_BASE="bundle"), text)
        self.assertNotIn("../", result)
        self.assertIn("/blob/" + "c" * 40 + "/docs/self-contained-deployment-plan.md", result)
        self.assertIn("/blob/main/PROJECT_STATUS.md", result)


if __name__ == "__main__":
    unittest.main()
