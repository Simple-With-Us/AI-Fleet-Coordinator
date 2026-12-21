// Contract tests for the App Store Connect client's boundary handling:
// the log allowlist for ASC errors, strict pagination cursors, bounded and
// shape-validated responses, origin pinning, the credential scan of
// user-supplied text, and per-item isolation in the tester batch.
//
// Everything here is in-process: no network, no credential, and every
// credential-shaped stand-in is assembled at run time from low-entropy parts,
// so nothing secret-shaped is ever committed.
import assert from "node:assert/strict";
import test from "node:test";

import {
  ascAllRows,
  ascErrorText,
  assertJsonBounds,
  credentialRefusalCode,
  ensureInternalTesterGroup,
  parseAndValidateAscEnvelope,
  readAscResponseText,
  readNextCursor,
  resolveAscUrl,
  scrubbedErrorName
} from "./asc-api.mjs";

// A credential SHAPE assembled at run time: it is never a real key, and no
// part of it is written into this file.
const keyShaped = () => ["AK", "IA"].join("") + "0123456789ABCDEF";
const tokenShaped = () => ["gh", "p_"].join("") + "0123456789abcdefghij";
const assignmentShaped = () => `api_key=${"0123456789abcdef"}`;

test("ascErrorText says only the status and the stable error code", () => {
  const res = {
    status: 409,
    parsed: {
      errors: [{
        code: "STATE_ERROR",
        title: "The request cannot be completed",
        detail: "Tester(s) cannot be assigned; request id 12345 for a@b.c"
      }]
    }
  };
  const text = ascErrorText(res);
  assert.equal(text, "HTTP 409 STATE_ERROR");
  assert.ok(!text.includes("cannot be assigned"), "free-form detail reached a log line");
  assert.ok(!text.includes("a@b.c"), "request data reached a log line");
});

test("ascErrorText falls back to unknown_error", () => {
  assert.equal(ascErrorText({ status: 500, parsed: {} }), "HTTP 500 unknown_error");
  assert.equal(ascErrorText({ status: 500, parsed: { errors: [{}] } }), "HTTP 500 unknown_error");
  // A code that is not a stable token is not printed either.
  assert.equal(
    ascErrorText({ status: 500, parsed: { errors: [{ code: "oops: token=abcdef" }] } }),
    "HTTP 500 unknown_error"
  );
  assert.equal(ascErrorText({ status: 503, parsed: { errors: "nope" } }), "HTTP 503 unknown_error");
  assert.equal(ascErrorText(undefined), "HTTP unknown unknown_error");
});

test("only an absent or null cursor ends a walk", () => {
  assert.equal(readNextCursor(undefined), "");
  assert.equal(readNextCursor({}), "");
  assert.equal(readNextCursor({ next: null }), "");
  assert.equal(readNextCursor({ next: "/v1/builds?page=2" }), "/v1/builds?page=2");
});

test("a malformed pager is an error, never the end of the inventory", () => {
  for (const links of [
    { next: "" },
    { next: 42 },
    { next: { href: "/v1/builds?page=2" } },
    { next: true },
    "oops",
    null,
    []
  ]) {
    assert.throws(() => readNextCursor(links), TypeError, JSON.stringify(links ?? null));
  }
});

test("collection pagination discards partial rows when the next origin differs", async () => {
  let calls = 0;
  const api = async () => {
    assert.equal(++calls, 1);
    return { ok: true, parsed: { data: [{ id: "partial" }], links: { next: "//other.invalid/page" } } };
  };
  const result = await ascAllRows({ api, url: "/v1/users" });
  assert.deepEqual(result, { ok: false, error: "malformed pagination", rows: [] });
});

