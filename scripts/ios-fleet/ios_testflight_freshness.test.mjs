// node --test scripts/ios-fleet/ios_testflight_freshness.test.mjs
// App Store Connect, gh, build-window.sh, the state file and Zulip are all
// stubbed:  nothing here touches the network or ~/.cache.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  EXIT_BEHIND, EXIT_CURRENT, EXIT_FAILED, SENTENCE_GAP,
  acquireLockDir, annotateExternalGroups, annotateInternalLanding, assertRegistryPathsExist, attachPreReleaseVersions, betaTesterCountFromJson, buildCutTime, buildsFilterForBetaGroupPath, buildsRelationshipForBetaGroupPath, externalBetaGroupsListPath, oldestRun, preReleaseVersionsBulkPath, correlateRun, dispatchCommand, evaluateApp, exitCodeFor, loadRegistry, shouldRemedyApp,
  ascFailureText, ascRequest, main, makeAscGuard, makeContext, makeDeps, makeGate, matchCheckName, ownerTime, parseArgs, planAlerts, renderTable, runRemedies, sentences,
} from "./ios_testflight_freshness.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const NOW = new Date("2026-10-18T00:15:00Z"); // Sat, Oct 17, 7:15pm on the owner's clock

// ---------------------------------------------------------------------------
// Fake world
// ---------------------------------------------------------------------------

function registry(apps, extra = {}) {
  return { owner: "Org", rateGateHours: 2.5, staleAlertHours: 6, apps, ...extra };
}

function app(over = {}) {
  return {
    displayName: "Demo", appleId: "111", bundleId: "demo.ios", platform: "IOS", repo: "Demo",
    paths: ["ios"], ship: { workflow: "ios-ship.yml", inputs: {} }, sourceWorkflows: ["ios-ship.yml"],
    compileCheck: "xcodebuild (unsigned)", autoRemedy: true, ...over,
  };
}

function ascBuild(id, build, marketing, uploaded, state = "VALID", expired = false, platform = "IOS") {
  return {
    data: { type: "builds", id: `b${id}`, attributes: { version: build, uploadedDate: uploaded, processingState: state, expired }, relationships: { preReleaseVersion: { data: { id: `p${id}` } } } },
    inc: { type: "preReleaseVersions", id: `p${id}`, attributes: { version: marketing, platform } },
  };
}

/**
 * repos: { Demo: { head, headDate, natives: {path: {sha,date}}, wfState, recentRuns, createdRuns,
 *                  compare: {"a...b": status}, checks: {sha: [check runs]} } }
 * builds: { appleId: [ascBuild(...)] }
 * betaGroups: { appleId: [{ id, name, builds: [...ascBuild], testerTotal, publicLinkEnabled }] }
 */
function fakeDeps({ repos = {}, builds = {}, betaGroups = {}, window = "normal", lastShip = {}, state = null, failPost = false } = {}) {
  const calls = { gh: [], asc: [], dispatch: [], posts: [], states: [] };
  const deps = {
    now: () => NOW,
    async gh(p) {
      calls.gh.push(p);
      const m = /^repos\/Org\/([^/]+)\/(.*)$/.exec(p);
      if (!m) throw new Error(`unexpected gh path ${p}`);
      const repo = repos[m[1]];
      if (!repo) throw new Error(`unknown repo ${m[1]}`);
      const rest = m[2];
      let mm;
      if (rest === "commits/main") return { sha: repo.head, commit: { committer: { date: repo.headDate || "2026-10-17T20:00:00Z" } } };
      if ((mm = /^commits\?sha=main&path=([^&]+)&per_page=1$/.exec(rest))) {
        const n = (repo.natives || {})[decodeURIComponent(mm[1])];
        return n ? [{ sha: n.sha, commit: { committer: { date: n.date }, message: `${n.subject || "native change"}\n\nbody` } }] : [];
      }
      if ((mm = /^actions\/variables\/([A-Z_]+)$/.exec(rest))) {
        const v = (repo.vars || {})[mm[1]];
        if (v === undefined) { const e = new Error("gh: Not Found (HTTP 404)"); e.notFound = true; throw e; }
        return { name: mm[1], value: v };
      }
      if ((mm = /^actions\/workflows\/([^/?]+)$/.exec(rest))) {
        if (repo.wfMissing) { const e = new Error("gh: Not Found (HTTP 404)"); e.notFound = true; throw e; }
        return { state: repo.wfState || "active", html_url: `https://github.com/Org/${m[1]}/actions/workflows/${mm[1]}` };
      }
      if ((mm = /^actions\/workflows\/([^/?]+)\/runs\?(.*)$/.exec(rest))) {
        if (mm[2].includes("created=")) return { workflow_runs: repo.createdRuns || [] };
        return { workflow_runs: repo.recentRuns || [] };
      }
      if ((mm = /^compare\/([0-9a-z]+)\.\.\.([0-9a-z]+)/.exec(rest))) {
        return { status: (repo.compare || {})[`${mm[1]}...${mm[2]}`] || "behind" };
      }
      if ((mm = /^commits\/([0-9a-z]+)\/check-runs/.exec(rest))) {
        return { check_runs: (repo.checks || {})[mm[1]] || [] };
      }
      throw new Error(`unrouted gh path ${p}`);
    },
    async ghDispatch(repoFull, workflow, ref, inputs) { calls.dispatch.push({ repoFull, workflow, ref, inputs }); },
    async asc(p) {
      calls.asc.push(p);
      if (p.startsWith("/v1/apps?")) return { data: [] };
      const groupList = /^\/v1\/apps\/(\d+)\/betaGroups/.exec(p);
      if (groupList) {
        const groups = (betaGroups[groupList[1]] || []).map((g) => ({
          type: "betaGroups",
          id: g.id,
          attributes: { name: g.name, isInternalGroup: Boolean(g.internal), publicLinkEnabled: Boolean(g.publicLinkEnabled) },
        }));
        return { data: groups };
      }
      const buildsForGroup = /filter\[betaGroups\]=([^&]+)/.exec(p);
      if (buildsForGroup) {
        const gid = decodeURIComponent(buildsForGroup[1]);
        for (const list of Object.values(betaGroups)) {
          const g = list.find((x) => x.id === gid);
          if (g) {
            const b = g.builds || [];
            return { data: b.map((x) => x.data), included: b.map((x) => x.inc) };
          }
        }
        return { data: [], included: [] };
      }
      const groupBuilds = /^\/v1\/betaGroups\/([^/]+)\/builds/.exec(p);
      if (groupBuilds) {
        if (/[?&]include=|[?&]sort=/.test(p)) {
          throw new Error(`App Store Connect /v1/betaGroups/${groupBuilds[1]}/builds: HTTP 400 PARAMETER_ERROR.ILLEGAL`);
        }
        for (const list of Object.values(betaGroups)) {
          const g = list.find((x) => x.id === groupBuilds[1]);
          if (g) {
            const b = g.builds || [];
            return { data: b.map((x) => x.data), included: b.map((x) => x.inc) };
          }
        }
        return { data: [], included: [] };
      }
      const groupTesters = /^\/v1\/betaGroups\/([^/]+)\/betaTesters/.exec(p);
      if (groupTesters) {
        for (const list of Object.values(betaGroups)) {
          const g = list.find((x) => x.id === groupTesters[1]);
          if (g) {
            const total = g.testerTotal ?? 0;
            return { data: total ? [{ type: "betaTesters", id: "t1" }] : [], meta: { paging: { total, limit: 1 } } };
          }
        }
        return { data: [], meta: { paging: { total: 0, limit: 1 } } };
      }
      const prBulk = /^\/v1\/preReleaseVersions\?/.exec(p);
      if (prBulk) {
        const ids = new Set((/filter\[id\]=([^&]+)/.exec(p)?.[1] || "").split(",").map(decodeURIComponent));
        const out = [];
        for (const list of Object.values(builds)) {
          for (const b of list) {
            const pid = b.inc?.id?.replace(/^p/, "p") || b.inc?.id;
            if (b.inc && ids.has(b.inc.id)) out.push(b.inc);
          }
        }
        return { data: out.length ? out : [...ids].map((id) => ({ type: "preReleaseVersions", id, attributes: { version: "9.9", platform: "IOS" } })) };
      }
      const prOne = /^\/v1\/preReleaseVersions\/([^?]+)/.exec(p);
      if (prOne) {
        return { data: { type: "preReleaseVersions", id: prOne[1], attributes: { version: "9.9", platform: "IOS" } } };
      }
      const appFilter = /filter\[app\]=(\d+)/.exec(p);
      if (appFilter) {
        const list = builds[appFilter[1]] || [];
        return { data: list.map((b) => b.data), included: list.map((b) => b.inc) };
      }
      throw new Error(`unrouted asc path ${p}`);
    },
    async buildWindow() { return window; },
    readLastShip: (k) => lastShip[k] || null,
    readState: () => state || { schemaVersion: 1, apps: {} },
    writeState: (s) => calls.states.push(JSON.parse(JSON.stringify(s))),
    writeReport() {},
    lock: () => () => {},
    async post(body) { if (failPost) throw new Error("simple-chat exit 1"); calls.posts.push(body); },
  };
  return { deps, calls };
}

function run(sha, started, updated, extra = {}) {
  return { id: Math.floor(Math.random() * 1e9), head_sha: sha, run_started_at: started, created_at: started, updated_at: updated, status: "completed", conclusion: "success", event: "push", html_url: `https://github.com/run/${sha}`, ...extra };
}

// The BotFleet shape from 2026-10-17:  the upload came from a push run that
// ended red, between two quick gate-skip schedule runs.
function botfleetLike(over = {}) {
  return {
    head: "head1", natives: { ios: { sha: "nat1", date: "2026-10-17T17:02:32Z" } },
    createdRuns: [
      run("old1", "2026-10-17T16:29:07Z", "2026-10-17T16:29:55Z", { event: "schedule" }),
      run("ship1", "2026-10-17T17:02:36Z", "2026-10-17T17:10:45Z", { conclusion: "failure" }),
      run("skip1", "2026-10-17T18:51:37Z", "2026-10-17T18:52:26Z", { event: "schedule" }),
    ],
    compare: { "nat1...ship1": "identical" },
    checks: { head1: [{ id: 5, name: "xcodebuild (unsigned)", status: "completed", conclusion: "success", html_url: "u" }] },
    ...over,
  };
}

