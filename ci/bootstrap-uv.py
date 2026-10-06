"""Stage a checksum-pinned uv binary in disposable Linux CI, never on the host."""

import hashlib
import io
import os
import platform
import sys
import urllib.request
import zipfile
from pathlib import Path

URL = (
    "https://files.pythonhosted.org/packages/1e/fd/"
    "432451d732917c49152a291de3ef171aa6b0f1a22d39780fb2c1f085ca4c/"
    "uv-0.12.15-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
)
SHA256 = "aee9802f46bae436bd91751bb33ddeb379ef1596b5c19df193219d545d244b60"


def main() -> None:
    if not os.environ.get("CI") or platform.system() != "Linux":
        raise SystemExit("This bootstrap is restricted to disposable Linux CI jobs.")
    if platform.machine() != "x86_64" or sys.version_info[:3] != (3, 11, 16):
        raise SystemExit("CI requires Linux x86_64 and Python 3.11.16.")
    with urllib.request.urlopen(URL, timeout=60) as response:  # noqa: S310
        payload = response.read(64 * 1024 * 1024 + 1)
    if len(payload) > 64 * 1024 * 1024 or hashlib.sha256(payload).hexdigest() != SHA256:
        raise SystemExit("uv archive checksum or size verification failed.")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        candidates = [name for name in archive.namelist() if name.endswith("/uv")]
        if len(candidates) != 1:
            raise SystemExit("Expected exactly one uv executable in the verified wheel.")
        binary = archive.read(candidates[0])
    destination = Path(__file__).resolve().parent.parent / ".cache" / "ci-tools" / "uv"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(binary)
    destination.chmod(0o700)
    print("Prepared checksum-verified uv 0.12.15 in project CI cache.")


if __name__ == "__main__":
    main()
