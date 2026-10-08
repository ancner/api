"""Verify credential destination and no output on corrupt or oversized responses."""

import hashlib
import importlib.util
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "browser_resource_download", Path(__file__).with_name("browser-resource-download.py")
)
assert spec is not None and spec.loader is not None
download = importlib.util.module_from_spec(spec)
spec.loader.exec_module(download)


class DownloadBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = json.loads(Path(__file__).with_name("browser-resources.json").read_text())
        self.environment = {
            "CI_API_V4_URL": "https://git.anid.cn/api/v4",
            "CI_PROJECT_ID": "4",
            "CI_JOB_TOKEN": "synthetic-test-credential",
        }
        self.manifest["resource"]["bytes"] = 3
        self.manifest["resource"]["sha256"] = hashlib.sha256(b"abc").hexdigest()

    def test_rejects_another_origin_or_project(self) -> None:
        for name, value in (
            ("CI_API_V4_URL", "https://outside.invalid/api/v4"),
            ("CI_PROJECT_ID", "5"),
            ("CI_JOB_TOKEN", ""),
        ):
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                download.request_spec(self.manifest, {**self.environment, name: value})

    def test_no_redirect_forwards_credential(self) -> None:
        with self.assertRaises(RuntimeError):
            download.NoRedirect().redirect_request(
                None, None, 302, "redirect", {}, "https://outside.invalid"
            )

    def test_exact_transfer_uses_header_and_fixed_origin(self) -> None:
        class Opener:
            def open(inner, request, timeout):
                self.assertEqual(request.host, "git.anid.cn")
                self.assertNotIn(self.environment["CI_JOB_TOKEN"], request.full_url)
                self.assertEqual(request.get_header("Job-token"), self.environment["CI_JOB_TOKEN"])
                self.assertEqual(timeout, 60)
                return io.BytesIO(b"abc")

        output = io.BytesIO()
        with patch.object(download.urllib.request, "build_opener", return_value=Opener()):
            download.transfer(self.manifest, self.environment, output)
        self.assertEqual(output.getvalue(), b"abc")

    def test_no_bytes_emitted_for_bad_digest_or_size(self) -> None:
        for payload in (b"abd", b"abcd", b"ab"):
            with self.subTest(length=len(payload)):
                output = io.BytesIO()
                opener = unittest.mock.Mock()
                opener.open.return_value = io.BytesIO(payload)
                with (
                    patch.object(download.urllib.request, "build_opener", return_value=opener),
                    self.assertRaises(RuntimeError),
                ):
                    download.transfer(self.manifest, self.environment, output)
                self.assertEqual(output.getvalue(), b"")


if __name__ == "__main__":
    unittest.main()
