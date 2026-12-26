// secret_consumers_log on the hosted Worker (AFC-1119), against a fake Google Sheets:  no network.
// The append call's shape, the live-header mapping, the refusals, the read-only calls, and the
// outcome rules of an append that is never silently retried.
// No dependencies:  CI runs this with plain `node --test`.

import test from "node:test";
import assert from "node:assert/strict";
import { generateKeyPairSync } from "node:crypto";
import * as S from "../src/seat-state.js";
import { ADDITIVE_WRITE_TOOLS } from "../src/tool-hints.js";
import { HOSTED_READ_TOOLS, HOSTED_WRITE_TOOLS, HOSTED_TOOLS_BY_NAME, HOSTED_TOOL_LIST } from "../src/hosted-tools.js";
import { SECRET_CONSUMERS_METHODS, SECRET_CONSUMERS_TOOLS, SECRET_CONSUMERS_WRITE_TOOLS, TAB, appendUrl, checkedFields, columnLetter, headerKey, headerRow, idemKey, mapFields, spreadsheetIdFrom, tabFacts } from "../src/secret_consumers.js";
import { SHEETS_SA_TOKEN_BINDING } from "../src/peer_actions.js";
import { _resetInfisicalForTests } from "../src/infisical.js";

// A fresh test-only RSA key signs the Google JWT in memory;  it authenticates nothing.
const PAIR = generateKeyPairSync("rsa", { modulusLength: 2048, privateKeyEncoding: { type: "pkcs8", format: "pem" }, publicKeyEncoding: { type: "spki", format: "pem" } });
// A field of the service account that no general pattern flags:  only loading it can refuse a copy.
const KEY_ID = "synthetic-key-id-0123456789abcdef";
const SA_JSON = JSON.stringify({ type: "service_account", client_email: "sheets@example.test", private_key: PAIR.privateKey, private_key_id: KEY_ID });

const ID = "1fyp76U-GnlRbm5GeevnPY5WxPekxualMiZW5M-5VlSY";
const SHEETS = "https://sheets.googleapis.com/v4/spreadsheets/";
const OAUTH = "https://oauth2.googleapis.com/token";
const TAB_RANGE = "'Secret Consumers'";
const headerUrl = `${SHEETS}${ID}/values/${encodeURIComponent(`${TAB_RANGE}!1:1`)}`;
const tabUrl = `${SHEETS}${ID}/values/${encodeURIComponent(TAB_RANGE)}`;
const appendUrlFor = (last) => `${SHEETS}${ID}/values/${encodeURIComponent(`${TAB_RANGE}!A:${last}`)}:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS`;
const HEADERS = ["Consumer", "Owner Seat", "Secure Storage Reference"];
const RECEIPT = { updates: { updatedRange: "'Secret Consumers'!A9:C9", updatedRows: 1 } };
const FIELDS = { Consumer: "fleet tools bearer", "Owner Seat": "OPENCODE", "Secure Storage Reference": "keychain entry fleet-tools/opencode" };
const ROW = ["fleet tools bearer", "OPENCODE", "keychain entry fleet-tools/opencode"];

/** Every request the tool makes, in order, and the answers it gives. */
function fakeGoogle(options = {}) {
  const state = { header: HEADERS, rows: [["a", "b", "c"], ["d", "", "f"]], read: null, append: () => Response.json(RECEIPT), ...options };
  let reads = 0;
  const calls = [];
  return {
    calls,
    async fetch(url, init = {}) {
      const at = String(url);
      const method = init.method ?? "GET";
      calls.push({ url: at, method, body: init.body ?? null, auth: init.headers?.Authorization });
      if (at === OAUTH) return Response.json({ access_token: "tok_synthetic_access_token" });
      if (at.startsWith("https://app.infisical.com/")) return Response.json({ secret: { secretValue: SA_JSON } });
      if (!at.startsWith(SHEETS)) return new Response("unexpected request", { status: 599 });
      if (method === "POST") return state.append();
      const hooked = state.read?.(at, ++reads);
      if (hooked) return hooked;
      if (at === tabUrl) return Response.json({ values: state.header.length || state.rows.length ? [state.header, ...state.rows] : [] });
      if (at === headerUrl) return Response.json({ values: [state.header] });
      return new Response("unexpected range", { status: 599 });
    },
  };
}

async function withGoogle(options, body) {
  const fake = fakeGoogle(options);
  const realFetch = globalThis.fetch;
  globalThis.fetch = fake.fetch;
  _resetInfisicalForTests();
  try {
    return await body(fake);
  } finally {
    globalThis.fetch = realFetch;
    _resetInfisicalForTests();
  }
}

/** One hosted seat over the real idempotency functions and an in-memory store. */
function context(overrides = {}) {
  const store = S.memoryStore();
  const clock = { t: Date.now() };
  const ctx = {
    seat: "TEST-SEAT",
    known: [],
    workerEnv: { INFISICAL_MODE: "required", INFISICAL_WORKSPACE_ID: "project-test", [SHEETS_SA_TOKEN_BINDING]: "synthetic-sheets-reader" },
    reserves: [],
    sleeps: [],
    store,
    clock,
    async reserve(kind) {
      ctx.reserves.push(kind);
    },
    async sleep(ms) {
      ctx.sleeps.push(ms);
    },
    gate: {
      idemBegin: (o) => S.idemBegin(store, o, clock.t),
      idemSet: (o) => S.idemSet(store, o, clock.t),
      idemDrop: (o) => S.idemDrop(store, o, clock.t),
      idemPeek: (o) => S.idemPeek(store, o, clock.t),
    },
    ...overrides,
  };
  return ctx;
}