const BOTFLEET_BUILDS = { 111: [ascBuild(1, "202610171703", "1.0.113", "2026-10-17T10:09:00-07:00"), ascBuild(2, "202610170807", "1.0.112", "2026-10-17T01:12:03-07:00")] };

// ---------------------------------------------------------------------------
// Pure helpers
// ---------------------------------------------------------------------------

test("buildCutTime reads the Central Time cut time and rejects implausible numbers", () => {
  const up = Date.parse("2026-10-17T17:09:00Z");
  assert.equal(new Date(buildCutTime("202610171203", up)).toISOString(), "2026-10-17T17:03:00.000Z", "CDT stamp, UTC-5");
  assert.equal(new Date(buildCutTime("202611160900", Date.parse("2026-11-16T15:05:00Z"))).toISOString(), "2026-11-16T15:00:00.000Z", "CST stamp, UTC-6");
  assert.equal(buildCutTime("42", up), null);
  assert.equal(buildCutTime("202610171703", up), null, "a Central stamp that lands after the upload is not a cut time");
  assert.equal(buildCutTime("202610181203", up), null, "a cut after the upload is not a cut time");
  assert.equal(buildCutTime("202610100000", up), null, "a cut days before the upload is not a cut time");
});

test("correlateRun picks the run that uploaded, even when it ended red", () => {
  const w = botfleetLike();
  const up = Date.parse("2026-10-17T17:09:00Z");
  const hit = correlateRun(w.createdRuns, buildCutTime("202610171203", up), up);
  assert.equal(hit.head_sha, "ship1");
  assert.equal(correlateRun(w.createdRuns.filter((r) => r.head_sha !== "ship1"), Date.parse("2026-10-17T17:03:00Z"), up), null,
    "a gate-skip run that finished before the cut is not the upload");
});

test("matchCheckName is exact unless the pattern ends in *", () => {
  assert.ok(matchCheckName("test", "test"));
  assert.ok(!matchCheckName("test", "test-reporter"));
  assert.ok(matchCheckName("apple (ContactLogoiOS*", "apple (ContactLogoiOS, generic/platform=iOS Simulator)"));
  assert.ok(!matchCheckName("apple (ContactLogoiOS*", "apple (ContactLogoMac, platform=macOS)"));
});

test("owner clock is 12-hour Central with no zone abbreviation", () => {
  assert.equal(ownerTime(NOW), "Sat, Oct 17, 7:15pm");
  assert.equal(ownerTime("2026-10-17T14:05:00Z"), "Sat, Oct 17, 9:05am");
  assert.doesNotMatch(ownerTime(NOW), /C[DS]?T/);
});

test("sentences use U+00A0 plus a space", () => {
  assert.equal(sentences("One.", "Two."), `One.${SENTENCE_GAP}Two.`);
  assert.ok(SENTENCE_GAP.startsWith(" "));
});

test("exit codes:  0 current, 1 behind or in flight, 2 failed", () => {
  assert.equal(exitCodeFor([{ status: "current" }, { status: "skipped" }]), EXIT_CURRENT);
  for (const s of ["behind", "no-build", "expired", "shipping", "processing"]) assert.equal(exitCodeFor([{ status: "current" }, { status: s }]), EXIT_BEHIND);
  assert.equal(exitCodeFor([{ status: "behind" }, { status: "error" }]), EXIT_FAILED);
  assert.equal(exitCodeFor([{ status: "current" }], ["boom"]), EXIT_FAILED);
});

test("parseArgs", () => {
  const o = parseArgs(["--app", "a,b", "--app", "c", "--ship-behind", "--dry-run", "--max-ships", "2", "--json"]);
  assert.deepEqual(o.apps, ["a", "b", "c"]);
  assert.ok(o.shipBehind && o.dryRun && o.json);
  assert.equal(o.maxShips, 2);
  assert.throws(() => parseArgs(["--force-ship"]), /unknown argument/, "no gate override exists");
});

// ---------------------------------------------------------------------------
// evaluateApp
// ---------------------------------------------------------------------------

async function evalOne(world, builds, appOver = {}, depOver = {}) {
  const reg = registry({ demo: app(appOver) });
  const { deps, calls } = fakeDeps({ repos: { Demo: world }, builds, ...depOver });
  const r = await evaluateApp(makeContext(deps, reg), "demo", reg.apps.demo, NOW);
  return { r, calls };
}

const STALE_GROUP_BUILD = ascBuild(9, "202608311519", "1.0.200", "2026-08-31T15:19:00Z");
const FRESH_GROUP_BUILD = ascBuild(10, "202610171703", "1.0.113", "2026-10-17T17:09:00Z");

test("external beta groups: stale group raises behind even when the app build is current", async () => {
  const beta = {
    111: [{
      id: "bg-public",
      name: "Public Beta",
      builds: [STALE_GROUP_BUILD],
      testerTotal: 12,
      publicLinkEnabled: true,
    }],
  };
  const { r } = await evalOne(botfleetLike(), BOTFLEET_BUILDS, {}, { betaGroups: beta });
  assert.equal(r.externalGroups?.length, 1);
  assert.equal(r.status, "behind", r.reason);
  assert.equal(r.externalGroupsOnly, true);
  assert.equal(r.behindReason, "externalGroups");
  assert.ok(!shouldRemedyApp(r));
  assert.match(r.reason, /Public Beta.*older than the valid build/);
  assert.deepEqual(r.externalGroups[0].findings, ["staleBuild"]);
});

test("group-only behind: ship-behind is blocked and does not dispatch", async () => {
  const beta = {
    111: [{
      id: "bg-public",
      name: "Public Beta",
      builds: [STALE_GROUP_BUILD],
      testerTotal: 12,
      publicLinkEnabled: true,
    }],
  };
  const reg = registry({ demo: app() });
  const { deps, calls } = fakeDeps({
    repos: { Demo: botfleetLike() },
    builds: BOTFLEET_BUILDS,
    betaGroups: beta,
  });
  const r = await evaluateApp(makeContext(deps, reg), "demo", reg.apps.demo, NOW);
  assert.equal(r.externalGroupsOnly, true);
  await runRemedies([r], { apps: {} }, deps, reg, { now: NOW, maxShips: 1 });
  assert.equal(r.remedy.action, "blocked");
  assert.match(r.remedy.reason, /external beta groups/);
  assert.equal(calls.dispatch.length, 0);
  assert.equal(exitCodeFor([r]), EXIT_BEHIND);
});

test("build-level behind with stale external groups stays remediable", async () => {
  const w = botfleetLike({ natives: { ios: { sha: "nat2", date: "2026-10-17T20:15:00Z" } } });
  const beta = {
    111: [{
      id: "bg-public",
      name: "Public Beta",
      builds: [STALE_GROUP_BUILD],
      testerTotal: 12,
      publicLinkEnabled: true,
    }],
  };
  const reg = registry({ demo: app() });
  const { deps, calls } = fakeDeps({
    repos: { Demo: w },
    builds: BOTFLEET_BUILDS,
    betaGroups: beta,
  });
  const r = await evaluateApp(makeContext(deps, reg), "demo", reg.apps.demo, NOW);
  assert.equal(r.status, "behind");
  assert.notEqual(r.externalGroupsOnly, true);
  assert.ok(shouldRemedyApp(r));
  await runRemedies([r], { apps: {} }, deps, reg, { now: NOW, maxShips: 1, dryRun: true });
  assert.equal(r.remedy.action, "would-dispatch");
  assert.equal(calls.dispatch.length, 0);
});

test("external beta groups: empty group (no builds, no testers)", async () => {
  const beta = {
    111: [{
      id: "bg-invited",
      name: "Invited Testers",
      builds: [],
      testerTotal: 0,
      publicLinkEnabled: false,
    }],
  };
  const { r, calls } = await evalOne(botfleetLike(), BOTFLEET_BUILDS, {}, { betaGroups: beta });
  assert.equal(r.status, "behind");
  assert.match(r.reason, /has no builds/);
  assert.match(r.reason, /zero testers/);
  assert.deepEqual(r.externalGroups[0].findings.sort(), ["noBuilds", "noTesters"]);
  assert.ok(
    calls.asc.some((p) => p.startsWith(buildsFilterForBetaGroupPath("bg-invited").split("?")[0])),
    "uses filter[betaGroups] first",
  );
  assert.ok(
    !calls.asc.some((p) => /\/v1\/betaGroups\/bg-invited\/builds/.test(p)),
    "does not call the relationship when filter returns an empty list",
  );
});

test("betaGroups relationship path rejects include and sort like ASC", () => {
  assert.doesNotMatch(buildsRelationshipForBetaGroupPath("g1"), /include=|sort=/);
  assert.match(buildsFilterForBetaGroupPath("g1"), /filter\[betaGroups\]=g1/);
  assert.match(buildsFilterForBetaGroupPath("g1"), /include=preReleaseVersion/);
});

test("mixed external groups: empty filter skips relationship; sibling with builds still reports", async () => {
  const beta = {
    111: [
      {
        id: "bg-invited",
        name: "Invited Testers",
        builds: [],
        testerTotal: 0,
        publicLinkEnabled: false,
      },
      {
        id: "bg-public",
        name: "Public Beta",
        builds: [STALE_GROUP_BUILD],
        testerTotal: 3,
        publicLinkEnabled: true,
      },
    ],
  };
  const { r, calls } = await evalOne(botfleetLike(), BOTFLEET_BUILDS, {}, { betaGroups: beta });
  assert.equal(r.externalGroups.length, 2);
  assert.equal(r.status, "behind");
  const invited = r.externalGroups.find((g) => g.id === "bg-invited");
  const pub = r.externalGroups.find((g) => g.id === "bg-public");
  assert.deepEqual(invited.findings.sort(), ["noBuilds", "noTesters"]);
  assert.deepEqual(pub.findings, ["staleBuild"]);
  assert.equal(r.externalGroupsWarning, undefined);
  assert.ok(!calls.asc.some((p) => /\/betaGroups\/bg-invited\/builds/.test(p)));
  assert.ok(calls.asc.some((p) => p.includes("filter%5BbetaGroups%5D=bg-public") || p.includes("filter[betaGroups]=bg-public")));
});