test("a response is capped before it is parsed and bounded after it", () => {
  // The byte cap runs before JSON.parse, so an oversized body is refused
  // without ever being parsed.
  const oversized = "x".repeat(33 * 1024 * 1024);
  assert.throws(() => parseAndValidateAscEnvelope(oversized), /byte limit/);

  assert.throws(() => parseAndValidateAscEnvelope("<html>not json</html>"), /invalid JSON/);
  assert.throws(() => parseAndValidateAscEnvelope("[]"), /not a JSON object/);
  assert.throws(() => parseAndValidateAscEnvelope('{"data":"oops"}'), /malformed data member/);
  assert.throws(() => parseAndValidateAscEnvelope('{"errors":{}}'), /malformed errors member/);
  assert.throws(() => parseAndValidateAscEnvelope('{"included":{}}'), /malformed included member/);
  assert.throws(() => parseAndValidateAscEnvelope('{"meta":7}'), /malformed meta member/);

  const envelope = parseAndValidateAscEnvelope('{"data":[{"id":"1","attributes":{}}],"links":{}}');
  assert.equal(envelope.data[0].id, "1");
  // A member that is present but null reads as absent, not as a wrong type.
  assert.deepEqual(parseAndValidateAscEnvelope('{"data":null}'), { data: null });
});

test("depth and node count are bounded", () => {
  let deep = { leaf: true };
  for (let i = 0; i < 100; i++) deep = { child: deep };
  assert.throws(() => assertJsonBounds(deep), /nested too deeply/);

  const wide = new Array(500000);
  Object.defineProperty(wide, 0, { get() { assert.fail("over-budget array element was read"); } });
  assert.throws(() => assertJsonBounds(wide), /too many nodes/);

  assert.equal(assertJsonBounds({ a: [1, 2, { b: null }] }).a.length, 3);
});

test("the stream reader counts decoded bytes across chunks and cancels at the limit", async () => {
  const chunks = [Uint8Array.of(0x61, 0xc3), Uint8Array.of(0xa9)];
  function stream(onCancel) {
    let index = 0;
    return new ReadableStream({
      pull(controller) {
        if (index < chunks.length) controller.enqueue(chunks[index++]);
        else controller.close();
      },
      cancel: onCancel
    }, { highWaterMark: 0 });
  }
  assert.equal(await readAscResponseText(stream(), 3), "aé");
  let cancelled = false;
  const over = stream(() => { cancelled = true; });
  assert.equal(await readAscResponseText(over, 2), null);
  assert.equal(cancelled, true);
  assert.equal(over.locked, false);
  assert.equal(await readAscResponseText(null), "");
  await assert.rejects(readAscResponseText(null, Infinity), RangeError);
});

test("credential-shaped text is refused with a field-specific code and no value", () => {
  for (const value of [
    keyShaped(),
    tokenShaped(),
    assignmentShaped(),
    `Bearer ${"0123456789abcdefgh"}`,
    `-----BEGIN ${"PRIVATE KEY"}-----`,
    `https://user:${"0123456789"}@example.invalid/x`
  ]) {
    const code = credentialRefusalCode("release_notes", value);
    assert.equal(code, "secret:release_notes");
    assert.ok(!code.includes(value.slice(0, 6)), "the code echoed part of the suspected value");
  }
});

test("ordinary release-note prose is not refused", () => {
  const body = [
    "[1.0.7] ContactLogo Update",
    "Released: Fri, Dec 19, 2026 at 1:15pm · PRs #123, #124",
    "",
    "What's New:",
    "- Fix the token refresh race in the widget",
    "- Bump the deployment target to iOS 17",
    "- Add a retry to the logo upload (commit 9f1c2b3)"
  ].join("\n");
  assert.equal(credentialRefusalCode("release_notes", body), null);
});

test("only a scrubbed error name is recorded from a caught error", () => {
  assert.equal(scrubbedErrorName(new TypeError("fetch failed for a@b.c")), "TypeError");
  assert.equal(scrubbedErrorName({ name: "AscClientError" }), "AscClientError");
  assert.equal(scrubbedErrorName(new Error("no name worth printing")), "Error");
  assert.equal(scrubbedErrorName({ name: "bad name with spaces and a@b.c" }), "network_error");
  assert.equal(scrubbedErrorName(undefined), "network_error");
});

