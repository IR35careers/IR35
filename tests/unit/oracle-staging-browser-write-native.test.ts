/** Fake duplex frames only: no browser, HTTP, private home, keys or live backend. */
import { describe, expect, it, vi } from "vitest";
import { chromium } from "playwright-core";
import { createHash } from "node:crypto";
import { parseWriteBinding, beginOwnedBrowserCdc, QA_JOB_IDS, type BrowserWriteBinding,
  type runOwnedBrowserJourneys } from "../../scripts/oracle-staging-browser-write";
import { NativeRpcClient, PrivateFrames, nativeBrowserPlan, parseRpcRequest, publicBrowserBinding,
  publicJournal, runOwnedNativeStdio } from "../../scripts/oracle-staging-browser-write-native";

vi.mock("node:https", async importOriginal => {
  const actual = await importOriginal<typeof import("node:https")>();
  return { ...actual, request: vi.fn(() => { throw new Error("NETWORK_FORBIDDEN"); }) };
});

const sourceSHA = "a".repeat(40), slot = "writable-qa-20261128t110000z-0123abcd";
const token = "a".repeat(32) + "." + "b".repeat(32) + "." + "c".repeat(32);
function binding(): BrowserWriteBinding {
  return parseWriteBinding({ version: 1, scope: "OWNED_DISPOSABLE_STAGING_ONLY", sourceSHA, slot,
    fixture: "webqa01", origin: "https://staging.ir35careers.com", account: "anvesh.mannuru+ir35test@gmail.com",
    database: "ir35_p4_20261021t170139z_8be0fc2e_p8_webqa01",
    tunnel: { host: "127.0.0.1", port: 19443, fixture: "webqa01" },
    images: { web: { sourceSHA, digest: "sha256:" + "b".repeat(64) }, worker: { sourceSHA, digest: "sha256:" + "c".repeat(64) } },
    baselineManifestSHA256: "d".repeat(64), fixtureManifestSHA256: "e".repeat(64), originalRuntimeReadOnly: true,
    cloneHbaDenials: 8, applyRunner: "mock", smtpSink: true, acceptJobs: false, liveProvidersConfigured: false,
    publicPorts: 0, credentials: { username: "ir35", password: "f".repeat(48) } });
}
function sink(kind: "recovery" | "magiclink") {
  return "https://api-staging.ir35careers.com/auth/v1/verify?token=" + "a".repeat(56) + "&type=" + kind
    + "&redirect_to=" + encodeURIComponent("https://staging.ir35careers.com/auth/callback?next="
      + encodeURIComponent(kind === "recovery" ? "/account/reset" : "/dashboard"));
}
function terminal(index: number) {
  const failure = [null, "mock_ats_http_500", "mock_ats_timeout", "mock_unknown_outcome", "mock_captcha_required", "mock_input_required"][index];
  return { jobId: QA_JOB_IDS[index], applicationId: "11111111-1111-4111-8111-111111111111",
    status: index === 0 ? "submitted" : "failed", failure, mockReceipts: index === 0 ? 1 : 0,
    browserAttempts: 1, realEmailMessages: 0, employerPayloads: 0, queueAcknowledged: true };
}
function reply(id: number, operation: string, result: unknown) {
  return { version: 1, type: "reply", id, sourceSHA, slot, operation, ok: true, result };
}
function replies() {
  return [reply(1, "attest", { sourceSHA, slot, fixtureManifestSHA256: "e".repeat(64), verified: true }),
    reply(2, "sinkLink", sink("recovery")), reply(3, "requestMagicLink", { accepted: true, accountVerified: true, smtpSink: true }),
    reply(4, "sinkLink", sink("magiclink")),
    reply(5, "beginCdc", { subscribed: true, namedUserVerified: true, rlsRead: true, tokenPersisted: false }),
    ...QA_JOB_IDS.map((_, index) => reply(index + 6, "terminal", terminal(index)))];
}
async function* frames(values: unknown[]) { for (const value of values) yield Buffer.from(JSON.stringify(value) + "\n"); }
const names = ["recovery", "password-login", "magic-link", "job-search", "job-page", "save-job", "mock-apply", "account", "dashboard", "sitemap", "robots", "llms"];
function result() {
  return { status: "PASS", cases: names.map(name => ({ name, status: "PASS" })), headed: true, actualServerResponses: true,
    namedAccountOnly: true, mockOnly: true, credentialsPersisted: false, realEmailMessages: 0, employerRequests: 0,
    transportErrors: 0, nativeExecutionProven: true, phaseComplete: false, signupNewUserProven: false,
    googleLoginProven: false, realSmtpProven: false, magicLinkMode: "PRIVATE_GOTRUE_REQUEST_AND_BROWSER_CALLBACK" };
}
const fakeJourney: typeof runOwnedBrowserJourneys = async (input, native, journal) => {
  const value = parseWriteBinding(input);
  if (!native) throw new Error("FIXED_NATIVE_REQUIRED");
  await native.attest(value);
  expect(await native.sinkLink("recovery")).toBe(sink("recovery"));
  expect(await native.requestMagicLink()).toEqual({ accepted: true, accountVerified: true, smtpSink: true });
  expect(await native.sinkLink("magiclink")).toBe(sink("magiclink"));
  if (!native.onAuthenticated) throw new Error("NATIVE_CDC_REQUIRED");
  await native.onAuthenticated(token);
  for (const job of QA_JOB_IDS) await native.terminal(job);
  journal.put("recovery-result.json", { status: "PASS", actualServerResponses: true, rawValuesPrinted: false });
  return result() as Awaited<ReturnType<typeof runOwnedBrowserJourneys>>;
};

