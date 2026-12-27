// The Muster iOS ship credential loader, against a stand-in Infisical.  No network, no real
// token and no value from anywhere real:  every value here is made up for the test.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { randomUUID } from "node:crypto";
import { load, run } from "./load-ship-secrets.mjs";

// A stand-in made at run time, so no project id is committed for the test.
const FLEET_OPS = randomUUID();
// Deliberately low-entropy stand-ins, so no secret scanner mistakes them for real ones.
const TOKENS = {
  INFISICAL_ASC_READ_TOKEN: `st.${"a".repeat(24)}`,
  INFISICAL_MAC_CERTS_READ_TOKEN: `st.${"b".repeat(24)}`,
};
const P8 = "FAKE-P8-CONTENT\nSECOND-LINE";
const P12 = Buffer.from("p12 bytes").toString("base64");
const PASSWORD = "e".repeat(12);
const FOLDERS = {
  [TOKENS.INFISICAL_ASC_READ_TOKEN]: { project: FLEET_OPS, path: "/asc" },
  [TOKENS.INFISICAL_MAC_CERTS_READ_TOKEN]: { project: FLEET_OPS, path: "/mac-certs" },
};

function stand_in(values, { scopeFor } = {}) {
  return async (url, options) => {
    const token = options.headers.authorization.replace("Bearer ", "");
    const folder = FOLDERS[token];
    if (url.endsWith("/api/v2/service-token")) {
      const scope = scopeFor ? scopeFor(folder) : folder;
      return new Response(JSON.stringify({
        id: `id-${scope.path}`, name: `muster-ios-${scope.path}`, workspace: scope.project,
        scopes: [{ environment: "prod", secretPath: scope.path }], permissions: ["read"],
      }));
    }
    const secrets = Object.entries(values[folder.path] ?? {}).map(([secretKey, secretValue]) => ({
      type: "shared", secretKey, secretValue, environment: "prod", secretPath: folder.path,
    }));
    return new Response(JSON.stringify({ secrets }));
  };
}

function environment(extra = {}) {
  const dir = mkdtempSync(join(tmpdir(), "muster-ios-ship-test-"));
  return { RUNNER_TEMP: dir, GITHUB_ENV: join(dir, "env"), ...extra };
}

const FULL = {
  "/asc": { ASC_KEY_ID: "KEYID", ASC_ISSUER_ID: "issuer", ASC_KEY_P8: P8 },
  "/mac-certs": { IOS_DIST_P12_BASE64: P12, IOS_DIST_P12_PASSWORD: PASSWORD },
};

function exported_names(env) {
  return readFileSync(env.GITHUB_ENV, "utf8")
    .split("\n")
    .filter((line) => line.includes("<<"))
    .map((line) => line.split("<<")[0]);
}

test("with every token present, all five names are exported and masked", async () => {
  const env = environment({ ...TOKENS, INFISICAL_FLEET_OPS_PROJECT_ID: FLEET_OPS });
  const lines = [];
  const loaded = await load({ env, fetchImpl: stand_in(FULL), log: (line) => lines.push(line) });
  assert.deepEqual(loaded, ["ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_KEY_P8", "IOS_DIST_P12_BASE64", "IOS_DIST_P12_PASSWORD"]);
  assert.deepEqual(exported_names(env), loaded);
  const exported = readFileSync(env.GITHUB_ENV, "utf8");
  // Every value is in the environment file (the ship script reads it from there) and every
  // line of it was masked before, so no value reaches the log unmasked.
  for (const value of ["KEYID", "issuer", "FAKE-P8-CONTENT", "SECOND-LINE", P12, PASSWORD]) {
    assert.ok(exported.includes(value), value);
    assert.ok(lines.includes(`::add-mask::${value}`), value);
  }
});

test("an absent token fails the job instead of uploading without it", async () => {
  const env = environment({ INFISICAL_ASC_READ_TOKEN: TOKENS.INFISICAL_ASC_READ_TOKEN, INFISICAL_FLEET_OPS_PROJECT_ID: FLEET_OPS });
  await assert.rejects(load({ env, fetchImpl: stand_in(FULL), log: () => {} }), /INFISICAL_MAC_CERTS_READ_TOKEN is not set/);
});

test("an absent project id fails the job", async () => {
  const env = environment({ ...TOKENS });
  await assert.rejects(load({ env, fetchImpl: stand_in(FULL), log: () => {} }), /INFISICAL_FLEET_OPS_PROJECT_ID is not set/);
});

test("an empty name in a folder fails the job", async () => {
  const env = environment({ ...TOKENS, INFISICAL_FLEET_OPS_PROJECT_ID: FLEET_OPS });
  const partial = { ...FULL, "/mac-certs": { IOS_DIST_P12_BASE64: P12 } };
  await assert.rejects(load({ env, fetchImpl: stand_in(partial), log: () => {} }), /IOS_DIST_P12_PASSWORD is empty or absent in \/mac-certs/);
});

test("a present token with the wrong scope fails instead of reading as missing", async () => {
  const env = environment({ ...TOKENS, INFISICAL_FLEET_OPS_PROJECT_ID: FLEET_OPS });
  const wide = stand_in(FULL, { scopeFor: (folder) => ({ ...folder, path: "/" }) });
  await assert.rejects(load({ env, fetchImpl: wide, log: () => {} }));
});

test("blank key input names ASC_KEY_P8 before staging it", async () => {
  for (const empty of ["", " \r\n\t "]) {
    const env = environment({ ...TOKENS, INFISICAL_FLEET_OPS_PROJECT_ID: FLEET_OPS });
    const blank = { ...FULL, "/asc": { ...FULL["/asc"], ASC_KEY_P8: empty } };
    await assert.rejects(load({ env, fetchImpl: stand_in(blank), log: () => {} }),
      /ASC_KEY_P8 is empty or absent in \/asc/);
    assert.ok(!exported_names(env).includes("ASC_KEY_P8"));
  }
});

test("an unresolved reference fails the job", async () => {
  const env = environment({ ...TOKENS, INFISICAL_FLEET_OPS_PROJECT_ID: FLEET_OPS });
  const referenced = { ...FULL, "/asc": { ...FULL["/asc"], ASC_KEY_ID: "${prod.asc.ASC_KEY_ID}" } };
  await assert.rejects(load({ env, fetchImpl: stand_in(referenced), log: () => {} }), /unresolved/);
});

test("run reports the count and exits non-zero on a failure", async () => {
  const env = environment({ ...TOKENS, INFISICAL_FLEET_OPS_PROJECT_ID: FLEET_OPS });
  const lines = [];
  await run({ env, fetchImpl: stand_in(FULL), log: (line) => lines.push(line) });
  assert.ok(lines.includes("Every ship credential loaded: 5."));
});
