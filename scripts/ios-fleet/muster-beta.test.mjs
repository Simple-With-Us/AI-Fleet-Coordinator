import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { ascEnvironment, verifyMusterBeta, notes } from "./muster-beta.mjs";

test("the Apple verifier cannot inherit an endpoint override or signing material", () => {
  const expected = { ASC_KEY_ID: "fixture", ASC_ISSUER_ID: "fixture", ASC_KEY_P8: "fixture" };
  assert.deepEqual(ascEnvironment({ ...expected, ASC_API_BASE: "http://127.0.0.1:1",
    NODE_OPTIONS: "--inspect", IOS_DIST_P12_PASSWORD: "fixture" }), expected);
  for (const name of Object.keys(expected)) {
    for (const invalid of [undefined, null, 123, "", "  ", "${unresolved.example}"]) {
      assert.throws(() => ascEnvironment({ ...expected, [name]: invalid }),
        { message: `Missing or invalid App Store Connect credential ${name}.` });
    }
  }
});

const number = "202612210901";
test("the verification command reports only the missing setting", () => {
  const script = fileURLToPath(new URL("./muster-beta.mjs", import.meta.url));
  assert.throws(() => execFileSync(process.execPath, [script, number], {
    env: { ASC_KEY_ID: "fixture-id", ASC_KEY_P8: "fixture-key" }, stdio: "pipe",
  }), error => error.status === 1 && error.stdout.length === 0 &&
    error.stderr.toString().trim() === "Missing or invalid App Store Connect credential ASC_ISSUER_ID.");
});
const app = { type: "apps", id: "6849623980", attributes: { bundleId: "com.simplewithus.muster.ios" } };
const train = { type: "preReleaseVersions", id: "train", attributes: { version: "0.1.0", platform: "IOS" } };
const beta = { type: "buildBetaDetails", id: "detail", attributes: { externalBuildState: "MISSING_EXPORT_COMPLIANCE" } };
const ref = ({ type, id }) => ({ data: { type, id } });
const build = { type: "builds", id: "build", attributes: { version: number, expired: false,
  processingState: "VALID", usesNonExemptEncryption: null }, relationships: {
  app: ref(app), preReleaseVersion: ref(train), buildBetaDetail: ref(beta),
} };
const discovery = { data: [build], included: [app, train, beta] };
const english = text => ({ id: "english", type: "betaBuildLocalizations", attributes: { locale: "en-US", whatsNew: text } });

function fixture({ discoveryPages = [discovery], localizations = [], writable = true } = {}) {
  let time = 0;
  const calls = [];
  let localized = structuredClone(localizations);
  async function api(method, path, body) {
    calls.push({ method, path, body });
    if (method === "GET" && path.startsWith("/v1/builds?")) {
      assert.match(path, /filter\[app\]=6849623980/);
      assert.ok(path.includes(`filter[version]=${number}`));
      return structuredClone(discoveryPages.length > 1 ? discoveryPages.shift() : discoveryPages[0]);
    }
    if (method === "GET" && path.startsWith("/v1/builds/build/betaBuildLocalizations?")) {
      return { data: structuredClone(localized) };
    }
    if (method === "POST") {
      assert.equal(path, "/v1/betaBuildLocalizations");
      assert.deepEqual(body.data, { type: "betaBuildLocalizations", attributes: { locale: "en-US", whatsNew: notes },
        relationships: { build: ref(build) } });
      if (writable) localized.push(english(body.data.attributes.whatsNew));
    } else if (method === "PATCH") {
      assert.equal(path, "/v1/betaBuildLocalizations/english");
      assert.deepEqual(body.data, { type: "betaBuildLocalizations", id: "english", attributes: { whatsNew: notes } });
      if (writable) localized = localized.map(row => row.id === "english" ? english(notes) : row);
    } else {
      assert.fail("Unexpected method or endpoint");
    }
    if (!writable) throw Error("untrusted response");
    return {};
  }
  return { calls, api, now: () => time, wait: async delay => { time += delay; } };
}

test("discovers the exact processed build, creates and reads back its en-US notes", async () => {
  const processing = structuredClone(discovery);
  processing.data[0].attributes.processingState = "PROCESSING";
  const f = fixture({ discoveryPages: [{ data: [] }, processing, discovery],
    localizations: [{ ...english("Otra nota"), id: "spanish", attributes: { locale: "es-ES", whatsNew: "Otra nota" } }] });
  const result = await verifyMusterBeta(number, f);
  assert.deepEqual(result, { app: app.id, version: "0.1.0", build: number, processing: "VALID",
    external: "MISSING_EXPORT_COMPLIANCE", usesNonExemptEncryption: null, whatToTest: "verified" });
  assert.deepEqual(f.calls.map(c => c.method), ["GET", "GET", "GET", "GET", "POST", "GET"]);
});