test("build lookup failure leaves the app current (unknown group, not false empty)", async () => {
  const beta = {
    111: [{
      id: "bg-bad",
      name: "Broken",
      builds: [FRESH_GROUP_BUILD],
      testerTotal: 2,
      publicLinkEnabled: true,
    }],
  };
  const { deps } = fakeDeps({ repos: { Demo: botfleetLike() }, builds: BOTFLEET_BUILDS, betaGroups: beta });
  const orig = deps.asc;
  deps.asc = async (p) => {
    if (p.includes("bg-bad") && (p.includes("filter") || /\/betaGroups\/bg-bad\/builds/.test(p))) {
      throw new Error("App Store Connect /v1/builds: HTTP 503");
    }
    return orig(p);
  };
  const reg = registry({ demo: app() });
  const r = await evaluateApp(makeContext(deps, reg), "demo", reg.apps.demo, NOW);
  assert.equal(r.status, "current", r.reason);
  assert.equal(r.externalGroups[0].newestBuildKnown, false);
  assert.equal(r.externalGroups[0].testerCountKnown, true);
  assert.equal(r.externalGroups[0].testerCount, 2);
  assert.match(r.externalGroups[0].lookupWarning, /HTTP 503/);
  assert.deepEqual(r.externalGroups[0].findings, ["lookupUnknown"]);
  assert.ok(!r.reason?.includes("has no builds"));
});

test("tester lookup failure uses null count and does not flag noTesters", async () => {
  const beta = {
    111: [{
      id: "bg-bad",
      name: "Broken",
      builds: [FRESH_GROUP_BUILD],
      testerTotal: 2,
      publicLinkEnabled: true,
    }],
  };
  const { deps } = fakeDeps({ repos: { Demo: botfleetLike() }, builds: BOTFLEET_BUILDS, betaGroups: beta });
  const orig = deps.asc;
  deps.asc = async (p) => {
    if (p.includes("bg-bad/betaTesters")) throw new Error("App Store Connect /v1/betaGroups/bg-bad/betaTesters: HTTP 503");
    return orig(p);
  };
  const reg = registry({ demo: app() });
  const r = await evaluateApp(makeContext(deps, reg), "demo", reg.apps.demo, NOW);
  assert.equal(r.status, "current");
  assert.equal(r.externalGroups[0].testerCountKnown, false);
  assert.equal(r.externalGroups[0].testerCount, null);
  assert.ok(r.externalGroups[0].newestBuildKnown);
  assert.ok(!r.reason?.includes("zero testers"));
});

test("attachPreReleaseVersions bulk-fetches duplicate preRelease ids in one call", async () => {
  const builds = Array.from({ length: 8 }, (_, i) => ({
    type: "builds",
    id: `b${i}`,
    attributes: { version: `${i}`, uploadedDate: "2026-10-17T17:09:00Z", processingState: "VALID", expired: false },
    relationships: { preReleaseVersion: { data: { type: "preReleaseVersions", id: "pr-shared" } } },
  }));
  const ascCalls = [];
  const ctx = makeContext({
    asc: async (p) => {
      ascCalls.push(p);
      if (p.startsWith("/v1/preReleaseVersions?")) {
        return { data: [{ type: "preReleaseVersions", id: "pr-shared", attributes: { version: "1.0.1", platform: "IOS" } }] };
      }
      throw new Error(`unexpected ${p}`);
    },
  }, { owner: "Org", apps: {} });
  const out = await attachPreReleaseVersions(ctx, { data: builds });
  assert.equal(out.included.length, 1);
  assert.equal(ascCalls.length, 1);
  assert.ok(ascCalls[0].includes("filter%5Bid%5D=pr-shared") || ascCalls[0].includes("filter[id]=pr-shared"));
  assert.equal(preReleaseVersionsBulkPath(["a", "b"]).includes("filter[id]=a,b"), true);
});

test("external beta groups: clean group matches the valid build", async () => {
  const beta = {
    111: [{
      id: "bg-public",
      name: "Public Beta",
      builds: [FRESH_GROUP_BUILD],
      testerTotal: 4,
      publicLinkEnabled: true,
    }],
  };
  const { r } = await evalOne(botfleetLike(), BOTFLEET_BUILDS, {}, { betaGroups: beta });
  assert.equal(r.status, "current");
  assert.equal(r.externalGroups[0].findings, undefined);
  assert.equal(r.externalGroups[0].testerCount, 4);
  assert.equal(r.externalGroups[0].publicLinkEnabled, true);
});

test("external beta groups list path has no filter[isInternalGroup]", () => {
  const path = externalBetaGroupsListPath("123456789");
  assert.doesNotMatch(path, /filter\[isInternalGroup\]/);
  assert.match(path, /\/v1\/apps\/123456789\/betaGroups/);
  assert.match(path, /fields\[betaGroups\]=name,isInternalGroup,publicLinkEnabled/);
});

test("external beta groups ASC failure is a warning, not an app error", async () => {
  const reg = registry({ demo: app() });
  const { deps, calls } = fakeDeps({
    repos: { Demo: botfleetLike() },
    builds: BOTFLEET_BUILDS,
  });
  const orig = deps.asc;
  deps.asc = async (p) => {
    if (p.includes("/betaGroups")) throw new Error("App Store Connect /v1/apps/111/betaGroups: HTTP 400 PARAMETER_ERROR.ILLEGAL");
    return orig(p);
  };
  const r = await evaluateApp(makeContext(deps, reg), "demo", reg.apps.demo, NOW);
  assert.equal(r.status, "current", r.reason);
  assert.equal(r.externalGroupsWarning, "App Store Connect /v1/apps/111/betaGroups: HTTP 400 PARAMETER_ERROR.ILLEGAL");
  assert.deepEqual(r.externalGroups, []);
  assert.ok(calls.gh.length > 0, "build-level check still ran");
});

test("betaTesterCountFromJson and annotateExternalGroups", () => {
  assert.equal(betaTesterCountFromJson({ meta: { paging: { total: 7 } }, data: [] }), 7);
  assert.equal(betaTesterCountFromJson({ data: [{ id: "1" }, { id: "2" }] }), 2);
  const valid = { build: "b2", marketingVersion: "1.2", uploadedAt: Date.parse("2026-10-17T17:09:00Z") };
  const { groups, reason } = annotateExternalGroups(valid, [{
    name: "G",
    id: "1",
    newestBuild: { build: "b1", marketingVersion: "1.1", uploadedAt: "2026-08-01T00:00:00Z" },
    newestBuildKnown: true,
    testerCount: 1,
    testerCountKnown: true,
    publicLinkEnabled: false,
  }]);
  assert.match(reason, /older than the valid build/);
  assert.deepEqual(groups[0].findings, ["staleBuild"]);
});

function internalGroup(over = {}) {
  return {
    id: "bg-internal",
    name: "Internal",
    internal: true,
    builds: [FRESH_GROUP_BUILD],
    testerTotal: 2,
    ...over,
  };
}

test("internal landing: VALID build assigned to the internal group stays current", async () => {
  const beta = { 111: [internalGroup()] };
  const { r } = await evalOne(botfleetLike(), BOTFLEET_BUILDS, {}, { betaGroups: beta });
  assert.equal(r.status, "current", r.reason);
  assert.equal(r.internalLanding.installable, true);
  assert.equal(r.internalLandingOnly, undefined);
  assert.equal(r.internalLanding.groups[0].assigned, true);
  assert.equal(r.internalLanding.groups[0].testerCount, 2);
  assert.equal(r.internalLanding.groups[0].findings, undefined);
  assert.deepEqual(r.externalGroups, []);
  assert.equal(r.testflight.build, "202610171703");
  assert.equal(r.shipped.sha, "ship1");
  assert.equal(exitCodeFor([r]), EXIT_CURRENT);
  assert.ok(!shouldRemedyApp(r));
});

test("internal landing: VALID build missing from the internal group is not current and does not ship", async () => {
  const beta = { 111: [internalGroup({ builds: [STALE_GROUP_BUILD], testerTotal: 3 })] };
  const reg = registry({ demo: app() });
  const { deps, calls } = fakeDeps({
    repos: { Demo: botfleetLike() },
    builds: BOTFLEET_BUILDS,
    betaGroups: beta,
  });
  const r = await evaluateApp(makeContext(deps, reg), "demo", reg.apps.demo, NOW);
  assert.equal(r.status, "behind", r.reason);
  assert.equal(r.internalLandingOnly, true);
  assert.equal(r.behindReason, "internalLanding");
  assert.equal(r.internalLanding.installable, false);
  assert.equal(r.internalLanding.groups[0].assigned, false);
  assert.deepEqual(r.internalLanding.groups[0].findings, ["notAssigned"]);
  assert.match(r.reason, /does not include valid build/);
  assert.equal(r.testflight.build, "202610171703");
  assert.ok(!shouldRemedyApp(r));
  await runRemedies([r], { apps: {} }, deps, reg, { now: NOW, maxShips: 1 });
  assert.equal(r.remedy.action, "blocked");
  assert.match(r.remedy.reason, /internal tester access/);
  assert.equal(calls.dispatch.length, 0);
  assert.equal(exitCodeFor([r]), EXIT_BEHIND);
});

test("internal landing: VALID build with zero internal testers is not current and does not ship", async () => {
  const beta = { 111: [internalGroup({ testerTotal: 0 })] };
  const reg = registry({ demo: app() });
  const { deps, calls } = fakeDeps({
    repos: { Demo: botfleetLike() },
    builds: BOTFLEET_BUILDS,
    betaGroups: beta,
  });
  const r = await evaluateApp(makeContext(deps, reg), "demo", reg.apps.demo, NOW);
  assert.equal(r.status, "behind", r.reason);
  assert.equal(r.internalLanding.installable, false);
  assert.equal(r.internalLanding.groups[0].assigned, true);
  assert.equal(r.internalLanding.groups[0].testerCount, 0);
  assert.deepEqual(r.internalLanding.groups[0].findings, ["noTesters"]);
  assert.match(r.reason, /zero internal testers/);
  assert.ok(!shouldRemedyApp(r));
  await runRemedies([r], { apps: {} }, deps, reg, { now: NOW, maxShips: 1 });
  assert.equal(r.remedy.action, "blocked");
  assert.equal(calls.dispatch.length, 0);
  assert.equal(exitCodeFor([r]), EXIT_BEHIND);
});

