/** Actual headed-browser entry for the owning private QA CLI.
 * Stdin/stdout are PRIVATE duplex RPC pipes, not console logs. The root CLI
 * must supply its already-pinned SSH peer and attested loopback tunnel.
 * No file/env/argv credentials, default activation, fake backend or P5 bootstrap.
 */
import { z } from "zod";
import { createHash } from "node:crypto";
import { browserWriteBinding, parseWriteBinding, checkPersistedMock, privateSinkLink,
  runOwnedBrowserJourneys, QA_JOB_IDS, type BrowserWriteBinding, type OwnedQaNativeBindings,
  type WriteQaJournal } from "./oracle-staging-browser-write";

const sourceSHA = z.string().regex(/^[a-f0-9]{40}$/);
const slot = z.string().regex(/^writable-qa-[0-9]{8}t[0-9]{6}z-[a-f0-9]{8}$/);
const sha256 = z.string().regex(/^[a-f0-9]{64}$/);
const base = { version: z.literal(1), type: z.literal("rpc"), id: z.number().int().min(1).max(16), sourceSHA, slot };
export const rpcRequest = z.discriminatedUnion("operation", [
  z.strictObject({ ...base, operation: z.literal("attest"), args: z.strictObject({ binding: z.record(z.string(), z.unknown()) }) }),
  z.strictObject({ ...base, operation: z.literal("sinkLink"), args: z.strictObject({ kind: z.enum(["recovery", "magiclink"]) }) }),
  z.strictObject({ ...base, operation: z.literal("requestMagicLink"), args: z.strictObject({}) }),
  z.strictObject({ ...base, operation: z.literal("beginCdc"), args: z.strictObject({ accessToken: z.string().min(32).max(8192)
    .regex(/^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/) }) }),
  z.strictObject({ ...base, operation: z.literal("terminal"), args: z.strictObject({ jobId: z.enum(QA_JOB_IDS as [string, ...string[]]) }) }),
]);
type RpcRequest = z.infer<typeof rpcRequest>;
const reply = z.strictObject({ version: z.literal(1), type: z.literal("reply"), id: z.number().int().min(1).max(16),
  sourceSHA, slot, operation: z.enum(["attest", "sinkLink", "requestMagicLink", "beginCdc", "terminal"]),
  ok: z.literal(true), result: z.unknown() });
const attestation = z.strictObject({ sourceSHA, slot, fixtureManifestSHA256: sha256, verified: z.literal(true) });
const otp = z.strictObject({ accepted: z.literal(true), accountVerified: z.literal(true), smtpSink: z.literal(true) });
const cdc = z.strictObject({ subscribed: z.literal(true), namedUserVerified: z.literal(true), rlsRead: z.literal(true), tokenPersisted: z.literal(false) });
const journeys = ["recovery", "password-login", "magic-link", "job-search", "job-page", "save-job",
  "mock-apply", "account", "dashboard", "sitemap", "robots", "llms"] as const;
const finalResult = z.strictObject({
  status: z.literal("PASS"), cases: z.array(z.strictObject({ name: z.enum(journeys), status: z.literal("PASS") })).length(12),
  headed: z.literal(true), actualServerResponses: z.literal(true), namedAccountOnly: z.literal(true),
  mockOnly: z.literal(true), credentialsPersisted: z.literal(false), realEmailMessages: z.literal(0),
  employerRequests: z.literal(0), transportErrors: z.literal(0), nativeExecutionProven: z.literal(true),
  phaseComplete: z.literal(false), signupNewUserProven: z.literal(false), googleLoginProven: z.literal(false),
  realSmtpProven: z.literal(false), magicLinkMode: z.literal("PRIVATE_GOTRUE_REQUEST_AND_BROWSER_CALLBACK"),
}).superRefine((value, context) => {
  if (value.cases.some((item, index) => item.name !== journeys[index]))
    context.addIssue({ code: "custom", message: "Exact actual journey sequence required" });
});
const MAX_FRAME = 32768;