const run = (ctx, args, audit = {}) => SECRET_CONSUMERS_METHODS.tool_secret_consumers_log.call(ctx, args, audit);
/** The tool's result, or the ToolError it threw. */
const outcome = async (ctx, args, audit) => run(ctx, args, audit).then((result) => ({ ok: true, result }), (error) => ({ ok: false, error }));
const refusal = (fn) => {
  try {
    fn();
    return null;
  } catch (error) {
    return error;
  }
};
const sheetsCalls = (fake, method) => fake.calls.filter((call) => call.url.startsWith(SHEETS) && call.method === method);
const posts = (fake) => sheetsCalls(fake, "POST");
const gets = (fake) => sheetsCalls(fake, "GET");
const oauthCalls = (fake) => fake.calls.filter((call) => call.url === OAUTH).length;
const idemRows = async (ctx) => Object.keys((await ctx.store.get("idem")) ?? {});

test("the contract:  one write tool, additive, closed inputs, served after every earlier tool", () => {
  assert.deepEqual(SECRET_CONSUMERS_TOOLS.map((tool) => tool.name), ["secret_consumers_log"]);
  assert.equal(SECRET_CONSUMERS_WRITE_TOOLS.has("secret_consumers_log"), true);
  assert.equal(HOSTED_WRITE_TOOLS.has("secret_consumers_log"), true);
  assert.equal(HOSTED_READ_TOOLS.has("secret_consumers_log"), false);
  assert.equal(ADDITIVE_WRITE_TOOLS.has("secret_consumers_log"), true);
  assert.deepEqual(HOSTED_TOOL_LIST.slice(-1).map((tool) => tool.name), ["secret_consumers_log"]);
  const spec = HOSTED_TOOLS_BY_NAME["secret_consumers_log"];
  assert.equal(spec.inputSchema.additionalProperties, false);
  assert.equal(spec.annotations.readOnlyHint, false);
  assert.equal(spec.annotations.destructiveHint, false);
  assert.ok(spec.outputSchema?.required.includes("appended"));
  for (const banned of ["seat", "as", "rc", "no_tag", "fleet", "identity", "acting_seat"]) assert.ok(!(banned in spec.inputSchema.properties), `the tool takes no ${banned}`);
});

test("one append:  the tab's own range, RAW, INSERT_ROWS, the bearer, and no other write of any kind", async () => {
  await withGoogle({}, async (fake) => {
    const ctx = context();
    const audit = {};
    // Names are matched case-insensitively with whitespace collapsed, and passed out of header order.
    const { result } = await outcome(ctx, { fields: { "  owner   SEAT ": "OPENCODE", Consumer: FIELDS.Consumer, "secure storage\u00a0reference": FIELDS["Secure Storage Reference"] } }, audit);
    assert.equal(posts(fake).length, 1, "exactly one write");
    const [post] = posts(fake);
    assert.equal(post.url, appendUrlFor("C"));
    assert.deepEqual(JSON.parse(post.body), { values: [ROW] });
    assert.equal(post.auth, "Bearer tok_synthetic_access_token");
    assert.deepEqual(gets(fake).map((call) => call.url), [headerUrl], "the live header row is the only read");
    assert.equal(gets(fake)[0].auth, "Bearer tok_synthetic_access_token");
    for (const call of fake.calls) {
      assert.ok(!/(values:update|values:batchUpdate|:clear|:batchUpdate)/.test(call.url), call.url);
      assert.ok(["GET", "POST"].includes(call.method), "no PUT, PATCH or DELETE");
    }
    assert.equal(fake.calls.filter((call) => call.method === "POST" && call.url !== OAUTH).length, 1, "the append is the only write to Google");
    assert.deepEqual(ctx.reserves, ["read", "write"]);
    const out = result.structuredContent;
    assert.equal(out.dry_run, false);
    assert.equal(out.tab, TAB);
    assert.equal(out.spreadsheet_id, ID);
    assert.equal(out.appended, true);
    assert.equal(out.duplicate, false);
    assert.equal(out.updated_range, "'Secret Consumers'!A9:C9");
    assert.equal(out.updated_rows, 1);
    assert.deepEqual(out.headers, HEADERS);
    assert.deepEqual(out.row, ROW);
    assert.deepEqual(out.columns, [
      { column: "B", header: "Owner Seat", value: ROW[1] },
      { column: "A", header: "Consumer", value: ROW[0] },
      { column: "C", header: "Secure Storage Reference", value: ROW[2] },
    ]);
    assert.deepEqual(JSON.parse(result.content[0].text), out);
    assert.equal(audit.row_len, ROW.join("").length);
    assert.match(audit.idem_ref, /^[0-9a-f]{12}$/);
  });
});

test("a cell that starts with = is sent as text:  the row is never a formula", async () => {
  await withGoogle({}, async (fake) => {
    const { result } = await outcome(context(), { fields: { Consumer: '=HYPERLINK("https://example.test")', "Owner Seat": "+1 555 0100" } });
    assert.deepEqual(JSON.parse(posts(fake)[0].body), { values: [['=HYPERLINK("https://example.test")', "+1 555 0100", ""]] });
    assert.match(posts(fake)[0].url, /valueInputOption=RAW&insertDataOption=INSERT_ROWS$/);
    assert.equal(result.structuredContent.appended, true);
  });
});

test("the row follows the live header, whatever order the caller assumes", async () => {
  await withGoogle({ header: ["Owner Seat", "Notes", "Consumer"] }, async (fake) => {
    const { result } = await outcome(context(), { fields: { Consumer: "x", "Owner Seat": "OPENCODE", Notes: "checked" } });
    assert.deepEqual(JSON.parse(posts(fake)[0].body), { values: [["OPENCODE", "checked", "x"]] });
    assert.equal(posts(fake)[0].url, appendUrlFor("C"));
    assert.deepEqual(result.structuredContent.row, ["OPENCODE", "checked", "x"]);
    assert.deepEqual(result.structuredContent.headers, ["Owner Seat", "Notes", "Consumer"]);
  });
});