test("internal landing: unreadable internal count stays a lookup finding and leaves the app current", async () => {
  const beta = { 111: [internalGroup()] };
  const { deps } = fakeDeps({ repos: { Demo: botfleetLike() }, builds: BOTFLEET_BUILDS, betaGroups: beta });
  const orig = deps.asc;
  deps.asc = async (p) => {
    if (p.includes("bg-internal/betaTesters")) {
      throw new Error("App Store Connect /v1/betaGroups/bg-internal/betaTesters: HTTP 503");
    }
    return orig(p);
  };
  const reg = registry({ demo: app() });
  const r = await evaluateApp(makeContext(deps, reg), "demo", reg.apps.demo, NOW);
  assert.equal(r.status, "current", r.reason);
  assert.equal(r.internalLandingOnly, undefined);
  assert.equal(r.internalLanding.installable, null);
  assert.equal(r.internalLanding.groups[0].assigned, true);
  assert.equal(r.internalLanding.groups[0].assignedKnown, true);
  assert.equal(r.internalLanding.groups[0].testerCountKnown, false);
  assert.equal(r.internalLanding.groups[0].testerCount, null);
  assert.deepEqual(r.internalLanding.groups[0].findings, ["lookupUnknown"]);
  assert.match(r.internalLanding.groups[0].lookupWarning, /HTTP 503/);
  assert.equal(r.testflight.processingState, "VALID");
  assert.equal(exitCodeFor([r]), EXIT_CURRENT);
  assert.ok(!shouldRemedyApp(r));
});

test("internal landing: code behind with no internal access stays remediable", async () => {
  const w = botfleetLike({ natives: { ios: { sha: "nat2", date: "2026-10-17T20:15:00Z" } } });
  const beta = { 111: [internalGroup({ testerTotal: 0 })] };
  const reg = registry({ demo: app() });
  const { deps, calls } = fakeDeps({
    repos: { Demo: w },
    builds: BOTFLEET_BUILDS,
    betaGroups: beta,
  });
  const r = await evaluateApp(makeContext(deps, reg), "demo", reg.apps.demo, NOW);
  assert.equal(r.status, "behind");
  assert.notEqual(r.internalLandingOnly, true);
  assert.match(r.reason, /zero internal testers/);
  assert.ok(shouldRemedyApp(r));
  await runRemedies([r], { apps: {} }, deps, reg, { now: NOW, maxShips: 1, dryRun: true });
  assert.equal(r.remedy.action, "would-dispatch");
  assert.equal(calls.dispatch.length, 0);
});

test("annotateInternalLanding records assignment and tester findings", () => {
  const valid = { build: "202610171703", marketingVersion: "1.0.113" };
  const missing = annotateInternalLanding(valid, [{
    name: "Internal",
    id: "bg-internal",
    assigned: false,
    assignedKnown: true,
    testerCount: 0,
    testerCountKnown: true,
  }]);
  assert.equal(missing.installable, false);
  assert.deepEqual(missing.groups[0].findings.sort(), ["noTesters", "notAssigned"]);
  assert.match(missing.reason, /does not include valid build/);
  const unknown = annotateInternalLanding(valid, [{
    name: "Internal",
    id: "bg-internal",
    assigned: false,
    assignedKnown: false,
    testerCount: null,
    testerCountKnown: false,
  }]);
  assert.equal(unknown.installable, null);
  assert.equal(unknown.reason, null);
  assert.deepEqual(unknown.groups[0].findings, ["lookupUnknown"]);
  const missedAssignment = annotateInternalLanding(valid, [{
    name: "Internal",
    id: "bg-internal",
    assigned: false,
    assignedKnown: true,
    testerCount: null,
    testerCountKnown: false,
  }]);
  assert.equal(missedAssignment.installable, false);
  assert.deepEqual(missedAssignment.groups[0].findings.sort(), ["lookupUnknown", "notAssigned"]);
  const zeroUnreadable = annotateInternalLanding(valid, [{
    name: "Internal",
    id: "bg-internal",
    assigned: false,
    assignedKnown: false,
    testerCount: 0,
    testerCountKnown: true,
  }]);
  assert.equal(zeroUnreadable.installable, false);
  assert.deepEqual(zeroUnreadable.groups[0].findings.sort(), ["lookupUnknown", "noTesters"]);
  const mixed = annotateInternalLanding(valid, [
    {
      name: "Empty",
      id: "bg-empty",
      assigned: false,
      assignedKnown: true,
      testerCount: 0,
      testerCountKnown: true,
    },
    {
      name: "Unread",
      id: "bg-unread",
      assigned: false,
      assignedKnown: false,
      testerCount: null,
      testerCountKnown: false,
    },
  ]);
  assert.equal(mixed.installable, null);
  assert.equal(mixed.reason, null);
  assert.deepEqual(mixed.groups[0].findings.sort(), ["noTesters", "notAssigned"]);
  assert.deepEqual(mixed.groups[1].findings, ["lookupUnknown"]);
});

test("internal landing: a known miss beside an unreadable group stays current", async () => {
  const beta = {
    111: [
      internalGroup({ id: "bg-zero", name: "Zero", testerTotal: 0 }),
      internalGroup({ id: "bg-unread", name: "Unread" }),
    ],
  };
  const { deps } = fakeDeps({ repos: { Demo: botfleetLike() }, builds: BOTFLEET_BUILDS, betaGroups: beta });
  const orig = deps.asc;
  deps.asc = async (p) => {
    if (p.includes("bg-unread/betaTesters")) {
      throw new Error("App Store Connect /v1/betaGroups/bg-unread/betaTesters: HTTP 503");
    }
    return orig(p);
  };
  const reg = registry({ demo: app() });
  const r = await evaluateApp(makeContext(deps, reg), "demo", reg.apps.demo, NOW);
  assert.equal(r.status, "current", r.reason);
  assert.equal(r.internalLanding.installable, null);
  assert.equal(r.internalLandingOnly, undefined);
  const zero = r.internalLanding.groups.find((g) => g.id === "bg-zero");
  const unread = r.internalLanding.groups.find((g) => g.id === "bg-unread");
  assert.deepEqual(zero.findings, ["noTesters"]);
  assert.deepEqual(unread.findings, ["lookupUnknown"]);
  assert.equal(exitCodeFor([r]), EXIT_CURRENT);
  assert.ok(!shouldRemedyApp(r));
});

test("current:  the correlated ship run contains the newest native commit", async () => {
  const { r } = await evalOne(botfleetLike(), BOTFLEET_BUILDS);
  assert.equal(r.status, "current", r.reason);
  assert.equal(r.shipped.sha, "ship1");
  assert.equal(r.shipped.source, "ship-run");
  assert.equal(r.testflight.marketingVersion, "1.0.113");
  assert.equal(r.compile.state, "green");
  assert.equal(r.rateGate.open, true);
});

test("behind:  compare says the shipped sha does not contain the native commit", async () => {
  const w = botfleetLike({ natives: { ios: { sha: "nat2", date: "2026-10-17T20:15:00Z" } } });
  const { r } = await evalOne(w, BOTFLEET_BUILDS);
  assert.equal(r.status, "behind");
  assert.equal(r.gapHours, 4);
  assert.match(r.reason, /does not contain nat2/);
});

test("the newest commit across several native paths wins", async () => {
  const w = botfleetLike({ natives: { ios: { sha: "nat1", date: "2026-10-17T17:02:32Z" }, "project.yml": { sha: "yml1", date: "2026-10-17T21:00:00Z" } } });
  const { r } = await evalOne(w, BOTFLEET_BUILDS, { paths: ["ios", "project.yml"] });
  assert.equal(r.native.sha, "yml1");
  assert.equal(r.native.path, "project.yml");
  assert.equal(r.status, "behind");
});

test("time fallback when no run correlates and there is no state file", async () => {
  const w = botfleetLike({ createdRuns: [] });
  const { r } = await evalOne(w, BOTFLEET_BUILDS);
  assert.equal(r.shipped.source, "time");
  assert.equal(r.status, "current", "a Central-stamped build number carries no usable cut here, so the 17:09 upload is after the 17:02:32 commit");
  const late = botfleetLike({ createdRuns: [], natives: { ios: { sha: "nat9", date: "2026-10-17T17:10:00Z" } } });
  assert.equal((await evalOne(late, BOTFLEET_BUILDS)).r.status, "behind");
});

test("state-file fallback is used only when it matches the upload", async () => {
  const w = botfleetLike({ createdRuns: [], compare: { "nat1...st1": "ahead" } });
  const near = { demo: { at: "2026-10-17T17:15:00Z", sha: "st1" } };
  assert.equal((await evalOne(w, BOTFLEET_BUILDS, {}, { lastShip: near })).r.shipped.source, "state-file");
  const far = { demo: { at: "2026-10-10T17:15:00Z", sha: "st1" } };
  assert.equal((await evalOne(w, BOTFLEET_BUILDS, {}, { lastShip: far })).r.shipped.source, "time");
});

test("shipping:  a run in flight on main HEAD", async () => {
  const w = botfleetLike({
    natives: { ios: { sha: "nat2", date: "2026-10-17T20:15:00Z" } },
    recentRuns: [run("head1", "2026-10-18T00:10:00Z", "2026-10-18T00:12:00Z", { status: "in_progress", conclusion: null })],
  });
  const { r } = await evalOne(w, BOTFLEET_BUILDS);
  assert.equal(r.status, "shipping");
  assert.equal(r.pipeline.inflight.length, 1);
});

test("processing:  the newest upload is after the commit but not VALID yet", async () => {
  const builds = { 111: [ascBuild(3, "202610172100", "1.0.114", "2026-10-17T21:06:00Z", "PROCESSING"), ...BOTFLEET_BUILDS[111]] };
  const w = botfleetLike({ natives: { ios: { sha: "nat2", date: "2026-10-17T20:15:00Z" } } });
  const { r } = await evalOne(w, builds);
  assert.equal(r.status, "processing");
  assert.equal(r.rateGate.open, true, "3h09m since the 21:06 upload");
});

test("no-build, and a skipped app is not checked", async () => {
  const { r } = await evalOne(botfleetLike(), {});
  assert.equal(r.status, "no-build");
  const reg = registry({ mac: app({ skip: "ships through Sparkle" }) });
  const { deps, calls } = fakeDeps();
  const s = await evaluateApp(makeContext(deps, reg), "mac", reg.apps.mac, NOW);
  assert.equal(s.status, "skipped");
  assert.equal(calls.gh.length, 0);
});

