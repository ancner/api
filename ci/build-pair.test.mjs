import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { setTimeout as pause } from "node:timers/promises";
import test from "node:test";

const root = resolve(import.meta.dirname, "..");
const shell = process.env.BUILD_TEST_SHELL ?? "/bin/sh";
const linuxOnly = { skip: process.platform !== "linux", timeout: 15000 };
const helper = join(root, "ci/run-build-pair.sh");

test("build scripts parse with the available shell", () => {
  for (const name of [
    "browser-acceptance",
    "browser-build-branch",
    "run-build-pair",
  ]) {
    const result = spawnSync(shell, ["-n", join(root, `ci/${name}.sh`)]);
    assert.equal(result.status, 0, result.stderr?.toString());
  }
});

async function until(check) {
  const deadline = Date.now() + 6000;
  while (Date.now() < deadline) {
    if (await check()) return;
    await pause(25);
  }
  throw new Error("Controlled build did not reach its expected phase");
}

function watchdog(child, lines) {
  return setTimeout(async () => {
    try {
      const own = await readFile("/proc/self/stat", "utf8");
      const ownGroup = Number(
        own.slice(own.lastIndexOf(")") + 2).split(" ")[2],
      );
      for (const line of (await lines()).filter((v) =>
        v.startsWith("start "),
      )) {
        try {
          const stat = await readFile(
            `/proc/${line.split(" ")[2]}/stat`,
            "utf8",
          );
          const group = Number(
            stat.slice(stat.lastIndexOf(")") + 2).split(" ")[2],
          );
          if (group > 0 && group !== ownGroup) process.kill(-group, "SIGKILL");
        } catch (error) {
          if (error.code !== "ENOENT" && error.code !== "ESRCH") throw error;
        }
      }
    } finally {
      child.kill("SIGKILL");
    }
  }, 10000);
}

