// Contract tests for the App Store Connect client's transport and command
// boundaries, driven end to end against a LOCAL App Store Connect stand-in:
// the credential only reaches the pinned origin, a redirect is refused, an
// answer is validated before it is printed, a capped or malformed walk refuses
// to answer, a failed write says outcome_unknown, and credential-shaped
// release notes are refused before any log or write.
//
// Fully offline: the client is pointed at 127.0.0.1 through ASC_API_BASE, the
// key is generated here and never committed, and every credential-shaped
// stand-in is assembled at run time from low-entropy parts.
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { createServer } from "node:http";
import { generateKeyPairSync } from "node:crypto";
import { mkdtempSync, mkdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";
import { promisify } from "node:util";
import { gzipSync } from "node:zlib";
import { fileURLToPath } from "node:url";

const execFileAsync = promisify(execFile);
const here = dirname(fileURLToPath(import.meta.url));
const client = join(here, "asc-api.mjs");

const pem = generateKeyPairSync("ec", { namedCurve: "prime256v1" })
  .privateKey.export({ type: "pkcs8", format: "pem" });

const BUNDLE = "com.example.app";
const BUILD_VERSION = "202611091200";

function startServer(handler) {
  return new Promise((resolve) => {
    const requests = [];
    const server = createServer((req, res) => {
      let body = "";
      req.on("data", (chunk) => { body += chunk; });
      req.on("end", () => {
        const url = new URL(req.url, "http://127.0.0.1");
        requests.push({
          method: req.method,
          path: url.pathname,
          query: url.search,
          authorization: req.headers.authorization || "",
          body
        });
        handler({ req, res, url, body, requests });
      });
    });
    server.listen(0, "127.0.0.1", () => resolve({
      base: `http://127.0.0.1:${server.address().port}`,
      requests,
      close: () => server.close()
    }));
  });
}

function json(res, obj, status = 200) {
  res.writeHead(status, { "content-type": "application/json" });
  res.end(JSON.stringify(obj));
}

// A stand-in App Store Connect.  `scenario` selects the behaviour under test.
function ascHandler(scenario) {
  return ({ req, res, url, requests }) => {
    const path = url.pathname;
    const page = requests.filter((r) => r.path === "/v1/preReleaseVersions").length;

    if (scenario === "redirect" && path === "/v1/apps") {
      res.writeHead(302, { location: process.env.ASC_TEST_REDIRECT_TO || "http://127.0.0.1:1/v1/apps" });
      res.end();
      return;
    }
    if (scenario === "not-json" && path === "/v1/apps") {
      res.writeHead(200, { "content-type": "text/html" });
      res.end("<html>gateway</html>");
      return;
    }
    if (scenario === "gzip-chunked" && path === "/v1/apps") {
      res.writeHead(200, { "content-encoding": "gzip", "content-type": "application/json" });
      const bytes = gzipSync(JSON.stringify({ data: { id: "café" } }));
      res.write(bytes.subarray(0, 10));
      res.end(bytes.subarray(10));
      return;
    }
    if (scenario === "write-5xx" && path === "/v1/apps") {
      json(res, { errors: [{ code: "INTERNAL_ERROR" }] }, 500);
      return;
    }
    if (scenario === "write-408" && path === "/v1/apps") {
      json(res, { errors: [{ code: "REQUEST_TIMEOUT" }] }, 408);
      return;
    }

    if (path === "/v1/apps" && url.searchParams.has("filter[bundleId]")) {
      json(res, { data: [{ id: "app-1", attributes: { bundleId: BUNDLE } }], links: {} });
      return;
    }
    if (path === "/v1/preReleaseVersions" && url.searchParams.has("filter[app]")) {
      const row = { id: `prv-${page}`, attributes: { version: `1.0.${page + 1}`, platform: "IOS" } };
      if (scenario === "endless") {
        json(res, { data: [row], links: { next: `/v1/preReleaseVersions?filter[app]=app-1&page=${page + 2}` } });
        return;
      }
      if (scenario === "cursor-number") { json(res, { data: [row], links: { next: 42 } }); return; }
      if (scenario === "cursor-empty") { json(res, { data: [row], links: { next: "" } }); return; }
      if (scenario === "cursor-other-origin") { json(res, { data: [row], links: { next: "//other.invalid/page" } }); return; }
      if (scenario === "cursor-local" && page === 1) {
        json(res, { data: [row], links: { next: `http://${req.headers.host}/v1/preReleaseVersions?filter[app]=app-1&page=2` } });
        return;
      }
      if (scenario === "links-string") { json(res, { data: [row], links: "oops" }); return; }
      json(res, { data: [{ id: "prv-1", attributes: { version: "1.0.7", platform: "IOS" } }], links: {} });
      return;
    }
    if (path === "/v1/builds" && url.searchParams.has("filter[app]") && !url.searchParams.has("filter[version]")) {
      json(res, { data: [], links: {} });
      return;
    }
    // ensure-tf-ready: the build this run uploaded.
    if (path === "/v1/builds" && url.searchParams.has("filter[version]")) {
      json(res, {
        data: [{
          id: "build-1",
          type: "builds",
          attributes: { version: BUILD_VERSION, usesNonExemptEncryption: true, processingState: "VALID" }
        }],
        included: [{ id: "bbd-1", type: "buildBetaDetails", attributes: { internalBuildState: "PROCESSING" } }]
      });
      return;
    }
    if (path === "/v1/builds/build-1" && req.method === "PATCH") {
      json(res, { data: { id: "build-1", type: "builds", attributes: {} } });
      return;
    }
    if (path === "/v1/builds/build-1" && req.method === "GET") {
      json(res, {
        data: { id: "build-1", type: "builds", attributes: { usesNonExemptEncryption: false } },
        included: [{ id: "bbd-1", type: "buildBetaDetails", attributes: { internalBuildState: "IN_BETA_TESTING" } }]
      });
      return;
    }
    if (path === "/v1/builds/build-1/betaBuildLocalizations") {
      json(res, { data: [{ id: "loc-1", attributes: { locale: "en-US" } }], links: {} });
      return;
    }
    if (path === "/v1/betaBuildLocalizations/loc-1" && req.method === "PATCH") {
      if (scenario === "notes-500") {
        json(res, { errors: [{ code: "INTERNAL_ERROR", detail: "backend said no" }] }, 500);
        return;
      }
      json(res, { data: { id: "loc-1", type: "betaBuildLocalizations", attributes: {} } });
      return;
    }
    if (path === "/v1/apps/app-1/betaGroups") {
      json(res, {
        data: [{
          id: "grp-1",
          attributes: { name: "Internal Testers", isInternalGroup: true, hasAccessToAllBuilds: true }
        }],
        links: {}
      });
      return;
    }
    if (path === "/v1/betaGroups/grp-1/betaTesters") {
      json(res, { data: [{ id: "tester-1", attributes: { email: "one@example.invalid" } }], links: {} });
      return;
    }
    json(res, { errors: [{ code: "NOT_FOUND" }] }, 404);
  };
}

async function withServers(scenario, fn) {
  const other = await startServer(({ res }) => { res.writeHead(200, { "content-type": "application/json" }); res.end("{}"); });
  const main = await startServer(ascHandler(scenario));
  const root = mkdtempSync(join(tmpdir(), "asc-transport-"));
  try {
    await fn({ base: main.base, otherBase: other.base, requests: main.requests, otherRequests: other.requests, root });
  } finally {
    main.close();
    other.close();
    rmSync(root, { recursive: true, force: true });
  }
}

async function runClient(base, args, extraEnv = {}) {
  const env = {
    PATH: process.env.PATH,
    HOME: join(tmpdir(), "asc-transport-home"),
    ASC_KEY_ID: "TESTKEY001",
    ASC_ISSUER_ID: "test-issuer",
    ASC_KEY_P8: pem,
    ASC_API_BASE: base,
    ...extraEnv
  };
  try {
    const { stdout, stderr } = await execFileAsync(process.execPath, [client, ...args], { env, timeout: 30000 });
    return { code: 0, stdout, stderr };
  } catch (err) {
    return { code: err.code ?? "killed", stdout: String(err.stdout || ""), stderr: String(err.stderr || "") };
  }
}

// A throwaway git repo whose HEAD subject is the release note under test.
function notesRepo(root, subject) {
  const repo = join(root, "notes-repo");
  mkdirSync(repo, { recursive: true });
  const git = (args) => execFileAsync("git", [
    "-C", repo, "-c", "user.email=t@t.invalid", "-c", "user.name=t", "-c", "commit.gpgsign=false", ...args
  ]);
  return git(["init", "-q"])
    .then(() => git(["commit", "-q", "--allow-empty", "-m", subject]))
    .then(() => repo);
}

test("a valid answer is validated and printed as JSON", async () => {
  await withServers("plain", async ({ base }) => {
    const res = await runClient(base, ["GET", "/v1/apps?filter[bundleId]=com.example.app"]);
    assert.equal(res.code, 0, res.stderr);
    assert.match(res.stderr, /^HTTP 200$/m);
    const parsed = JSON.parse(res.stdout);
    assert.equal(parsed.data[0].id, "app-1");
  });
});

test("an answer that is not JSON is never printed", async () => {
  await withServers("not-json", async ({ base }) => {
    const res = await runClient(base, ["GET", "/v1/apps"]);
    assert.equal(res.code, 2);
    assert.equal(res.stdout, "");
    assert.match(res.stderr, /invalid JSON/);
  });
});

test("the generic client decodes chunked gzip and preserves an unreadable write outcome", async () => {
  await withServers("gzip-chunked", async ({ base }) => {
    const res = await runClient(base, ["GET", "/v1/apps"]);
    assert.equal(res.code, 0, res.stderr);
    assert.equal(JSON.parse(res.stdout).data.id, "café");
  });
  await withServers("not-json", async ({ base }) => {
    const res = await runClient(base, ["POST", "/v1/apps", "{}"]);
    assert.equal(res.code, 2);
    assert.match(res.stderr, /HTTP 200/);
    assert.match(res.stderr, /outcome=outcome_unknown/);
    assert.equal(res.stdout, "");
  });
});

test("a redirect is refused and the credential never leaves the origin", async () => {
  await withServers("redirect", async ({ base, otherBase, otherRequests }) => {
    process.env.ASC_TEST_REDIRECT_TO = `${otherBase}/v1/apps`;
    try {
      const res = await runClient(base, ["GET", "/v1/apps"]);
      assert.equal(res.code, 2, res.stderr);
      assert.equal(otherRequests.length, 0, "the bearer token followed a redirect to another origin");
      assert.match(res.stderr, /HTTP 302/);
      assert.match(res.stderr, /refusing to follow an App Store Connect redirect/);
    } finally {
      delete process.env.ASC_TEST_REDIRECT_TO;
    }
  });
});

test("an absolute path to another origin is refused before the request", async () => {
  await withServers("plain", async ({ base, otherBase, otherRequests }) => {
    const res = await runClient(base, ["GET", `${otherBase}/v1/apps`]);
    assert.equal(res.code, 2, res.stderr);
    assert.equal(otherRequests.length, 0, "the bearer token reached another origin");
    assert.match(res.stderr, /another origin/);
  });
});

test("a non-GET 5xx or 408 is classified outcome_unknown", async () => {
  await withServers("write-5xx", async ({ base }) => {
    const res = await runClient(base, ["POST", "/v1/apps", '{"data":{}}']);
    assert.equal(res.code, 2, res.stderr);
    assert.match(res.stderr, /outcome=outcome_unknown/);
  });
  await withServers("write-408", async ({ base }) => {
    const res = await runClient(base, ["POST", "/v1/apps", '{"data":{}}']);
    assert.equal(res.code, 2, res.stderr);
    assert.match(res.stderr, /outcome=outcome_unknown/);
  });
  await withServers("write-5xx", async ({ base }) => {
    const res = await runClient(base, ["GET", "/v1/apps"]);
    assert.equal(res.code, 2, res.stderr);
    assert.ok(!/outcome=/.test(res.stderr), "a read is not classified as a write outcome");
  });
});

test("a walk that reaches its page cap refuses to answer", async () => {
  await withServers("endless", async ({ base }) => {
    const res = await runClient(base, ["latest-build-seq", BUNDLE, "1.0"]);
    assert.equal(res.code, 2, res.stderr);
    assert.equal(res.stdout, "", "a capped walk printed an authoritative answer");
    assert.match(res.stderr, /incomplete preReleaseVersions pagination/);
  });
});

test("a malformed cursor ends the walk with an error, not with an answer", async () => {
  for (const [scenario, needle] of [
    ["cursor-number", /malformed pagination/],
    ["cursor-empty", /malformed pagination/],
    ["cursor-other-origin", /malformed pagination; cannot verify the train/],
    ["links-string", /malformed pagination/]
  ]) {
    await withServers(scenario, async ({ base }) => {
      const res = await runClient(base, ["latest-build-seq", BUNDLE, "1.0"]);
      assert.equal(res.code, 2, `${scenario}: ${res.stderr}`);
      assert.equal(res.stdout, "", `${scenario} printed an authoritative answer`);
      assert.match(res.stderr, needle, scenario);
    });
  }
});

test("a walk follows an absolute next link on the configured ASC origin", async () => {
  await withServers("cursor-local", async ({ base, requests }) => {
    const res = await runClient(base, ["latest-build-seq", BUNDLE, "1.0"]);
    assert.equal(res.code, 0, res.stderr);
    assert.equal(res.stdout.trim(), "7");
    assert.ok(requests.some(r => r.query.includes("page=2")));
  });
});

test("a complete walk still answers", async () => {
  await withServers("plain", async ({ base }) => {
    const res = await runClient(base, ["latest-build-seq", BUNDLE, "1.0"]);
    assert.equal(res.code, 0, res.stderr);
    assert.equal(res.stdout.trim(), "7");
  });
});

test("credential-shaped release notes are refused before any log or write", async () => {
  // A credential SHAPE assembled at run time: never a real key.
  const stand = ["AK", "IA"].join("") + "0123456789ABCDEF";
  await withServers("plain", async ({ base, root, requests }) => {
    const repo = await notesRepo(root, `fix(ios): rotate the release key ${stand}`);
    const res = await runClient(base, ["ensure-tf-ready", BUNDLE, BUILD_VERSION], {
      IOS_TF_RELEASE_NOTES: "1",
      IOS_TF_NOTES_REPO: repo,
      IOS_TF_NOTES_APP: "ContactLogo",
      IOS_TF_READY_TIMEOUT_SEC: "30"
    });
    assert.equal(res.code, 0, res.stderr);
    assert.match(res.stderr, /secret:release_notes/);
    assert.ok(!res.stdout.includes(stand), "the suspected value reached stdout");
    assert.ok(!res.stderr.includes(stand), "the suspected value reached a log line");
    assert.ok(!res.stderr.includes(stand.slice(0, 8)), "a prefix of the suspected value reached a log line");
    assert.ok(
      !requests.some((r) => r.path.startsWith("/v1/betaBuildLocalizations") && r.method !== "GET"),
      "the refused body was written to App Store Connect"
    );
  });
});

test("ordinary release notes are still published", async () => {
  await withServers("plain", async ({ base, root, requests }) => {
    const repo = await notesRepo(root, "Improve the widget refresh cadence");
    const res = await runClient(base, ["ensure-tf-ready", BUNDLE, BUILD_VERSION], {
      IOS_TF_RELEASE_NOTES: "1",
      IOS_TF_NOTES_REPO: repo,
      IOS_TF_NOTES_APP: "ContactLogo",
      IOS_TF_READY_TIMEOUT_SEC: "30"
    });
    assert.equal(res.code, 0, res.stderr);
    const write = requests.find((r) => r.path === "/v1/betaBuildLocalizations/loc-1" && r.method === "PATCH");
    assert.ok(write, "the What to Test update was not sent");
    assert.match(write.body, /Improve the widget refresh cadence/);
    assert.match(res.stderr, /updated en-US What to Test/);
  });
});

test("a failed release-note write is surfaced, not swallowed", async () => {
  await withServers("notes-500", async ({ base, root }) => {
    const repo = await notesRepo(root, "Improve the widget refresh cadence");
    const res = await runClient(base, ["ensure-tf-ready", BUNDLE, BUILD_VERSION], {
      IOS_TF_RELEASE_NOTES: "1",
      IOS_TF_NOTES_REPO: repo,
      IOS_TF_NOTES_APP: "ContactLogo",
      IOS_TF_READY_TIMEOUT_SEC: "30"
    });
    // The ship is not failed by a notes problem, but the outcome is reported.
    assert.equal(res.code, 0, res.stderr);
    assert.match(res.stderr, /release-notes step failed \(non-fatal\)/);
    assert.match(res.stderr, /outcome_unknown/);
    assert.ok(!res.stderr.includes("backend said no"), "Apple's free-form detail reached a log line");
  });
});