test("compile check falls back to the newest native commit, and pending is not green", async () => {
  const w = botfleetLike({ checks: { nat1: [{ id: 1, name: "xcodebuild (unsigned)", status: "in_progress", conclusion: null }] } });
  const { r } = await evalOne(w, BOTFLEET_BUILDS);
  assert.equal(r.compile.state, "pending");
  assert.equal(r.compile.source, "newest native commit");
  const none = botfleetLike({ checks: {} });
  assert.equal((await evalOne(none, BOTFLEET_BUILDS)).r.compile.state, "unknown");
});

test("a broken repo is an error for that app, not a crash", async () => {
  const w = botfleetLike({ natives: {} });
  const { r } = await evalOne(w, BOTFLEET_BUILDS);
  assert.equal(r.status, "error");
  assert.match(r.reason, /no main commit touches ios/);
});

// ---------------------------------------------------------------------------
// Remedy
// ---------------------------------------------------------------------------

function behindResult(key, over = {}) {
  return {
    key, name: key, repo: over.repo || "Demo", status: "behind", gapHours: 10,
    mainHead: { sha: "head1" }, native: { sha: "nat2", date: "2026-10-17T14:00:00Z" },
    shipped: { sha: "ship1", isMainHead: false },
    compile: { state: "green" },
    rateGate: { open: true, hours: 2.5, hoursSinceUpload: 7, minutesLeft: 0 },
    pipeline: { workflow: "ios-ship.yml", state: "active", inputs: {}, inflight: [] },
    ...over,
  };
}

test("remedy dispatches the oldest gap first, one per run, with the workflow's upload input", async () => {
  const reg = registry({ a: app({ repo: "A" }), cl: app({ repo: "ContactLogo", ship: { workflow: "ios-testflight.yml", inputs: { upload: "true" } } }) });
  const results = [
    behindResult("a", { repo: "A", gapHours: 3 }),
    behindResult("cl", { repo: "ContactLogo", gapHours: 30, pipeline: { workflow: "ios-testflight.yml", state: "active", inputs: { upload: "true" }, inflight: [] } }),
  ];
  const state = { apps: {} };
  const { deps, calls } = fakeDeps();
  const n = await runRemedies(results, state, deps, reg, { now: NOW, maxShips: 1 });
  assert.equal(n, 1);
  assert.deepEqual(calls.dispatch, [{ repoFull: "Org/ContactLogo", workflow: "ios-testflight.yml", ref: "main", inputs: { upload: "true" } }]);
  assert.equal(results[1].remedy.action, "dispatched");
  assert.equal(results[0].remedy.action, "deferred");
  assert.match(results[0].remedy.reason, /fleet ship is already running \(cl\)/);
  assert.equal(state.apps.cl.remedy.headSha, "head1");
  assert.equal(dispatchCommand("Org", results[1]), "gh workflow run ios-testflight.yml --repo Org/ContactLogo --ref main -f upload=true");
});

test("remedy guards:  disabled, manual-only, compile red or pending, rate gate, same HEAD, build window, fleet in flight", async () => {
  const reg = registry({ x: app() , m: app({ autoRemedy: false, manualReason: "manual only by design" }) });
  const cases = [
    [behindResult("x", { pipeline: { workflow: "ios-ship.yml", state: "disabled_manually", inputs: {}, inflight: [] } }), {}, "blocked", /disabled_manually/],
    [behindResult("m"), {}, "blocked", /manual only by design/],
    [behindResult("x", { compile: { state: "red" } }), {}, "blocked", /compile check on main is red/],
    [behindResult("x", { compile: { state: "unknown" } }), {}, "blocked", /unknown/],
    [behindResult("x", { compile: { state: "pending" } }), {}, "deferred", /still running/],
    [behindResult("x", { rateGate: { open: false, hours: 2.5, hoursSinceUpload: 1.2, minutesLeft: 78 } }), {}, "deferred", /rate gate:  last upload 1.2h ago, 78m left/],
    [behindResult("x"), { stateApps: { x: { remedy: { at: "2026-10-17T20:00:00Z", headSha: "head1" } } } }, "blocked", /already dispatched once for main HEAD head1/],
    [behindResult("x"), { window: "background" }, "deferred", /build-window/],
    [behindResult("x", { pipeline: { workflow: "ios-ship.yml", state: "active", inputs: {}, inflight: [{ id: 1 }] } }), {}, "deferred", /already running \(x\)/],
  ];
  for (const [r, opt, action, re] of cases) {
    const { deps, calls } = fakeDeps({ window: opt.window || "normal" });
    await runRemedies([r], { apps: opt.stateApps || {} }, deps, reg, { now: NOW, maxShips: 1 });
    assert.equal(r.remedy.action, action, `${r.key}: ${r.remedy.reason}`);
    assert.match(r.remedy.reason, re);
    assert.equal(calls.dispatch.length, 0);
  }
});

test("a new main HEAD re-arms the one-dispatch-per-HEAD guard", async () => {
  const reg = registry({ x: app() });
  const { deps, calls } = fakeDeps();
  const r = behindResult("x", { mainHead: { sha: "head2" } });
  await runRemedies([r], { apps: { x: { remedy: { at: "2026-10-17T20:00:00Z", headSha: "head1" } } } }, deps, reg, { now: NOW });
  assert.equal(r.remedy.action, "dispatched");
  assert.equal(calls.dispatch.length, 1);
});

test("dry run plans the dispatch but sends nothing and records nothing", async () => {
  const reg = registry({ x: app() });
  const { deps, calls } = fakeDeps();
  const state = { apps: {} };
  const r = behindResult("x");
  await runRemedies([r], state, deps, reg, { now: NOW, dryRun: true });
  assert.equal(r.remedy.action, "would-dispatch");
  assert.equal(r.remedy.reason, "gh workflow run ios-ship.yml --repo Org/Demo --ref main");
  assert.equal(calls.dispatch.length, 0);
  assert.equal(state.apps.x.remedy, undefined);
});

// ---------------------------------------------------------------------------
// Alerts
// ---------------------------------------------------------------------------

test("alerts wait six hours, post once per commit and reason, and cap at one per app per six hours", () => {
  const reg = registry({ x: app() });
  const state = { apps: {} };
  const r = behindResult("x", { remedy: { action: "blocked", reason: "ship workflow ios-ship.yml is disabled_manually" }, testflight: { marketingVersion: "1.0.5", build: "202610100000", uploadedAt: "2026-10-10T00:00:00Z" } });
  assert.equal(planAlerts([r], state, reg, { now: NOW, exitCode: 1 }), null, "first sighting starts the clock");
  const later = new Date(NOW.getTime() + 6.5 * 3600e3);
  const plan = planAlerts([r], state, reg, { now: later, exitCode: 1 });
  assert.deepEqual(plan.apps, ["x"]);
  assert.match(plan.body, /still behind main after 6 hours/);
  assert.match(plan.body, /disabled_manually/);
  assert.ok(plan.body.includes(SENTENCE_GAP), "Zulip text carries U+00A0 sentence gaps");
  assert.match(plan.body, /Fri, Oct 9, 7:00pm/, "TestFlight upload time on the owner's clock");
  assert.equal(planAlerts([r], state, reg, { now: new Date(later.getTime() + 7 * 3600e3), exitCode: 1 }), null, "same commit and reason never posts twice");
  const moved = { ...r, native: { sha: "nat3", date: "2026-10-18T05:00:00Z" } };
  assert.equal(planAlerts([moved], state, reg, { now: new Date(later.getTime() + 2 * 3600e3), exitCode: 1 }), null, "a new commit inside six hours is capped");
  assert.deepEqual(planAlerts([moved], state, reg, { now: new Date(later.getTime() + 6.1 * 3600e3), exitCode: 1 }).apps, ["x"]);
});

test("shipping and processing never alert, and current clears the clock", () => {
  const reg = registry({ x: app() });
  const state = { apps: { x: { behindSince: "2026-10-16T00:00:00Z" } } };
  assert.equal(planAlerts([behindResult("x", { status: "shipping" })], state, reg, { now: NOW, exitCode: 1 }), null);
  planAlerts([behindResult("x", { status: "current" })], state, reg, { now: NOW, exitCode: 0 });
  assert.equal(state.apps.x.behindSince, undefined);
});

test("a dispatched catch-up that never landed is named in the alert", () => {
  const reg = registry({ x: app() });
  const state = { apps: { x: { behindSince: "2026-10-17T10:00:00Z", remedy: { at: "2026-10-17T12:00:00Z", headSha: "head1", targetSha: "nat2" } } } };
  const plan = planAlerts([behindResult("x")], state, reg, { now: NOW, exitCode: 1 });
  assert.match(plan.body, /catch-up ship was dispatched Sat, Oct 17, 7:00am and has not landed/);
});

test("a failed check alerts once per six hours", () => {
  const reg = registry({ x: app() });
  const state = { apps: {} };
  const err = [{ key: "x", status: "error", reason: "App Store Connect /v1/builds: HTTP 401" }];
  const plan = planAlerts(err, state, reg, { now: NOW, exitCode: EXIT_FAILED });
  assert.ok(plan.checkFailed);
  assert.match(plan.body, /check itself failed/);
  assert.equal(planAlerts(err, state, reg, { now: new Date(NOW.getTime() + 3600e3), exitCode: EXIT_FAILED }), null);
});

// ---------------------------------------------------------------------------
// End to end through main()
// ---------------------------------------------------------------------------

function sink() {
  let text = "";
  return { write: (s) => { text += s; }, get text() { return text; } };
}

function writeRegistry(reg) {
  const dir = fs.mkdtempSync(path.join(process.env.TMPDIR || "/tmp", "tf-fresh-"));
  const file = path.join(dir, "reg.json");
  fs.writeFileSync(file, JSON.stringify(reg));
  return file;
}

test("main --json:  one current, one behind, exit 1", async () => {
  const reg = registry({ a: app({ repo: "A", appleId: "111" }), b: app({ repo: "B", appleId: "222" }) });
  const { deps } = fakeDeps({
    repos: { A: botfleetLike(), B: botfleetLike({ natives: { ios: { sha: "nat2", date: "2026-10-17T20:15:00Z" } } }) },
    builds: { 111: BOTFLEET_BUILDS[111], 222: BOTFLEET_BUILDS[111] },
  });
  const out = sink();
  const code = await main(["--json", "--registry", writeRegistry(reg)], deps, out);
  assert.equal(code, EXIT_BEHIND);
  const rep = JSON.parse(out.text);
  assert.equal(rep.exitCode, 1);
  assert.deepEqual(rep.apps.map((x) => [x.key, x.status]), [["a", "current"], ["b", "behind"]]);
  assert.equal(rep.summary.current, 1);
});