async function fixture(scenario, action) {
  const directory = await mkdtemp(join(tmpdir(), "api-build-pair-"));
  const trace = join(directory, "trace");
  const worker = join(directory, "worker.sh");
  await writeFile(trace, "");
  await writeFile(
    worker,
    `#!/bin/sh
set -eu
phase=$1
printf 'start %s %s %s\n' "$phase" "$$" "$PPID" >> "$TRACE"
while [ ! -f "$TRACE.$phase" ]; do sleep 0.05; done
if [ "$SCENARIO" = "fail_$phase" ]; then exit 7; fi
if [ "$SCENARIO" = hold ] || [ "$SCENARIO" = "fail_frontend_proxy" ] || [ "$SCENARIO" = "fail_resource_browser" ]; then
  sleep 60 &
  child=$!
  printf 'child %s\n' "$child" >> "$TRACE"
  trap 'wait "$child" 2>/dev/null || true; exit 143' TERM
  wait "$child"
fi
printf 'done %s\n' "$phase" >> "$TRACE"
`,
  );
  const child = spawn(shell, [helper, worker], {
    cwd: root,
    env: {
      ...process.env,
      BROWSER_SUITE: "data",
      TRACE: trace,
      SCENARIO: scenario,
      CI_JOB_TOKEN: "synthetic-DO-NOT-LOG",
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  child.stdout.on("data", (value) => {
    output += value;
  });
  child.stderr.on("data", (value) => {
    output += value;
  });
  const closed = new Promise((resolveExit, reject) => {
    child.once("error", reject);
    child.once("close", (code, signal) => resolveExit({ code, signal }));
  });
  const lines = async () => (await readFile(trace, "utf8")).trim().split("\n");
  const release = (phase) => writeFile(`${trace}.${phase}`, "go");
  const limit = watchdog(child, lines);
  try {
    await until(
      async () =>
        (await lines()).filter((line) => line.startsWith("start ")).length ===
        2,
    );
    await action({ child, closed, lines, release, output: () => output });
    assert.doesNotMatch(output, /synthetic-DO-NOT-LOG/);
    const recorded = await lines();
    for (const line of recorded) {
      const match = /^(?:start \S+|child) (\d+)/.exec(line);
      if (!match) continue;
      try {
        const stat = await readFile(`/proc/${match[1]}/stat`, "utf8");
        assert.match(
          stat,
          /\) [ZX] /,
          "A controlled descendant is still running",
        );
      } catch (error) {
        if (error.code !== "ENOENT") throw error;
      }
    }
  } finally {
    if (child.exitCode === null && child.signalCode === null)
      child.kill("SIGTERM");
    await closed;
    clearTimeout(limit);
    await rm(directory, { recursive: true, force: true });
  }
}

for (const first of ["frontend_proxy", "resource_browser"]) {
  test(
    `both branches must finish; ${first} finishes first`,
    linuxOnly,
    async () => {
      await fixture(
        "success",
        async ({ child, closed, release, lines, output }) => {
          await release(first);
          await until(async () => (await lines()).includes(`done ${first}`));
          await pause(100);
          assert.equal(
            child.exitCode,
            null,
            "Join passed before both branches finished",
          );
          await release(
            first === "frontend_proxy" ? "resource_browser" : "frontend_proxy",
          );
          assert.deepEqual(await closed, { code: 0, signal: null });
          assert.match(output(), /phase=join result=success/);
        },
      );
    },
  );
  test(
    `failure of ${first} stops the other process group`,
    linuxOnly,
    async () => {
      await fixture(
        `fail_${first}`,
        async ({ closed, release, lines, output }) => {
          const other =
            first === "frontend_proxy" ? "resource_browser" : "frontend_proxy";
          await release(other);
          await until(async () =>
            (await lines()).some((line) => line.startsWith("child ")),
          );
          await release(first);
          assert.deepEqual(await closed, { code: 1, signal: null });
          assert.match(output(), /phase=join result=failure/);
        },
      );
    },
  );
}

for (const [signal, code] of [
  ["SIGTERM", 143],
  ["SIGINT", 130],
]) {
  test(
    `${signal} stops and joins both descendant groups`,
    linuxOnly,
    async () => {
      await fixture(
        "hold",
        async ({ child, closed, release, lines, output }) => {
          await release("frontend_proxy");
          await release("resource_browser");
          await until(
            async () =>
              (await lines()).filter((line) => line.startsWith("child "))
                .length === 2,
          );
          child.kill(signal);
          assert.deepEqual(await closed, { code, signal: null });
          assert.match(output(), /phase=join result=failure/);
        },
      );
    },
  );
}

test(
  "a worker killed before publishing a result fails the join and stops descendants",
  linuxOnly,
  async () => {
    await fixture("hold", async ({ closed, release, lines }) => {
      await release("frontend_proxy");
      await release("resource_browser");
      await until(
        async () =>
          (await lines()).filter((line) => line.startsWith("child ")).length ===
          2,
      );
      const started = (await lines()).find((line) =>
        line.startsWith("start frontend_proxy "),
      );
      process.kill(Number(started.split(" ")[3]), "SIGKILL");
      assert.deepEqual(await closed, { code: 1, signal: null });
    });
  },
);

for (const cancel of [false, true]) {
  test(
    `acceptance entry ${cancel ? "cancels builds before cleanup" : "waits for both builds before fixture preparation"}`,
    linuxOnly,
    async () => {
      const directory = await mkdtemp(join(tmpdir(), "api-build-entry-"));
      const trace = join(directory, "trace");
      const bin = join(directory, "docker");
      await writeFile(trace, "");
      await writeFile(
        bin,
        `#!/bin/sh
set -eu
case "$1" in
  info) printf '["rootless"]\n' ;;
  build)
    phase=''
    case "$*" in
      *deploy/frontend.Dockerfile*) phase=frontend ;;
      *deploy/test-browser.Dockerfile*) phase=browser ;;
    esac
    if [ -n "$phase" ]; then
      printf 'start %s %s\n' "$phase" "$$" >> "$TRACE"
      while [ ! -f "$TRACE.$phase" ]; do sleep 0.05; done
      printf 'done %s\n' "$phase" >> "$TRACE"
    fi
    ;;
  run) printf 'synthetic-test-resource' ;;
  compose)
    case "$*" in
      *' prepare') printf 'prepare\n' >> "$TRACE"; exit 17 ;;
    esac
    ;;
  image) printf 'cleanup\n' >> "$TRACE" ;;
  *) exit 2 ;;
esac
`,
        { mode: 0o700 },
      );
      const child = spawn(shell, [join(root, "ci/browser-acceptance.sh")], {
        cwd: root,
        env: {
          ...process.env,
          PATH: `${directory}:${process.env.PATH}`,
          TRACE: trace,
          DOCKER_HOST: "tcp://docker:2376",
          DOCKER_TLS_VERIFY: "1",
          CI_DEBUG_TRACE: "false",
          BROWSER_SUITE: "data",
          CI_PROJECT_DIR: directory,
          CI_PROJECT_ID: "4",
          CI_PIPELINE_ID: "1",
          CI_JOB_ID: "1",
          CI_COMMIT_SHORT_SHA: "synthetic",
        },
        stdio: ["ignore", "ignore", "ignore"],
      });
      const closed = new Promise((resolveExit, reject) => {
        child.once("error", reject);
        child.once("close", (code, signal) => resolveExit({ code, signal }));
      });
      const lines = async () =>
        (await readFile(trace, "utf8")).trim().split("\n");
      const limit = watchdog(child, lines);
      try {
        await until(
          async () =>
            (await lines()).filter((line) => line.startsWith("start "))
              .length === 2,
        );
        if (cancel) child.kill("SIGTERM");
        else {
          await writeFile(`${trace}.frontend`, "go");
          await until(async () => (await lines()).includes("done frontend"));
          assert.equal((await lines()).includes("prepare"), false);
          await writeFile(`${trace}.browser`, "go");
        }
        assert.deepEqual(await closed, {
          code: cancel ? 143 : 17,
          signal: null,
        });
        const recorded = await lines();
        assert.equal(recorded.includes("prepare"), !cancel);
        assert.equal(recorded.at(-1), "cleanup");
        for (const line of recorded.filter((line) =>
          line.startsWith("start "),
        )) {
          try {
            const stat = await readFile(
              `/proc/${line.split(" ")[2]}/stat`,
              "utf8",
            );
            assert.match(stat, /\) [ZX] /);
          } catch (error) {
            if (error.code !== "ENOENT") throw error;
          }
        }
      } finally {
        if (child.exitCode === null && child.signalCode === null)
          child.kill("SIGTERM");
        await closed;
        clearTimeout(limit);
        await rm(directory, { recursive: true, force: true });
      }
    },
  );
}