export class NativeBrowserError extends Error {
  constructor(code: string) { super(/^[A-Za-z0-9_]{1,120}$/.test(code) ? code : "NativeBrowserErrorWithheld"); }
}

export function publicBrowserBinding(value: BrowserWriteBinding): Record<string, unknown> {
  const checked = parseWriteBinding(value);
  return Object.fromEntries(Object.entries(checked).filter(([key]) => key !== "credentials"));
}
export function parseRpcRequest(value: unknown): RpcRequest {
  const checked = rpcRequest.safeParse(value);
  if (!checked.success) throw new NativeBrowserError("ExactPrivateRpcRequestRequired");
  if (checked.data.operation === "attest") {
    const projection = checked.data.args.binding;
    if (Object.hasOwn(projection, "credentials")) throw new NativeBrowserError("CredentialsMustNotRoundTrip");
    const full = parseWriteBinding({ ...projection, credentials: { username: "ir35", password: "0".repeat(48) } });
    if (full.sourceSHA !== checked.data.sourceSHA || full.slot !== checked.data.slot)
      throw new NativeBrowserError("PrivateRpcRunMismatch");
  }
  return checked.data;
}

export class PrivateFrames {
  private readonly iterator: AsyncIterator<Uint8Array>;
  private pending = Buffer.alloc(0);
  private ended = false;
  constructor(input: AsyncIterable<Uint8Array>) { this.iterator = input[Symbol.asyncIterator](); }
  async next(): Promise<unknown> {
    try {
      while (true) {
        const newline = this.pending.indexOf(10);
        if (newline >= 0) {
          if (newline + 1 > MAX_FRAME) throw new Error();
          const body = Buffer.from(this.pending.subarray(0, newline));
          const rest = Buffer.from(this.pending.subarray(newline + 1)); this.pending.fill(0); this.pending = rest;
          try { return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(body)); }
          finally { body.fill(0); }
        }
        if (this.ended || this.pending.length >= MAX_FRAME) throw new Error();
        const chunk = await this.iterator.next();
        if (chunk.done) { this.ended = true; throw new Error(); }
        if (!(chunk.value instanceof Uint8Array) || chunk.value.byteLength > MAX_FRAME
          || this.pending.length + chunk.value.byteLength > MAX_FRAME * 2) throw new Error();
        const owned = Buffer.from(chunk.value);
        const combined = Buffer.concat([this.pending, owned]); this.pending.fill(0); owned.fill(0); this.pending = combined;
      }
    } catch { this.pending.fill(0); throw new NativeBrowserError("PrivateRpcFrameRejected_RawWithheld"); }
  }
  clear() { this.pending.fill(0); this.pending = Buffer.alloc(0); }
}

function sendFrame(send: (body: Buffer) => void, value: unknown) {
  const body = Buffer.from(JSON.stringify(value) + "\n");
  if (body.length > MAX_FRAME) { body.fill(0); throw new NativeBrowserError("PrivateFrameLimit"); }
  try { send(body); } finally { body.fill(0); }
}

