import { createRequire } from "node:module";
import { mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { tmpdir } from "node:os";
import { describe, expect, it } from "vitest";

const require = createRequire(import.meta.url);
const crossSpawn = require("cross-spawn") as {
  sync: typeof import("node:child_process").spawnSync;
};

function ownedDirectory(run: (root: string) => void) {
  const parent = realpathSync(tmpdir());
  const root = mkdtempSync(join(parent, "ir35-patched-command-"));
  try { run(root); }
  finally {
    if (dirname(root) !== parent || !basename(root).startsWith("ir35-patched-command-")) {
      throw new Error("Only this owned public fixture may be removed");
    }
    rmSync(root, { recursive: true, force: false });
  }
}

function windowsEnvironment(): NodeJS.ProcessEnv {
  const system = process.env.SystemRoot || "C:\\Windows";
  return { NODE_ENV: "test", SystemRoot: system, WINDIR: system,
    ComSpec: join(system, "System32", "cmd.exe"),
    PATH: dirname(process.execPath) + ";" + join(system, "System32"),
    PATHEXT: ".CMD;.EXE;.BAT;.COM", IR35_PATCH_FIXTURE: "PUBLIC_DO_NOT_EXPAND" };
}

describe("December dependency isolation regressions", () => {
  it("keeps every affected minimatch leaf patched and unaffected legacy callers unchanged", () => {
    const lock = JSON.parse(readFileSync("package-lock.json", "utf8")) as {
      packages: Record<string, { version?: string }>;
    };
    const rows = Object.entries(lock.packages).filter(([path]) => path.endsWith("node_modules/minimatch"));
    expect(rows).toHaveLength(3);
    for (const [path, row] of rows) {
      if (path === "node_modules/minimatch") expect(row.version).toBe("3.1.5");
      else expect(row.version, path).toBe("11.0.10");
    }
  });

  it.each(["@vercel/queue", "@typescript-eslint/typescript-estree"])(
    "prevents a proto option from poisoning an unrelated %s matcher",
    (consumer) => {
      const from = createRequire(require.resolve(consumer));
      const matcher = from("minimatch") as {
        minimatch: (value: string, pattern: string, options?: Record<string, unknown>) => boolean;
      };
      const metadata = JSON.parse(readFileSync(from.resolve("minimatch/package.json"), "utf8")) as { version: string };
      expect(metadata.version).toBe("11.0.10");
      const pattern = "ir35-december-isolation-" + consumer.replace(/[^a-z]/g, "") + ".txt";
      const upper = pattern.toUpperCase();
      const before = Object.getOwnPropertyDescriptor(Object.prototype, "nocase");
      expect(matcher.minimatch(upper, pattern)).toBe(false);
      // Local, harmless JSON options only. No prototype or global object is edited.
      const options = JSON.parse('{"__proto__":{"nocase":true}}') as Record<string, unknown>;
      expect(Object.prototype.hasOwnProperty.call(options, "__proto__")).toBe(true);
      expect(matcher.minimatch(upper, pattern, options)).toBe(false);
      expect(matcher.minimatch(upper, pattern)).toBe(false);
      expect(matcher.minimatch(upper, pattern + "-untouched")).toBe(false);
      expect(Object.getOwnPropertyDescriptor(Object.prototype, "nocase")).toEqual(before);
    },
  );

  it.runIf(process.platform === "win32")("round-trips a quoted owned batch path with literal arguments", () => {
    ownedDirectory((root) => {
      const script = join(root, "echo.cjs"), command = join(root, "owned-command.cmd");
      writeFileSync(script, "process.stdout.write(JSON.stringify(process.argv.slice(2)))", { flag: "wx", mode: 0o600 });
      writeFileSync(command, '@echo off\r\n"' + process.execPath + '" "' + script + '" %*\r\n', { flag: "wx", mode: 0o600 });
      const args = ["normal", "space argument", 'a"b', "literal&value", "", "%IR35_PATCH_FIXTURE%"];
      const result = crossSpawn.sync('"' + command + '"', args, { cwd: root, env: windowsEnvironment(),
        shell: false, windowsHide: true, encoding: "utf8", timeout: 10_000, maxBuffer: 4096 });
      expect(result.error).toBeNull(); expect(result.status).toBe(0); expect(result.signal).toBeNull();
      expect(result.stderr).toBe(""); expect(JSON.parse(result.stdout as string)).toEqual(args);
    });
  }, 20_000);

  it.runIf(process.platform === "win32")("rejects a command containing extra words instead of executing its prefix", () => {
    ownedDirectory((root) => {
      const command = join(root, "prefix-must-not-run.cmd");
      writeFileSync(command, "@echo off\r\necho PUBLIC_PREFIX_SHOULD_NOT_RUN\r\n", { flag: "wx", mode: 0o600 });
      const result = crossSpawn.sync(command + " extra-word", [], { cwd: root, env: windowsEnvironment(),
        shell: false, windowsHide: true, encoding: "utf8", timeout: 10_000, maxBuffer: 4096 });
      expect((result.error as NodeJS.ErrnoException | undefined)?.code).toBe("ENOENT");
      expect(result.status).not.toBe(0);
      expect(String(result.stdout)).not.toContain("PUBLIC_PREFIX_SHOULD_NOT_RUN");
    });
  }, 20_000);
});