test("a header that grows moves the append range with it", async () => {
  const wide = Array.from({ length: 17 }, (_, index) => `Column ${index + 1}`);
  await withGoogle({ header: wide }, async (fake) => {
    await run(context(), { fields: { "Column 17": "last", "Column 1": "first" } });
    assert.equal(posts(fake)[0].url, appendUrlFor("Q"));
    const row = JSON.parse(posts(fake)[0].body).values[0];
    assert.equal(row.length, 17);
    assert.equal(row[0], "first");
    assert.equal(row[16], "last");
  });
});

test("an empty value leaves its cell empty, and a field nobody sent writes an empty cell", async () => {
  await withGoogle({}, async (fake) => {
    const { result } = await outcome(context(), { fields: { Consumer: "x", "Owner Seat": "" } });
    assert.deepEqual(JSON.parse(posts(fake)[0].body), { values: [["x", "", ""]] });
    assert.deepEqual(result.structuredContent.columns, [
      { column: "A", header: "Consumer", value: "x" },
      { column: "B", header: "Owner Seat", value: "" },
    ]);
  });
});

test("a field that matches no header is its own refusal, lists the real headers, and appends nothing", async () => {
  await withGoogle({}, async (fake) => {
    for (const name of ["Consmuer", "consumer name", "Token"]) {
      const { ok, error } = await outcome(context(), { fields: { "Owner Seat": "OPENCODE", [name]: "x" } });
      assert.equal(ok, false, name);
      assert.equal(error.code, "unknown_field", name);
      assert.equal(error.extra.field, name);
      assert.deepEqual(error.extra.headers, HEADERS);
      assert.match(error.message, new RegExp(`no header of the ${TAB} tab matches '${name}'; headers lists the real ones`));
      assert.equal(error.asObject().headers.length, HEADERS.length, "the list survives the error object");
    }
    assert.equal(posts(fake).length, 0, "nothing was appended for any of them");
    assert.equal(gets(fake).length, 3, "each call read the live header once");
  });
});

test("a refusal never carries the caller's value, and a credential-shaped name is not repeated either", async () => {
  const shaped = "gh" + "p_" + "B".repeat(40);
  await withGoogle({}, async (fake) => {
    const { ok, error } = await outcome(context(), { fields: { [shaped]: "x", "Owner Seat": "OPENCODE" } });
    assert.equal(ok, false);
    assert.equal(error.code, "refused_secret");
    assert.ok(!error.message.includes(shaped) && !error.message.includes("gh" + "p_"));
    assert.equal(error.extra.field, undefined);
    assert.equal(fake.calls.length, 0, "refused before any request");
  });
});

test("a credential-shaped value is refused by the shared scanner before any request or reservation", async () => {
  const shaped = "gh" + "p_" + "A".repeat(40);
  for (const dry_run of [true, false]) {
    await withGoogle({}, async (fake) => {
      const ctx = context();
      for (const [fields, at] of [[{ Consumer: shaped }, 0], [{ "Owner Seat": "OPENCODE", Consumer: `see ${shaped}` }, 1], [{ [shaped.slice(0, 20) + "x"]: "y", Consumer: "kept " + shaped }, 1]]) {
        const { ok, error } = await outcome(ctx, { fields, dry_run });
        assert.equal(ok, false);
        assert.equal(error.code, "refused_secret");
        assert.equal(error.message, `refusing to append:  fields[${at}] looks like it contains GitHub token`);
        assert.ok(!error.message.includes(shaped));
      }
      assert.equal(fake.calls.length, 0, "no Infisical, OAuth or Sheets request");
      assert.deepEqual(ctx.reserves, []);
      assert.equal(ctx.store.map.size, 0, "no idempotency row was claimed");
    });
  }
});

test("a value that repeats a loaded secret (the service account's key id, the access token) is refused before the append", async () => {
  for (const [value, requests] of [[KEY_ID, 1], ["tok_synthetic_access_token", 2]]) {
    await withGoogle({}, async (fake) => {
      // Before anything loads, the same text is not credential-shaped:  the refusal below is the loaded-value guard.
      assert.equal(checkedFields({ Consumer: value }, []).length, 1);
      const { ok, error } = await outcome(context(), { fields: { Consumer: value } });
      assert.equal(ok, false);
      assert.equal(error.code, "refused_secret");
      assert.ok(!error.message.includes(value.slice(0, 24)));
      assert.equal(fake.calls.length, requests, "the key id refuses once it is loaded, the token once it is minted");
      assert.equal(sheetsCalls(fake, "GET").length + posts(fake).length, 0, "nothing reached Sheets");
      assert.equal(oauthCalls(fake), requests - 1);
    });
  }
});

test("no fields:  the headers and the row count come back, and nothing is written or claimed", async () => {
  await withGoogle({ rows: [["a", "b", "c"], ["d", "", "f"], ["", "", ""], ["g"]] }, async (fake) => {
    const ctx = context();
    const { result } = await outcome(ctx, {});
    assert.deepEqual(gets(fake).map((call) => call.url), [tabUrl]);
    assert.equal(posts(fake).length, 0);
    assert.deepEqual(ctx.reserves, ["read"]);
    assert.deepEqual(await idemRows(ctx), [], "a read claims no idempotency row");
    const out = result.structuredContent;
    assert.deepEqual(out.headers, HEADERS);
    assert.equal(out.row_count, 3, "rows under the header that hold any text");
    assert.equal(out.appended, false);
    assert.equal(out.dry_run, false);
    assert.equal(out.row, undefined);
    assert.deepEqual(JSON.parse(result.content[0].text), out);
  });
  await withGoogle({ header: [], rows: [] }, async () => {
    const { result } = await outcome(context(), {});
    assert.deepEqual(result.structuredContent.headers, []);
    assert.equal(result.structuredContent.row_count, 0);
  });
});