describe("owned native browser bridge source contracts (all backend/process I/O fake)", () => {
  it("defaults to source-only and rejects arbitrary invocation before stdin", () => {
    expect(nativeBrowserPlan([])).toMatchObject({ status: "SOURCE_ONLY", nativeExecutionProven: false, phaseComplete: false });
    expect(nativeBrowserPlan(["--dry-run"])).toEqual(nativeBrowserPlan([]));
    expect(nativeBrowserPlan(["--owned-private-stdio"])).toBeNull();
    expect(() => nativeBrowserPlan(["--url", "https://www.ir35careers.com"])).toThrow("FixedOwnedPrivateInvocationRequired");
  });
  it("removes credentials from the attestation request and rejects command/URL/credential arguments", () => {
    const projection = publicBrowserBinding(binding());
    expect(projection).not.toHaveProperty("credentials");
    const request = { version: 1, type: "rpc", id: 1, sourceSHA, slot, operation: "attest", args: { binding: projection } };
    expect(parseRpcRequest(request)).toEqual(request);
    for (const bad of [{ ...request, operation: "exec" }, { ...request, args: { command: "PRIVATE_SENTINEL" } },
      { ...request, id: true }, { ...request, url: "https://www.ir35careers.com" },
      { ...request, args: { binding: binding() } }]) expect(() => parseRpcRequest(bad)).toThrow();
  });
  it("parses bounded fragmented RAM frames and rejects partial/oversized/invalid UTF8", async () => {
    async function* chunks() { yield Buffer.from('{"value":'); yield Buffer.from('1}\n{"next":2}\n'); }
    const reader = new PrivateFrames(chunks());
    expect(await reader.next()).toEqual({ value: 1 }); expect(await reader.next()).toEqual({ next: 2 }); reader.clear();
    for (const body of [Buffer.from("{}"), Buffer.alloc(32769, 120), Buffer.from([255, 10])]) {
      async function* input() { yield body; }
      await expect(new PrivateFrames(input()).next()).rejects.toThrow("PrivateRpcFrameRejected_RawWithheld");
    }
  });
  it("calls exactly the five actual backend operations with matching source/slot/monotonic IDs", async () => {
    const sent: unknown[] = [], value = binding();
    const client = new NativeRpcClient(value, new PrivateFrames(frames(replies())), body => sent.push(JSON.parse(body.toString())));
    await fakeJourney(value, client, { put: () => undefined });
    expect(client.complete).toBe(true);
    expect(sent.map(item => (item as { id: number }).id)).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]);
    expect(JSON.stringify(sent)).not.toContain("f".repeat(48));
    expect(JSON.stringify(sent)).not.toContain(sink("recovery"));
  });
  it("rejects crossed-run replies and consumes the failed client without a retry", async () => {
    const response = { ...replies()[0]!, slot: slot.replace("0123abcd", "0123abce") };
    const sent: unknown[] = [], value = binding();
    const client = new NativeRpcClient(value, new PrivateFrames(frames([response])), body => sent.push(JSON.parse(body.toString())));
    await expect(client.attest(value)).rejects.toThrow("PrivateRpcFailed_RawWithheld_NoRetry");
    await expect(client.attest(value)).rejects.toThrow("PrivateRpcConcurrentOrClosed");
    expect(sent).toHaveLength(1); expect(client.complete).toBe(false);
  });
  it("rejects terminal-before-attestation and no RPC output is emitted", async () => {
    const send = vi.fn();
    const client = new NativeRpcClient(binding(), new PrivateFrames(frames([])), send);
    await expect(client.terminal(QA_JOB_IDS[0]!)).rejects.toThrow("PrivateRpcFailed");
    expect(send).not.toHaveBeenCalled();
  });
  it("strictly projects journal status/count/hash facts, not credentials, raw links or arbitrary file paths", () => {
    expect(publicJournal("recovery-result.json", { status: "PASS", actualServerResponses: true, rawValuesPrinted: false }))
      .toEqual({ status: "PASS", actualServerResponses: true, rawValuesPrinted: false });
    for (const [name, value] of [["../../private.json", {}],
      ["recovery-result.json", { status: "PASS", actualServerResponses: true, rawValuesPrinted: false, password: "PRIVATE_SENTINEL" }],
      ["recovery-intent.json", { operation: "recovery", retryAllowed: 0 }],
      ["mock-outcome-0-result.json", { status: "PASS", jobIdSHA256: createHash("sha256").update(QA_JOB_IDS[0]!).digest("hex"),
        deliveryStatus: "submitted", failure: sink("recovery"), visibleAfterReload: true, mockReceipts: 1,
        browserAttempts: 1, employerPayloads: 0, realEmailMessages: 0 }]] as const) {
      expect(() => publicJournal(name, value)).toThrow();
    }
  });
  it("runs only the injected fake journey and emits safe complete proof after all actual RPC replies", async () => {
    const launch = vi.spyOn(chromium, "launch").mockRejectedValue(new Error("BROWSER_FORBIDDEN"));
    try {
      const sent: unknown[] = [], value = binding();
      const observed = await runOwnedNativeStdio(frames([{ version: 1, type: "binding", binding: value }, ...replies()]),
        body => sent.push(JSON.parse(body.toString())), fakeJourney);
      expect(observed).toEqual(result());
      expect((sent.at(-1) as { type: string }).type).toBe("complete");
      expect(JSON.stringify(sent)).not.toContain("f".repeat(48));
      expect(JSON.stringify(sent)).not.toContain("token=");
      expect(launch).not.toHaveBeenCalled();
    } finally { launch.mockRestore(); }
  });
  it("does not turn a supplied PASS object into native proof without backend execution", async () => {
    const fake: typeof runOwnedBrowserJourneys = async () => result() as Awaited<ReturnType<typeof runOwnedBrowserJourneys>>;
    const sent: unknown[] = [];
    await expect(runOwnedNativeStdio(frames([{ version: 1, type: "binding", binding: binding() }]),
      body => sent.push(JSON.parse(body.toString())), fake)).rejects.toThrow("OwnedNativeBrowserFailed_RawWithheld");
    expect(sent).toEqual([]);
  });
  it("rejects invalid initial binding before invoking browser/backend and withholds raw errors", async () => {
    const run = vi.fn(fakeJourney), sent = vi.fn();
    const invalid = { version: 1, type: "binding", binding: { ...binding(), account: "PRIVATE_SENTINEL@invalid.test" } };
    await expect(runOwnedNativeStdio(frames([invalid]), sent, run)).rejects.toThrow("OwnedNativeBrowserFailed_RawWithheld");
    expect(run).not.toHaveBeenCalled(); expect(sent).not.toHaveBeenCalled();
  });
  it("preserves old callers: absent optional authenticated hook reads no browser storage", async () => {
    const evaluate = vi.fn(() => { throw new Error("STORAGE_MUST_NOT_BE_READ"); });
    const native = { attest: vi.fn(), sinkLink: vi.fn(), requestMagicLink: vi.fn(), terminal: vi.fn() };
    expect(await beginOwnedBrowserCdc({ evaluate }, native)).toEqual({ configured: false });
    expect(evaluate).not.toHaveBeenCalled();
  });
  it("hands only the exact owned browser access token to CDC in RAM and emits no token proof", async () => {
    const evaluate = vi.fn().mockResolvedValue(token);
    const onAuthenticated = vi.fn().mockResolvedValue({ subscribed: true, namedUserVerified: true, rlsRead: true, tokenPersisted: false });
    const native = { attest: vi.fn(), sinkLink: vi.fn(), requestMagicLink: vi.fn(), terminal: vi.fn(), onAuthenticated };
    const observed = await beginOwnedBrowserCdc({ evaluate }, native);
    expect(observed).toEqual({ configured: true });
    expect(onAuthenticated).toHaveBeenCalledExactlyOnceWith(token);
    expect(evaluate.mock.calls[0]?.[1]).toEqual({ key: "sb-staging-auth-token", account: "anvesh.mannuru+ir35test@gmail.com" });
    expect(JSON.stringify(observed)).not.toContain(token);
  });
  it("requires CDC proof for the native client and never echoes a failed token", async () => {
    const values = replies(); values[4] = reply(5, "beginCdc", { subscribed: true, namedUserVerified: true, rlsRead: true, tokenPersisted: true });
    const sent: unknown[] = [];
    await expect(runOwnedNativeStdio(frames([{ version: 1, type: "binding", binding: binding() }, ...values]),
      body => sent.push(JSON.parse(body.toString())), fakeJourney)).rejects.toThrow("OwnedNativeBrowserFailed_RawWithheld");
    expect(sent.filter(item => (item as { type: string }).type === "complete")).toEqual([]);
    expect(sent.filter(item => (item as { type: string }).type === "journal").some(item => JSON.stringify(item).includes(token))).toBe(false);
  });
});
