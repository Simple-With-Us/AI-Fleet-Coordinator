import test from "node:test";
import assert from "node:assert/strict";
import { ToolError } from "../src/contract.js";
import { assertDocumentBodyLength, assertDocumentStamp, assertPublicInputs, DOCUMENT_BODY_FENCE, DOCUMENT_STAMP_FENCE, INTERNAL_INPUT_FIELDS, PUBLIC_INPUT_FIELDS } from "../src/linear-public-inputs.js";
import { LINEAR_READ_COMMANDS } from "../src/linear-read-catalog.js";
import { LINEAR_WRITE_COMMANDS } from "../src/linear-write-catalog.js";
import { LINEAR_NAMED_TOOLS } from "../src/linear-named-specs.js";
import { callNamedLinear } from "../src/linear-named.js";
import { HostedTools } from "../src/hosted-tools.js";
import { loadConfig } from "../src/config.js";
import * as S from "../src/seat-state.js";
import { testEnv } from "./helpers.mjs";
import { readFileSync } from "node:fs";

const named = (catalog, name) => {
  const command = catalog.find((item) => item.name === name);
  assert.ok(command, `catalog command ${name}`);
  return command;
};

function rejects(command, args, message) {
  assert.throws(() => assertPublicInputs(command, args), (error) => {
    assert.ok(error instanceof ToolError);
    assert.equal(error.code, "invalid_argument");
    if (message) assert.equal(error.message, message);
    return true;
  });
}

test("static metadata includes public read and write input types and restricted fields", () => {
  assert.equal(PUBLIC_INPUT_FIELDS.IssueCreateInput.description, "String");
  assert.equal(PUBLIC_INPUT_FIELDS.TemplateCreateInput.templateData, "JSON!");
  assert.ok(INTERNAL_INPUT_FIELDS.IssueCreateInput.includes("descriptionData"));
  assert.ok(INTERNAL_INPUT_FIELDS.IssueUpdateInput.includes("trusted"));
  assert.ok(INTERNAL_INPUT_FIELDS.CommentCreateInput.includes("subscriberIds"));
  assert.ok(INTERNAL_INPUT_FIELDS.DocumentUpdateInput.includes("personalUserId"));
  assert.ok(INTERNAL_INPUT_FIELDS.ProjectCreateInput.includes("leadTeamId"));
  assert.ok(PUBLIC_INPUT_FIELDS.IssueFilter);
  assert.ok(INTERNAL_INPUT_FIELDS.IssueFilter.includes("searchableContent"));
});

test("public write inputs identify restricted schema fields without echoing supplied values", () => {
  const secretLike = "private-example-do-not-echo";
  const cases = [
    ["linear_create_issue", { input: { title: "x", descriptionData: secretLike } }],
    ["linear_update_issue", { id: "issue-id", input: { trusted: true } }],
    ["linear_create_comment", { input: { issueId: "issue-id", body: "text", bodyData: secretLike, subscriberIds: [secretLike] } }],
    ["linear_update_comment", { id: "comment-id", input: { bodyData: secretLike } }],
    ["linear_create_document", { input: { title: "x", teamId: secretLike } }],
    ["linear_update_document", { id: "doc-id", input: { personalUserId: secretLike } }],
    ["linear_update_document", { id: "doc-id", input: { teamId: secretLike } }],
    ["linear_create_project", { input: { name: "x", leadTeamId: secretLike } }],
    ["linear_update_project", { id: "project-id", input: { leadTeamId: secretLike } }],
  ];
  for (const [name, args] of cases) {
    let caught;
    try { assertPublicInputs(named(LINEAR_WRITE_COMMANDS, name), args); }
    catch (error) { caught = error; }
    assert.ok(caught instanceof ToolError, name);
    assert.equal(caught.code, "invalid_argument", name);
    assert.ok(!caught.message.includes(secretLike), name);
    assert.match(caught.message, /^Linear input contains a restricted field \([A-Za-z]+\.[A-Za-z]+\)\.$/, name);
  }
});

