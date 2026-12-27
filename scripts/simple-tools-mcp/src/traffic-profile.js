// AFC-617: sample request shape without reading another byte of the body,
// trusting a client-supplied MCP header, or storing any caller identifiers.
import { AsyncLocalStorage } from "node:async_hooks";

export const TRAFFIC_SAMPLE_EVERY = 32;
const active = new AsyncLocalStorage();
const HTTP = new Set(["GET", "POST", "HEAD", "OPTIONS", "DELETE"]);
const ROUTES = new Set([
  "mcp", "health", "wake", "wa", "spike", "linear_health", "token", "gr_verify",
  "gr_assert_verify", "authorize", "metadata", "admin", "git", "proof", "linear_webhook", "unknown", "host_refused",
]);

const FRAME_KEYS = new Set(["jsonrpc", "id", "method", "params"]);

export function noteTrafficRoute(kind) {
  const sample = active.getStore();
  if (sample) sample.route = ROUTES.has(kind) ? kind : "other";
}

export function noteTrafficFrame(frame) {
  const sample = active.getStore();
  if (!sample) return;
  if (Array.isArray(frame)) { sample.rpc = "batch"; return; }
  if (frame?.jsonrpc !== "2.0" || typeof frame.method !== "string"
    || Object.keys(frame).some((key) => !FRAME_KEYS.has(key))) {
    sample.rpc = "invalid";
    return;
  }
  switch (frame.method) {
    case "initialize": sample.rpc = "initialize"; break;
    case "tools/list": sample.rpc = "list"; break;
    case "tools/call": sample.rpc = "tool"; break;
    case "ping": sample.rpc = "ping"; break;
    default: sample.rpc = frame.method.startsWith("notifications/") && !Object.hasOwn(frame, "id") ? "notification" : "other";
  }
}

/** One bounded log line per sampled invocation, independent of request behavior. */
export function profileTraffic(request, serve, { random = Math.random, log = console.log } = {}) {
  if (random() >= 1 / TRAFFIC_SAMPLE_EVERY) return serve();
  const sample = {
    event: "worker_traffic_sample",
    sample_every: TRAFFIC_SAMPLE_EVERY,
    http: HTTP.has(request.method) ? request.method : "other",
    route: "unclassified",
    rpc: "unclassified",
    status: null,
  };
  return active.run(sample, async () => {
    try {
      const response = await serve();
      sample.status = response.status;
      return response;
    } finally {
      // Observability must never change a response, including a thrown error.
      try { log(JSON.stringify(sample)); } catch { /* log unavailable */ }
    }
  });
}
