import { createRequire } from "node:module";
import { mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { tmpdir } from "node:os";
import { describe, expect, it } from "vitest";

const require = createRequire(import.meta.url);
const crossSpawn = require("cross-spawn") as typeof import("node:child_process").spawn & {
  sync: typeof import("node:child_process").spawnSync;
};
const argumentsFixture = ["normal", "space argument", 'a"b', "trailing\\", "literal&value", "", "café"];
const echoArguments = "process.stdout.write(JSON.stringify(process.argv.slice(1)))";

function environment(): NodeJS.ProcessEnv {
  if (process.platform !== "win32") return { NODE_ENV: "test", PATH: dirname(process.execPath) + ":/usr/bin:/bin", LANG: "C.UTF-8" };
  const system = process.env.SystemRoot || "C:\\Windows";
  return { NODE_ENV: "test", SystemRoot: system, WINDIR: system, ComSpec: join(system, "System32", "cmd.exe"),
    PATH: dirname(process.execPath) + ";" + join(system, "System32"),
    IR35_CROSS_SPAWN_FIXTURE: "SYNTHETIC_DO_NOT_EXPAND", "IR35_CROSS_SPAWN_FIXTURE^": "SYNTHETIC_DO_NOT_EXPAND" };
}

function withOwnedDirectory<T>(run: (root: string) => T): T {
  const parent = realpathSync(tmpdir());
  const root = mkdtempSync(join(parent, "ir35-cross-spawn-"));
  try { return run(root); }
  finally {
    if (dirname(root) !== parent || !basename(root).startsWith("ir35-cross-spawn-")) throw new Error("Owned fixture path required");
    rmSync(root, { recursive: true, force: false });
  }
}

describe("patched cross-spawn in existing consumers", () => {
  it("has no affected locked resolution and the installed package matches the patched lock", () => {
    const lock = JSON.parse(readFileSync("package-lock.json", "utf8")) as {
      packages: Record<string, { version?: string }>;
    };
    const rows = Object.entries(lock.packages).filter(([path]) => path.endsWith("node_modules/cross-spawn"));
    expect(rows.length).toBeGreaterThan(0);
    for (const [path, row] of rows) {
      expect(row.version, path).toMatch(/^\d+\.\d+\.\d+$/);
      const [major, minor, patch] = row.version!.split(".").map(Number);
      expect(major > 7 || (major === 7 && (minor > 1 || (minor === 1 && patch >= 1))) || (major === 6 && (minor > 0 || patch >= 8)), path).toBe(true);
    }
    const installed = JSON.parse(readFileSync(require.resolve("cross-spawn/package.json"), "utf8")) as { version: string };
    expect(installed.version).toBe(lock.packages["node_modules/cross-spawn"].version);
    expect(installed.version).toBe("7.1.1");
  });

  it("patches both the real production Queue-to-execa path and ESLint without a parent major or shim", () => {
    const lock = JSON.parse(readFileSync("package-lock.json", "utf8")) as {
      packages: Record<string, { version: string; dev?: boolean; dependencies?: Record<string, string> }>;
    };
    const chain = ["@vercel/queue", "@vercel/oidc", "@vercel/cli-exec", "execa", "cross-spawn"];
    let from = require;
    for (let index = 0; index < chain.length; index += 1) {
      const name = chain[index];
      const entry = from.resolve(name);
      from = createRequire(entry);
      const row = lock.packages["node_modules/" + name];
      expect(row.dev, name).not.toBe(true);
      if (index + 1 < chain.length) expect(row.dependencies?.[chain[index + 1]], name).toBeTruthy();
    }
    const producerResolution = JSON.parse(readFileSync(from.resolve("cross-spawn/package.json"), "utf8")) as { version: string };
    expect(producerResolution.version).toBe("7.1.1");
    const fromEslint = createRequire(require.resolve("eslint"));
    const lintResolution = JSON.parse(readFileSync(fromEslint.resolve("cross-spawn/package.json"), "utf8")) as { version: string };
    expect(lintResolution.version).toBe("7.1.1");
    expect(lock.packages["node_modules/execa"].version).toBe("5.1.1");
    expect(lock.packages["node_modules/execa"].dependencies?.["cross-spawn"]).toBe("^7.0.3");
    expect(lock.packages["node_modules/eslint"].dependencies?.["cross-spawn"]).toBe("^7.0.6");
  });

  it("preserves the actual default callable API with a native Node executable and public arguments", async () => {
    expect(typeof crossSpawn).toBe("function");
    const child = crossSpawn(process.execPath, ["-e", echoArguments, "--", ...argumentsFixture], {
      env: environment(), shell: false, windowsHide: true, stdio: "pipe",
    });
    if (!child.stdin || !child.stdout || !child.stderr) {
      child.kill(); throw new Error("Actual piped Node fixture streams required");
    }
    child.stdin.end();
    let stdout = "", stderr = "";
    child.stdout.setEncoding("utf8"); child.stderr.setEncoding("utf8");
    child.stdout.on("data", (value: string) => { stdout += value; });
    child.stderr.on("data", (value: string) => { stderr += value; });
    const result = await new Promise<{ code: number | null; signal: NodeJS.Signals | null }>((resolve, reject) => {
      const timer = setTimeout(() => { child.kill(); reject(new Error("Owned Node argument fixture timed out")); }, 10_000);
      child.once("error", (error) => { clearTimeout(timer); reject(error); });
      child.once("close", (code, signal) => { clearTimeout(timer); resolve({ code, signal }); });
    });
    expect(result).toEqual({ code: 0, signal: null });
    expect(stderr).toBe(""); expect(stdout.length).toBeLessThan(4096);
    expect(JSON.parse(stdout)).toEqual(argumentsFixture);
  }, 20_000);

  it("preserves the actual sync API without a shell or inherited credentials", () => {
    expect(typeof crossSpawn.sync).toBe("function");
    const result = crossSpawn.sync(process.execPath, ["-e", echoArguments, "--", ...argumentsFixture], {
      env: environment(), shell: false, windowsHide: true, encoding: "utf8", timeout: 10_000, maxBuffer: 4096,
    });
    // Both 7.0.6 and 7.1.0 explicitly return error:null on successful sync.
    expect(result.error).toBeNull(); expect(result.status).toBe(0); expect(result.signal).toBeNull();
    expect(result.stderr).toBe(""); expect(JSON.parse(result.stdout)).toEqual(argumentsFixture);
  }, 20_000);

  it.runIf(process.platform === "win32")("round-trips harmless owned batch %* arguments without environment expansion", () => {
    withOwnedDirectory((root) => {
      const script = join(root, "echo-owned.cjs"), command = join(root, "forward-owned.cmd");
      writeFileSync(script, "process.stdout.write(JSON.stringify(process.argv.slice(2)))", { flag: "wx", mode: 0o600 });
      writeFileSync(command, '@echo off\r\n"' + process.execPath + '" "' + script + '" %*\r\n', { flag: "wx", mode: 0o600 });
      const args = [...argumentsFixture, "%IR35_CROSS_SPAWN_FIXTURE%", "!IR35_CROSS_SPAWN_FIXTURE!"];
      const result = crossSpawn.sync(command, args, { cwd: root, env: environment(), shell: false, windowsHide: true,
        encoding: "utf8", timeout: 10_000, maxBuffer: 4096 });
      expect(result.error).toBeNull(); expect(result.status).toBe(0); expect(result.signal).toBeNull();
      expect(result.stderr).toBe(""); expect(JSON.parse(result.stdout)).toEqual(args);
    });
  }, 20_000);

  it.runIf(process.platform === "win32")("rejects unescapable line breaks before running an owned batch file", () => {
    withOwnedDirectory((root) => {
      const command = join(root, "reject-owned.cmd");
      writeFileSync(command, "@echo off\r\nexit /b 99\r\n", { flag: "wx", mode: 0o600 });
      expect(() => crossSpawn.sync(command, ["line\nbreak"], { cwd: root, env: environment(), shell: false,
        windowsHide: true, encoding: "utf8", timeout: 10_000, maxBuffer: 4096 })).toThrow(TypeError);
    });
  });
});