test("recursive typed input checks reject internal and unknown nested filter fields", () => {
  const view = named(LINEAR_WRITE_COMMANDS, "linear_create_custom_view");
  rejects(view, { input: { name: "view", filterData: { searchableContent: { contains: "private" } } } });
  rejects(view, { input: { name: "view", filterData: { madeUpInternalField: "private" } } });

  const issue = { title: "x" };
  issue.and = [issue];
  rejects(named(LINEAR_READ_COMMANDS, "linear_list_issues"), { filter: issue }, "Linear input is cyclic or exceeds the validation limit.");
});

test("unknown typed fields are rejected while public descriptions, JSON leaves, and scalar userId remain valid", () => {
  rejects(named(LINEAR_WRITE_COMMANDS, "linear_create_issue"), { input: { title: "x", unexpectedField: "value" } });
  assert.equal(assertPublicInputs(named(LINEAR_WRITE_COMMANDS, "linear_create_issue"), {
    input: { title: "x", description: "Public markdown.", labelIds: ["label-id"] },
  }).input.description, "Public markdown.");
  assert.equal(assertPublicInputs(named(LINEAR_WRITE_COMMANDS, "linear_create_template"), {
    input: { name: "Template", templateData: { trusted: true, descriptionData: { arbitrary: [1, 2] } } },
  }).input.templateData.trusted, true);
  assert.equal(assertPublicInputs(named(LINEAR_WRITE_COMMANDS, "linear_share_issue"), {
    id: "issue-id", userId: "user-id",
  }).userId, "user-id");
});

test("typed input traversal is bounded by depth and total node count", () => {
  const command = named(LINEAR_WRITE_COMMANDS, "linear_create_custom_view");
  let nested = {};
  for (let index = 0; index < 18; index++) nested = { and: [nested] };
  rejects(command, { input: { name: "view", filterData: nested } }, "Linear input exceeds the validation limit.");
  const wide = { and: Array.from({ length: 1001 }, () => ({})) };
  rejects(command, { input: { name: "view", filterData: wide } }, "Linear input exceeds the validation limit.");
});


test("GraphQL singleton list coercion remains available for public typed inputs", () => {
  const command = named(LINEAR_READ_COMMANDS, "linear_list_issues");
  const value = { filter: { and: { title: { contains: "Fleet" } }, id: { in: "issue-id" } } };
  assert.doesNotThrow(() => assertPublicInputs(command, value));
});


// The live body of the fixture document:  the guard compares the new body with it.
const LIVE_BODY = "Fleet deficiency log line.\n".repeat(200);
const LIVE_STAMP = "2026-12-08T00:00:00.000Z";
const EDITED_STAMP = "2026-12-08T00:05:00.000Z";

function linearFixture(edited = false, liveBody = LIVE_BODY) {
  const store = S.memoryStore();
  const gate = Object.fromEntries(["reserve", "auditCall", "linearApiBegin", "linearApiSet", "linearApiDrop"]
    .map((name) => [name, (args) => S[name](store, args)]));
  const requests = [];
  const linear = {
    secrets: () => [],
    confirmViewer: async () => ({ name: "MM", app: true }),
    async call(query, variables) {
      requests.push({ query, variables });
      if (query.includes("SimpleToolsDocumentBody")) return { document: { id: variables.id, content: liveBody, updatedAt: LIVE_STAMP } };
      if (query.includes("SimpleToolsDocumentStamp")) return { document: { id: variables.id, updatedAt: edited ? EDITED_STAMP : LIVE_STAMP } };
      if (query.includes("documentUpdate")) return { documentUpdate: { success: true, document: { id: variables.id, title: "Log" } } };
      return { success: true };
    },
  };
  const tools = new HostedTools({
    seat: "MM", scopes: ["zulip:read", "zulip:write"], config: loadConfig(testEnv()), zulip: null, key: "", gate,
    linear, linearWrites: true, sleep: async () => {}, log: () => {},
  });
  return { tools, requests };
}

const writes = (requests) => requests.filter((request) => request.query.includes("documentUpdate")).length;

