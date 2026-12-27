import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { externalReview } from "./muster-external.mjs";

const number = "202612210901";
const appId = "6849623980";
const group = { type: "betaGroups", id: "group", attributes: {
  name: "Muster Private External", isInternalGroup: false, publicLinkEnabled: false, hasAccessToAllBuilds: false,
} };
const manual = { type: "betaGroups", id: "manual", attributes: {
  name: "Existing Manual", isInternalGroup: true, hasAccessToAllBuilds: false,
} };
const prerequisite = { type: "betaGroups", id: "internal", attributes: {
  name: "Muster External Review Prerequisite", isInternalGroup: true, hasAccessToAllBuilds: false,
} };
const tester = { type: "betaTesters", id: "external1", attributes: { email: "one@example.invalid" } };
const app = { type: "apps", id: appId, attributes: { bundleId: "com.simplewithus.muster.ios" } };
const train = { type: "preReleaseVersions", id: "train", attributes: { version: "0.1.0", platform: "IOS" } };
const detail = { type: "buildBetaDetails", id: "detail", attributes: {
  externalBuildState: "READY_FOR_BETA_SUBMISSION", autoNotifyEnabled: false,
} };
const ref = ({ type, id }) => ({ data: { type, id } });
const build = { type: "builds", id: "build", attributes: { version: number, expired: false,
  processingState: "VALID", usesNonExemptEncryption: false, buildAudienceType: "APP_STORE_ELIGIBLE" },
  relationships: { app: ref(app), preReleaseVersion: ref(train), buildBetaDetail: ref(detail) } };
const review = { type: "betaAppReviewSubmissions", id: "review", relationships: { build: ref(build) },
  attributes: { betaReviewState: "WAITING_FOR_REVIEW" } };

function fixture() {
  const state = structuredClone({ builds: { data: [build], included: [app, train, detail] }, groups: [manual],
    internalTesters: [], internalBuilds: [],
    assigned: [], testers: [], individual: [], reviews: [], localizations: [
      { type: "betaBuildLocalizations", id: "locale", attributes: { locale: "en-US", whatsNew: "Read Fleet." } },
    ] });
  const writes = [];
  async function api(method, raw, body) {
    const url = new URL(raw, "https://example.invalid");
    const path = url.pathname;
    if (method === "GET") {
      if (path === "/v1/builds") return state.builds;
      if (path === "/v1/builds/build/betaBuildLocalizations") return { data: state.localizations };
      if (path === "/v1/builds/build/individualTesters") return { data: state.individual };
      if (path === `/v1/apps/${appId}/betaGroups`) return { data: state.groups };
      if (path === "/v1/betaGroups/group/betaTesters") return { data: state.testers };
      if (path === "/v1/betaGroups/group/relationships/builds") return { data: state.assigned.some(g => g.id === group.id) ? [ref(build).data] : [] };
      if (path === "/v1/betaGroups/internal/relationships/betaTesters") return { data: state.internalTesters };
      if (path === "/v1/betaGroups/internal/relationships/builds") return { data: state.internalBuilds };
      if (path === "/v1/betaGroups") {
        assert.equal(url.searchParams.get("filter[app]"), appId);
        assert.equal(url.searchParams.get("filter[builds]"), "build");
        return { data: state.assigned };
      }
      if (path === "/v1/betaAppReviewSubmissions") {
        assert.equal(url.searchParams.get("filter[build]"), "build");
        return { data: state.reviews };
      }
    } else {
      assert.equal(method, "POST");
      writes.push(path);
      if (path === "/v1/betaGroups") {
        const created = body.data.attributes.isInternalGroup ? prerequisite : group;
        assert.deepEqual(body.data, { type: "betaGroups", attributes: created.attributes, relationships: { app: ref(app) } });
        state.groups.push(structuredClone(created));
        return { data: { type: created.type, id: created.id } };
      }
      if (path === "/v1/betaGroups/group/relationships/builds") {
        assert.deepEqual(body.data, [ref(build).data]);
        state.assigned = [structuredClone(state.groups.find(row => row.id === group.id))];
        return null;
      }
      if (path === "/v1/betaAppReviewSubmissions") {
        assert.deepEqual(body.data, { type: review.type, relationships: { build: ref(build) } });
        state.reviews.push(structuredClone(review));
        return { data: review };
      }
    }
    assert.fail("Unexpected request");
  }
  return { api, state, writes, standing: "one@example.invalid, two@example.invalid" };
}

