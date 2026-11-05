"""ADR-033 config, confinement, credential persistence and topology checks."""

import copy
import importlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "deploy/bundle"
if not TOOLS.exists():
    TOOLS = Path("/bundle")
sys.path.insert(0, str(TOOLS))
control = importlib.import_module("control")
runtime = importlib.import_module("runtime")


def choices(features=None):
    return dict(
        project="api-bundle-fixture",
        hostname="bundle.test",
        address="127.0.0.1",
        port=8443,
        features=features or [],
        state="/isolated/api-state",
    )


def release_fixture():
    commit = "c" * 40
    version = f"sha-{commit}-p500-j900"
    return dict(
        source_commit=commit,
        version=version,
        platform="linux/amd64",
        images={
            name: dict(
                tag=prefix + version,
                image_id="sha256:" + (str(index) * 64),
            )
            for index, (name, prefix) in enumerate(control.IMAGES.items(), 1)
        },
    )


def release_environment(value):
    return "".join(
        f"{name.upper()}_{kind}={image[field]}\n"
        for name, image in value["images"].items()
        for kind, field in (("IMAGE", "tag"), ("ID", "image_id"))
    )


def certificate(hostname="bundle.test"):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    return (
        cert.public_bytes(serialization.Encoding.PEM),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


class ConfigurationTests(unittest.TestCase):
    def test_activation_requires_the_exact_recorded_host_state_path(self):
        metadata = dict(parameters=dict(state="/private/source"))
        with patch.object(control, "check", return_value=metadata):
            for value in (None, "/private/backup/state", "/private/other"):
                with self.subTest(value=value), patch.dict(os.environ, {}, clear=False):
                    if value is None:
                        os.environ.pop("BUNDLE_STATE", None)
                    else:
                        os.environ["BUNDLE_STATE"] = value
                    with self.assertRaises(ValueError):
                        control.main(["ready"])
            with patch.dict(os.environ, {"BUNDLE_STATE": "/private/source"}):
                control.main(["ready"])

    def test_default_flags_and_explicit_feature_dependencies(self):
        control.parameters(choices())
        values, _, _ = control.generated_environment(choices())
        self.assertTrue(all(values[k] == "false" for k in runtime.FLAGS))
        for features in (["claims"], ["tasks"], ["presence"], ["unknown"], ["data", "data"]):
            with self.subTest(features=features), self.assertRaises(ValueError):
                control.parameters(choices(features))

    def test_private_input_paths_hosts_and_binding_are_bounded(self):
        for name, value in (
            ("project", "other"),
            ("hostname", "bad;host.test"),
            ("hostname", "*.test"),
            ("address", "0.0.0.0"),
            ("address", "8.8.8.8"),
            ("port", 0),
            ("port", True),
            ("state", "/"),
            ("state", "/a/../b"),
            ("state", "/a,b"),
        ):
            with self.subTest(field=name), self.assertRaises(ValueError):
                control.parameters(dict(choices(), **{name: value}))

    def test_independent_keys_and_actual_existing_validators(self):
        selected = choices(["data", "claims", "devices", "presence", "tasks"])
        first, pg, redis = control.generated_environment(selected)
        second, pg2, redis2 = control.generated_environment(selected)
        self.assertTrue(pg != redis, "Independent service passwords were reused")
        self.assertTrue(
            pg != pg2 and redis != redis2, "Independent installations reused a password"
        )
        self.assertTrue(first[runtime.AUTH[0]] != second[runtime.AUTH[0]], "Signing key was reused")
        materials = [
            json.loads(first[k]) for k in (runtime.KEYS[0], runtime.KEYS[2], runtime.KEYS[4])
        ]
        self.assertEqual(len({next(iter(v.values())) for v in materials}), 3)
        from api_platform.bootstrap.auth_settings import AuthSettings
        from api_platform.bootstrap.data_settings import DataSettings
        from api_platform.bootstrap.settings import Settings
        from api_platform.bootstrap.task_settings import TaskSettings

        with patch.dict(os.environ, first):
            settings = Settings()
            AuthSettings(environment=settings.environment).access_tokens()
            DataSettings().key_ring()
            TaskSettings().key_ring()

    def test_trusted_proxy_is_fixed_and_older_bundles_still_validate(self):
        values, _, _ = control.generated_environment(choices())
        self.assertEqual(values["API_TRUSTED_PROXIES"], runtime.TRUSTED_PROXIES)
        runtime.validate(values)
        older = {k: v for k, v in values.items() if k != "API_TRUSTED_PROXIES"}
        runtime.validate(older)
        for forged in ("0.0.0.0/0", "::/0", ""):
            with self.subTest(value=forged), self.assertRaises(ValueError):
                runtime.validate(dict(values, API_TRUSTED_PROXIES=forged))

    def test_runtime_rejects_extra_fields_external_dependencies_and_unsafe_flags(self):
        values, _, _ = control.generated_environment(choices())
        for key, value in (
            ("API_DATABASE_URL", "postgresql+asyncpg://bundle:secret@outside:5432/bundle"),
            ("API_REDIS_URL", "redis://default:secret@redis:6379/1"),
            ("API_AUTH_DEVELOPMENT_COOKIE_INSECURE", "true"),
            ("API_ENVIRONMENT", "production"),
            ("API_DATA_CLAIMS_ENABLED", "true"),
            ("UNRELATED", "synthetic-secret"),
        ):
            with self.subTest(field=key), self.assertRaises(ValueError) as error:
                runtime.validate(dict(values, **{key: value}))
            self.assertNotIn(value, str(error.exception))

    def test_tls_rejects_wrong_name_and_wrong_private_key(self):
        cert, private = certificate()
        control.validate_tls("bundle.test", cert, private, cert)
        _, other = certificate()
        for name, key in (("other.test", private), ("bundle.test", other)):
            with self.subTest(name=name), self.assertRaises(ValueError):
                control.validate_tls(name, cert, key, b"")

    def test_render_has_no_credentials_external_ports_or_pull_and_preserves_boundary(self):
        config = control.render(TOOLS, choices(), release_fixture())
        self.assertEqual(
            set(config["services"]), {"postgres", "redis", "backend", "frontend", "ops"}
        )
        self.assertTrue(config["networks"]["data"]["internal"])
        for name, service in config["services"].items():
            self.assertEqual(service["pull_policy"], "never")
            self.assertFalse(service.get("build"))
            self.assertFalse(service.get("privileged"))
            self.assertFalse(any(k.startswith("API_") for k in service.get("environment", {})))
            if name != "frontend":
                self.assertFalse(service.get("ports"))
        self.assertEqual(set(config["services"]["frontend"]["networks"]), {"edge"})
        self.assertEqual(len(config["services"]["frontend"]["ports"]), 1)
        self.assertEqual(config["services"]["backend"]["user"], "10001:10001")

    def test_dind_adapter_changes_only_config_mount_sources(self):
        original = control.render(TOOLS, choices(), release_fixture())
        adapted = control.render(
            TOOLS, choices(), release_fixture(), "api-bundle-fixture-configuration"
        )
        restored = copy.deepcopy(adapted)
        restored["volumes"].pop("configuration")
        for name, service in restored["services"].items():
            for index, mount in enumerate(service.get("volumes", [])):
                if mount["source"] == "configuration":
                    service["volumes"][index] = original["services"][name]["volumes"][index]
        self.assertTrue(restored == original, "Remote mount adapter changed a service contract")

    def test_release_rejects_mutated_platform_tag_image_count_and_id(self):
        mutations = [
            lambda r: r.update(platform="linux/arm64"),
            lambda r: r["images"]["postgres"].update(tag="postgres:latest"),
            lambda r: r["images"]["backend"].update(image_id="invalid"),
            lambda r: r["images"].pop("redis"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for mutation in mutations:
                value = release_fixture()
                (root / "release.env").write_text(release_environment(value))
                mutation(value)
                (root / "release.json").write_text(json.dumps(value))
                with self.assertRaises(ValueError):
                    control.read_release(root)

    def test_cli_errors_do_not_print_supplied_secret_or_traceback(self):
        secret = "synthetic-secret-never-report"
        for name in ("runtime.py", "control.py"):
            result = subprocess.run(
                [sys.executable, str(TOOLS / name), secret],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(secret, result.stdout + result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_runtime_dispatch_cannot_execute_arbitrary_operator_commands(self):
        with patch.object(runtime, "load") as load:
            with self.assertRaises(ValueError):
                runtime.main(["shell"])
            load.assert_not_called()

    def test_ready_state_requires_current_migration_and_existing_bootstrap_fact(self):
        runtime.verify_snapshot("head-fixture", ["head-fixture"], datetime.now(UTC))
        for expected, actual, initialized in (
            (None, ["head-fixture"], datetime.now(UTC)),
            ("head-fixture", ["old-fixture"], datetime.now(UTC)),
            ("head-fixture", ["head-fixture"], None),
        ):
            with self.assertRaises(ValueError):
                runtime.verify_snapshot(expected, actual, initialized)

    @unittest.skipUnless(os.name == "posix", "POSIX ownership/O_NOFOLLOW checked in isolated Linux")
    def test_private_reader_rejects_world_readable_file_and_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "credential"
            file.write_text("synthetic")
            file.chmod(0o600)
            self.assertEqual(runtime.read_private(file), b"synthetic")
            file.chmod(0o644)
            with self.assertRaises(ValueError):
                runtime.read_private(file)
            file.chmod(0o600)
            link = Path(directory) / "link"
            link.symlink_to(file)
            with self.assertRaises(ValueError):
                runtime.read_private(link)

    @unittest.skipUnless(
        os.name == "posix" and os.geteuid() == 0,
        "Multi-UID provisioning checked in isolated Linux root tool container",
    )
    def test_created_state_cannot_be_reinitialized_and_missing_keys_are_not_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            state, tools, tls = base / "state", base / "tools", base / "tls"
            for path in (state, tools, tls):
                path.mkdir(mode=0o700)
            for name in ("compose.json", "nginx.conf", "runtime.py"):
                (tools / name).write_bytes((TOOLS / name).read_bytes())
            (tools / "mime.types").write_text("types { text/html html; }\n")
            (tools / "release.json").write_text(json.dumps(release_fixture()))
            (tools / "release.env").write_text(release_environment(release_fixture()))
            cert, key = certificate()
            (tls / "server.crt").write_bytes(cert)
            (tls / "server.key").write_bytes(key)
            (tls / "server.key").chmod(0o400)
            control.create(state, tools, choices(["data", "claims"]), tls)
            control.check(state, tools)
            with self.assertRaises(ValueError):
                control.check(state, tools, ready=True)
            with self.assertRaises(ValueError):
                control.create(state, tools, choices(), tls)
            original = (state / "app/environment.json").read_bytes()
            (state / "app/environment.json").rename(state / "app/missing.json")
            with self.assertRaises(OSError):
                control.check(state, tools)
            self.assertFalse((state / "app/environment.json").exists())
            (state / "app/missing.json").rename(state / "app/environment.json")
            self.assertTrue((state / "app/environment.json").read_bytes() == original)
            control.check(state, tools)


@unittest.skipUnless(
    os.name == "posix" and os.geteuid() == 0,
    "Stopped recovery ownership checked in isolated Linux root tool container",
)
class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.state, self.tools, tls = (self.base / name for name in ("state", "tools", "tls"))
        for path in (self.state, self.tools, tls):
            path.mkdir(mode=0o700)
        for name in ("compose.json", "nginx.conf", "runtime.py"):
            (self.tools / name).write_bytes((TOOLS / name).read_bytes())
        (self.tools / "mime.types").write_text("types { text/html html; }\n")
        (self.tools / "release.json").write_text(json.dumps(release_fixture()))
        (self.tools / "release.env").write_text(release_environment(release_fixture()))
        cert, key = certificate()
        (tls / "server.crt").write_bytes(cert)
        (tls / "server.key").write_bytes(key)
        (tls / "server.key").chmod(0o400)
        control.create(self.state, self.tools, choices(["data", "claims", "devices", "tasks"]), tls)
        # This unit fixture simulates only the checked file phase, never DB acceptance.
        metadata = json.loads((self.state / "control.json").read_bytes())
        metadata["phase"] = "ready"
        (self.state / "control.json").chmod(0o600)
        (self.state / "control.json").write_text(json.dumps(metadata))
        (self.state / "control.json").chmod(0o400)
        self.target = dict(project="api-recovered", state="/isolated/recovered")

    def test_restore_preserves_every_secret_and_only_rebinds_project_and_path(self):
        destination = self.base / "restored"
        with patch.object(control, "generated_environment", side_effect=AssertionError("no rekey")):
            control.copy_state(self.state, destination, self.tools, self.target)
        metadata = control.check(destination, self.tools, True)
        self.assertEqual(metadata["parameters"]["project"], self.target["project"])
        for name in metadata["files"]:
            self.assertEqual((self.state / name).read_bytes(), (destination / name).read_bytes())
            self.assertEqual((self.state / name).stat().st_uid, (destination / name).stat().st_uid)
        with self.assertRaises(ValueError):
            control.copy_state(self.state, destination, self.tools, self.target)

    def test_restore_refuses_lock_extra_file_and_missing_key_before_target_creation(self):
        for fault in ("lock", "extra", "missing"):
            with self.subTest(fault=fault):
                destination = self.base / fault
                if fault == "lock":
                    (self.state / ".lock").mkdir()
                elif fault == "extra":
                    (self.state / "app/unknown.key").write_bytes(b"not in inventory")
                else:
                    (self.state / "app/environment.json").rename(self.state / "app/missing.json")
                with self.assertRaises((ValueError, OSError)):
                    control.copy_state(self.state, destination, self.tools, self.target)
                self.assertFalse(destination.exists())
                if fault == "lock":
                    (self.state / ".lock").rmdir()
                elif fault == "extra":
                    (self.state / "app/unknown.key").unlink()
                else:
                    (self.state / "app/missing.json").rename(self.state / "app/environment.json")

    def test_restore_refuses_version_drift_and_unchanged_target_identity(self):
        for target in (
            dict(project=choices()["project"], state="/new/state"),
            dict(project="api-new", state=choices()["state"]),
        ):
            with self.assertRaises(ValueError):
                control.copy_state(self.state, self.base / "restored", self.tools, target)
        with patch.object(control, "read_release", return_value={}):
            with self.assertRaises(ValueError):
                control.copy_state(self.state, self.base / "restored", self.tools, self.target)
        self.assertFalse((self.base / "restored").exists())

    def test_restore_refuses_shared_parent_without_creating_target(self):
        parent = self.base / "shared"
        parent.mkdir(mode=0o755)
        parent.chmod(0o755)
        with self.assertRaises(ValueError):
            control.copy_state(self.state, parent / "state", self.tools, self.target)
        self.assertFalse((parent / "state").exists())


if __name__ == "__main__":
    unittest.main()
