import { execFile } from "node:child_process";
import { fileURLToPath, pathToFileURL } from "node:url";
import { promisify } from "node:util";
import { setTimeout as sleep } from "node:timers/promises";
import { isUnresolvedReference } from "../infisical-fetch.mjs";
import { readNextCursor } from "./asc-api.mjs";

const exec = promisify(execFile);
const client = fileURLToPath(new URL("./asc-api.mjs", import.meta.url));
export const appId = "6849623980";
const marketing = "0.1.0";
const resourceId = /^[a-zA-Z0-9_-]{1,128}$/;
const externalStates = new Set([
  "PROCESSING", "PROCESSING_EXCEPTION", "MISSING_EXPORT_COMPLIANCE", "READY_FOR_BETA_SUBMISSION",
  "WAITING_FOR_BETA_REVIEW", "IN_BETA_REVIEW", "BETA_REJECTED", "BETA_APPROVED", "READY_FOR_BETA_TESTING",
  "IN_BETA_TESTING", "EXPIRED", "IN_EXPORT_COMPLIANCE_REVIEW", "READY_FOR_REVIEW",
]);
export const notes = "Start the offline sample preview on iPhone or iPad.  Open Fleet, read the sample host details and navigate back.  Scan or paste a pairing code and compare the fingerprint shown on your device with the one on your Mac.";

export class VerificationError extends Error {}

export function requireValue(condition, message) {
  if (!condition) throw new VerificationError(message);
}

// The job also holds signing material.  Pass only the scoped ASC trio to the client.
export function ascEnvironment(source) {
  const credentials = {};
  for (const name of ["ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_KEY_P8"]) {
    const value = source[name];
    requireValue(typeof value === "string" && value.trim().length > 0 && !isUnresolvedReference(value),
      `Missing or invalid App Store Connect credential ${name}.`);
    credentials[name] = value;
  }
  return credentials;
}

export async function asc(method, path, body, source = process.env) {
  const env = ascEnvironment(source);
  const args = [client, method, path];
  if (body) args.push(JSON.stringify(body));
  try {
    const { stdout } = await exec(process.execPath, args, { env, timeout: 30_000, maxBuffer: 1024 * 1024 });
    return stdout.trim() ? JSON.parse(stdout) : null;
  } catch {
    // Error objects from execFile include argv, stdout and stderr.
    throw new VerificationError("App Store Connect request failed.");
  }
}

const object = value => value !== null && typeof value === "object" && !Array.isArray(value);

function resource(value) {
  return object(value) && typeof value.type === "string" && validId(value.id)
    && (value.attributes === undefined || object(value.attributes))
    && (value.relationships === undefined || object(value.relationships));
}

// These runner scripts execute with stock Node and no package installation.
// Validate the JSON:API container before applying each endpoint's field checks.
function envelope(response) {
  requireValue(object(response) && !Object.hasOwn(response, "errors")
    && (response.links === undefined || object(response.links))
    && (response.meta === undefined || object(response.meta))
    && (response.meta?.paging === undefined || object(response.meta.paging))
    && (response.included === undefined ||
        (Array.isArray(response.included) && response.included.every(resource))),
  "Malformed App Store Connect response.");
  return response;
}

export function createdResource(response, expectedType) {
  const { data } = envelope(response);
  requireValue(resource(data) && data.type === expectedType, "Unverified creation receipt.");
  return data;
}

export function rows(response) {
  envelope(response);
  requireValue(Array.isArray(response.data) && response.data.every(resource) && !readNextCursor(response.links),
    "Incomplete App Store Connect collection.");
  const total = response.meta?.paging?.total;
  requireValue(total === undefined || total === response.data.length, "Incomplete App Store Connect collection count.");
  return response.data;
}

export function validId(id) {
  return typeof id === "string" && resourceId.test(id);
}

function linked(build, included, name, type) {
  const link = build.relationships?.[name];
  const relation = link?.data;
  requireValue(object(link) && resource(relation) && relation.type === type, "Unverified build relationship.");
  const matches = included.filter(row => row?.type === type && row.id === relation.id);
  requireValue(matches.length === 1, "Missing or ambiguous build relationship.");
  return matches[0];
}