test("status only reads and submit creates a private group, assigns one build and verifies review", async () => {
  const f = fixture();
  assert.equal((await externalReview("status", number, f)).privateGroup, "absent");
  assert.deepEqual(f.writes, []);
  const result = await externalReview("submit", number, f);
  assert.equal(result.review, "WAITING_FOR_REVIEW");
  assert.equal(result.linked, true);
  assert.deepEqual(f.writes, ["/v1/betaGroups", "/v1/betaGroups/group/relationships/builds", "/v1/betaAppReviewSubmissions"]);
  assert.deepEqual(await externalReview("submit", number, f), result);
  assert.equal(f.writes.length, 3);
});

test("reuses an empty group without a roster or a group containing standing testers only", async () => {
  for (const withMember of [false, true]) {
    const f = fixture();
    f.state.groups.push(structuredClone(group));
    if (withMember) f.state.testers.push(tester);
    else delete f.standing;
    const receipt = await externalReview("submit", number, f);
    assert.equal(receipt.privateGroup, "verified");
    assert.equal(f.writes.length, 2);
    assert.ok(!JSON.stringify(receipt).includes("@"));
  }
});

test("rejects unsafe build, audience, tester list, notes, or submission before any write", async () => {
  for (const change of [
    ({ state }) => { state.builds.data[0].attributes.expired = true; },
    ({ state }) => { state.builds.data[0].attributes.processingState = "PROCESSING"; },
    ({ state }) => { state.builds.data[0].attributes.buildAudienceType = "INTERNAL_ONLY"; },
    ({ state }) => { state.builds.data[0].attributes.usesNonExemptEncryption = null; },
    ({ state }) => { state.builds.included[1].attributes.version = "1.0.0"; },
    ({ state }) => { state.builds.included[1].attributes.platform = "MAC_OS"; },
    ({ state }) => { state.builds.included[0].id = "elsewhere"; },
    ({ state }) => { state.builds.included[2].attributes.externalBuildState = "MISSING_EXPORT_COMPLIANCE"; },
    ({ state }) => { state.builds.included[2].attributes.autoNotifyEnabled = true; },
    ({ state }) => { delete state.builds.included[2].attributes.autoNotifyEnabled; },
    ({ state }) => { state.groups[0].attributes.isInternalGroup = true; },
    ({ state }) => { state.groups[0].attributes.publicLinkEnabled = true; },
    ({ state }) => { state.groups[0].attributes.hasAccessToAllBuilds = true; },
    ({ state }) => { state.groups.push({ ...group, id: "duplicate-name" }); },
    ({ state }) => { state.assigned = [{ ...group, id: "unknown" }]; },
    ({ state }) => { state.individual = [tester]; },
    ({ state }) => { state.testers[0].attributes.email = "outsider@example.invalid"; },
    f => { f.standing = undefined; }, f => { f.standing = "one@example.invalid"; },
    f => { f.standing = "one@example.invalid not-an-address"; },
    f => { f.standing = "one@example.invalid ONE@example.invalid"; },
    f => { f.standing = "one@example.invalid two@example.invalid three@example.invalid four@example.invalid"; },
    ({ state }) => { delete state.testers[0].attributes.email; },
    ({ state }) => { state.localizations[0].attributes.whatsNew = " "; },
    ({ state }) => { state.reviews = [{ ...review, relationships: { build: ref({ type: "builds", id: "different" }) } }]; },
  ]) {
    const f = fixture();
    f.state.groups = [structuredClone(group)];
    f.state.testers = [structuredClone(tester)];
    change(f);
    await assert.rejects(externalReview("submit", number, f), e => !e.message.includes("@"));
    assert.deepEqual(f.writes, []);
  }
});

