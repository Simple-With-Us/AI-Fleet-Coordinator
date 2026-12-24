import assert from "node:assert/strict";
import { createHash, createHmac } from "node:crypto";
import test from "node:test";
import { LETTERS_METHODS, LETTERS_TOOLS, LETTERS_WRITE_TOOLS, letterAnswer, letterRequestBody, letterSessionId, letterTitle } from "../src/letters.js";
import { ListenerClient, registrySigningString } from "../src/eavesdropper.js";
import { ToolError } from "../src/contract.js";

const KEY = "k".repeat(32);
const NOW = 1798127000000;
const SID = "cse_01CloudSession0000000001";
const ISSUED = { outcome: "registered", created: true, label: "AA", generation: 1, record_id: 7, title_display: "AA: Fix the thing" };

// A HostedTools stand-in:  the grant's seat, its listener client and the write budget.
function context(seat = "CLAUDE", answer = ISSUED) {
  const calls = [];
  const budget = [];
  const listener = {
    seat,
    secrets: () => [KEY],
    registryCall: async (request) => {
      calls.push(request);
      if (answer instanceof Error) throw answer;
      return answer;
    },
  };
  const run = (args, audit = {}) =>
    LETTERS_METHODS.tool_letter_request.call({ seat, known: [], listener, reserve: async (kind) => budget.push(kind) }, args, audit);
  return { seat, calls, budget, listener, run };
}

const refuse = (promise, code) => assert.rejects(promise, (error) => error instanceof ToolError && error.code === code);

test("letters tool contract", () => {
  assert.equal(LETTERS_TOOLS.length, 1);
  assert.equal(LETTERS_TOOLS[0].name, "letter_request");
  assert.equal(LETTERS_WRITE_TOOLS.has("letter_request"), true);
  assert.deepEqual(Object.keys(LETTERS_TOOLS[0].inputSchema.properties).sort(), ["session", "title"]);
});

test("a cloud session id is filed in one form", () => {
  assert.equal(letterSessionId(SID), "session_01CloudSession0000000001");
  assert.equal(letterSessionId(" session_01CloudSession0000000001 "), "session_01CloudSession0000000001");
  for (const bad of ["", "01CloudSession0000000001", "cse_", "sess_d8037ee3-1933-4b9a", "cse_has spaces", 42, undefined]) {
    assert.throws(() => letterSessionId(bad), (error) => error instanceof ToolError && error.code === "invalid_argument", String(bad));
  }
});

test("title words are folded, cut and optional", () => {
  assert.equal(letterTitle(undefined), "");
  assert.equal(letterTitle("  Fix   the\nthing  "), "Fix the thing");
  const cut = letterTitle("long ".repeat(60));
  assert.equal(cut.length, 120 - "long ".length + "long".length);
  assert.equal(cut, cut.trim());
  assert.throws(() => letterTitle(7), (error) => error.code === "invalid_argument");
});

test("the request body names the seat's platform and reaches no letter field", () => {
  assert.deepEqual(JSON.parse(letterRequestBody("CLAUDE", "session_abc123456", "Fix the thing")), {
    platform: "claude",
    location: "cloud",
    scope: "default",
    session_id: "session_abc123456",
    title: "Fix the thing",
  });
  assert.deepEqual(Object.keys(JSON.parse(letterRequestBody("CLAUDE", "session_abc123456", ""))).sort(), ["location", "platform", "scope", "session_id"]);
});

test("the registry call is signed the way listener_registry signs it", async () => {
  const seen = [];
  const client = new ListenerClient({
    baseUrl: "https://operator.example",
    seat: "CLAUDE",
    key: KEY,
    now: () => NOW,
    fetch: async (url, init) => {
      seen.push({ url, init });
      return new Response(JSON.stringify(ISSUED), { status: 200 });
    },
  });
  const body = letterRequestBody("CLAUDE", "session_abc123456", "");
  assert.deepEqual(await client.registryCall({ method: "POST", path: "/registry/v1/request", body, principal: "CLAUDE" }), ISSUED);
  const [{ url, init }] = seen;
  assert.equal(url, "https://operator.example/registry/v1/request");
  assert.equal(init.body, body);
  assert.equal(init.headers["X-Simple-Tools-Principal"], "CLAUDE");
  const timestamp = String(Math.floor(NOW / 1000));
  assert.equal(init.headers["X-Simple-Tools-Timestamp"], timestamp);
  const hash = createHash("sha256").update(body).digest("hex");
  assert.equal(registrySigningString("post", "/registry/v1/request", "", timestamp, "CLAUDE", hash), `simple-tools-registry/1\nPOST\n/registry/v1/request\n\n${timestamp}\nCLAUDE\n${hash}`);
  assert.equal(init.headers["X-Simple-Tools-Signature"], createHmac("sha256", KEY).update(registrySigningString("POST", "/registry/v1/request", "", timestamp, "CLAUDE", hash)).digest("hex"));
  assert.equal(init.headers["Content-Type"], "application/json");
});

