import { pathToFileURL } from "node:url";
import { isUnresolvedReference, listSecretsRaw } from "../infisical-fetch.mjs";
import { SOURCES } from "./load-ship-secrets.mjs";
import { appId, asc, createdResource, readBuild, readEnglishNotes, requireValue, rows, validId, VerificationError } from "./muster-beta.mjs";

const groupName = "Muster Private External";
const prerequisiteName = "Muster External Review Prerequisite";
const groupFields = "name,isInternalGroup,publicLinkEnabled,hasAccessToAllBuilds";
const ready = "READY_FOR_BETA_SUBMISSION";
const active = ["WAITING_FOR_BETA_REVIEW", "IN_BETA_REVIEW", "BETA_APPROVED", "IN_BETA_TESTING", "READY_FOR_BETA_TESTING"];
const emailPattern = /^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$/;
const ref = (type, id) => ({ type, id });

async function collection(api, path, type) {
  const list = rows(await api("GET", path));
  requireValue(list.every(row => row?.type === type && validId(row.id))
    && new Set(list.map(row => row.id)).size === list.length, "Unrecognized or duplicate audience or review record.");
  return list;
}

async function verifyPrerequisite(api, groups) {
  const matches = groups.filter(row => row.attributes.name === prerequisiteName);
  requireValue(matches.length <= 1, "Ambiguous internal prerequisite group.");
  const group = matches[0];
  if (!group) return null;
  requireValue(group.attributes.isInternalGroup === true && group.attributes.hasAccessToAllBuilds === false
    && [false, null, undefined].includes(group.attributes.publicLinkEnabled), "The prerequisite group has changed.");
  for (const type of ["betaTesters", "builds"]) {
    const assigned = await collection(api, `/v1/betaGroups/${group.id}/relationships/${type}?limit=1`, type);
    requireValue(!assigned.length, "The internal prerequisite group must have zero testers and zero builds.");
  }
  return group.id;
}

function verifyMembers(members, standing) {
  if (!members.length) return;
  const addresses = String(standing ?? "").trim().toLowerCase().split(/[\s,]+/);
  const allowed = new Set(addresses);
  requireValue(allowed.size === addresses.length && [2, 3].includes(allowed.size)
    && addresses.every(email => emailPattern.test(email)), "Cannot verify the standing external tester list.");
  const observed = members.map(row => row.attributes?.email?.toLowerCase());
  requireValue(observed.every(email => allowed.has(email)) && new Set(observed).size === observed.length,
    "The private group has an unverified tester.");
}

async function inspect(api, buildNumber, standing) {
  const build = await readBuild(api, buildNumber);
  requireValue(build?.processing === "VALID", "The requested processed build is unavailable.");
  requireValue(build.audience === "APP_STORE_ELIGIBLE", "The build is ineligible for external TestFlight.");
  requireValue(typeof build.usesNonExemptEncryption === "boolean", "App Store Connect reports an undeclared export classification.");
  requireValue(build.external === ready || active.includes(build.external), `External review is blocked (${build.external}).`);
  const notes = await readEnglishNotes(api, build.id);
  requireValue(notes?.text.trim(), "Cannot verify en-US What to Test on the requested build.");

  const individual = await collection(api, `/v1/builds/${build.id}/individualTesters?limit=200&fields[betaTesters]=inviteType`, "betaTesters");
  requireValue(!individual.length, "Build has individually assigned testers outside the private group.");
  const groups = await collection(api, `/v1/apps/${appId}/betaGroups?limit=200&fields[betaGroups]=${groupFields}`, "betaGroups");
  requireValue(groups.every(row => typeof row.attributes?.isInternalGroup === "boolean"
    && typeof row.attributes.name === "string" && row.attributes.hasAccessToAllBuilds === false),
    "Cannot isolate this build from an all-builds group.");
  const prerequisiteId = await verifyPrerequisite(api, groups);
  const named = groups.filter(row => row.attributes?.name === groupName);
  requireValue(named.length <= 1, "Ambiguous private group name.");
  const assigned = await collection(api, `/v1/betaGroups?filter[app]=${appId}&filter[builds]=${build.id}&limit=200&fields[betaGroups]=${groupFields}`, "betaGroups");
  requireValue(assigned.length <= 1, "Build is associated with multiple groups.");
  const group = assigned.length ? groups.find(row => row.id === assigned[0].id) : named[0];
  if (assigned.length) {
    const attrs = assigned[0].attributes;
    requireValue(group && attrs?.isInternalGroup === false && attrs.publicLinkEnabled === false
      && attrs.hasAccessToAllBuilds === false, "Build is associated with an unverified group.");
  }
  if (group) {
    requireValue(group.attributes.isInternalGroup === false && group.attributes.publicLinkEnabled === false,
      "The named group is not a verified private external group.");
    const builds = await collection(api, `/v1/betaGroups/${group.id}/relationships/builds?limit=200`, "builds");
    requireValue(builds.some(row => row.id === build.id) === (assigned.length === 1),
      "The group's build list disagrees with the build's assigned groups.");
    const members = await collection(api, `/v1/betaGroups/${group.id}/betaTesters?limit=200&fields[betaTesters]=email`, "betaTesters");
    verifyMembers(members, standing);
    requireValue(!members.length || build.autoNotifyEnabled === false,
      "Cannot verify automatic tester notifications are off for this populated external group.");
  }
  const reviews = await collection(api, `/v1/betaAppReviewSubmissions?filter[build]=${build.id}&limit=2&include=build&fields[betaAppReviewSubmissions]=betaReviewState,build&fields[builds]=version`, "betaAppReviewSubmissions");
  requireValue(reviews.length <= 1, "Ambiguous Beta App Review submission.");
  const review = reviews[0];
  if (review) {
    const related = review.relationships?.build?.data;
    requireValue(related?.type === "builds" && related.id === build.id
      && ["WAITING_FOR_REVIEW", "IN_REVIEW", "APPROVED"].includes(review.attributes?.betaReviewState),
      "Unverified or rejected Beta App Review submission.");
  }
  if (["WAITING_FOR_BETA_REVIEW", "IN_BETA_REVIEW"].includes(build.external)) {
    requireValue(review, "Apple reports a pending review without a verifiable submission.");
  }
  return { build, group, assigned: assigned.length === 1, review: review?.attributes.betaReviewState ?? null,
    prerequisiteId, noGroups: !groups.length, hasInternal: groups.some(row => row.attributes.isInternalGroup) };
}