test("malformed collection and mutation receipts halt before another audience write", async () => {
  for (const [endpoint, body, count] of [
    ["individualTesters", { data: [], included: [false] }, 0],
    ["/v1/betaGroups", { data: { type: "betaGroups", id: "group" }, errors: [] }, 1],
    ["relationships/builds", { data: [] }, 2],
    ["/v1/betaAppReviewSubmissions", { data: { type: "builds", id: "build" } }, 3],
  ]) {
    const f = fixture();
    const api = async (method, path, input) => {
      const actual = await f.api(method, path, input);
      if (method === "GET" && endpoint === "individualTesters" && path.includes(endpoint)) return body;
      if (method === "POST" && path.endsWith(endpoint)) return body;
      return actual;
    };
    await assert.rejects(externalReview("submit", number, { ...f, api }));
    assert.equal(f.writes.length, count);
  }
});

test("pagination is refused even when the first audience page looks safe", async () => {
  for (const fragment of ["individualTesters", "/apps/", "/betaTesters", "filter[builds]", "betaAppReviewSubmissions"]) {
    const f = fixture();
    f.state.groups = [structuredClone(group)];
    const api = async (method, path, body) => {
      const response = await f.api(method, path, body);
      if (path.includes(fragment)) response.links = { next: "https://example.invalid/next" };
      return response;
    };
    await assert.rejects(externalReview("submit", number, { ...f, api }));
    assert.deepEqual(f.writes, []);
  }
});

test("reuses a verified private already-assigned group with its original name", async () => {
  const f = fixture();
  const assigned = structuredClone(group);
  assigned.attributes.name = "Invite Only";
  f.state.groups = [assigned];
  f.state.assigned = [assigned];
  const receipt = await externalReview("submit", number, f);
  assert.equal(receipt.linked, true);
  assert.deepEqual(f.writes, ["/v1/betaAppReviewSubmissions"]);
});

test("rechecks the audience after linking, refuses unconfirmed writes and does not replay", async () => {
  for (const change of ["audience", "not-linked", "bad-create"]) {
    const f = fixture();
    const api = async (method, path, body) => {
      const response = await f.api(method, path, body);
      if (method === "POST" && path === "/v1/betaGroups" && change === "bad-create") return { data: { type: "builds", id: "other" } };
      if (method === "POST" && path.endsWith("/relationships/builds")) {
        if (change === "audience") f.state.groups.find(row => row.id === group.id).attributes.publicLinkEnabled = true;
        if (change === "not-linked") f.state.assigned = [];
      }
      return response;
    };
    await assert.rejects(externalReview("submit", number, { ...f, api }));
    assert.ok(f.writes.length <= 2);
    assert.ok(!f.writes.includes("/v1/betaAppReviewSubmissions"));
  }
});

test("the external command names only the missing reader setting before fetching", () => {
  const script = fileURLToPath(new URL("./muster-external.mjs", import.meta.url));
  for (const [name, env] of [
    ["INFISICAL_ASC_READ_TOKEN", { INFISICAL_ASC_READ_TOKEN: "  " }],
    ["INFISICAL_FLEET_OPS_PROJECT_ID", { INFISICAL_ASC_READ_TOKEN: "fixture-reader" }],
  ]) {
    assert.throws(() => execFileSync(process.execPath, [script, "status", number], { env, stdio: "pipe" }),
      error => error.status === 1 && error.stdout.length === 0 &&
        error.stderr.toString().trim() === `Missing scoped reader setting ${name}.`);
  }
});

test("invalid inputs exit before loading a credential", () => {
  const script = fileURLToPath(new URL("./muster-external.mjs", import.meta.url));
  assert.throws(() => execFileSync(process.execPath, [script, "any", number], { env: {}, stdio: "pipe" }),
    error => error.status === 1 && String(error.stderr).trim() === "Expected status or submit and a 12-digit build number.");
});

