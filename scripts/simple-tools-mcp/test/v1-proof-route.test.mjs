// The bounded /v1 proof route: two actions only, bearer unchanged, Access pair added and never returned, answer verbatim.
import assert from "node:assert/strict";
import test from "node:test";

import { isV1ProofPath, serveV1Proof } from "../src/v1-proof-route.js";
import { GR_UNAVAILABLE_REASON } from "../src/gr-tools.js";

const ENV = { GR_UPSTREAM_URL: "https://relay.example" };
const SECRETS = async () => ({ accessId: "access-id", accessSecret: "access-secret" });
const AUTH = { Authorization: "Bearer seat-bearer", "Content-Type": "application/json" };
const URL_ = (a) => `https://agents.example/v1/${a}`;

function upstream(status = 200, headers = { "Content-Type": "application/json" }, body = "{}") {
  const calls = [];
  const fetchImpl = async (url, init) => { calls.push({ url, init }); return new Response(body, { status, headers }); };
  return { calls, fetchImpl };
}
const post = (action, extra = {}) => new Request(URL_(action), { method: "POST", body: "{}", headers: { ...AUTH, "Content-Length": "2", ...extra } });

test("path allowlist is exactly the two proof actions", () => {
  assert.equal(isV1ProofPath("/v1/wf_repo_get"), true);
  assert.equal(isV1ProofPath("/v1/wf_file_patch"), true);
  for (const p of ["/v1/wf_file_put", "/v1/open_pr", "/v1/", "/v1/wf_repo_get/x", "/v1/../git/x", "/v2/wf_repo_get"]) assert.equal(isV1ProofPath(p), false, p);
});

test("bearer passes unchanged, Access pair added, answer returned verbatim", async () => {
  const body = '{"error":"default branch is not writable"}';
  const { calls, fetchImpl } = upstream(400, { "Content-Type": "application/json", "Set-Cookie": "a=b", "CF-Access-Client-Secret": "leak" }, body);
  const resp = await serveV1Proof(post("wf_file_patch", { Cookie: "x=y" }), ENV, { fetchImpl, secrets: SECRETS });
  assert.equal(resp.status, 400);
  assert.equal(await resp.text(), body);
  assert.equal(resp.headers.get("Set-Cookie"), null);
  assert.equal(resp.headers.get("CF-Access-Client-Secret"), null);
  assert.equal(calls[0].url, "https://relay.example/v1/wf_file_patch");
  const sent = calls[0].init.headers;
  assert.equal(sent.get("Authorization"), "Bearer seat-bearer");
  assert.equal(sent.get("CF-Access-Client-Id"), "access-id");
  assert.equal(sent.get("CF-Access-Client-Secret"), "access-secret");
  assert.equal(sent.get("Cookie"), null);
  assert.equal(calls[0].init.redirect, "manual");
  assert.equal(calls[0].init.method, "POST");
});

test("401 from the relay passes through (bootstrap proof relies on it)", async () => {
  const { fetchImpl } = upstream(401, { "Content-Type": "application/json" }, '{"error":"seat_not_in_policy"}');
  const resp = await serveV1Proof(post("wf_repo_get"), ENV, { fetchImpl, secrets: SECRETS });
  assert.equal(resp.status, 401);
  assert.equal(await resp.text(), '{"error":"seat_not_in_policy"}');
});

test("other methods, queries, missing bearer, bad length, unset relay never reach upstream", async () => {
  const { calls, fetchImpl } = upstream();
  const o = { fetchImpl, secrets: SECRETS };
  assert.equal((await serveV1Proof(new Request(URL_("wf_repo_get")), ENV, o)).status, 405);
  assert.equal((await serveV1Proof(new Request(URL_("wf_repo_get") + "?a=1", { method: "POST", body: "{}", headers: { ...AUTH, "Content-Length": "2" } }), ENV, o)).status, 400);
  assert.equal((await serveV1Proof(new Request(URL_("wf_repo_get"), { method: "POST", body: "{}", headers: { "Content-Length": "2" } }), ENV, o)).status, 401);
  assert.equal((await serveV1Proof(post("wf_repo_get", { "Content-Length": String(2 * 1024 * 1024) }), ENV, o)).status, 411);
  assert.equal((await serveV1Proof(new Request(URL_("wf_file_put"), { method: "POST", body: "{}", headers: { ...AUTH, "Content-Length": "2" } }), ENV, o)).status, 404);
  const unset = await serveV1Proof(post("wf_repo_get"), {}, o);
  assert.equal(unset.status, 503);
  assert.equal((await unset.json()).reason, GR_UNAVAILABLE_REASON.RELAY_ENV_MISSING);
  const noPair = async () => ({ accessId: "", accessSecret: "" });
  assert.equal((await serveV1Proof(post("wf_repo_get"), ENV, { fetchImpl, secrets: noPair })).status, 503);
  assert.equal(calls.length, 0);
});

test("redirects and transport failures are normalized, never relayed", async () => {
  const r = await serveV1Proof(post("wf_repo_get"), ENV, { fetchImpl: async () => new Response(null, { status: 302, headers: { Location: "https://evil.example" } }), secrets: SECRETS });
  assert.equal(r.status, 502);
  assert.equal(r.headers.get("Location"), null);
  const t = await serveV1Proof(post("wf_repo_get"), ENV, { fetchImpl: async () => { throw new Error("x"); }, secrets: SECRETS });
  assert.equal(t.status, 502);
});


test("compressed upstream bytes keep manual response encoding", async () => {
  const NativeResponse = globalThis.Response;
  const compressed = new Uint8Array([31, 139, 8, 0, 0, 0, 0, 0, 0, 3, 171, 174, 5, 0, 67, 191, 166, 163, 2, 0, 0, 0]);
  const answer = new NativeResponse(compressed, { status: 200, headers: { "Content-Type": "application/json", "Content-Encoding": "gzip" } });
  const inits = [];
  globalThis.Response = class extends NativeResponse {
    constructor(body, init) {
      inits.push(init);
      super(body, init);
    }
  };
  try {
    const resp = await serveV1Proof(post("wf_repo_get"), ENV, { fetchImpl: async () => answer, secrets: SECRETS });
    assert.equal(inits.length, 1);
    assert.equal(inits[0].encodeBody, "manual");
    assert.equal(resp.headers.get("Content-Encoding"), "gzip");
    assert.deepEqual(new Uint8Array(await resp.arrayBuffer()), compressed);
  } finally {
    globalThis.Response = NativeResponse;
  }
});
