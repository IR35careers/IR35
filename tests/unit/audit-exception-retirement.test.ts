import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { evaluateDependencyAudit } from "../../scripts/security-audit";

describe("owner-approved retirement of unused withdrawn exceptions", () => {
  const active = JSON.parse(readFileSync("security/audit-exceptions.json", "utf8"));
  const retiredBytes = readFileSync("security/audit-exceptions-retired-20261130.json");
  const retired = JSON.parse(retiredBytes.toString("utf8"));
  const atExpiry = new Date("2026-11-30T00:00:00Z");
  const lock = { packages: { "node_modules/braces": { version: "3.0.3" } } };

  it("has no active exception and preserves the exact expired approval archive", () => {
    expect(active).toEqual([]);
    expect(createHash("sha256").update(retiredBytes).digest("hex"))
      .toBe("a8eaa449a863fde157218634963e4e855fd729c229095c0e5a930ea3145cc810");
    expect(retired.map((row: { expiresAt: string }) => row.expiresAt))
      .toEqual(["2026-11-30T00:00:00Z", "2026-11-30T00:00:00Z"]);
    expect(evaluateDependencyAudit({ auditReportVersion: 2, vulnerabilities: {} }, lock, active, atExpiry).problems).toEqual([]);
    expect(evaluateDependencyAudit({ auditReportVersion: 2, vulnerabilities: {} }, lock, retired, atExpiry).problems)
      .toHaveLength(2);
  });

  it("blocks both retired and previously unknown advisories without an archive fallback", () => {
    for (const id of ["GHSA-vfj7-8cjw-p6xm", "GHSA-aaaa-bbbb-cccc"]) {
      const report = { auditReportVersion: 2, vulnerabilities: {
        braces: { name: "braces", nodes: ["node_modules/braces"], via: [{ name: "braces",
          title: "Synthetic finding", url: `https://github.com/advisories/${id}` }] },
      } };
      const result = evaluateDependencyAudit(report, lock, active, atExpiry);
      expect(result.accepted).toEqual([]);
      expect(result.problems).toEqual([`braces: ${id} (3.0.3)`]);
    }
  });
});