test("dry_run validates everything against the live header and writes nothing", async () => {
  await withGoogle({}, async (fake) => {
    const ctx = context();
    const { result } = await outcome(ctx, { fields: FIELDS, dry_run: true });
    assert.deepEqual(gets(fake).map((call) => call.url), [headerUrl]);
    assert.equal(posts(fake).length, 0);
    assert.deepEqual(ctx.reserves, ["read"], "a dry run takes no write slot");
    assert.deepEqual(await idemRows(ctx), [], "and claims no idempotency row");
    const out = result.structuredContent;
    assert.equal(out.dry_run, true);
    assert.equal(out.appended, false);
    assert.equal(out.updated_range, undefined);
    assert.deepEqual(out.row, ROW);
    assert.deepEqual(out.columns.map((column) => [column.column, column.header, column.value]), [["A", "Consumer", ROW[0]], ["B", "Owner Seat", ROW[1]], ["C", "Secure Storage Reference", ROW[2]]]);
    await run(ctx, { fields: FIELDS });
    assert.equal(posts(fake).length, 1, "the real append after a dry run is the first write");
  });
  await withGoogle({}, async (fake) => {
    const { ok, error } = await outcome(context(), { fields: { Nope: "x" }, dry_run: true });
    assert.equal(ok, false);
    assert.equal(error.code, "unknown_field", "a dry run runs the same refusals");
    assert.equal(posts(fake).length, 0);
  });
});

test("an uncertain outcome says so:  a 5xx is not retried, and the same append is refused as unknown", async () => {
  await withGoogle({ append: () => new Response("backend error", { status: 503 }) }, async (fake) => {
    const ctx = context();
    const { ok, error } = await outcome(ctx, { fields: FIELDS });
    assert.equal(ok, false);
    assert.equal(error.code, "outcome_unknown");
    assert.equal(error.retryable, false);
    assert.equal(error.extra.status, 503);
    assert.match(error.message, /may or may not have been appended to the Secret Consumers tab/);
    assert.match(error.message, /It was not retried/);
    assert.equal(posts(fake).length, 1);
    assert.deepEqual(ctx.sleeps, [], "nothing waited to send it again");
    const again = await outcome(ctx, { fields: FIELDS });
    assert.equal(again.ok, false);
    assert.equal(again.error.code, "outcome_unknown");
    assert.match(again.error.message, /was cut off/);
    assert.equal(posts(fake).length, 1, "a retry after an unknown outcome never appends");
    assert.equal(gets(fake).length, 2, "the retry reads the live header for its key, then the kept row refuses it");
  });
});

test("a lost answer and a 2xx with no receipt are uncertain too;  each is sent once", async () => {
  for (const append of [() => { throw new TypeError("fetch failed"); }, () => new Response("<html>", { status: 200 }), () => Response.json({})]) {
    await withGoogle({ append }, async (fake) => {
      const { ok, error } = await outcome(context(), { fields: FIELDS });
      assert.equal(ok, false);
      assert.equal(error.code, "outcome_unknown");
      assert.equal(posts(fake).length, 1);
      assert.equal(fake.calls.filter((call) => call.method === "POST" && call.url !== OAUTH).length, 1, "the append is the only write to Google");
    });
  }
});

test("quota:  HTTP 429 is asked again after Retry-After, and a refusal that outlasts the retries is a plain failure", async () => {
  let answered = 0;
  await withGoogle({ append: () => (++answered <= 2 ? new Response("quota", { status: 429, headers: { "retry-after": "7" } }) : Response.json(RECEIPT)) }, async (fake) => {
    const ctx = context();
    const { result } = await outcome(ctx, { fields: FIELDS });
    assert.equal(result.structuredContent.updated_range, "'Secret Consumers'!A9:C9");
    assert.equal(posts(fake).length, 3, "a refused request wrote nothing, so it is safe to ask again");
    assert.deepEqual(ctx.sleeps, [7000, 7000]);
  });
  await withGoogle({ append: () => new Response("quota", { status: 429 }) }, async (fake) => {
    const ctx = context();
    const { ok, error } = await outcome(ctx, { fields: FIELDS });
    assert.equal(ok, false);
    assert.equal(error.code, "sheets_write_failed");
    assert.equal(error.retryable, true);
    assert.match(error.message, /quota retries exhausted/);
    assert.equal(posts(fake).length, 5);
    assert.deepEqual(ctx.sleeps, [2000, 4000, 8000, 16000]);
    assert.deepEqual(await idemRows(ctx), [], "a refusal drops its idempotency row, so the append can be tried again");
  });
});

test("a definite refusal (403) is sheets_write_failed, is not retried, and leaves no idempotency row", async () => {
  await withGoogle({ append: () => new Response("forbidden", { status: 403 }) }, async (fake) => {
    const ctx = context();
    const { ok, error } = await outcome(ctx, { fields: FIELDS });
    assert.equal(ok, false);
    assert.equal(error.code, "sheets_write_failed");
    assert.equal(error.retryable, false);
    assert.match(error.message, /HTTP 403/);
    assert.equal(posts(fake).length, 1);
    assert.deepEqual(await idemRows(ctx), []);
  });
});

