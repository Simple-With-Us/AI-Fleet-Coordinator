import test from "node:test";
import assert from "node:assert/strict";
import { noteTrafficFrame, noteTrafficRoute, profileTraffic, TRAFFIC_SAMPLE_EVERY } from "../src/traffic-profile.js";

const forceSample = (rows) => ({ random: () => 0, log: (line) => rows.push(JSON.parse(line)) });
const authRequest = { method: "POST", url: "https://redacted.invalid/private", headers: { authorization: "never-log-me" } };
const frame = (method, extra = {}) => ({ jsonrpc: "2.0", method, ...extra });

test("sample distinguishes lifecycle, tools, notifications, batches and invalid without logging raw data", async () => {
  for (const [input, expected] of [
    [frame("initialize", { params: { clientInfo: { name: "private-client" } } }), "initialize"],
    [frame("tools/list"), "list"],
    [frame("tools/call", { params: { name: "private-tool", arguments: { key: "private-argument" } } }), "tool"],
    [frame("ping"), "ping"],
    [frame("notifications/private-topic"), "notification"],
    [frame("notifications/private-topic", { id: 0 }), "other"],
    [[frame("tools/call"), frame("initialize")], "batch"],
    [null, "invalid"],
    [frame("tools/call", { extra: 1 }), "invalid"],
    [frame("unknown-private-operation"), "other"],
  ]) {
    const rows = [];
    const expectedResponse = new Response("same response", { status: 202 });
    const resp = await profileTraffic(authRequest, () => {
      noteTrafficRoute("mcp"); noteTrafficFrame(input); return expectedResponse;
    }, forceSample(rows));
    assert.equal(resp, expectedResponse);
    assert.deepEqual(rows, [{ event: "worker_traffic_sample", sample_every: 32, http: "POST", route: "mcp", rpc: expected, status: 202 }]);
  }
});

test("unsampled calls run once and never log; opaque requests stay unclassified", async () => {
  let count = 0;
  const run = () => { ++count; return new Response(null, { status: 404 }); };
  const rows = [];
  assert.equal((await profileTraffic(authRequest, run, { ...forceSample(rows), random: () => 1 / TRAFFIC_SAMPLE_EVERY })).status, 404);
  assert.equal(count, 1);
  assert.deepEqual(rows, []);
  await profileTraffic({ method: "untrusted-method" }, () => { noteTrafficRoute("untrusted-route"); return run(); }, forceSample(rows));
  assert.equal(count, 2);
  assert.deepEqual(rows, [{ event: "worker_traffic_sample", sample_every: 32, http: "other", route: "other", rpc: "unclassified", status: 404 }]);
});

test("concurrent samples retain their own labels and a logging failure cannot override the outcome", async () => {
  const rows = [];
  let resume;
  const suspended = new Promise((r) => { resume = r; });
  const first = profileTraffic(authRequest, async () => {
    noteTrafficRoute("mcp"); await suspended; noteTrafficFrame(frame("initialize")); return new Response(null, { status: 200 });
  }, forceSample(rows));
  const next = await profileTraffic(authRequest, () => { noteTrafficRoute("admin"); return new Response(null, { status: 401 }); }, forceSample(rows));
  resume();
  await first;
  assert.equal(next.status, 401);
  assert.deepEqual(rows.map(({ route, rpc, status }) => [route, rpc, status]), [["admin", "unclassified", 401], ["mcp", "initialize", 200]]);
  const error = new Error("original");
  await assert.rejects(profileTraffic(authRequest, () => { throw error; }, { random: () => 0, log: () => { throw new Error("logging"); } }), (e) => e === error);
});

test("OAuth authorization and discovery routes keep their own labels", async () => {
  for (const route of ["authorize", "metadata"]) {
    const rows = [];
    await profileTraffic(authRequest, () => { noteTrafficRoute(route); return new Response(null, { status: 200 }); }, forceSample(rows));
    assert.equal(rows[0].route, route);
  }
});