test("requests resolve against the pinned origin and refuse any other", () => {
  const saved = process.env.ASC_API_BASE;
  try {
    delete process.env.ASC_API_BASE;
    assert.equal(
      resolveAscUrl("/v1/apps?filter[bundleId]=com.example.app").origin,
      "https://api.appstoreconnect.apple.com"
    );
    assert.equal(
      resolveAscUrl("https://api.appstoreconnect.apple.com/v1/apps").origin,
      "https://api.appstoreconnect.apple.com"
    );
    for (const hostile of [
      "https://evil.invalid/v1/apps",
      "http://api.appstoreconnect.apple.com/v1/apps",
      "//evil.invalid/v1/apps"
    ]) {
      assert.throws(() => resolveAscUrl(hostile), /another origin|malformed/, hostile);
    }

    process.env.ASC_API_BASE = "http://127.0.0.1:9/";
    assert.equal(resolveAscUrl("/v1/apps").origin, "http://127.0.0.1:9");
    assert.throws(() => resolveAscUrl("https://api.appstoreconnect.apple.com/v1/apps"), /another origin/);

    for (const base of ["https://api.appstoreconnect.apple.com/", "http://[::1]:8080"]) {
      process.env.ASC_API_BASE = base;
      assert.equal(resolveAscUrl("/v1/apps").origin, new URL(base).origin);
    }
    for (const base of [
      "not a url", "https://example.invalid", "http://api.appstoreconnect.apple.com",
      "http://user@127.0.0.1:8080", "http://127.0.0.1:8080/path",
      "http://127.0.0.1:8080/?", "http://127.0.0.1:8080/#", "http://127.1:8080"
    ]) {
      process.env.ASC_API_BASE = base;
      assert.throws(() => resolveAscUrl("/v1/apps"), /ASC_API_BASE/);
    }
  } finally {
    if (saved === undefined) delete process.env.ASC_API_BASE;
    else process.env.ASC_API_BASE = saved;
  }
});

// A fake App Store Connect for ensureInternalTesterGroup: one internal group
// with access to all builds, one ASC user per standing email, and a POST that
// throws for exactly one address.
function fakeApi(failingEmail) {
  const calls = [];
  const ok = (parsed, status = 200) => ({ ok: true, status, parsed, text: JSON.stringify(parsed) });
  const api = async (method, path, body) => {
    calls.push({ method, path, body });
    if (method === "GET" && path.startsWith("/v1/apps/")) {
      return ok({
        data: [{
          id: "grp-1",
          attributes: { name: "Internal Testers", isInternalGroup: true, hasAccessToAllBuilds: true }
        }],
        links: {}
      });
    }
    if (method === "GET" && path.startsWith("/v1/users")) {
      return ok({
        data: ["one@example.invalid", "two@example.invalid", "three@example.invalid"].map((email, i) => ({
          id: `u-${i}`,
          attributes: { username: email }
        })),
        links: {}
      });
    }
    if (method === "GET" && path.includes("/betaTesters")) return ok({ data: [], links: {} });
    if (method === "POST" && path === "/v1/betaTesters") {
      if (String(body).includes(failingEmail)) {
        const err = new TypeError("fetch failed");
        err.name = "TypeError";
        throw err;
      }
      return ok({ data: { id: "tester-1", attributes: { email: failingEmail } } }, 201);
    }
    return { ok: false, status: 404, parsed: { errors: [{ code: "NOT_FOUND" }] }, text: "{}" };
  };
  return { api, calls };
}

test("one tester's failure does not abort the internal-tester batch", async () => {
  const { api } = fakeApi("two@example.invalid");
  const logs = [];
  const warnings = [];
  const out = await ensureInternalTesterGroup({
    api,
    appId: "app-1",
    emails: ["one@example.invalid", "two@example.invalid", "three@example.invalid"],
    log: (m) => logs.push(m),
    warn: (m) => warnings.push(m)
  });
  assert.equal(out.added, 2, "the two independent testers after the failure were still added");
  assert.equal(out.warnings, 1);
  assert.equal(warnings.length, 1);
  assert.match(warnings[0], /t\*\*\*@example\.invalid/);
  assert.match(warnings[0], /\(TypeError\)/, "the scrubbed error name is recorded");
  assert.ok(!warnings[0].includes("fetch failed"), "the error message reached the log");
  assert.equal(out.testers, 2);
});
