// Bracketed dynamic-route segments are legitimate GitHub paths (Next.js
// [domain] and [slug] routes, SvelteKit [param] routes, and similar).  The
// wf path validator refused them outright, which made every bracketed file
// unreadable and unwritable through the relay (ContactLogo bundle publish,
// 2026-12-14).  The brackets are now accepted while every structural guard
// the validator exists for stays in force.  This file is separate from
// gr-workflow-v1.test.mjs so the cases stay small and scan-clean.

import test from "node:test";
import assert from "node:assert/strict";
import { validWfV1Args } from "../src/gr-workflow-v1.js";

const repo = "example/repo";

test("bracketed dynamic-route paths are accepted", () => {
  for (const path of [
    "web/api/logo/[domain].js",
    "apps/web/api/logo/[domain].js",
    "src/app/[slug]/page.tsx",
    "src/routes/[param]/+page.svelte",
    "a/[...rest]/b.txt",
  ]) {
    assert.equal(validWfV1Args("wf_file_get", { repo, path, ref: "main" }), true, path);
    assert.equal(
      validWfV1Args("wf_git_tree_create", {
        repo,
        base_tree: "a".repeat(40),
        files: [{ path, text: "x", mode: "100644" }],
      }),
      true,
      path,
    );
  }
  assert.equal(
    validWfV1Args("wf_file_put", {
      repo,
      path: "web/api/logo/[domain].js",
      branch: "feature/x",
      message: "publish bundle",
      content_b64: "AAEC",
    }),
    true,
  );
});

test("dangerous path shapes stay rejected", () => {
  for (const path of [
    "../a",
    "/a",
    "a/../b",
    "a//b",
    "a/./b",
    "a/",
    "",
    "a b",
    "a\\b",
    "a?b",
    "a#b",
    "a:b",
    "a\nb",
    "a\u0000b",
  ]) {
    assert.equal(validWfV1Args("wf_file_get", { repo, path, ref: "main" }), false, JSON.stringify(path));
  }
});
