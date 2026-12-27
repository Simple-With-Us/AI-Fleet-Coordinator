import assert from "node:assert/strict";
import { test } from "node:test";
import { GR_TOOLS } from "../src/gr-tools.js";

test("gr_create_repo advertises explicit permission per repo and private by default", () => {
  const tool = GR_TOOLS.find((t) => t.name === "gr_create_repo");
  assert.match(tool.description, /get Jay's explicit permission for this specific repository before calling/);
  assert.match(tool.description, /Visibility defaults to private; select public explicitly/);
  assert.doesNotMatch(tool.description, /seat policy grants|create_repo_public/);
  assert.deepEqual(tool.inputSchema.required, ["repo"]);
  assert.deepEqual(tool.inputSchema.properties.visibility.enum, ["private", "public"]);
});