test("main table, --repo filter, and an unknown --app fails the check", async () => {
  const reg = registry({ a: app({ repo: "A" }), mac: app({ repo: "A", skip: "Sparkle" }) });
  const { deps } = fakeDeps({ repos: { A: botfleetLike() }, builds: BOTFLEET_BUILDS });
  const out = sink();
  assert.equal(await main(["--repo", "Org/A", "--registry", writeRegistry(reg)], deps, out), EXIT_CURRENT);
  assert.match(out.text, /^APP\s+STATUS/m);
  assert.match(out.text, /Summary:  1 current, .* 1 skipped/);
  assert.equal(await main(["--app", "nope", "--registry", writeRegistry(reg)], deps, sink()), EXIT_FAILED);
});

test("main --ship-behind --alert:  dispatches without alerting, then a later run's failed post keeps the exit code and retries", async () => {
  const reg = registry({ b: app({ repo: "B" }) });
  const world = { B: botfleetLike({ natives: { ios: { sha: "nat2", date: "2026-10-17T14:15:00Z" } }, createdRuns: [], checks: { head1: [{ id: 1, name: "xcodebuild (unsigned)", status: "completed", conclusion: "success" }] } }) };
  const builds = { 111: [ascBuild(1, "202610100000", "1.0.5", "2026-10-10T00:05:00Z")] };
  const first = fakeDeps({ repos: world, builds, state: { apps: { b: { behindSince: "2026-10-17T00:00:00Z" } } }, failPost: true });
  const out = sink();
  const code = await main(["--ship-behind", "--alert", "--json", "--registry", writeRegistry(reg)], first.deps, out);
  assert.equal(code, EXIT_BEHIND);
  const rep = JSON.parse(out.text);
  assert.equal(rep.apps[0].remedy.action, "dispatched");
  assert.equal(first.calls.dispatch.length, 1);
  assert.equal(rep.alert, undefined, "no did-not-land alert in the run that dispatched");
  const saved = first.calls.states.at(-1);
  assert.equal(saved.apps.b.remedy.headSha, "head1");

  // Four hours later the catch-up has not landed:  the alert is due, the post fails.
  const later = fakeDeps({ repos: world, builds, state: saved, failPost: true });
  later.deps.now = () => new Date(NOW.getTime() + 4 * 3600e3);
  const out2 = sink();
  assert.equal(await main(["--ship-behind", "--alert", "--json", "--registry", writeRegistry(reg)], later.deps, out2), EXIT_BEHIND);
  const rep2 = JSON.parse(out2.text);
  assert.equal(rep2.apps[0].remedy.action, "blocked", "one dispatch per main HEAD");
  assert.equal(later.calls.dispatch.length, 0);
  assert.equal(rep2.alert.posted, false);
  assert.match(rep2.alert.error, /simple-chat/);
  assert.match(rep2.alert.body, /has not landed/);
  assert.equal(later.calls.states.at(-1).apps.b.alert, undefined, "alert stamp rolled back so the next run retries");
  const uncertain = fakeDeps({ repos: world, builds, state: JSON.parse(JSON.stringify(saved)) });
  uncertain.deps.now = later.deps.now;
  uncertain.deps.post = async () => { const err = new Error("service send uncertain"); err.deliveryUnknown = true; throw err; };
  const unknownOut = sink();
  await main(["--ship-behind", "--alert", "--json", "--registry", writeRegistry(reg)], uncertain.deps, unknownOut);
  assert.equal(JSON.parse(unknownOut.text).alert.outcome, "unknown");
  const unknownState = uncertain.calls.states.at(-1);
  assert.equal(unknownState.apps.b.alert.outcome, "unknown");
  const retryUnknown = fakeDeps({ repos: world, builds, state: unknownState });
  retryUnknown.deps.now = later.deps.now;
  await main(["--ship-behind", "--alert", "--json", "--registry", writeRegistry(reg)], retryUnknown.deps, sink());
  assert.equal(retryUnknown.calls.posts.length, 0, "uncertain delivery is not blindly reposted");
});

test("main --app --ship-behind still sees another app's ship in flight", async () => {
  const reg = registry({ b: app({ repo: "B" }), other: app({ repo: "O", appleId: "999" }) });
  const { deps, calls } = fakeDeps({
    repos: {
      B: botfleetLike({ natives: { ios: { sha: "nat2", date: "2026-10-17T14:15:00Z" } }, createdRuns: [] }),
      O: { recentRuns: [run("o1", "2026-10-18T00:00:00Z", "2026-10-18T00:05:00Z", { status: "in_progress", conclusion: null })] },
    },
    builds: { 111: [ascBuild(1, "202610100000", "1.0.5", "2026-10-10T00:05:00Z")] },
  });
  const out = sink();
  await main(["--app", "b", "--ship-behind", "--dry-run", "--json", "--registry", writeRegistry(reg)], deps, out);
  const rep = JSON.parse(out.text);
  assert.equal(rep.apps[0].remedy.action, "deferred");
  assert.match(rep.apps[0].remedy.reason, /already running \(other\)/);
  assert.equal(calls.dispatch.length, 0);
});

test("narrowed catch-up reports unknown overlap without claiming another ship is running", async () => {
  const reg = registry({ b: app({ repo: "B" }), other: app({ repo: "O", appleId: "999" }) });
  const {deps,calls} = fakeDeps({
    repos: {B: botfleetLike({natives:{ios:{sha:"nat2",date:"2026-10-17T14:15:00Z"}},createdRuns:[]})},
    builds: {111: [ascBuild(1,"202610100000","1.0.5","2026-10-10T00:05:00Z")]},
  });
  const read = deps.gh.bind(deps);
  deps.gh = async route => {
    if (route.includes("/O/actions/workflows/")) throw new Error("provider-private-fixture");
    return read(route);
  };
  const out = sink();
  await main(["--app", "b", "--ship-behind", "--json", "--registry", writeRegistry(reg)], deps, out);
  const rep = JSON.parse(out.text);
  assert.equal(rep.exitCode, EXIT_BEHIND);
  assert.deepEqual(rep.errors, []);
  assert.deepEqual(rep.overlapWarnings, ["other: github-read-failed"]);
  assert.match(renderTable(rep), /Overlap warning:  other: github-read-failed/);
  assert.deepEqual(rep.apps[0].remedy, {action:"deferred", reason:"fleet overlap check could not clear a new ship (other: github-read-failed)"});
  assert.equal(calls.dispatch.length, 0);
  assert.doesNotMatch(out.text,/provider-private-fixture/);
});

test("unrelated overlap read warning does not fail or alert on a current selected app", async () => {
  const reg = registry({ b: app({repo:"B"}), other: app({repo:"O",appleId:"999"}) });
  const {deps,calls} = fakeDeps({repos:{B:botfleetLike()},builds:BOTFLEET_BUILDS});
  const read = deps.gh.bind(deps);
  deps.gh = route => route.includes("/O/actions/workflows/") ? Promise.reject(new Error("fixture upstream body")) : read(route);
  const out = sink();
  assert.equal(await main(["--app","b","--ship-behind","--alert","--json","--registry",writeRegistry(reg)],deps,out),EXIT_CURRENT);
  const rep = JSON.parse(out.text);
  assert.equal(rep.apps[0].status,"current");
  assert.deepEqual(rep.errors,[]);
  assert.deepEqual(rep.overlapWarnings,["other: github-read-failed"]);
  assert.equal(calls.posts.length,0);
  assert.equal(calls.dispatch.length,0);
});

test("narrowed dispatch holds on an unauthenticated or missing other-app workflow", async () => {
  const reg = registry({ b: app({ repo: "B" }), other: app({ repo: "O", appleId: "999" }) });
  const {deps,calls} = fakeDeps({
    repos:{B:botfleetLike({natives:{ios:{sha:"nat2",date:"2026-10-17T14:15:00Z"}},createdRuns:[]})},
    builds:{111:[ascBuild(1,"202610100000","1.0.5","2026-10-10T00:05:00Z")]},
  });
  const read = deps.gh.bind(deps);
  deps.gh = route => route.includes("/O/actions/workflows/")
    ? Promise.reject(Object.assign(new Error("provider-private-fixture"),{notFound:true})) : read(route);
  const out = sink();
  assert.equal(await main(["--app","b","--ship-behind","--json","--registry",writeRegistry(reg)],deps,out),EXIT_BEHIND);
  const rep = JSON.parse(out.text);
  assert.deepEqual(rep.apps[0].remedy,{action:"deferred",reason:"fleet overlap check could not clear a new ship (other: workflow-runs-not-found)"});
  assert.deepEqual(rep.overlapWarnings,["other: workflow-runs-not-found"]);
  assert.deepEqual(rep.errors,[]);
  assert.equal(out.text.includes("provider-private-fixture"),false);
  assert.equal(calls.dispatch.length,0);
});

test("narrowed overlap preserves a proven live run and an independent malformed read", async () => {
  const reg = registry({ b: app({ repo: "B" }), live: app({repo:"L",appleId:"998"}), malformed: app({repo:"M",appleId:"999"}) });
  for (const response of [{}, {workflow_runs:[null]}, {workflow_runs:[{status:null,created_at:NOW.toISOString()}]},
                          {workflow_runs:[{status:"queued",created_at:"invalid"}]}]) {
    const {deps,calls} = fakeDeps({
      repos: {
        B: botfleetLike({natives:{ios:{sha:"nat2",date:"2026-10-17T14:15:00Z"}},createdRuns:[]}),
        L: {recentRuns:[run("l1","2026-10-18T00:00:00Z","2026-10-18T00:05:00Z",{status:"in_progress",conclusion:null})]},
      },
      builds: {111: [ascBuild(1,"202610100000","1.0.5","2026-10-10T00:05:00Z")]},
    });
    const read = deps.gh.bind(deps);
    deps.gh = route => route.includes("/M/actions/workflows/") ? Promise.resolve(response) : read(route);
    const out = sink();
    assert.equal(await main(["--app","b","--ship-behind","--json","--registry",writeRegistry(reg)],deps,out),EXIT_FAILED);
    const rep = JSON.parse(out.text);
    assert.deepEqual(rep.errors,["malformed: workflow-runs-response-invalid"]);
    assert.match(rep.apps[0].remedy.reason,/already running \(live\);.*malformed: workflow-runs-response-invalid/);
    assert.equal(calls.dispatch.length,0);
  }
});