export async function readBuild(api, number) {
  const path = `/v1/builds?filter[app]=${appId}&filter[version]=${number}&filter[preReleaseVersion.version]=${marketing}`
    + "&filter[preReleaseVersion.platform]=IOS&limit=2&include=app,preReleaseVersion,buildBetaDetail"
    + "&fields[apps]=bundleId&fields[preReleaseVersions]=version,platform&fields[buildBetaDetails]=externalBuildState,autoNotifyEnabled";
  const response = await api("GET", path);
  const builds = rows(response);
  if (!builds.length) return null;
  const [build] = builds;
  requireValue(builds.length === 1 && build?.type === "builds" && validId(build.id)
    && build.attributes?.version === number, "Missing, mismatched or ambiguous build.");
  const processing = build.attributes.processingState;
  requireValue(["VALID", "PROCESSING", "FAILED", "INVALID"].includes(processing), "Unknown build processing state.");
  requireValue(processing !== "FAILED" && processing !== "INVALID", `Build processing state is ${processing}.`);
  if (processing === "PROCESSING") return { id: build.id, processing };
  requireValue(build.attributes.expired === false, "Cannot verify an unexpired build.");
  requireValue(Array.isArray(response.included), "Build relationship records are missing.");
  const app = linked(build, response.included, "app", "apps");
  const train = linked(build, response.included, "preReleaseVersion", "preReleaseVersions");
  requireValue(app.id === appId && app.attributes?.bundleId === "com.simplewithus.muster.ios"
    && train.attributes?.version === marketing && train.attributes?.platform === "IOS", "Wrong app or release train.");
  const detail = linked(build, response.included, "buildBetaDetail", "buildBetaDetails");
  const external = detail.attributes?.externalBuildState;
  requireValue(externalStates.has(external), "Unrecognized external TestFlight state.");
  const encryption = build.attributes.usesNonExemptEncryption;
  requireValue([true, false, null].includes(encryption), "Unrecognized export compliance response.");
  return { id: build.id, processing, external, audience: build.attributes.buildAudienceType,
    autoNotifyEnabled: detail.attributes.autoNotifyEnabled,
    usesNonExemptEncryption: encryption };
}

export async function readEnglishNotes(api, buildId) {
  const response = await api("GET", `/v1/builds/${buildId}/betaBuildLocalizations?limit=200&fields[betaBuildLocalizations]=locale,whatsNew`);
  const localizations = rows(response);
  for (const row of localizations) {
    requireValue(row?.type === "betaBuildLocalizations" && validId(row.id)
      && typeof row.attributes?.locale === "string", "Malformed build localization.");
  }
  const matches = localizations.filter(row => row.attributes.locale === "en-US");
  requireValue(matches.length <= 1, "Ambiguous en-US build localization.");
  if (!matches.length) return null;
  const [row] = matches;
  requireValue(row.attributes.whatsNew === null || typeof row.attributes.whatsNew === "string",
    "Unreadable en-US What to Test.");
  return { id: row.id, text: row.attributes.whatsNew ?? "" };
}

async function verifyNotes(api, buildId) {
  const prior = await readEnglishNotes(api, buildId);
  const existing = Boolean(prior?.text.trim());
  if (!existing) {
    const type = "betaBuildLocalizations";
    const attributes = { whatsNew: notes };
    try {
      if (prior) {
        await api("PATCH", `/v1/${type}/${prior.id}`, { data: { type, id: prior.id, attributes } });
      } else {
        await api("POST", `/v1/${type}`, { data: {
          type, attributes: { ...attributes, locale: "en-US" },
          relationships: { build: { data: { type: "builds", id: buildId } } },
        } });
      }
    } catch {
      // The write may already have landed.  Read it back and never replay it here.
    }
  }
  const result = await readEnglishNotes(api, buildId);
  requireValue(result && (!prior || result.id === prior.id) && result.text === (existing ? prior.text : notes),
    "Could not verify the en-US What to Test on the requested build.");
  return existing ? "preserved" : "verified";
}

export async function verifyMusterBeta(number, { api = asc, wait = sleep, now = Date.now } = {}) {
  requireValue(typeof number === "string" && /^[1-9][0-9]{11}$/.test(number), "Expected one 12-digit build number.");
  const deadline = now() + 10 * 60_000;
  let observedId;
  do {
    const build = await readBuild(api, number);
    if (build) {
      requireValue(!observedId || observedId === build.id, "The build ID changed during processing.");
      observedId = build.id;
      if (build.processing === "VALID") {
        const whatToTest = await verifyNotes(api, build.id);
        return { app: appId, version: marketing, build: number, processing: build.processing,
          external: build.external, usesNonExemptEncryption: build.usesNonExemptEncryption, whatToTest };
      }
    }
    await wait(Math.min(15_000, Math.max(0, deadline - now())));
  } while (now() < deadline);
  throw new VerificationError("The exact build did not finish processing before the deadline.");
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    requireValue(process.argv.length === 3, "Expected one 12-digit build number.");
    console.log(JSON.stringify(await verifyMusterBeta(process.argv[2])));
  } catch (error) {
    console.error(error instanceof VerificationError ? error.message : "Muster TestFlight verification failed.");
    process.exitCode = 1;
  }
}