test("a retry of the same append returns the first receipt instead of appending twice", async () => {
  await withGoogle({}, async (fake) => {
    const ctx = context();
    const first = await outcome(ctx, { fields: FIELDS });
    const second = await outcome(ctx, { fields: FIELDS });
    assert.equal(posts(fake).length, 1);
    assert.equal(gets(fake).length, 2, "the retry reads the live header for its key, then the sent row answers it");
    assert.equal(first.result.structuredContent.duplicate, false);
    assert.equal(second.result.structuredContent.duplicate, true);
    assert.equal(second.result.structuredContent.updated_range, first.result.structuredContent.updated_range);
    assert.equal(second.result.structuredContent.appended, true);
    // The key is the seat's and the row's:  another row, and another seat, are their own append.
    await run(ctx, { fields: { ...FIELDS, Consumer: "another consumer" } });
    await run({ ...ctx, seat: "OTHER-SEAT" }, { fields: FIELDS });
    assert.equal(posts(fake).length, 3);
  });
});

test("an explicit idempotency_key returns the first receipt even for a changed row, and a fresh key appends", async () => {
  await withGoogle({}, async (fake) => {
    const ctx = context();
    const key = "sweep-2026-12-25-opencode-1";
    await run(ctx, { fields: FIELDS, idempotency_key: key });
    const again = await outcome(ctx, { fields: { ...FIELDS, Consumer: "changed" }, idempotency_key: key });
    assert.equal(posts(fake).length, 1);
    assert.equal(again.result.structuredContent.duplicate, true);
    assert.deepEqual(again.result.structuredContent.row, ROW, "the first row is what was appended");
    await run(ctx, { fields: { ...FIELDS, Consumer: "changed" }, idempotency_key: "sweep-2026-12-25-opencode-2" });
    assert.equal(posts(fake).length, 2);
  });
});

test("the same append in flight in another chat of the seat is rate_limited, and a refused write slot frees the key", async () => {
  await withGoogle({}, async (fake) => {
    const ctx = context();
    const idem = await idemKey("in-flight-key-0001", ctx.seat, ROW);
    await S.idemBegin(ctx.store, { key: idem.key, ttlMs: idem.ttlMs, fields: {} }, ctx.clock.t);
    const { ok, error } = await outcome(ctx, { fields: FIELDS, idempotency_key: "in-flight-key-0001" });
    assert.equal(ok, false);
    assert.equal(error.code, "rate_limited");
    assert.equal(error.retryable, true);
    assert.equal(posts(fake).length, 0);
  });
  await withGoogle({}, async (fake) => {
    const busy = context();
    busy.reserve = async (kind) => {
      if (kind === "write") throw Object.assign(new Error("spent"), { code: "budget_exhausted" });
    };
    const key = "budget-key-00000001";
    const spent = await outcome(busy, { fields: FIELDS, idempotency_key: key });
    assert.equal(spent.ok, false);
    assert.equal(spent.error.code, "budget_exhausted");
    assert.equal(posts(fake).length, 0);
    assert.deepEqual(await idemRows(busy), [], "the key was released");
    const free = { ...context(), gate: busy.gate, store: busy.store };
    await run(free, { fields: FIELDS, idempotency_key: key });
    assert.equal(posts(fake).length, 1, "the same key appends once the slot is free");
  });
});

test("a 429 on the header read is retried like any read, and the append follows it", async () => {
  let reads = 0;
  await withGoogle({ read: (url) => (url === headerUrl && ++reads === 1 ? new Response("quota", { status: 429, headers: { "retry-after": "3" } }) : null) }, async (fake) => {
    const ctx = context();
    const { result } = await outcome(ctx, { fields: FIELDS });
    assert.equal(result.structuredContent.appended, true);
    assert.equal(gets(fake).length, 2);
    assert.equal(posts(fake).length, 1);
    assert.deepEqual(ctx.sleeps, [3000]);
  });
});

test("a tab with no header row is not_configured:  nothing is mapped, nothing is appended", async () => {
  await withGoogle({ header: [] }, async (fake) => {
    const { ok, error } = await outcome(context(), { fields: FIELDS });
    assert.equal(ok, false);
    assert.equal(error.code, "not_configured");
    assert.match(error.message, /no header to map fields to/);
    assert.equal(posts(fake).length, 0);
  });
});

test("a tab that cannot be read is sheets_read_failed, and nothing is appended", async () => {
  for (const [status, retryable, attempts] of [[404, false, 1], [503, true, 1], [429, true, 5]]) {
    await withGoogle({ read: () => new Response("no", { status }) }, async (fake) => {
      const ctx = context();
      const { ok, error } = await outcome(ctx, { fields: FIELDS });
      assert.equal(ok, false);
      assert.equal(error.code, "sheets_read_failed");
      assert.equal(error.retryable, retryable);
      assert.equal(posts(fake).length, 0);
      assert.equal(gets(fake).length, attempts, "a read may be asked again until its retries are spent");
      assert.deepEqual(await idemRows(ctx), []);
    });
  }
  for (const answer of [() => { throw new TypeError("offline"); }, () => new Response("<html>", { status: 200 }), () => Response.json({ values: "not a table" })]) {
    await withGoogle({ read: answer }, async (fake) => {
      const { ok, error } = await outcome(context(), { fields: FIELDS });
      assert.equal(ok, false);
      assert.equal(error.code, "sheets_read_failed", "a read that fails wrote nothing, so it is a plain failure");
      assert.equal(error.retryable, true);
      assert.equal(posts(fake).length, 0);
    });
  }
  await withGoogle({ read: () => Response.json({}) }, async (fake) => {
    // No `values` is how Google answers an empty range.
    const { result } = await outcome(context(), {});
    assert.deepEqual([result.structuredContent.headers, result.structuredContent.row_count], [[], 0]);
  });
});