test("a registry refusal keeps its own code, and a missing op or a bad signature is named", async () => {
  const clientWith = (status, payload) => new ListenerClient({ baseUrl: "https://operator.example", seat: "CLAUDE", key: KEY, fetch: async () => new Response(JSON.stringify(payload), { status }) });
  await refuse(clientWith(409, { error: "request_lettered_elsewhere", message: "that session already holds a letter at mac" }).registryCall({ method: "POST", path: "/registry/v1/request", body: "{}", principal: "CLAUDE" }), "request_lettered_elsewhere");
  await refuse(clientWith(400, { error: "request_cloud_only", message: "cloud only" }).registryCall({ method: "POST", path: "/registry/v1/request", body: "{}", principal: "CLAUDE" }), "request_cloud_only");
  await refuse(clientWith(404, { error: "no_such_op" }).registryCall({ method: "POST", path: "/registry/v1/request", body: "{}", principal: "CLAUDE" }), "not_configured");
  await refuse(clientWith(401, {}).registryCall({ method: "POST", path: "/registry/v1/request", body: "{}", principal: "CLAUDE" }), "not_authorized");
  await refuse(clientWith(503, {}).registryCall({ method: "POST", path: "/registry/v1/request", body: "{}", principal: "CLAUDE" }), "unavailable");
  // The key belongs to one seat:  another principal is refused before anything is sent.
  let sent = 0;
  const shy = new ListenerClient({ baseUrl: "https://operator.example", seat: "CLAUDE", key: KEY, fetch: async () => { sent += 1; return new Response("{}", { status: 200 }); } });
  await refuse(shy.registryCall({ method: "POST", path: "/registry/v1/request", body: "{}", principal: "DUET" }), "not_authorized");
  await refuse(shy.registryCall({ method: "POST", path: "/listener/v1/CLAUDE/inbox", body: "{}", principal: "CLAUDE" }), "invalid_argument");
  assert.equal(sent, 0);
});

test("a Claude Code cloud session asks and is told its letters", async () => {
  const { calls, budget, run } = context();
  const audit = {};
  const out = await run({ session: SID, title: " Fix  the thing " }, audit);
  assert.deepEqual(budget, ["write"]);
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0], { method: "POST", path: "/registry/v1/request", body: letterRequestBody("CLAUDE", "session_01CloudSession0000000001", "Fix the thing"), principal: "CLAUDE" });
  const structured = out.structuredContent ?? out.structured;
  assert.deepEqual(structured, { outcome: "registered", label: "AA", generation: 1, host: "cloud", prefix: "AA.1.C", session: "session_01CloudSession0000000001", title_display: "AA: Fix the thing", rename: "/rename AA.1.C: Fix the thing" });
  assert.equal(audit.letter, "AA.1.C");
  assert.match(JSON.stringify(out), /how_to_use/);
});

test("the letters come from the registry:  a resumed or reopened session keeps its own", () => {
  const back = letterAnswer({ outcome: "reopened", label: "CC", generation: 3, title_display: "CC: Back again" }, "session_abc123456", "");
  assert.equal(back.prefix, "CC.3.C");
  assert.equal(back.outcome, "reopened");
  assert.equal(back.rename, "/rename CC.3.C: Back again");
  assert.throws(() => letterAnswer({ outcome: "registered" }, "session_abc123456", ""), (error) => error.code === "upstream_error");
});

test("a registry that predates the op is named in one sentence, and its own form of the letters is used", async () => {
  const old = context("CLAUDE", new ToolError("not_configured", "the registry on this host does not serve this call yet"));
  await assert.rejects(old.run({ session: SID }), (error) => error instanceof ToolError && error.code === "not_configured" && /has not been redeployed/.test(error.message));
  // Another refusal keeps its own message.
  const down = context("CLAUDE", new ToolError("unavailable", "the registry answered HTTP 503"));
  await refuse(down.run({ session: SID }), "unavailable");
  const composed = letterAnswer({ outcome: "resumed", label: "BB", generation: 2, identity: "BB.2.C", title: "BB.2.C: Registry words" }, "session_abc123456", "");
  assert.equal(composed.prefix, "BB.2.C");
  assert.equal(composed.rename, "/rename BB.2.C: Registry words");
  const bare = letterAnswer({ outcome: "registered", label: "CC", generation: 1, identity: "CC.1.C", title: "CC.1.C: New Chat" }, "session_abc123456", "");
  assert.equal(bare.rename, "/rename CC.1.C: ");
  // The request's own words win over the stored ones.
  assert.equal(letterAnswer({ outcome: "resumed", label: "BB", generation: 2, identity: "BB.2.C", title: "BB.2.C: Old words" }, "session_abc123456", "New words").rename, "/rename BB.2.C: New words");
});

test("Duet and a seat with no registry key are refused, and nothing is sent", async () => {
  const duet = context("DUET");
  await refuse(duet.run({ session: SID }), "unsupported_seat");
  assert.equal(duet.calls.length, 0);
  assert.deepEqual(duet.budget, []);
  const bare = { seat: "CLAUDE", known: [], listener: null, reserve: async () => {} };
  await refuse(LETTERS_METHODS.tool_letter_request.call(bare, { session: SID }, {}), "not_configured");
  // The registry's own refusal (a session lettered on the Mac) reaches the caller unchanged.
  const lettered = context("CLAUDE", new ToolError("request_lettered_elsewhere", "that session already holds a letter at mac"));
  await refuse(lettered.run({ session: SID }), "request_lettered_elsewhere");
  assert.equal(lettered.calls.length, 1);
});