test("fills an existing empty row and preserves existing text without printing it", async () => {
  for (const [initial, methods, expected] of [
    [null, ["GET", "GET", "PATCH", "GET"], "verified"],
    ["maintainer's note", ["GET", "GET", "GET"], "preserved"],
  ]) {
    const f = fixture({ localizations: [english(initial)] });
    const result = await verifyMusterBeta(number, f);
    assert.equal(result.whatToTest, expected);
    assert.deepEqual(f.calls.map(c => c.method), methods);
    assert.ok(!JSON.stringify(result).includes("maintainer"));
  }
});

test("rejects a wrong app, train, ambiguous build, malformed ID, expired or failed processing before write", async () => {
  for (const change of [
    p => { p.meta = []; }, p => { p.meta = { paging: "bad" }; }, p => { p.errors = false; },
    p => { p.included.push(null); }, p => { p.data[0].relationships = []; },
    p => { p.data[0].attributes = []; }, p => { p.data[0].relationships.app.data = []; },
    p => { p.data.push(p.data[0]); }, p => { p.links = { next: "unexpected" }; },
    p => { p.data[0].id = "../other"; }, p => { p.data[0].attributes.version = "999"; },
    p => { p.included[0].attributes.bundleId = "other"; }, p => { p.included[1].attributes.version = "0.2.0"; },
    p => { p.included[1].attributes.platform = "MAC_OS"; }, p => { p.included[0].id = "elsewhere"; },
    p => { p.data[0].attributes.processingState = "INVALID"; }, p => { p.data[0].attributes.expired = true; },
    p => { p.included[2].attributes.externalBuildState = "sensitive untrusted value"; },
    p => { p.data[0].attributes.usesNonExemptEncryption = "sensitive untrusted value"; },
  ]) {
    const response = structuredClone(discovery);
    change(response);
    const f = fixture({ discoveryPages: [response] });
    await assert.rejects(verifyMusterBeta(number, f), err => !err.message.includes("sensitive"));
    assert.equal(f.calls.length, 1);
  }
});

test("missing build times out, and a changed build ID fails before any note mutation", async () => {
  const missing = fixture({ discoveryPages: [{ data: [] }] });
  await assert.rejects(verifyMusterBeta(number, missing), /deadline/);
  assert.equal(missing.now(), 600_000);
  const initial = structuredClone(discovery);
  initial.data[0].attributes.processingState = "PROCESSING";
  initial.data[0].id = "other";
  const changed = fixture({ discoveryPages: [initial, discovery] });
  await assert.rejects(verifyMusterBeta(number, changed), /ID changed/);
  assert.equal(changed.calls.length, 2);
});

test("refuses ambiguous, unreadable and unwritable localizations", async () => {
  for (const bad of [[english(""), english("")], [english({})], [{ ...english(""), id: "../"}]]) {
    const f = fixture({ localizations: bad });
    await assert.rejects(verifyMusterBeta(number, f));
    assert.equal(f.calls.length, 2);
  }
  const refused = fixture({ writable: false });
  await assert.rejects(verifyMusterBeta(number, refused), /Could not verify/);
  assert.deepEqual(refused.calls.map(c => c.method), ["GET", "GET", "POST", "GET"]);
});

test("bad CLI input produces only a fixed usage message before authentication", () => {
  const script = fileURLToPath(new URL("./muster-beta.mjs", import.meta.url));
  assert.throws(() => execFileSync(process.execPath, [script, "private-example"], { env: {}, stdio: "pipe" }),
    error => error.status === 1 && String(error.stderr).trim() === "Expected one 12-digit build number.");
});

test("reconciles an unacknowledged write and rejects inconsistent readback", async () => {
  for (const mismatch of [false, true]) {
    const f = fixture();
    const dispatch = f.api;
    let writeAttempted = false;
    f.api = async (method, path, body) => {
      const observed = await dispatch(method, path, body);
      if (method === "POST") {
        writeAttempted = true;
        throw Error("untrusted response");
      }
      if (mismatch && writeAttempted && method === "GET") return { data: [english("different note")] };
      return observed;
    };
    if (mismatch) await assert.rejects(verifyMusterBeta(number, f), /Could not verify/);
    else assert.equal((await verifyMusterBeta(number, f)).whatToTest, "verified");
    assert.equal(f.calls.filter(c => c.method === "POST").length, 1);
  }
});