test("a table with a row or a cell that is not one is sheets_read_failed and retryable:  every row and cell is checked before it is used", async () => {
  const notATable = [
    { values: [["a", "b"], "not a row"] },
    { values: [["a", ["nested"]]] },
    { values: [["a", { cell: "an object" }]] },
    { values: [null] },
  ];
  for (const answer of notATable) {
    const read = () => Response.json(answer);
    await withGoogle({ read }, async (fake) => {
      const ctx = context();
      const { ok, error } = await outcome(ctx, { fields: FIELDS });
      assert.equal(ok, false, JSON.stringify(answer));
      assert.equal(error.code, "sheets_read_failed", "a read that fails wrote nothing, so it is a plain failure");
      assert.equal(error.retryable, true);
      assert.equal(error.message, "Google Sheets answered without a table reading the Secret Consumers tab", "the stdio transport's own error");
      assert.equal(posts(fake).length, 0, "nothing is mapped from a malformed table, so nothing is appended");
      assert.deepEqual(await idemRows(ctx), []);
    });
    await withGoogle({ read }, async (fake) => {
      // The no-fields call reads the whole tab through the same boundary.
      const { ok, error } = await outcome(context(), {});
      assert.equal(ok, false, JSON.stringify(answer));
      assert.equal(error.code, "sheets_read_failed");
      assert.equal(posts(fake).length, 0);
    });
  }
});

test("a table of text, numbers, booleans and empty cells reads as before, and the append's receipt is parsed the same way", async () => {
  // A number is header text;  an empty or a boolean cell is no header, as before.
  const header = ["Consumer", "Owner Seat", 3, null, true, ""];
  await withGoogle({ read: (url) => (url === headerUrl ? Response.json({ range: "'Secret Consumers'!A1:Z1", majorDimension: "ROWS", values: [header] }) : null) }, async (fake) => {
    const { ok, result, error } = await outcome(context(), { fields: { Consumer: "x", "Owner Seat": "OPENCODE", "3": "three" } });
    assert.equal(ok, true, error?.message);
    assert.deepEqual(result.structuredContent.headers, ["Consumer", "Owner Seat", "3"]);
    assert.deepEqual(JSON.parse(posts(fake)[0].body), { values: [["x", "OPENCODE", "three"]] });
  });
  // A number, a blank and an absent count are all a receipt;  the count is an integer or nothing.
  for (const [updates, rows] of [[{ updatedRange: "'Secret Consumers'!A9:C9", updatedRows: 1, updatedCells: 3, updatedColumns: 3 }, 1], [{ updatedRange: "'Secret Consumers'!A9:C9" }, null], [{ updatedRange: "'Secret Consumers'!A9:C9", updatedRows: "1" }, null]]) {
    await withGoogle({ append: () => Response.json({ updates }) }, async () => {
      const { result } = await outcome(context(), { fields: FIELDS });
      assert.equal(result.structuredContent.updated_range, "'Secret Consumers'!A9:C9");
      assert.equal(result.structuredContent.updated_rows, rows);
    });
  }
  // A 2xx whose body is not that receipt says nothing about what was written.
  for (const receipt of [{ updates: "A9:C9" }, { updates: { updatedRange: 7 } }, { updates: { updatedRange: "" } }, { updates: [] }]) {
    await withGoogle({ append: () => Response.json(receipt) }, async (fake) => {
      const ctx = context();
      const { ok, error } = await outcome(ctx, { fields: FIELDS });
      assert.equal(ok, false, JSON.stringify(receipt));
      assert.equal(error.code, "outcome_unknown");
      assert.equal(error.retryable, false);
      assert.match(error.message, /answered without a receipt for the append/);
      assert.equal(posts(fake).length, 1, "it was sent once");
      assert.deepEqual(Object.values((await ctx.store.get("idem")) ?? {}).map((row) => row.state), ["unknown"], "the row is kept as unknown, so the key is never sent again");
    });
  }
});

test("nothing is bound:  no Worker environment, no scan list or no service-account reader answers not_configured", async () => {
  await withGoogle({}, async (fake) => {
    for (const [ctx, expected] of [
      [{ ...context(), workerEnv: undefined }, "not bound"],
      [{ ...context(), known: undefined }, "this.known"],
      [{ ...context(), workerEnv: { INFISICAL_MODE: "fallback", INFISICAL_WORKSPACE_ID: "project-test" } }, SHEETS_SA_TOKEN_BINDING],
    ]) {
      const { ok, error } = await outcome(ctx, { fields: FIELDS });
      assert.equal(ok, false);
      assert.equal(error.code, "not_configured", expected);
      assert.ok(error.message.includes(expected), error.message);
      assert.equal(posts(fake).length, 0);
    }
    assert.equal(fake.calls.length, 0, "nothing reached Google");
  });
});

test("fields that are not an object of single-line strings are invalid_argument, before any request", async () => {
  await withGoogle({}, async (fake) => {
    const cases = [
      [[], "argument 'fields' must be of type object"],
      ["x", "argument 'fields' must be of type object"],
      [{ Consumer: 7 }, "argument 'fields[0]' must be of type string"],
      [{ Consumer: "two\nlines" }, "argument 'fields[0]' must be a single line"],
      [{ Consumer: "x".repeat(4001) }, "argument 'fields[0]' must be at most 4000 characters"],
      [Object.fromEntries(Array.from({ length: 65 }, (_, index) => [`Column ${index}`, "x"])), "argument 'fields' must have at most 64 properties"],
      [{ ["n".repeat(121)]: "x" }, "argument 'fields' has a name longer than 120 characters"],
      [{ "": "x" }, "argument 'fields' has an empty name"],
    ];
    for (const [fields, message] of cases) {
      const { ok, error } = await outcome(context(), { fields });
      assert.equal(ok, false, message);
      assert.equal(error.code, "invalid_argument", message);
      assert.equal(error.message, message);
    }
    assert.equal(fake.calls.length, 0, "none of them made a request");
    // A value is trimmed, and a dry run of the same shape says so without writing.
    const { result } = await outcome(context(), { fields: { Consumer: " line " }, dry_run: true });
    assert.deepEqual(result.structuredContent.row, ["line", "", ""]);
    assert.equal(posts(fake).length, 0);
  });
});