test("a document body shorter than the live body is refused with a named error", () => {
  assert.throws(() => assertDocumentBodyLength({ bodyLength: 2577, liveLength: 92180 }), (error) => {
    assert.ok(error instanceof ToolError);
    assert.equal(error.code, "document_body_shorter");
    assert.match(error.message, /^document_body_shorter:/);
    assert.ok(error.message.includes("92180"), error.message);
    return true;
  });
});

test("the fence argument confirms the shrink and the write goes through", () => {
  assert.equal(assertDocumentBodyLength({ bodyLength: 2577, liveLength: 92180, fence: 92180 }), true);
});

test("a body that is not shorter than the live body needs no fence", () => {
  assert.equal(assertDocumentBodyLength({ bodyLength: 92180, liveLength: 92180 }), true);
  assert.equal(assertDocumentBodyLength({ bodyLength: 92181, liveLength: 92180 }), true);
});

test("an empty document body is refused outright", () => {
  assert.throws(() => assertDocumentBodyLength({ bodyLength: 0, liveLength: 92180, fence: 92180 }), (error) => {
    assert.ok(error instanceof ToolError);
    assert.equal(error.code, "document_body_empty");
    return true;
  });
});

test("a fence that does not match the live body length is refused", () => {
  assert.throws(() => assertDocumentBodyLength({ bodyLength: 2577, liveLength: 92180, fence: 1234 }), (error) => {
    assert.ok(error instanceof ToolError);
    assert.equal(error.code, "document_body_fence_mismatch");
    return true;
  });
});

test("the update_document command declares the fence argument and never sends it upstream", () => {
  const command = named(LINEAR_WRITE_COMMANDS, "linear_update_document");
  assert.deepEqual(Object.keys(command.localArgs), [DOCUMENT_BODY_FENCE, DOCUMENT_STAMP_FENCE]);
  assert.equal(command.localArgs[DOCUMENT_BODY_FENCE].local, true);
  assert.equal(command.localArgs[DOCUMENT_STAMP_FENCE].local, true);
  assert.equal(Object.hasOwn(command.args, DOCUMENT_BODY_FENCE), false, "the fence never becomes a GraphQL variable");
  assert.equal(Object.hasOwn(command.args, DOCUMENT_STAMP_FENCE), false, "the stamp fence never becomes a GraphQL variable");
  const tool = LINEAR_NAMED_TOOLS.find((entry) => entry.name === "linear_update_document");
  assert.equal(tool.inputSchema.properties[DOCUMENT_BODY_FENCE].type, "integer");
  assert.equal(tool.inputSchema.properties[DOCUMENT_STAMP_FENCE].type, "string");
  assert.equal(tool.inputSchema.required.includes(DOCUMENT_BODY_FENCE), false);
  assert.equal(tool.inputSchema.required.includes(DOCUMENT_STAMP_FENCE), false);
});

test("the mirrored parity catalog carries the fence argument", () => {
  const catalog = JSON.parse(readFileSync(new URL("../../linear-board/catalog/named-commands.json", import.meta.url), "utf8"));
  const command = catalog.commands.find((entry) => entry.name === "linear_update_document");
  assert.equal(command.input_schema.properties[DOCUMENT_BODY_FENCE].type, "integer");
  assert.equal(command.input_schema.properties[DOCUMENT_STAMP_FENCE].type, "string");
  assert.equal(command.args.map((arg) => arg.name).includes(DOCUMENT_BODY_FENCE), false);
  assert.equal(command.args.map((arg) => arg.name).includes(DOCUMENT_STAMP_FENCE), false);
});

test("a document update shorter than the live body is refused and nothing is written", async () => {
  const { tools, requests } = linearFixture();
  await assert.rejects(
    () => callNamedLinear(tools, "linear_update_document", {
      id: "doc-1", input: { content: "short body" }, idempotency_key: "fence-1",
    }, { tool: "linear_update_document" }),
    (error) => {
      assert.ok(error instanceof ToolError);
      assert.equal(error.code, "document_body_shorter");
      return true;
    },
  );
  assert.equal(writes(requests), 0, "the refused update reached Linear");
});