export function publicJournal(name: string, value: unknown): unknown {
  const intent = z.strictObject({ operation: z.enum(journeys), retryAllowed: z.literal(false) });
  const success = z.strictObject({ status: z.literal("PASS"), actualServerResponses: z.literal(true), rawValuesPrinted: z.literal(false) });
  const failure = z.strictObject({ status: z.literal("FAIL"), code: z.literal("ActualBrowserJourneyFailed_RawWithheld") });
  const match = /^(recovery|password-login|magic-link|job-search|job-page|save-job|mock-apply|account|dashboard|sitemap|robots|llms)-(intent|result)\.json$/.exec(name);
  if (match) {
    if (match[2] === "intent") {
      const parsed = intent.safeParse(value);
      if (!parsed.success || parsed.data.operation !== match[1]) throw new NativeBrowserError("PublicJournalProjectionRequired");
      return parsed.data;
    }
    const parsed = z.union([success, failure]).safeParse(value);
    if (parsed.success) return parsed.data;
  }
  if (name === "browser-failure.json") {
    const parsed = z.strictObject({ status: z.literal("FAIL"), case: z.enum(["launch", ...journeys]),
      code: z.literal("BrowserWriteFailed_RawWithheld") }).safeParse(value);
    if (parsed.success) return parsed.data;
  }
  const outcome = /^mock-outcome-([0-5])-result\.json$/.exec(name);
  if (outcome) {
    const parsed = z.strictObject({ status: z.literal("PASS"), jobIdSHA256: sha256,
      deliveryStatus: z.enum(["submitted", "failed"]), failure: z.string().nullable(), visibleAfterReload: z.literal(true),
      mockReceipts: z.number().int().min(0).max(1), browserAttempts: z.literal(1), employerPayloads: z.literal(0),
      realEmailMessages: z.literal(0) }).safeParse(value);
    if (parsed.success) {
      const index = Number(outcome[1]);
      const failures = [null, "mock_ats_http_500", "mock_ats_timeout", "mock_unknown_outcome", "mock_captcha_required", "mock_input_required"];
      if (parsed.data.jobIdSHA256 !== createHash("sha256").update(QA_JOB_IDS[index]!).digest("hex")
        || parsed.data.deliveryStatus !== (index === 0 ? "submitted" : "failed")
        || parsed.data.failure !== failures[index] || parsed.data.mockReceipts !== (index === 0 ? 1 : 0))
        throw new NativeBrowserError("PublicMockOutcomeProjectionRequired");
      return parsed.data;
    }
  }
  throw new NativeBrowserError("PublicJournalProjectionRequired");
}

export class NativeRpcClient implements OwnedQaNativeBindings {
  private nextId = 1;
  private busy = false;
  private failed = false;
  private position = 0;
  private proofs = 0;
  constructor(private readonly binding: BrowserWriteBinding, private readonly frames: PrivateFrames,
    private readonly send: (body: Buffer) => void) {}
  private async call(operation: RpcRequest["operation"], args: RpcRequest["args"]): Promise<unknown> {
    if (this.busy || this.failed) throw new NativeBrowserError("PrivateRpcConcurrentOrClosed");
    this.busy = true;
    try {
      const request = parseRpcRequest({ version: 1, type: "rpc", id: this.nextId++, sourceSHA: this.binding.sourceSHA,
        slot: this.binding.slot, operation, args });
      const expected = ["attest", "sinkLink:recovery", "requestMagicLink", "sinkLink:magiclink", "beginCdc",
        ...QA_JOB_IDS.map(job => "terminal:" + job)];
      const signature = request.operation === "sinkLink" ? "sinkLink:" + request.args.kind
        : request.operation === "terminal" ? "terminal:" + request.args.jobId : request.operation;
      if (signature !== expected[this.position++]) throw new NativeBrowserError("PrivateRpcOrderingRejected");
      sendFrame(this.send, request);
      const checked = reply.safeParse(await this.frames.next());
      if (!checked.success || checked.data.id !== request.id || checked.data.operation !== operation
        || checked.data.sourceSHA !== this.binding.sourceSHA || checked.data.slot !== this.binding.slot)
        throw new NativeBrowserError("ExactPrivateRpcReplyRequired");
      return checked.data.result;
    } catch { this.failed = true; throw new NativeBrowserError("PrivateRpcFailed_RawWithheld_NoRetry"); }
    finally { this.busy = false; }
  }
  async attest(binding: BrowserWriteBinding) {
    if (binding.sourceSHA !== this.binding.sourceSHA || binding.slot !== this.binding.slot)
      throw new NativeBrowserError("PrivateRpcRunMismatch");
    const checked = attestation.safeParse(await this.call("attest", { binding: publicBrowserBinding(binding) }));
    if (!checked.success || checked.data.sourceSHA !== binding.sourceSHA || checked.data.slot !== binding.slot
      || checked.data.fixtureManifestSHA256 !== binding.fixtureManifestSHA256)
      throw new NativeBrowserError("IndependentFixtureAttestationRequired");
    this.proofs++; return checked.data;
  }
  async sinkLink(kind: "recovery" | "magiclink") {
    const value = await this.call("sinkLink", { kind });
    privateSinkLink(value, kind); // Validate actual URL, but let the real browser exchange it.
    this.proofs++;
    return value as string;
  }
  async requestMagicLink() {
    const checked = otp.safeParse(await this.call("requestMagicLink", {}));
    if (!checked.success) throw new NativeBrowserError("ActualPrivateOtpRequestRequired");
    this.proofs++; return checked.data;
  }
  async terminal(jobId: string) {
    const observed = await this.call("terminal", { jobId: jobId as typeof QA_JOB_IDS[number] });
    const checked = checkPersistedMock(observed, QA_JOB_IDS.indexOf(jobId));
    this.proofs++; return checked;
  }
  async onAuthenticated(accessToken: string) {
    const observed = cdc.safeParse(await this.call("beginCdc", { accessToken }));
    if (!observed.success) throw new NativeBrowserError("ActualNamedUserCdcSubscriptionRequired");
    this.proofs++; return observed.data;
  }
  get complete() { return !this.failed && !this.busy && this.position === 11 && this.proofs === 11; }
}