test("narrowed overlap distinguishes missing runs from a verified empty list", async () => {
  const reg = registry({ b: app({repo:"B"}), other: app({repo:"O",appleId:"999"}) });
  for (const workflowRuns of [undefined, []]) {
    const {deps,calls} = fakeDeps({
      repos: {B: botfleetLike({natives:{ios:{sha:"nat2",date:"2026-10-17T14:15:00Z"}},createdRuns:[]})},
      builds: {111: [ascBuild(1,"202610100000","1.0.5","2026-10-10T00:05:00Z")]},
    });
    const read = deps.gh.bind(deps);
    deps.gh = route => route.includes("/O/actions/workflows/") ? Promise.resolve({workflow_runs:workflowRuns}) : read(route);
    const out = sink();
    await main(["--app","b","--ship-behind","--dry-run","--json","--registry",writeRegistry(reg)],deps,out);
    const rep = JSON.parse(out.text);
    assert.equal(rep.apps[0].remedy.action,workflowRuns ? "would-dispatch" : "deferred");
    assert.equal(rep.exitCode,workflowRuns ? EXIT_BEHIND : EXIT_FAILED);
    assert.equal(calls.dispatch.length,0);
  }
});

test("reported overlap token cleanup stays a separate no-dispatch reason", async () => {
  const reg = registry({ b: app({ repo: "B" }) });
  const {deps,calls} = fakeDeps();
  const result = behindResult("b", {repo:"B"});
  await runRemedies([result], {apps:{}}, deps, reg, {now:NOW, overlapBlocks:["other: repository-token-revoke-failed"]});
  assert.deepEqual(result.remedy, {action:"deferred", reason:"fleet overlap check could not clear a new ship (other: repository-token-revoke-failed)"});
  assert.equal(calls.dispatch.length, 0);
});

// ---------------------------------------------------------------------------
// Review fixes (PR 617)
// ---------------------------------------------------------------------------

test("a catch-up dispatched this run, or inside the landing window, is not called a failure", () => {
  const reg = registry({ x: app() });
  const state = { apps: { x: { behindSince: "2026-10-17T10:00:00Z", remedy: { at: NOW.toISOString(), headSha: "head1", targetSha: "nat2" } } } };
  const r = behindResult("x", { remedy: { action: "dispatched", reason: "gh workflow run ios-ship.yml --repo Org/Demo --ref main" } });
  assert.equal(planAlerts([r], state, reg, { now: NOW, exitCode: 1 }), null, "dispatched seconds ago");
  assert.equal(state.apps.x.alert, undefined, "no alert key is stored, so a later real failure still alerts");
  const in2h = new Date(NOW.getTime() + 2 * 3600e3);
  assert.equal(planAlerts([behindResult("x")], state, reg, { now: in2h, exitCode: 1 }), null, "still inside the 3 hour landing window");
  const in4h = new Date(NOW.getTime() + 4 * 3600e3);
  const plan = planAlerts([behindResult("x")], state, reg, { now: in4h, exitCode: 1 });
  assert.deepEqual(plan.apps, ["x"]);
  assert.match(plan.body, /has not landed/);
});

test("an in-flight ship run older than the cap is stale:  not shipping, not blocking, and it alerts", async () => {
  const stuck = run("head1", "2026-10-17T19:00:00Z", "2026-10-17T19:01:00Z", { status: "in_progress", conclusion: null });
  const w = botfleetLike({ natives: { ios: { sha: "nat2", date: "2026-10-17T14:15:00Z" } }, recentRuns: [stuck] });
  const { r } = await evalOne(w, BOTFLEET_BUILDS);
  assert.equal(r.status, "behind", "a run in progress for 5h15m no longer counts as shipping");
  assert.equal(r.pipeline.inflight.length, 0);
  assert.equal(r.pipeline.staleRuns.length, 1);
  assert.match(r.reason, /ship run in flight for 5\.3h/);
  const fresh = run("head1", "2026-10-18T00:00:00Z", "2026-10-18T00:01:00Z", { status: "queued", conclusion: null });
  assert.equal((await evalOne({ ...w, recentRuns: [fresh] }, BOTFLEET_BUILDS)).r.status, "shipping");

  const state = { apps: { x: { behindSince: "2026-10-17T10:00:00Z" } } };
  const plan = planAlerts([{ ...r, key: "x" }], state, registry({ x: app() }), { now: NOW, exitCode: 1 });
  assert.deepEqual(plan.apps, ["x"]);
  assert.match(plan.body, /5\.3h/);

  const reg = registry({ b: app({ repo: "B" }), other: app({ repo: "O", appleId: "999" }) });
  const { deps, calls } = fakeDeps({
    repos: { B: botfleetLike({ natives: { ios: { sha: "nat2", date: "2026-10-17T14:15:00Z" } }, createdRuns: [] }), O: { recentRuns: [stuck] } },
    builds: { 111: [ascBuild(1, "202610100000", "1.0.5", "2026-10-10T00:05:00Z")] },
  });
  const out = sink();
  await main(["--app", "b", "--ship-behind", "--dry-run", "--json", "--registry", writeRegistry(reg)], deps, out);
  assert.equal(JSON.parse(out.text).apps[0].remedy.action, "would-dispatch", "another app's stuck run does not block the fleet");
  assert.equal(calls.dispatch.length, 0);
});

test("two stuck runs:  the reason and the alert quote the oldest run's age with that run's link", async () => {
  const newer = run("head1", "2026-10-17T20:00:00Z", "2026-10-17T20:01:00Z", { status: "in_progress", conclusion: null, html_url: "https://github.com/run/newer" });
  const older = run("head0", "2026-10-17T18:00:00Z", "2026-10-17T18:01:00Z", { status: "queued", conclusion: null, html_url: "https://github.com/run/older" });
  const w = botfleetLike({ natives: { ios: { sha: "nat2", date: "2026-10-17T14:15:00Z" } }, recentRuns: [newer, older] });
  const { r } = await evalOne(w, BOTFLEET_BUILDS);
  assert.equal(oldestRun(r.pipeline.staleRuns).url, "https://github.com/run/older");
  assert.match(r.reason, /in flight for 6\.3h looks stuck \(https:\/\/github\.com\/run\/older\)/);
  const state = { apps: { x: { behindSince: "2026-10-17T10:00:00Z" } } };
  const plan = planAlerts([{ ...r, key: "x" }], state, registry({ x: app() }), { now: NOW, exitCode: 1 });
  assert.match(plan.body, /in flight for 6\.3h and looks stuck \(https:\/\/github\.com\/run\/older\)/);
});

test("a ship gated on a repo variable is not dispatched while the variable is unset or not true", async () => {
  const shipCfg = { workflow: "ios-testflight.yml", inputs: { upload: "true" }, enabledVar: "CL_IOS_TESTFLIGHT_ENABLED" };
  const base = botfleetLike({ natives: { ios: { sha: "nat2", date: "2026-10-17T14:15:00Z" } }, createdRuns: [] });
  const builds = { 111: [ascBuild(1, "202610100000", "1.0.5", "2026-10-10T00:05:00Z")] };
  for (const [vars, action, re] of [
    [{}, "blocked", /CL_IOS_TESTFLIGHT_ENABLED is not set, so ios-testflight\.yml skips its upload/],
    [{ CL_IOS_TESTFLIGHT_ENABLED: "false" }, "blocked", /is "false"/],
    [{ CL_IOS_TESTFLIGHT_ENABLED: "true" }, "would-dispatch", /-f upload=true/],
  ]) {
    const reg = registry({ cl: app({ ship: shipCfg, sourceWorkflows: ["ios-testflight.yml"] }) });
    const { deps } = fakeDeps({ repos: { Demo: { ...base, vars } }, builds });
    const out = sink();
    await main(["--ship-behind", "--dry-run", "--json", "--registry", writeRegistry(reg)], deps, out);
    const r = JSON.parse(out.text).apps[0];
    assert.equal(r.remedy.action, action, r.remedy.reason);
    assert.match(r.remedy.reason, re);
  }
});

test("an app with autoRemedy on must name a compile check:  the registry fails loudly", async () => {
  assert.throws(() => loadRegistry(writeRegistry(registry({ x: app({ compileCheck: null }) }))), /x: autoRemedy is on but compileCheck is empty/);
  loadRegistry(writeRegistry(registry({ x: app({ compileCheck: null, autoRemedy: false, manualReason: "none" }) })));
  loadRegistry(writeRegistry(registry({ x: app({ compileCheck: null, skip: "Sparkle" }) })));
  const out = sink();
  assert.equal(await main(["--registry", writeRegistry(registry({ x: app({ compileCheck: null }) }))], fakeDeps().deps, out), EXIT_FAILED);
  assert.match(out.text, /compileCheck is empty/);
});

test("the run lock:  held, reclaimed when stale, and a lost reclaim race returns null instead of throwing", () => {
  const dir = path.join(fs.mkdtempSync(path.join(process.env.TMPDIR || "/tmp", "tf-lock-")), "freshness.lockdir");
  const release = acquireLockDir(dir);
  assert.equal(typeof release, "function");
  assert.equal(acquireLockDir(dir), null, "a fresh lock is held");
  assert.equal(typeof acquireLockDir(dir, { nowMs: Date.now() + 31 * 60e3 }), "function", "a 31 minute old lock is reclaimed");
  release();

  // Another run re-creates the lock between our rmSync and our mkdirSync.
  const eexist = () => Object.assign(new Error("EEXIST: file already exists"), { code: "EEXIST" });
  const racing = {
    mkdirSync() { throw eexist(); },
    statSync: () => ({ mtimeMs: 0 }),
    rmSync() {},
  };
  assert.equal(acquireLockDir("/x/freshness.lockdir", { fsx: racing, nowMs: 3600e3 }), null);
  const denied = { ...racing, mkdirSync() { throw Object.assign(new Error("EACCES"), { code: "EACCES" }); } };
  assert.throws(() => acquireLockDir("/x/freshness.lockdir", { fsx: denied }), /EACCES/, "a real error is not mistaken for a held lock");
});

// ---------------------------------------------------------------------------
// The tracked registry
// ---------------------------------------------------------------------------

