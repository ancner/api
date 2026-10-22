"""CI-only bundle phases. Uses generated disposable materials; never production state."""

import asyncio
import hashlib
import json
import os
import runpy
import shutil
import sys
from pathlib import Path

sys.path.insert(0, "/bundle")
import control
import runtime


def guard():
    runtime.require(
        os.environ.get("CI") == "true"
        and os.environ.get("CI_PROJECT_ID") == "4"
        and os.environ.get("CI_SERVER_HOST") == "git.anid.cn"
        and os.environ.get("BUNDLE_PROJECT", "").startswith("api-bundle-ci-")
    )


def prepare():
    tools = Path("/tools")
    runtime.require(not any(tools.iterdir()))
    for source in Path("/bundle").iterdir():
        if source.is_file():
            shutil.copyfile(source, tools / source.name)
    release = json.loads(os.environ["BUNDLE_RELEASE"])
    (tools / "release.json").write_text(json.dumps(release))
    (tools / "release.env").write_text(
        "".join(
            f"{name.upper()}_{kind}={image[field]}\n"
            for name, image in release["images"].items()
            for kind, field in (("IMAGE", "tag"), ("ID", "image_id"))
        )
    )
    values = dict(
        project=os.environ["BUNDLE_PROJECT"],
        hostname="trial.test",
        address="127.0.0.1",
        port=8443,
        features=["data", "claims", "devices", "presence", "tasks"],
        state="/isolated/bundle-state",
    )
    rendered = control.create(Path("/state"), tools, values)
    runtime.require(not list(Path("/cache").iterdir()))
    os.chown("/cache", 999, 999)
    control.write_new(
        Path("/credentials/admin.json"), Path("/input-credentials/admin.json").read_bytes(), 10001
    )
    control.write_new(Path("/credentials/receipt.json"), "{}", 10001)
    print(json.dumps(rendered))


def reject_and_preserve():
    state, tools = Path("/state"), Path("/tools")
    original = control.check(state, tools)
    private = state / "app/environment.json"
    old_digest = hashlib.sha256(private.read_bytes()).hexdigest()
    try:
        private.rename(state / "app/missing.json")
        try:
            control.check(state, tools)
        except FileNotFoundError:
            pass
        else:
            raise ValueError()
        runtime.require(not private.exists())
    finally:
        (state / "app/missing.json").rename(private)
    runtime.require(hashlib.sha256(private.read_bytes()).hexdigest() == old_digest)
    try:
        control.create(state, tools, original["parameters"])
    except ValueError:
        pass
    else:
        raise ValueError()
    control.check(state, tools)


def main(action):
    guard()
    if action == "prepare":
        prepare()
    elif action == "preserve":
        reject_and_preserve()
        print("Bundle missing-key/reinitialization rejection preserved original configuration.")
    elif action == "mark-ready":
        metadata = control.check(Path("/state"), Path("/tools"))
        runtime.require(metadata["phase"] == "configured")
        metadata["phase"] = "ready"
        control.write_new(Path("/state/control.next"), json.dumps(metadata))
        os.replace("/state/control.next", "/state/control.json")
    elif action in ("seed", "probe", "verify", "ready-preserved"):
        runtime.load()
        original = runpy.run_path("/trial-fixture.py", run_name="library")
        if action == "seed":
            original["seed"]()
        elif action == "ready-preserved":
            asyncio.run(original["ready"](True))
        else:
            asyncio.run(original["dependencies"](action == "verify"))
            original["probe"](action == "verify")
        print("Bundle existing authenticated data/claim protocol phase passed: " + action)
    else:
        raise ValueError()


if __name__ == "__main__":
    try:
        runtime.require(len(sys.argv) == 2)
        main(sys.argv[1])
    except (Exception, KeyboardInterrupt):
        import traceback

        line = traceback.extract_tb(sys.exc_info()[2])[-1].lineno
        print(f"Bundle CI fixture failed; line={line}; values suppressed.", file=sys.stderr)
        raise SystemExit(1) from None