export async function runOwnedNativeStdio(input: AsyncIterable<Uint8Array>, send: (body: Buffer) => void,
  run: typeof runOwnedBrowserJourneys = runOwnedBrowserJourneys) {
  const frames = new PrivateFrames(input);
  let binding: BrowserWriteBinding | undefined;
  try {
    const first = z.strictObject({ version: z.literal(1), type: z.literal("binding"), binding: browserWriteBinding }).safeParse(await frames.next());
    if (!first.success) throw new NativeBrowserError("OwnedPrivateBindingFrameRequired");
    binding = first.data.binding;
    const native = new NativeRpcClient(binding, frames, send);
    const journal: WriteQaJournal = { put: (name, value) => sendFrame(send, { version: 1, type: "journal",
      sourceSHA: binding!.sourceSHA, slot: binding!.slot, name, value: publicJournal(name, value) }) };
    const observed = finalResult.safeParse(await run(binding, native, journal));
    if (!observed.success || !native.complete) throw new NativeBrowserError("AllActualBrowserResultsRequired");
    sendFrame(send, { version: 1, type: "complete", sourceSHA: binding.sourceSHA, slot: binding.slot, result: observed.data });
    return observed.data;
  } catch { throw new NativeBrowserError("OwnedNativeBrowserFailed_RawWithheld"); }
  finally { if (binding) binding.credentials.password = ""; frames.clear(); }
}

export function nativeBrowserPlan(argv: string[]) {
  if (!argv.length || argv.join(" ") === "--dry-run") return { status: "SOURCE_ONLY", nativeExecutionProven: false,
    phaseComplete: false, cutover: false, rootPinnedSshAndOwnedTunnelRequired: true, credentials: "RAM_STDIN_ONLY" };
  if (argv.join(" ") !== "--owned-private-stdio") throw new NativeBrowserError("FixedOwnedPrivateInvocationRequired");
  return null;
}

if (process.argv[1]?.replaceAll("\\", "/").endsWith("/oracle-staging-browser-write-native.ts")) {
  process.stdout.on("error", () => { process.exitCode = 1; process.stdin.destroy(); });
  void (async () => {
    try {
      const plan = nativeBrowserPlan(process.argv.slice(2));
      if (plan) process.stdout.write(JSON.stringify(plan) + "\n");
      else await runOwnedNativeStdio(process.stdin, body => {
        const owned = Buffer.from(body);
        process.stdout.write(owned, () => owned.fill(0));
      });
    } catch {
      process.stdout.write(JSON.stringify({ version: 1, type: "failure", code: "OwnedNativeBrowserFailed_RawWithheld",
        nativeExecutionProven: false, phaseComplete: false, cutover: false }) + "\n");
      process.exitCode = 1;
    }
  })();
}