test("every argument is validated before any of it is read:  a wrong type or an unknown name is invalid_argument, and nothing is requested", async () => {
  await withGoogle({}, async (fake) => {
    const takes = "this tool takes dry_run, fields, idempotency_key";
    const cases = [
      // A text "true" is not a flag:  it is refused, never read as a dry run or as a real append.
      [{ fields: FIELDS, dry_run: "true" }, "argument 'dry_run' must be of type boolean"],
      [{ fields: FIELDS, dry_run: 1 }, "argument 'dry_run' must be of type boolean"],
      [{ fields: FIELDS, idempotency_key: 7 }, "argument 'idempotency_key' must be of type string"],
      [{ fields: FIELDS, idempotency_key: { key: 1 } }, "argument 'idempotency_key' must be of type string"],
      [{ fields: FIELDS, seat: "OTHER-SEAT", as: "OTHER" }, `unknown argument 'seat', 'as'; ${takes}`],
      [{ fields: FIELDS, "a key with spaces": 1 }, `unknown argument (name not shown); ${takes}`],
      [["fields"], "arguments must be of type object"],
      [null, "arguments must be of type object"],
      // A JSON null is a value of the wrong type, not an absent argument, as the served schema reads it.
      [{ fields: FIELDS, dry_run: null }, "argument 'dry_run' must be of type boolean"],
      [{ fields: FIELDS, idempotency_key: null }, "argument 'idempotency_key' must be of type string"],
      [{ fields: null }, "argument 'fields' must be of type object"],
      // A bad field is still refused by the position it has, as before, and before any later argument.
      [{ fields: { Consumer: 7 } }, "argument 'fields[0]' must be of type string"],
      [{ fields: { Consumer: 7 }, dry_run: "true" }, "argument 'fields[0]' must be of type string"],
      [{ fields: [] }, "argument 'fields' must be of type object"],
      // Too many fields is refused by the count, before any of them is looked at.
      [{ fields: Object.fromEntries(Array.from({ length: 65 }, (_, index) => [`Column ${index}`, index === 0 ? 7 : "x"])) }, "argument 'fields' must have at most 64 properties"],
    ];
    for (const [args, message] of cases) {
      const ctx = context();
      const { ok, error } = await outcome(ctx, args);
      assert.equal(ok, false, message);
      assert.equal(error.code, "invalid_argument", message);
      assert.equal(error.message, message);
      assert.deepEqual(ctx.reserves, [], "no slot was taken");
      assert.deepEqual(await idemRows(ctx), [], "no idempotency row was claimed");
    }
    assert.equal(fake.calls.length, 0, "no Infisical, OAuth or Sheets request for any of them");
    assert.equal(posts(fake).length, 0, "and nothing was appended");
    // Every value comes from the validated object:  the three arguments behave as before.
    const ctx = context();
    const key = "validate-args-key-0001";
    await run(ctx, { fields: FIELDS, idempotency_key: key });
    const again = await outcome(ctx, { fields: FIELDS, idempotency_key: key });
    assert.equal(again.result.structuredContent.duplicate, true);
    assert.equal(posts(fake).length, 1);
  });
});

test("an oversized fields map is refused by its count before any value is read:  the record is never parsed", async () => {
  await withGoogle({}, async (fake) => {
    let reads = 0;
    const fields = {};
    for (let index = 0; index < 65; index += 1) {
      Object.defineProperty(fields, `Column ${index}`, { enumerable: true, get() { reads += 1; return "x"; } });
    }
    const { ok, error } = await outcome(context(), { fields });
    assert.equal(ok, false);
    assert.equal(error.code, "invalid_argument");
    assert.equal(error.message, "argument 'fields' must have at most 64 properties");
    assert.equal(reads, 0, "no field value was read");
    assert.equal(fake.calls.length, 0, "nothing was requested");
  });
});

test("arguments beyond the size limits are refused by their size, before the schema walks them", async () => {
  await withGoogle({}, async (fake) => {
    let deep = {};
    for (let index = 0; index < 10; index += 1) deep = { a: deep };
    const loop = { Consumer: "x" };
    loop.self = loop;
    const cases = [
      [{ fields: { Consumer: deep } }, "arguments must be nested at most 8 levels deep"],
      [{ fields: { Consumer: Array.from({ length: 600 }, () => "x") } }, "arguments must contain at most 512 values"],
      [{ idempotency_key: "x".repeat(2 * 1024 * 1024 + 1) }, "arguments must be at most 2097152 bytes"],
      // Well inside every cap: only the cycle itself refuses it.
      [{ fields: loop }, "arguments must not contain a cycle"],
    ];
    for (const [args, message] of cases) {
      const ctx = context();
      const { ok, error } = await outcome(ctx, args);
      assert.equal(ok, false, message);
      assert.equal(error.code, "invalid_argument", message);
      assert.equal(error.message, message);
      assert.deepEqual(ctx.reserves, [], "no slot was taken");
      assert.deepEqual(await idemRows(ctx), [], "no idempotency row was claimed");
    }
    assert.equal(fake.calls.length, 0, "nothing was requested");
  });
});