test("testflight-apps.json is complete and carries no gate override", () => {
  const reg = loadRegistry(path.join(HERE, "testflight-apps.json"));
  assert.equal(reg.rateGateHours, 2.5);
  assert.equal(reg.staleAlertHours, 6);
  const ids = new Set();
  for (const [key, a] of Object.entries(reg.apps)) {
    assert.ok(/^\d+$/.test(String(a.appleId)), `${key}: appleId`);
    assert.ok(!ids.has(a.appleId), `${key}: duplicate appleId`);
    ids.add(a.appleId);
    assert.ok(a.repo && Array.isArray(a.paths) && a.paths.length, `${key}: repo and paths`);
    if (a.skip) continue;
    assert.ok(a.ship && /\.ya?ml$/.test(a.ship.workflow), `${key}: ship workflow`);
    assert.ok(!/appstore-gm/.test(a.ship.workflow), `${key}: never the App Store GM workflow`);
    for (const k of Object.keys(a.ship.inputs || {})) assert.doesNotMatch(k, /force|interval|gate/i, `${key}: no gate override input`);
    if (a.autoRemedy !== false) assert.ok(a.compileCheck, `${key}: autoRemedy needs a compile check`);
    assert.ok(["IOS", "MAC_OS"].includes(a.platform), `${key}: platform`);
  }
  const clMac = reg.apps["contactlogo-mac"];
  assert.ok(clMac && !clMac.skip, "contactlogo-mac is monitored for Mac TestFlight");
  assert.equal(clMac.ship.workflow, "mac-testflight.yml");
  assert.doesNotMatch(clMac.ship.workflow, /mac-release/);
  assert.equal(clMac.autoRemedy, false, "Mac TestFlight auto-remedy stays off until Jay approves it");
  assert.deepEqual(reg.apps.dealdex.paths, ["apps/ios"]);
  assert.ok(!reg.apps.contactlogo.paths.some((p) => p.startsWith("Apps/")));
});

test("assertRegistryPathsExist rejects a path GitHub does not have on main", async () => {
  const reg = registry({
    demo: app({ repo: "Demo", paths: ["ios", "gone/tree"] }),
  });
  const gh = async (apiPath) => {
    if (apiPath.includes("gone%2Ftree") || apiPath.includes("gone/tree")) {
      const e = new Error("HTTP 404: Not Found");
      e.notFound = true;
      throw e;
    }
    return { name: "ios", path: "ios" };
  };
  await assert.rejects(() => assertRegistryPathsExist(reg, gh), /gone\/tree.*not found on main/);
});

test("registry path audit never includes unknown upstream error text", async () => {
  const reg = registry({ demo: app({ repo: "Demo", paths: ["ios"] }) });
  const gh = async () => { throw new Error("synthetic provider body that must stay out"); };
  await assert.rejects(() => assertRegistryPathsExist(reg, gh),
    (err) => err.message.includes("github-read-failed") && !err.message.includes("synthetic provider body"));
});

test("registry paths in testflight-apps.json exist on each repo's main branch", async (t) => {
  if (process.env.TESTFLIGHT_SERVICE_LIVE_READS !== "1") {
    t.skip("dedicated TestFlight service live reads not enabled; registry paths remain unverified");
    return;
  }
  const reg = loadRegistry(path.join(HERE, "testflight-apps.json"));
  const deps = makeDeps(process.env);
  await assertRegistryPathsExist(reg, (p) => deps.gh(p));
});

// ---------------------------------------------------------------------------
// App Store Connect calls under a thrashing host (2026-10-20:  "testflight_asc_service.mjs exit ?")
// ---------------------------------------------------------------------------

const killedErr = () => Object.assign(new Error("Command failed"), { killed: true, signal: "SIGTERM", code: null, stdout: "", stderr: "" });

test("a killed asc-api call names the signal, the timeout and the host load, not exit ?", () => {
  const msg = ascFailureText(killedErr(), "/v1/builds?filter[app]=1", { timeoutMs: 120_000, load: 151.4 });
  assert.match(msg, /^App Store Connect \/v1\/builds: testflight_asc_service\.mjs killed by SIGTERM after the 120s timeout, host load 151$/);
  assert.doesNotMatch(msg, /exit \?/);
  assert.equal(ascFailureText(Object.assign(new Error("x"), { code: 1, stderr: "HTTP 401", stdout: "" }), "/v1/apps"), "App Store Connect /v1/apps: HTTP 401");
  assert.equal(ascFailureText(Object.assign(new Error("x"), { code: 1, stderr: "", stdout: "" }), "/v1/apps"), "App Store Connect /v1/apps: testflight_asc_service.mjs exit 1");
});

test("a killed asc-api call is retried once and the retry's answer is used", async () => {
  let calls = 0;
  const out = await ascRequest(async () => { calls++; if (calls === 1) throw killedErr(); return 'HTTP 200\n{"data":[1]}'; }, "/v1/apps", makeAscGuard());
  assert.deepEqual(out, { data: [1] });
  assert.equal(calls, 2);
});

test("an HTTP failure is not retried", async () => {
  let calls = 0;
  await assert.rejects(
    ascRequest(async () => { calls++; throw Object.assign(new Error("x"), { code: 1, stderr: "HTTP 403", stdout: "" }); }, "/v1/apps", makeAscGuard()),
    /HTTP 403/,
  );
  assert.equal(calls, 1);
});

test("a transport failure with no HTTP status is retried once and the retry's answer is used (2026-12-27 codecaps case)", async () => {
  let calls = 0;
  const out = await ascRequest(async () => { calls++; if (calls === 1) throw Object.assign(new Error("x"), { code: 1, stderr: "scoped-asc-read-unavailable transport\n", stdout: "" }); return '{"data":[2]}'; }, "/v1/builds", makeAscGuard());
  assert.deepEqual(out, { data: [2] });
  assert.equal(calls, 2);
});

test("a repeated transport failure still fails after the one retry, with the plain exit line", async () => {
  let calls = 0;
  await assert.rejects(
    ascRequest(async () => { calls++; throw Object.assign(new Error("x"), { code: 1, stderr: "scoped-asc-read-unavailable transport\n", stdout: "" }); }, "/v1/builds", makeAscGuard()),
    /testflight_asc_service\.mjs exit 1/,
  );
  assert.equal(calls, 2);
});

test("a statusless local failure without the transport marker is not retried", async () => {
  let calls = 0;
  await assert.rejects(
    ascRequest(async () => { calls++; throw Object.assign(new Error("x"), { code: 1, stderr: "scoped-asc-read-unavailable\n", stdout: "" }); }, "/v1/apps", makeAscGuard()),
    /testflight_asc_service\.mjs exit 1/,
  );
  assert.equal(calls, 1);
});

test("an App Store Connect 503 is retried once, a missing credential is not", async () => {
  let calls = 0;
  const out = await ascRequest(async () => { calls++; if (calls === 1) throw Object.assign(new Error("x"), { code: 1, stderr: "scoped-asc-read-unavailable HTTP 503\n", stdout: "" }); return '{"data":[]}'; }, "/v1/apps", makeAscGuard());
  assert.deepEqual(out, { data: [] });
  assert.equal(calls, 2);
  let missing = 0;
  await assert.rejects(
    ascRequest(async () => { missing++; throw Object.assign(new Error("x"), { code: 1, stderr: "scoped-asc-read-unavailable missing ASC_KEY_P8\n", stdout: "" }); }, "/v1/apps", makeAscGuard()),
    /missing ASC_KEY_P8/,
  );
  assert.equal(missing, 1);
});

test("repeated kills trip the guard so a thrashing host fails fast instead of waiting out every call", async () => {
  const guard = makeAscGuard({ tripAfter: 3, load: () => 160 });
  let spawned = 0;
  const run = async () => { spawned++; throw killedErr(); };
  await assert.rejects(ascRequest(run, "/v1/apps", guard), /killed by SIGTERM/);
  await assert.rejects(ascRequest(run, "/v1/builds", guard), /skipped after \d+ testflight_asc_service\.mjs calls were killed.*host load 160/);
  assert.ok(spawned <= 4, `spawned ${spawned}`);
});

test("the gate runs at most `limit` calls at once and lets the rest through in order", async () => {
  const gate = makeGate(2);
  let live = 0;
  let peak = 0;
  const order = [];
  await Promise.all([1, 2, 3, 4, 5].map((n) => gate(async () => {
    live++; peak = Math.max(peak, live); order.push(n);
    await new Promise((r) => setTimeout(r, 5));
    live--;
  })));
  assert.equal(peak, 2);
  assert.deepEqual(order, [1, 2, 3, 4, 5]);
});

test('dispatch accepted plus revoke failure remains deduped',async()=>{const reg=registry({x:app()});const {deps}=fakeDeps();let n=0;deps.ghDispatch=async()=>{n++;return {dispatchOutcome:'accepted',revocationFailed:true}};const state={apps:{}};let r=behindResult('x');await runRemedies([r],state,deps,reg,{now:NOW});assert.equal(r.remedy.action,'dispatched');assert.equal(r.remedy.revocationFailed,true);assert.equal(state.apps.x.remedy.dispatchOutcome,'accepted');await runRemedies([behindResult('x')],state,deps,reg,{now:NOW});assert.equal(n,1);});
test('dispatch unknown persists before POST and blocks even changed HEAD',async()=>{const reg=registry({x:app()});const {deps,calls}=fakeDeps();let n=0;deps.ghDispatch=async()=>{n++;assert.equal(calls.states[0].apps.x.remedy.dispatchOutcome,'unknown');throw Error('transport lost')};const state={apps:{}};let r=behindResult('x');await runRemedies([r],state,deps,reg,{now:NOW});assert.equal(r.remedy.action,'dispatch-unknown');assert.equal(state.apps.x.remedy.dispatchOutcome,'unknown');await runRemedies([behindResult('x',{mainHead:{sha:'new-head'}})],state,deps,reg,{now:NOW});assert.equal(n,1);});
test('failed intent persistence never makes dispatch call',async()=>{const reg=registry({x:app()});const {deps,calls}=fakeDeps();deps.writeState=()=>{throw Error('disk fail')};const state={apps:{}};await runRemedies([behindResult('x')],state,deps,reg,{now:NOW});assert.equal(calls.dispatch.length,0);assert.equal(state.apps.x.remedy,undefined);});
test('known pre-POST refusal clears durable intent',async()=>{const reg=registry({x:app()});const {deps}=fakeDeps();deps.ghDispatch=async()=>{const e=Error('auth refused');e.dispatchOutcome='not-attempted';throw e};const state={apps:{}};await runRemedies([behindResult('x')],state,deps,reg,{now:NOW});assert.equal(state.apps.x.remedy,undefined);});
