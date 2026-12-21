import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { transformWithOxc, version } from "vite";

describe("Vite development toolchain (GHSA-p4f5-76q4-ffq7)", () => {
  it("uses the reviewed patched development-only release on every path", () => {
    const lock = JSON.parse(readFileSync("package-lock.json", "utf8"));
    const paths = Object.keys(lock.packages).filter(path => path.endsWith("node_modules/vite"));
    expect(paths).toEqual(["node_modules/vite"]);
    expect(lock.packages[paths[0]]).toMatchObject({ dev: true, version: "8.2.6" });
    expect(version).toBe("8.2.6");
  });

  it("transforms a typed module without opening a development server", async () => {
    const result = await transformWithOxc("export const value: number = 17;", "fixture.ts", { lang: "ts" });
    expect(result.code).toContain("value");
    expect(result.code).toContain("17");
    expect(result.code).not.toContain(": number");
  });
});
