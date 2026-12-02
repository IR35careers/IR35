import { EventEmitter } from "node:events";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import type { AddressInfo } from "node:net";
import { describe, expect, it } from "vitest";
import { z } from "zod";

const require = createRequire(import.meta.url);
const lockedPackage = z.object({
  version: z.string().optional(),
  dependencies: z.record(z.string(), z.string()).optional(),
}).passthrough();
const lockSchema = z.object({ packages: z.record(z.string(), lockedPackage) });
const packageSchema = z.object({ version: z.string() }).passthrough();
const consumers = [
  { parent: "lighthouse", expected: "7.5.14" },
  { parent: "puppeteer-core", expected: "8.23.0" },
] as const;

interface OwnedPeer extends EventEmitter {
  send(data: string): void;
  ping(data: string): void;
  terminate(): void;
}
interface OwnedServer extends EventEmitter {
  clients: Set<OwnedPeer>;
  address(): AddressInfo | string | null;
  close(callback: (error?: Error) => void): void;
}
interface WebSocketConstructor {
  new(url: string, options: {
    followRedirects: false; perMessageDeflate: false; handshakeTimeout: number; maxPayload: number;
  }): OwnedPeer;
  Server: new(options: {
    host: "127.0.0.1"; port: 0; clientTracking: true; perMessageDeflate: false; maxPayload: number;
  }) => OwnedServer;
}

function installedFrom(parent: string) {
  const from = createRequire(require.resolve(parent));
  return {
    api: from("ws") as WebSocketConstructor,
    version: packageSchema.parse(JSON.parse(readFileSync(from.resolve("ws/package.json"), "utf8"))).version,
  };
}

function textFrame(data: unknown): string | null {
  // ws7 exposes text as string; ws8 exposes Buffer. Preserve each caller's actual API.
  return typeof data === "string" ? data : Buffer.isBuffer(data) ? data.toString("utf8") : null;
}

async function ownedLoopbackExchange(WebSocket: WebSocketConstructor) {
  const server = new WebSocket.Server({
    host: "127.0.0.1", port: 0, clientTracking: true, perMessageDeflate: false, maxPayload: 1024,
  });
  let client: OwnedPeer | undefined;
  let port: number | undefined;
  let receivedMessage = 0, receivedPong = 0, acceptedConnections = 0;
  try {
    await new Promise<void>((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error("Owned loopback listen deadline")), 2000);
      server.once("error", () => { clearTimeout(timeout); reject(new Error("Owned loopback listen failed")); });
      server.once("listening", () => { clearTimeout(timeout); resolve(); });
    });
    const address = server.address();
    if (!address || typeof address === "string" || address.address !== "127.0.0.1"
      || address.family !== "IPv4" || address.port < 1 || address.port > 65535) {
      throw new Error("Exact IPv4 loopback listener required");
    }
    port = address.port;
    await new Promise<void>((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error("Owned loopback exchange deadline")), 3000);
      const fail = () => { clearTimeout(timeout); reject(new Error("Owned loopback exchange failed")); };
      const complete = () => {
        if (receivedMessage === 1 && receivedPong === 1) { clearTimeout(timeout); resolve(); }
      };
      server.on("error", fail);
      server.once("connection", (peer: OwnedPeer, request: { socket: { remoteAddress?: string } }) => {
        acceptedConnections += 1;
        if (request.socket.remoteAddress !== "127.0.0.1" || acceptedConnections !== 1) {
          peer.terminate(); fail(); return;
        }
        peer.on("error", fail);
        peer.once("message", (data: unknown) => {
          if (textFrame(data) !== "owned-public-message") { fail(); return; }
          peer.send("owned-public-echo");
        });
      });
      // The only address is this owned ephemeral listener; no DNS, redirects or external peer.
      client = new WebSocket("ws://127.0.0.1:" + port, {
        followRedirects: false, perMessageDeflate: false, handshakeTimeout: 2000, maxPayload: 1024,
      });
      client.on("error", fail);
      client.once("message", (data: unknown) => {
        if (textFrame(data) !== "owned-public-echo") { fail(); return; }
        receivedMessage += 1; complete();
      });
      client.once("pong", (data: unknown) => {
        if (!Buffer.isBuffer(data) || data.toString("utf8") !== "owned-public-ping") { fail(); return; }
        receivedPong += 1; complete();
      });
      client.once("open", () => {
        client!.send("owned-public-message");
        client!.ping("owned-public-ping");
      });
    });
  } finally {
    // Clean only objects created above; never kill other processes or use a flood/exploit fixture.
    client?.terminate();
    for (const peer of server.clients) peer.terminate();
    await new Promise<void>((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error("Owned loopback cleanup deadline")), 2000);
      server.close((error) => {
        clearTimeout(timeout);
        if (error) reject(new Error("Owned loopback cleanup failed")); else resolve();
      });
    });
  }
  return { receivedMessage, receivedPong, acceptedConnections, closed: server.address() === null };
}

describe("compatible patched ws consumers", () => {
  it("locks every ws resolution to the patched existing major without a new override", () => {
    const lock = lockSchema.parse(JSON.parse(readFileSync("package-lock.json", "utf8")));
    const rows = Object.entries(lock.packages).filter(([path]) => path.endsWith("node_modules/ws"));
    expect(rows.map(([path, row]) => [path, row.version])).toEqual([
      ["node_modules/puppeteer-core/node_modules/ws", "8.23.0"],
      ["node_modules/ws", "7.5.14"],
    ]);
    const manifest = z.object({ overrides: z.unknown().optional() }).passthrough()
      .parse(JSON.parse(readFileSync("package.json", "utf8")));
    expect(JSON.stringify(manifest.overrides ?? {})).not.toContain('"ws"');
  });

  it("resolves each real caller to its compatible patched API", () => {
    const lock = lockSchema.parse(JSON.parse(readFileSync("package-lock.json", "utf8")));
    expect(lock.packages["node_modules/lighthouse"].dependencies?.ws).toBe("^7.0.0");
    expect(lock.packages["node_modules/puppeteer-core"].dependencies?.ws).toMatch(/^\^8\.22\.[01]$/);
    for (const consumer of consumers) {
      const installed = installedFrom(consumer.parent);
      expect(installed.version).toBe(consumer.expected);
      expect(typeof installed.api).toBe("function");
      expect(typeof installed.api.Server).toBe("function");
    }
  });

  for (const consumer of consumers) {
    it("preserves " + consumer.parent + " message and one automatic ping/pong on owned IPv4 loopback", async () => {
      expect(await ownedLoopbackExchange(installedFrom(consumer.parent).api)).toEqual({
        receivedMessage: 1, receivedPong: 1, acceptedConnections: 1, closed: true,
      });
    }, 10_000);
  }
});
