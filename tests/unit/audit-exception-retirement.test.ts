import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { evaluateDependencyAudit } from "../../scripts/security-audit";

describe("owner-approved retirement of unused withdrawn exceptions", () => {
  const active = JSON.parse(readFileSync("security/audit-exceptions.json", "utf8"));
  const retiredBytes = readFileSync("security/audit-exceptions-retired-20261201.json");
  const retired = JSON.parse(retiredBytes.toString("utf8"));
  const now = new Date("2026-12-01T00:00:00Z");
  const lock = { packages: {
    "node_modules/braces": { version: "3.0.3" },
    "node_modules/sprintf-js": { version: "1.0.3" },
  } };

  it("uses no active exception while preserving the exact expired main-branch approval", () => {
    expect(active).toEqual([]);
    expect(createHash("sha256").update(retiredBytes).digest("hex"))
      .toBe("7d7404d61c33d84008d57a0f648431840c6574cbe55f1b2b2226acbc3c7be5b4");
    expect(retired.map((row: { expiresAt: string }) => row.expiresAt))
      .toEqual(["2026-11-30T00:00:00Z", "2026-11-30T00:00:00Z"]);
    expect(evaluateDependencyAudit({ auditReportVersion: 2, vulnerabilities: {} }, lock, active, now).problems)
      .toEqual([]);
    expect(evaluateDependencyAudit({ auditReportVersion: 2, vulnerabilities: {} }, lock, retired, now).problems)
      .toEqual(["Expired exception: GHSA-vfj7-8cjw-p6xm", "Expired exception: GHSA-hp3w-g68c-fv3c"]);
  });

  it("blocks both retired advisory IDs and an unknown advisory without an archive fallback", () => {
    for (const [name, id, version] of [
      ["braces", "GHSA-vfj7-8cjw-p6xm", "3.0.3"],
      ["sprintf-js", "GHSA-hp3w-g68c-fv3c", "1.0.3"],
      ["braces", "GHSA-aaaa-bbbb-cccc", "3.0.3"],
    ]) {
      const report = { auditReportVersion: 2, vulnerabilities: {
        [name]: { name, nodes: [`node_modules/${name}`], via: [{ name,
          title: "Synthetic finding", url: `https://github.com/advisories/${id}` }] },
      } };
      const result = evaluateDependencyAudit(report, lock, active, now);
      expect(result.accepted).toEqual([]);
      expect(result.problems).toEqual([`${name}: ${id} (${version})`]);
    }
  });
});