test("a document update is refused when the formatted body is shorter than the live body", async () => {
  // The body Linear receives is the formatted one, and formatting can shorten
  // it:  the entity form of the gap is longer than the character it becomes.
  const { tools, requests } = linearFixture(false, "A body with more actual text.");
  await assert.rejects(
    () => callNamedLinear(tools, "linear_update_document", {
      id: "doc-1", input: { content: "Example.&nbsp; Another sentence." }, idempotency_key: "fence-formatted",
    }, { tool: "linear_update_document" }),
    (error) => {
      assert.ok(error instanceof ToolError);
      assert.equal(error.code, "document_body_shorter");
      return true;
    },
  );
  assert.equal(writes(requests), 0, "the refused update reached Linear");
});

test("the fence argument lets the confirmed shrink through to the write", async () => {
  const { tools, requests } = linearFixture();
  await callNamedLinear(tools, "linear_update_document", {
    id: "doc-1", input: { content: "short body" }, expected_body_length: LIVE_BODY.length, idempotency_key: "fence-2",
  }, { tool: "linear_update_document" });
  assert.equal(writes(requests), 1, "the confirmed update never reached Linear");
});

test("a document edited while the update was prepared is refused instead of overwritten", async () => {
  const { tools, requests } = linearFixture(true);
  await assert.rejects(
    () => callNamedLinear(tools, "linear_update_document", {
      id: "doc-1", input: { content: LIVE_BODY }, idempotency_key: "fence-4",
    }, { tool: "linear_update_document" }),
    (error) => {
      assert.ok(error instanceof ToolError);
      assert.equal(error.code, "document_changed");
      return true;
    },
  );
  assert.equal(writes(requests), 0, "the stale update reached Linear");
});

test("a document update that is not shorter than the live body needs no fence", async () => {
  const { tools, requests } = linearFixture();
  await callNamedLinear(tools, "linear_update_document", {
    id: "doc-1", input: { content: LIVE_BODY }, idempotency_key: "fence-3",
  }, { tool: "linear_update_document" });
  assert.equal(writes(requests), 1, "the update never reached Linear");
});


test("a document update whose base is stale is refused with a named error", () => {
  assert.throws(() => assertDocumentStamp({ liveStamp: "2026-12-08T00:00:00.000Z", fence: "2026-12-08T00:05:00.000Z" }), (error) => {
    assert.ok(error instanceof ToolError);
    assert.equal(error.code, "document_base_stale");
    assert.match(error.message, /^document_base_stale:/);
    return true;
  });
});

test("the stamp fence accepts the stamp from the read and needs no fence otherwise", () => {
  assert.equal(assertDocumentStamp({ liveStamp: "2026-12-08T00:00:00.000Z", fence: "2026-12-08T00:00:00.000Z" }), true);
  assert.equal(assertDocumentStamp({ liveStamp: "2026-12-08T00:00:00.000Z" }), true);
});

test("a stamp fence that is not a stamp is refused", () => {
  assert.throws(() => assertDocumentStamp({ liveStamp: "2026-12-08T00:00:00.000Z", fence: 42 }), (error) => {
    assert.ok(error instanceof ToolError);
    assert.equal(error.code, "invalid_argument");
    return true;
  });
});

test("a document update built on a stale read is refused instead of overwriting another seat's row", async () => {
  const { tools, requests } = linearFixture();
  await assert.rejects(
    () => callNamedLinear(tools, "linear_update_document", {
      id: "doc-1", input: { content: LIVE_BODY }, expected_updated_at: "2026-12-08T00:05:00.000Z", idempotency_key: "fence-stale",
    }, { tool: "linear_update_document" }),
    (error) => {
      assert.ok(error instanceof ToolError);
      assert.equal(error.code, "document_base_stale");
      return true;
    },
  );
  assert.equal(writes(requests), 0, "the stale update reached Linear");
});

test("the stamp from the read lets the update through to the write", async () => {
  const { tools, requests } = linearFixture();
  await callNamedLinear(tools, "linear_update_document", {
    id: "doc-1", input: { content: LIVE_BODY }, expected_updated_at: "2026-12-08T00:00:00.000Z", idempotency_key: "fence-fresh",
  }, { tool: "linear_update_document" });
  assert.equal(writes(requests), 1, "the confirmed update never reached Linear");
});
