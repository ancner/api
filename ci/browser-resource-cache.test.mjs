import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { test } from "node:test";
import { serveResource } from "./browser-resource-cache.mjs";

const baseline = JSON.parse(
  await readFile(new URL("./browser-resources.json", import.meta.url), "utf8"),
);
async function fixture(run) {
  const parent = resolve("../.cache/browser-cache-tests");
  await mkdir(parent, { recursive: true });
  const root = await mkdtemp(join(parent, "case-"));
  const bytes = Buffer.from("synthetic-binary-fixture");
  const manifest = structuredClone(baseline);
  manifest.resource.bytes = bytes.length;
  manifest.resource.sha256 = createHash("sha256").update(bytes).digest("hex");
  await writeFile(join(root, manifest.resource.file_name), bytes);
  try {
    await run({ root, manifest, bytes });
  } finally {
    assert.equal(dirname(root), parent); // Verify the absolute target before recursive deletion.
    await rm(root, { recursive: true });
  }
}

test("serves verified bytes and HEAD only at the fixed route", async () => {
  await fixture(async ({ root, manifest, bytes }) => {
    const cache = await serveResource(manifest, root);
    try {
      const response = await fetch(cache.host + cache.route);
      assert.equal(response.status, 200);
      assert.deepEqual(Buffer.from(await response.arrayBuffer()), bytes);
      const head = await fetch(cache.host + cache.route, { method: "HEAD" });
      assert.equal(head.status, 200);
      assert.equal(Number(head.headers.get("content-length")), bytes.length);
      assert.equal((await head.arrayBuffer()).byteLength, 0);
      assert.equal(
        (await fetch(cache.host + "/browser-resources.json")).status,
        404,
      );
      assert.equal(
        (await fetch(cache.host + cache.route + "?another=resource")).status,
        404,
      );
      assert.equal(
        (await fetch(cache.host + cache.route, { method: "POST" })).status,
        405,
      );
      assert.equal(cache.server.address().address, "127.0.0.1");
    } finally {
      cache.server.closeAllConnections();
      await new Promise((done) => cache.server.close(done));
    }
  });
});

test("rejects a replaced archive before opening a listener", async () => {
  await fixture(async ({ root, manifest, bytes }) => {
    await writeFile(
      join(root, manifest.resource.file_name),
      Buffer.alloc(bytes.length),
    );
    await assert.rejects(serveResource(manifest, root), /digest mismatch/);
  });
});

test("rejects wrong size and unknown revision", async () => {
  await fixture(async ({ root, manifest }) => {
    manifest.resource.bytes += 1;
    await assert.rejects(
      serveResource(manifest, root),
      /Invalid resource file/,
    );
    manifest.resource.revision = "unreviewed";
    await assert.rejects(
      serveResource(manifest, root),
      /Unexpected browser resource/,
    );
  });
});

test("rejects traversal filenames and malformed hashes", async () => {
  await fixture(async ({ root, manifest }) => {
    manifest.resource.file_name = "../chrome-headless-shell-linux64.zip";
    await assert.rejects(
      serveResource(manifest, root),
      /Unexpected browser resource/,
    );
    manifest.resource.file_name = baseline.resource.file_name;
    manifest.resource.sha256 = "not-a-digest";
    await assert.rejects(
      serveResource(manifest, root),
      /Invalid browser resource manifest/,
    );
  });
});
