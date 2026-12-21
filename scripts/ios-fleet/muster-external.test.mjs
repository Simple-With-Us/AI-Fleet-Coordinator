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
const tester = { type: "betaTesters", id: "external1", attributes: { email: "one@example.invalid" } };
const app = { type: "apps", id: appId, attributes: { bundleId: "com.simplewithus.muster.ios" } };
const train = { type: "preReleaseVersions", id: "train", attributes: { version: "0.1.0", platform: "IOS" } };
const detail = { type: "buildBetaDetails", id: "detail", attributes: { externalBuildState: "READY_FOR_BETA_SUBMISSION" } };
const ref = ({ type, id }) => ({ data: { type, id } });
const build = { type: "builds", id: "build", attributes: { version: number, expired: false,
  processingState: "VALID", usesNonExemptEncryption: false, buildAudienceType: "APP_STORE_ELIGIBLE" },
  relationships: { app: ref(app), preReleaseVersion: ref(train), buildBetaDetail: ref(detail) } };
const review = { type: "betaAppReviewSubmissions", id: "review", relationships: { build: ref(build) },
  attributes: { betaReviewState: "WAITING_FOR_REVIEW" } };

function fixture() {
  const state = structuredClone({ builds: { data: [build], included: [app, train, detail] }, groups: [],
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
        assert.deepEqual(body.data, { type: "betaGroups", attributes: group.attributes, relationships: { app: ref(app) } });
        state.groups.push(structuredClone(group));
        return { data: { type: group.type, id: group.id } };
      }
      if (path === "/v1/betaGroups/group/relationships/builds") {
        assert.deepEqual(body.data, [ref(build).data]);
        state.assigned = structuredClone(state.groups);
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
    ({ state }) => { state.groups[0].attributes.isInternalGroup = true; },
    ({ state }) => { state.groups[0].attributes.publicLinkEnabled = true; },
    ({ state }) => { state.groups[0].attributes.hasAccessToAllBuilds = true; },
    ({ state }) => { state.groups.push({ ...group, id: "duplicate-name" }); },
    ({ state }) => { state.assigned = [{ ...group, id: "unknown" }]; },
    ({ state }) => { state.individual = [tester]; },
    ({ state }) => { state.testers[0].attributes.email = "outsider@example.invalid"; },
    f => { f.standing = undefined; }, f => { f.standing = "one@example.invalid"; },
    f => { f.standing = "one@example.invalid not-an-address"; },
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
        if (change === "audience") f.state.groups[0].attributes.publicLinkEnabled = true;
        if (change === "not-linked") f.state.assigned = [];
      }
      return response;
    };
    await assert.rejects(externalReview("submit", number, { ...f, api }));
    assert.ok(f.writes.length <= 2);
    assert.ok(!f.writes.includes("/v1/betaAppReviewSubmissions"));
  }
});

test("invalid inputs exit before loading a credential", () => {
  const script = fileURLToPath(new URL("./muster-external.mjs", import.meta.url));
  assert.throws(() => execFileSync(process.execPath, [script, "any", number], { env: {}, stdio: "pipe" }),
    error => error.status === 1 && String(error.stderr).trim() === "Expected status or submit and a 12-digit build number.");
});
