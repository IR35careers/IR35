import { createRequire } from "node:module";
import { readFileSync, realpathSync } from "node:fs";
import { relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { z } from "zod";

const packageSchema = z.object({ version: z.string() }).passthrough();
const parentSchema = z.object({ name: z.string(), dependencies: z.record(z.string(), z.string()) }).passthrough();
const lockSchema = z.object({ packages: z.record(z.string(), z.object({ version: z.string().optional() }).passthrough()) });
const leaves = [
  ["node_modules/@babel/core/node_modules/semver", "6.3.2"],
  ["node_modules/@babel/helper-compilation-targets/node_modules/semver", "6.3.2"],
  ["node_modules/eslint-plugin-import/node_modules/semver", "6.3.2"],
  ["node_modules/eslint-plugin-react/node_modules/semver", "6.3.2"],
  ["node_modules/node-exports-info/node_modules/semver", "6.3.2"],
  ["node_modules/semver", "7.8.6"],
] as const;
const consumers = [
  ["@babel/core", "6.3.2"],
  ["@babel/helper-compilation-targets", "6.3.2"],
  ["eslint-plugin-import", "6.3.2"],
  ["eslint-plugin-react", "6.3.2"],
  ["node-exports-info", "6.3.2"],
  ["@typescript-eslint/typescript-estree", "7.8.6"],
  ["is-bun-module", "7.8.6"],
  ["sharp", "7.8.6"],
] as const;
type SemverApi = {
  valid(value: string): string | null;
  validRange(value: string): string | null;
  satisfies(version: string, range: string): boolean;
  maxSatisfying(versions: string[], range: string): string | null;
  minVersion(range: string): { version: string } | null;
  Range: new (range: string) => { test(version: string): boolean };
};

describe("compatible semver patches for every actual consumer", () => {
  it("keeps all six locked and installed leaves on their patched existing majors", () => {
    const lock = lockSchema.parse(JSON.parse(readFileSync("package-lock.json", "utf8")));
    const rows = Object.keys(lock.packages).filter((path) => path.endsWith("node_modules/semver")).sort();
    expect(rows).toEqual(leaves.map(([path]) => path).sort());
    for (const [path, version] of leaves) {
      expect(lock.packages[path].version, path).toBe(version);
      const installed = packageSchema.parse(JSON.parse(readFileSync(resolve(path, "package.json"), "utf8")));
      expect(installed.version, path).toBe(version);
    }
  });

  it.each(consumers)("preserves harmless range APIs through %s", (consumer, version) => {
    // Resolve the real parent's dependency without executing that parent or
    // reading any CLI configuration, credentials, customer state or network.
    const modulesRoot = realpathSync(resolve("node_modules"));
    const parentRoot = realpathSync(resolve(modulesRoot, consumer));
    expect(relative(modulesRoot, parentRoot).replaceAll("\\", "/")).toBe(consumer);
    const parentPath = resolve(parentRoot, "package.json");
    const parent = parentSchema.parse(JSON.parse(readFileSync(parentPath, "utf8")));
    expect(parent.name).toBe(consumer);
    expect(parent.dependencies.semver).toBeTypeOf("string");
    const from = createRequire(parentPath);
    const installed = packageSchema.parse(JSON.parse(readFileSync(from.resolve("semver/package.json"), "utf8")));
    expect(installed.version).toBe(version);
    const semver = from("semver") as SemverApi;
    expect(semver.valid("v1.2.3")).toBe("1.2.3");
    expect(semver.validRange("not-a-range")).toBeNull();
    expect(semver.satisfies("1.9.0", "^1.2.3")).toBe(true);
    expect(semver.satisfies("2.0.0", "^1.2.3")).toBe(false);
    expect(semver.satisfies("1.4.0-beta.1", ">=1.2.3 <2.0.0")).toBe(false);
    expect(semver.maxSatisfying(["1.2.3", "1.9.0", "2.0.0"], "^1.2.3")).toBe("1.9.0");
    expect(semver.minVersion("^1.2.3")?.version).toBe("1.2.3");
    const range = new semver.Range("  >=1.2.3   <2.0.0  ");
    expect(range.test("1.9.0")).toBe(true);
    expect(range.test("2.0.0")).toBe(false);
  });
});