export async function externalReview(mode, number, { api, standing, allowEmptyInternal = false }) {
  requireValue(["status", "submit"].includes(mode) && typeof number === "string" && /^[1-9][0-9]{11}$/.test(number),
    "Expected status or submit and a 12-digit build number.");
  let buildId, groupId, prerequisiteId;
  const attempted = new Set();
  for (;;) {
    const state = await inspect(api, number, standing);
    requireValue(!buildId || state.build.id === buildId, "The build ID changed after verification.");
    buildId = state.build.id;
    requireValue(!groupId || state.group?.id === groupId, "The private group ID changed after verification.");
    groupId = state.group?.id;
    requireValue(!prerequisiteId || prerequisiteId === state.prerequisiteId, "The internal prerequisite group ID changed.");
    prerequisiteId = state.prerequisiteId;
    if (mode === "status" || (state.assigned && (state.review || ["BETA_APPROVED", "IN_BETA_TESTING"].includes(state.build.external)))) {
      return { build: number, external: state.build.external, privateGroup: groupId ? "verified" : "absent",
        linked: state.assigned, review: state.review, usesNonExemptEncryption: state.build.usesNonExemptEncryption,
        emptyPrerequisite: prerequisiteId ? "verified" : state.noGroups ? "required" : "not-created" };
    }

    // At most one attempt at each mutation.  Re-read the complete audience before the next write.
    let path, body;
    const needsInternal = !groupId && !state.hasInternal;
    if (!groupId) {
      // Apple requires an internal group before creating an external group.
      // https://developer.apple.com/help/app-store-connect/test-a-beta-version/invite-external-testers/
      if (needsInternal) {
        requireValue(state.noGroups && allowEmptyInternal === true,
          "An internal group is required.  The opt-in prerequisite is available only when this app has no groups.");
      }
      path = "/v1/betaGroups";
      body = { data: { type: "betaGroups", attributes: {
        ...(needsInternal ? { name: prerequisiteName, isInternalGroup: true } :
          { name: groupName, isInternalGroup: false, publicLinkEnabled: false }),
        hasAccessToAllBuilds: false,
      }, relationships: { app: { data: ref("apps", appId) } } } };
    } else if (!state.assigned) {
      path = `/v1/betaGroups/${groupId}/relationships/builds`;
      body = { data: [ref("builds", buildId)] };
    } else {
      requireValue(state.build.external === ready, "Beta App Review has not returned a verifiable submission.");
      path = "/v1/betaAppReviewSubmissions";
      body = { data: { type: "betaAppReviewSubmissions", relationships: { build: { data: ref("builds", buildId) } } } };
    }
    const operation = needsInternal ? "create-empty-prerequisite" : path;
    requireValue(!attempted.has(operation), "The requested change was not confirmed.  Recheck status before retrying.");
    attempted.add(operation);
    const receipt = await api("POST", path, body);
    if (path === "/v1/betaGroups") {
      const created = createdResource(receipt, "betaGroups");
      if (needsInternal) prerequisiteId = created.id;
      else groupId = created.id;
    } else if (path === "/v1/betaAppReviewSubmissions") {
      createdResource(receipt, "betaAppReviewSubmissions");
    } else {
      requireValue(receipt === null, "Unexpected group assignment response.  Check status before retrying.");
    }
  }
}

async function run() {
  const [mode, number] = process.argv.slice(2);
  requireValue(process.argv.length === 4 && ["status", "submit"].includes(mode) && /^[1-9][0-9]{11}$/.test(number),
    "Expected status or submit and a 12-digit build number.");
  const source = SOURCES.find(row => row.path === "/asc");
  const token = process.env[source.token], projectId = process.env[source.projectFrom];
  requireValue(token && projectId, "The scoped App Store Connect reader is unavailable.");
  const values = await listSecretsRaw({ siteUrl: "https://app.infisical.com", token, projectId,
    environment: "prod", secretPath: source.path });
  const env = {};
  for (const name of source.names) {
    const value = values.get(name);
    requireValue(value && !isUnresolvedReference(value), "App Store Connect credentials are incomplete.");
    env[name] = value;
  }
  const api = (method, path, body) => asc(method, path, body, env);
  console.log(JSON.stringify(await externalReview(mode, number, { api, standing: values.get("ASC_STANDING_TESTERS"),
    allowEmptyInternal: process.env.ALLOW_EMPTY_INTERNAL_PREREQUISITE === "true" })));
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  run().catch(error => {
    console.error(error instanceof VerificationError ? error.message : "Could not verify the private TestFlight review.");
    process.exitCode = 1;
  });
}