test("only explicit submission with zero groups may create the empty internal prerequisite", async () => {
  const f = fixture();
  f.state.groups = [];
  assert.equal((await externalReview("status", number, { ...f, allowEmptyInternal: true })).emptyPrerequisite, "required");
  await assert.rejects(externalReview("submit", number, f), /opt-in prerequisite/);
  assert.deepEqual(f.writes, []);
  const result = await externalReview("submit", number, { ...f, allowEmptyInternal: true });
  assert.equal(result.emptyPrerequisite, "verified");
  assert.deepEqual(f.writes, ["/v1/betaGroups", "/v1/betaGroups", "/v1/betaGroups/group/relationships/builds",
    "/v1/betaAppReviewSubmissions"]);
  assert.deepEqual(f.state.internalBuilds, []);
  assert.deepEqual(f.state.internalTesters, []);
  assert.deepEqual(await externalReview("status", number, f), result);
  assert.equal(f.writes.length, 4);
});

test("existing manual group satisfies the prerequisite unchanged; unrelated external groups prevent fallback", async () => {
  for (const existing of [manual, { ...group, attributes: { ...group.attributes, name: "Someone Else's Group" } }]) {
    const f = fixture();
    f.state.groups = [structuredClone(existing)];
    if (existing === manual) {
      await externalReview("submit", number, { ...f, allowEmptyInternal: true });
      assert.deepEqual(f.state.groups[0], manual);
      assert.equal(f.writes.filter(path => path === "/v1/betaGroups").length, 1);
    } else {
      await assert.rejects(externalReview("submit", number, { ...f, allowEmptyInternal: true }), /only when this app has no groups/);
      assert.deepEqual(f.writes, []);
    }
  }
});

test("stops when Apple readback cannot prove a private, empty, manual internal prerequisite", async () => {
  for (const issue of ["automatic", "wrong-id", "external", "link", "testers", "builds", "partial", "duplicate"]) {
    const f = fixture();
    f.state.groups = [];
    const api = async (method, path, body) => {
      const response = await f.api(method, path, body);
      if (method === "POST") {
        const created = f.state.groups[0];
        if (issue === "automatic") created.attributes.hasAccessToAllBuilds = true;
        if (issue === "wrong-id") response.data.id = "other";
        if (issue === "external") created.attributes.isInternalGroup = false;
        if (issue === "link") created.attributes.publicLinkEnabled = true;
        if (issue === "testers") f.state.internalTesters = [ref(tester).data];
        if (issue === "builds") f.state.internalBuilds = [ref(build).data];
        if (issue === "duplicate") f.state.groups.push({ ...created, id: "duplicate" });
      } else if (issue === "partial" && path.includes("internal/relationships")) {
        response.meta = { paging: { total: 1 } };
      }
      return response;
    };
    await assert.rejects(externalReview("submit", number, { ...f, api, allowEmptyInternal: true }));
    assert.deepEqual(f.writes, ["/v1/betaGroups"]);
  }
});

test("rechecks the internal prerequisite before review after the external group receives the build", async () => {
  const f = fixture();
  f.state.groups = [structuredClone(prerequisite), structuredClone(group)];
  const api = async (method, path, body) => {
    const response = await f.api(method, path, body);
    if (method === "POST") f.state.internalTesters.push(ref(tester).data);
    return response;
  };
  await assert.rejects(externalReview("submit", number, { ...f, api }), /zero testers/);
  assert.deepEqual(f.writes, ["/v1/betaGroups/group/relationships/builds"]);
});

test("filtered assignments must agree with the group's own build IDs", async () => {
  const f = fixture();
  f.state.groups = [structuredClone(group)];
  f.state.assigned = [structuredClone(group)];
  const api = (method, path, body) => method === "GET" && path.includes("group/relationships/builds")
    ? { data: [{ type: "builds", id: "another" }] } : f.api(method, path, body);
  await assert.rejects(externalReview("submit", number, { ...f, api }), /disagrees/);
  assert.deepEqual(f.writes, []);
});
