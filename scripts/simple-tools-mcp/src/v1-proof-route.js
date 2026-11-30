// The bounded raw /v1 route:  exactly the two relay actions the deployment proofs
// (git_relay.deploy_proof ExternalProof and BootstrapProof) call from outside the
// relay host, at the proof's own hardcoded public endpoint.
//
//   POST /v1/wf_repo_get
//   POST /v1/wf_file_patch
//
// The proofs' contract needs the relay's own answer byte-for-byte:  the read probe
// must see the repository JSON the relay returned, and the negative probe is
// PROVEN only by the relay's exact refusal string, so the hosted MCP tool
// envelope (which collapses refusals into workflow_request_refused) cannot carry
// them.  The caller's bearer passes unchanged and only the Worker-held Access
// pair is added, so the relay authenticates the seat row's own bearer, applies
// its policy and rate caps, and audits the denied probe under its proof-id path.
// The Worker adds no policy of its own - the same contract as the git route.
// Every other /v1 action stays unreachable here;  fleet callers keep the hosted
// MCP tools.  Redirects are never followed, so neither the bearer nor the Access
// pair can be carried to another host.

import { GR_SECRETS, GR_UNAVAILABLE_REASON, grUpstreamUrl, resolveGrSecrets } from "./gr-tools.js";

const PATH = /^\/v1\/(wf_repo_get|wf_file_patch)$/;
const REQUEST_HEADERS = ["Authorization", "Content-Type", "Content-Length"];
const RESPONSE_HEADERS = ["Content-Type", "Content-Encoding", "Cache-Control"];
// Proof bodies are a few hundred bytes;  the relay enforces its own per-action
// bounds, so this is only a first screen matching the hosted workflow stream cap.
const MAX_REQUEST_BYTES = 1024 * 1024;

function refuse(status, body) {
  const payload = typeof body === "string" ? { error: body } : body;
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}

export function isV1ProofPath(pathname) {
  return PATH.test(pathname);
}

export async function serveV1Proof(request, env, { fetchImpl = globalThis.fetch?.bind(globalThis), secrets = resolveGrSecrets } = {}) {
  const url = new URL(request.url);
  if (!PATH.test(url.pathname)) return refuse(404, "not found");
  if (request.method !== "POST") return refuse(405, "method not allowed");
  if (url.search) return refuse(400, "no query is accepted");
  if (!(request.headers.get("Authorization") || "").startsWith("Bearer ")) return refuse(401, "unauthenticated");
  const length = Number(request.headers.get("Content-Length") || "0");
  if (!Number.isInteger(length) || length < 1 || length > MAX_REQUEST_BYTES) {
    return refuse(411, "a Content-Length within the byte bound is required");
  }
  // Name exactly what is missing:  a generic not_configured leaves operators
  // guessing which variable to fix.  Names only, never values.
  const base = grUpstreamUrl(env.GR_UPSTREAM_URL);
  const { accessId, accessSecret } = await secrets(env);
  const missing = [];
  if (!base) missing.push("GR_UPSTREAM_URL");
  if (!accessId) missing.push(GR_SECRETS.accessId);
  if (!accessSecret) missing.push(GR_SECRETS.accessSecret);
  if (missing.length) {
    return refuse(503, { error: "not_configured", reason: GR_UNAVAILABLE_REASON.RELAY_ENV_MISSING, missing });
  }
  const headers = new Headers({
    "CF-Access-Client-Id": accessId,
    "CF-Access-Client-Secret": accessSecret,
    "User-Agent": "simple-tools-mcp/v1-proof-route",
  });
  for (const name of REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  let upstream;
  try {
    upstream = await fetchImpl(`${base}${url.pathname}`, {
      method: "POST",
      headers,
      body: request.body,
      redirect: "manual",
    });
  } catch {
    return refuse(502, "upstream_unavailable");
  }
  // A redirect must never be relayed:  the caller would either follow it with
  // the Access pair attached or see a foreign location.  Normalize to a plain
  // server error instead.
  if (upstream.status >= 300 && upstream.status < 400) return refuse(502, "upstream_redirect_refused");
  const out = new Headers();
  for (const name of RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value) out.set(name, value);
  }
  // Status and body pass verbatim:  the proof matches the relay's exact
  // refusal strings, and a collapsed or rewritten answer is no proof.
  return new Response(upstream.body, { status: upstream.status, headers: out, encodeBody: "manual" });
}