test("a wide array or object is refused by the node budget before its children are read", async () => {
  await withGoogle({}, async (fake) => {
    let arrayReads = 0;
    const wide = Array.from({ length: 600 }, () => null);
    for (let index = 0; index < wide.length; index += 1) {
      Object.defineProperty(wide, index, { get: () => { arrayReads += 1; return null; }, enumerable: true });
    }
    let objectReads = 0;
    const sprawling = {};
    for (let index = 0; index < 600; index += 1) {
      Object.defineProperty(sprawling, "key" + index, { get: () => { objectReads += 1; return null; }, enumerable: true });
    }
    const message = "arguments must contain at most 512 values";
    assert.equal(arrayReads, 0, "the wide array was refused by its length alone");
    for (const [args, reads, name] of [[{ fields: { Consumer: wide } }, () => arrayReads, "array"], [{ fields: { Consumer: sprawling } }, () => objectReads, "object"]]) {
      const ctx = context();
      const { ok, error } = await outcome(ctx, args);
      assert.equal(ok, false, name);
      assert.equal(error.code, "invalid_argument", name);
      assert.equal(error.message, message, name);
      assert.ok(reads() <= 512, name + ": no more children were read than the budget allows, " + reads());
      assert.deepEqual(await idemRows(ctx), [], "no idempotency row was claimed");
    }
    assert.equal(arrayReads, 0, "the wide array was refused by its length alone");
    assert.equal(fake.calls.length, 0, "nothing was requested");
  });
});

test("the mapping helpers:  keys, columns, duplicate headers and a tab with no header", () => {
  assert.equal(headerKey("  Secure\u00a0  Storage\nReference\t"), "secure storage reference");
  assert.equal(headerKey("\ufeffName\ufeff"), "name");
  assert.equal(columnLetter(1), "A");
  assert.equal(columnLetter(17), "Q");
  assert.equal(columnLetter(28), "AB");
  assert.deepEqual(headerRow([["Name", " Owner ", 42, null, "", ""]]), ["Name", "Owner", "42"]);
  assert.deepEqual(headerRow(undefined), []);
  assert.deepEqual(tabFacts([["A", "B"], ["1"], ["", ""], [" ", "x"], []]), { headers: ["A", "B"], row_count: 2 });
  assert.deepEqual(tabFacts({ values: [] }), { headers: [], row_count: 0 });

  const entries = checkedFields({ " owner ": "OPENCODE", NAME: "x" }, []);
  assert.deepEqual(mapFields(["Name", "Owner"], entries), { headers: ["Name", "Owner"], row: ["x", "OPENCODE"], columns: [{ column: "B", header: "Owner", value: "OPENCODE" }, { column: "A", header: "Name", value: "x" }] });

  const twice = refusal(() => mapFields(["Owner", "owner "], checkedFields({ Owner: "x" }, [])));
  assert.equal(twice.code, "ambiguous_field");
  assert.deepEqual(twice.extra, { field: "Owner", columns: ["A", "B"] });

  const clash = refusal(() => mapFields(["Name", "Owner"], checkedFields({ Name: "x", " NAME ": "y" }, [])));
  assert.equal(clash.code, "invalid_argument");
  assert.match(clash.message, /two fields map to the Secret Consumers header 'Name' \(A\):  'Name' and ' NAME '/);

  const none = refusal(() => mapFields([], checkedFields({ Name: "x" }, [])));
  assert.equal(none.code, "not_configured");

  const unknown = refusal(() => mapFields(["Consumer", "Consumer "], checkedFields({ Owner: "x" }, [])));
  assert.equal(unknown.code, "unknown_field");
  assert.deepEqual(unknown.extra, { field: "Owner", headers: ["Consumer", "Consumer"] }, "the real header cells, as they are");
  const long = "n".repeat(80);
  const cut = refusal(() => mapFields(["Consumer"], checkedFields({ [long]: "x" }, [])));
  assert.deepEqual(cut.extra, { field: "n".repeat(60) + "…", headers: ["Consumer"] });
});

test("the append URL, the workbook setting and the idempotency key", async () => {
  assert.equal(appendUrl(ID, 3), appendUrlFor("C"));
  assert.equal(appendUrl(ID, 17), appendUrlFor("Q"));
  assert.match(appendUrl(ID, 17), /!A%3AQ:append\?valueInputOption=RAW&insertDataOption=INSERT_ROWS$/);
  assert.equal(spreadsheetIdFrom({}), ID);
  assert.equal(spreadsheetIdFrom(undefined), ID);
  assert.equal(spreadsheetIdFrom({ SECRET_CONSUMERS_SPREADSHEET_ID: " other-id_1 " }), "other-id_1");
  assert.equal(refusal(() => spreadsheetIdFrom({ SECRET_CONSUMERS_SPREADSHEET_ID: "a/b" }))?.code, "invalid_argument");
  const explicit = await idemKey("any-unique-string", "TEST-SEAT", ROW);
  assert.equal(explicit.key, "ck:any-unique-string");
  assert.equal(explicit.ttlMs, 24 * 3600 * 1000);
  const implicit = await idemKey(undefined, "TEST-SEAT", ROW);
  assert.match(implicit.key, /^ci:[0-9a-f]{64}$/);
  assert.equal(implicit.ttlMs, 10 * 60 * 1000);
  assert.notEqual(implicit.key, (await idemKey(undefined, "OTHER-SEAT", ROW)).key);
  assert.notEqual(implicit.key, (await idemKey(undefined, "TEST-SEAT", [...ROW].reverse())).key);
});
