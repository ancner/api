"""Read one pinned private package; stdout is binary, errors never contain credentials."""

import hashlib
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A private package may use object storage; never forward the job header there.
        raise RuntimeError("Package redirects require review")


def request_spec(manifest: dict, environment: dict) -> tuple[str, str, dict]:
    if environment.get("CI_API_V4_URL") != "https://git.anid.cn/api/v4":
        raise RuntimeError("Unexpected package origin")
    if environment.get("CI_PROJECT_ID") != "4" or manifest["project_id"] != "4":
        raise RuntimeError("Unexpected package project")
    if manifest["playwright_version"] != "1.64.0":
        raise RuntimeError("Unexpected browser tool version")
    token = environment.get("CI_JOB_TOKEN", "")
    if not token or any(ord(character) < 33 for character in token):
        raise RuntimeError("Missing or invalid job credential")
    resource = manifest["resource"]
    if resource["file_name"] != "chrome-headless-shell-linux64.zip":
        raise RuntimeError("Unexpected resource name")
    if (
        manifest["package_name"] != "playwright-browser-resources"
        or manifest["package_version"] != "1.64.0-r1248"
    ):
        raise RuntimeError("Unexpected package version")
    if not isinstance(resource["bytes"], int) or not 0 < resource["bytes"] <= 256 * 1024 * 1024:
        raise RuntimeError("Invalid resource size")
    digest = resource["sha256"]
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
        raise RuntimeError("Invalid resource digest")
    url = (
        "https://git.anid.cn/api/v4/projects/4/packages/generic/"
        "playwright-browser-resources/1.64.0-r1248/chrome-headless-shell-linux64.zip"
    )
    return url, token, resource


def transfer(manifest: dict, environment: dict, output) -> None:
    url, token, resource = request_spec(manifest, environment)
    request = urllib.request.Request(url, headers={"JOB-TOKEN": token})
    opener = urllib.request.build_opener(NoRedirect())
    digest = hashlib.sha256()
    length = 0
    with tempfile.TemporaryFile() as buffer:
        with opener.open(request, timeout=60) as response:
            while block := response.read(1024 * 1024):
                length += len(block)
                if length > resource["bytes"]:
                    raise RuntimeError("Resource size exceeded")
                digest.update(block)
                buffer.write(block)
        if length != resource["bytes"] or digest.hexdigest() != resource["sha256"]:
            raise RuntimeError("Resource checksum mismatch")
        # Emit only after verifying the entire response, not on partial download.
        buffer.seek(0)
        while block := buffer.read(1024 * 1024):
            output.write(block)


if __name__ == "__main__":
    try:
        transfer(json.load(sys.stdin), dict(os.environ), sys.stdout.buffer)
    except urllib.error.HTTPError as failure:
        print(f"Private browser resource HTTP status {failure.code}.", file=sys.stderr)
        raise SystemExit(1) from None
    except Exception:
        print(
            "Private browser resource failed validation or transfer; details suppressed.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
