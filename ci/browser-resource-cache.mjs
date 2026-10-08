import { createHash } from "node:crypto";
import { createReadStream } from "node:fs";
import { lstat, readFile, realpath } from "node:fs/promises";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { resolve, dirname } from "node:path";
import { spawn } from "node:child_process";
import { pathToFileURL } from "node:url";

export async function serveResource(manifest, directory) {
  const resource = manifest.resource;
  if (
    manifest.playwright_version !== "1.64.0" ||
    resource.revision !== "1248" ||
    resource.browser_version !== "156.0.8078.4" ||
    resource.file_name !== "chrome-headless-shell-linux64.zip"
  )
    throw new Error("Unexpected browser resource");
  if (
    !/^[a-f0-9]{64}$/.test(resource.sha256) ||
    !Number.isSafeInteger(resource.bytes) ||
    resource.bytes <= 0 ||
    resource.bytes > 256 * 1024 * 1024
  )
    throw new Error("Invalid browser resource manifest");
  const root = await realpath(directory);
  const archive = resolve(root, resource.file_name);
  const stat = await lstat(archive);
  if (
    !stat.isFile() ||
    dirname(await realpath(archive)) !== root ||
    stat.size !== resource.bytes
  )
    throw new Error("Invalid resource file");
  const digest = createHash("sha256");
  for await (const block of createReadStream(archive)) digest.update(block);
  if (digest.digest("hex") !== resource.sha256)
    throw new Error("Resource digest mismatch");
  const route = `/builds/cft/${resource.browser_version}/linux64/${resource.file_name}`;
  const server = createServer((request, response) => {
    if (request.url !== route) {
      response.writeHead(404).end();
      return;
    }
    if (!["GET", "HEAD"].includes(request.method)) {
      response.writeHead(405).end();
      return;
    }
    response.writeHead(200, {
      "Content-Type": "application/zip",
      "Content-Length": stat.size,
    });
    if (request.method === "HEAD") {
      response.end();
      return;
    }
    const input = createReadStream(archive);
    input.on("error", () => response.destroy());
    response.on("close", () => input.destroy());
    input.pipe(response);
  });
  await new Promise((done, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", done);
  });
  return { server, host: `http://127.0.0.1:${server.address().port}`, route };
}

async function install() {
  const manifest = JSON.parse(await readFile(process.argv[2], "utf8"));
  const require = createRequire(resolve("package.json"));
  if (
    require("playwright-core/package.json").version !==
    manifest.playwright_version
  )
    throw new Error("Tool version mismatch");
  const browsers = JSON.parse(
    await readFile(
      resolve(
        dirname(require.resolve("playwright-core/package.json")),
        "browsers.json",
      ),
      "utf8",
    ),
  );
  const descriptor = browsers.browsers.find(
    (item) => item.name === "chromium-headless-shell",
  );
  if (
    descriptor.revision !== manifest.resource.revision ||
    descriptor.browserVersion !== manifest.resource.browser_version
  )
    throw new Error("Bundled browser mismatch");
  const cache = await serveResource(manifest, process.argv[3]);
  try {
    const code = await new Promise((done, reject) => {
      const child = spawn(
        resolve("node_modules/.bin/playwright"),
        ["install", "--with-deps", "--only-shell", "chromium"],
        {
          env: {
            ...process.env,
            PLAYWRIGHT_CHROMIUM_DOWNLOAD_HOST: cache.host,
          },
          stdio: "inherit",
        },
      );
      child.once("error", reject);
      child.once("exit", (status) => done(status ?? 1));
    });
    if (code !== 0) throw new Error("Fixed browser installation failed");
  } finally {
    await new Promise((done) => cache.server.close(done));
  }
}

if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(resolve(process.argv[1])).href
) {
  install().catch(() => {
    console.error(
      "Fixed browser cache or installer failed; no credentials or raw errors emitted.",
    );
    process.exitCode = 1;
  });
}
