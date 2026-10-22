"""Public, bounded release metadata/packing helpers. Never accept runtime secret files."""

import gzip
import hashlib
import json
import os
import posixpath
import re
import shutil
import sys
import tarfile
from pathlib import Path

PUBLIC = {
    "apictl",
    "control.py",
    "runtime.py",
    "compose.json",
    "nginx.conf",
    "mime.types",
    "README.md",
    "THIRD_PARTY.md",
    "REDIS-LICENSE.txt",
    "POSTGRES-LICENSE.txt",
    "release.json",
    "release.env",
    "images.tar",
    "SHA256SUMS",
}


def require(condition):
    if not condition:
        raise ValueError("Bundle release rejected; values suppressed")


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
    require(env.get("CI_PIPELINE_SOURCE") in ("push", "web"))
    require(re.fullmatch(r"[0-9a-f]{40}", env.get("CI_COMMIT_SHA", "")))
    for key in ("CI_PIPELINE_ID", "CI_JOB_ID"):
        require(re.fullmatch(r"[1-9][0-9]*", env.get(key, "")))
    version = f"sha-{env['CI_COMMIT_SHA']}-p{env['CI_PIPELINE_ID']}-j{env['CI_JOB_ID']}"
    return version


def release(env, handoff):
    version = context(env)
    images = {}
    refs = {
        "backend": "api-platform/backend:" + version,
        "frontend": "api-platform/frontend:" + version,
        "postgres": "api-platform/postgres:" + version,
        "redis": "api-platform/redis:" + version,
    }
    for line in handoff.splitlines():
        parts = line.split("\t")
        require(len(parts) == 2 and parts[0] in refs and parts[0] not in images)
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", parts[1]))
        images[parts[0]] = {"tag": refs[parts[0]], "image_id": parts[1]}
    require(set(images) == set(refs) and len({v["image_id"] for v in images.values()}) == 4)
    return dict(
        source_commit=env["CI_COMMIT_SHA"], version=version, platform="linux/amd64", images=images
    )


def checked_record(env, record):
    require(set(record) == {"source_commit", "version", "platform", "images"})
    require(set(record["images"]) == {"backend", "frontend", "postgres", "redis"})
    normalized = release(
        env, "\n".join(name + "\t" + value["image_id"] for name, value in record["images"].items())
    )
    require(record == normalized)
    return normalized


def digest(source, gzip_header=False):
    value, size = hashlib.sha256(), 0
    while chunk := source.read(65536):
        if size == 0 and gzip_header:
            require(chunk.startswith(b"\x1f\x8b"))
        size += len(chunk)
        value.update(chunk)
    require(size > 0)
    return size, value.hexdigest()


def pack(source, target, env):
    context(env)
    # Validate and compress the exact tar stream; do not extract or buffer images.tar.
    seen = set()
    with gzip.GzipFile(filename="", fileobj=target, mode="wb", mtime=0, compresslevel=6) as output:

        class Reader:
            def read(self, size=-1):
                data = source.read(size)
                output.write(data)
                return data

        stream = Reader()
        with tarfile.open(fileobj=stream, mode="r|*") as archive:
            for item in archive:
                name = item.name.removeprefix("./")
                require(item.isfile() and name in PUBLIC and name not in seen)
                require(item.mode & 0o7000 == 0)
                require(item.mode & 0o022 == 0)
                require(item.mode & 0o111 == (0o111 if name == "apictl" else 0))
                require(0 < item.size <= (10 * 1024**3 if name == "images.tar" else 1024**2))
                seen.add(name)
                content = archive.extractfile(item)
                require(content is not None)
                if name == "release.json":
                    checked_record(env, json.load(content))
                else:
                    while content.read(65536):
                        pass
        require(seen == PUBLIC)
        while stream.read(65536):
            pass


def extract(source, destination):
    require(not destination.exists() and not destination.is_symlink())
    destination.mkdir(mode=0o700)
    seen = set()
    with tarfile.open(fileobj=source, mode="r|gz") as archive:
        for item in archive:
            name = item.name.removeprefix("./")
            require(item.isfile() and name in PUBLIC and name not in seen)
            require(item.mode & 0o7000 == 0)
            require(item.mode & 0o022 == 0)
            require(item.mode & 0o111 == (0o111 if name == "apictl" else 0))
            require(0 < item.size <= (10 * 1024**3 if name == "images.tar" else 1024**2))
            seen.add(name)
            content = archive.extractfile(item)
            require(content is not None)
            fd = os.open(
                destination / name,
                os.O_WRONLY | os.O_EXCL | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            with os.fdopen(fd, "wb") as output:
                shutil.copyfileobj(content, output, 65536)
            (destination / name).chmod(0o755 if name == "apictl" else 0o644)
    require(seen == PUBLIC)


def manifest(env, record, stream):
    record = checked_record(env, record)
    size, checksum = digest(stream, True)
    return dict(
        schema_version=3,
        status="complete",
        source_commit=record["source_commit"],
        pipeline_id=int(env["CI_PIPELINE_ID"]),
        job_id=int(env["CI_JOB_ID"]),
        platform="linux/amd64",
        version=record["version"],
        images=record["images"],
        image_sources={"postgres": "postgres:17.11-bookworm", "redis": "redis:7.4.7-alpine"},
        archive=dict(
            filename=f"api-bundle-{record['version']}-linux-amd64.tar.gz",
            format="api-deployment-bundle+gzip",
            size_bytes=size,
            sha256=checksum,
        ),
    )


def readme(env, text):
    context(env)
    base = {"bundle": "deploy/bundle", "usage": "docs"}[env["BUNDLE_README_BASE"]]

    def replace(match):
        target = match[2]
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target) or target.startswith("#"):
            return match[0]
        path = posixpath.normpath(posixpath.join(base, target))
        require(not path.startswith(("../", "/")))
        ref = "main" if path.split("#")[0] == "PROJECT_STATUS.md" else env["CI_COMMIT_SHA"]
        return match[1] + "https://git.anid.cn/ancner/api/-/blob/" + ref + "/" + path + match[3]

    return re.sub(r"(\[[^\]]+\]\()([^)]+)(\))", replace, text)


def main():
    action = os.environ.get("BUNDLE_PACKAGE_ACTION", "")
    if action == "release":
        record = release(os.environ, sys.stdin.read())
        print(json.dumps(record, indent=2))
    elif action == "env":
        record = checked_record(os.environ, json.load(sys.stdin))
        for name, image in record["images"].items():
            require(name in ("backend", "frontend", "postgres", "redis"))
            for kind, field in (("IMAGE", "tag"), ("ID", "image_id")):
                print(f"{name.upper()}_{kind}={image[field]}")
    elif action == "pack":
        pack(sys.stdin.buffer, sys.stdout.buffer, os.environ)
    elif action == "readme":
        print(readme(os.environ, sys.stdin.read()), end="")
    elif action == "extract":
        require(os.environ.get("CI") == "true" and os.environ.get("CI_PROJECT_ID") == "4")
        with Path("/package/archive.tar.gz").open("rb") as source:
            _, checksum = digest(source, True)
        require(checksum == os.environ["BUNDLE_ARCHIVE_SHA256"])
        with Path("/package/archive.tar.gz").open("rb") as source:
            extract(source, Path("/package/release"))
    elif action == "manifest":
        record = json.loads(os.environ["BUNDLE_RELEASE"])
        print(json.dumps(manifest(os.environ, record, sys.stdin.buffer), indent=2))
    else:
        require(False)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        print("Bundle package failed; values suppressed.", file=sys.stderr)
        raise SystemExit(1) from None
