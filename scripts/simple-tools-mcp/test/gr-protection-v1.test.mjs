import test from "node:test";
import assert from "node:assert/strict";
import { WF_V1_ACTIONS, WF_V1_READ_ACTIONS, validWfV1Args, validWfV1Response } from "../src/gr-workflow-v1.js";

const repo = "Fixture-Org/fixture-repo";
const sha = "a".repeat(40);
const ruleset = { id: 42, name: "main protection", target: "branch", source_type: "Repository", source: repo,
  enforcement: "active", node_id: "RRS_x", current_user_can_bypass: "never",
  conditions: { ref_name: { include: ["~DEFAULT_BRANCH"], exclude: [] }, repository_name: null, repository_id: null },
  bypass_actors: [], rules: [{ type: "deletion", parameters: null },
    { type: "pull_request", parameters: { required_approving_review_count: 0, allowed_merge_methods: ["squash"] } }],
  created_at: "2026-11-01T00:00:00Z", updated_at: "2026-11-02T00:00:00Z" };
const protection = { required_status_checks: { strict: true, contexts: ["test"], checks: [{ context: "test", app_id: 123 }] },
  enforce_admins: false,
  required_pull_request_reviews: { required_approving_review_count: 1, dismiss_stale_reviews: true,
    require_code_owner_reviews: false, require_last_push_approval: false, dismissal_restrictions: null, bypass_pull_request_allowances: null },
  restrictions: { users: ["owner"], teams: [], apps: [] },
  required_linear_history: false, allow_force_pushes: false, allow_deletions: false, block_creations: false,
  required_conversation_resolution: true, lock_branch: false, allow_fork_syncing: false };
test("protection verbs are registered; only the reads are reads", () => {
  for (const a of ["wf_branch_protection_get", "wf_ruleset_get", "wf_org_ruleset_get", "wf_ruleset_enforcement_set", "wf_org_ruleset_enforcement_set", "wf_ref_force_update", "wf_ruleset_update", "wf_org_ruleset_update", "wf_ruleset_create", "wf_org_ruleset_create"])
    assert.ok(WF_V1_ACTIONS.includes(a), a);
  for (const a of ["wf_branch_protection_get", "wf_ruleset_get", "wf_org_ruleset_get"]) assert.ok(WF_V1_READ_ACTIONS.includes(a), a);
  for (const a of ["wf_ruleset_enforcement_set", "wf_org_ruleset_enforcement_set", "wf_ref_force_update", "wf_ruleset_update", "wf_org_ruleset_update", "wf_ruleset_create", "wf_org_ruleset_create"]) assert.ok(!WF_V1_READ_ACTIONS.includes(a), a);
});
test("ruleset create args: name and enforcement required, groups closed", () => {
  assert.ok(validWfV1Args("wf_ruleset_create", { repo, name: "main protection", enforcement: "active" }));
  assert.ok(validWfV1Args("wf_org_ruleset_create", { repo, name: "org protection", enforcement: "evaluate", target: "tag", rules: [{ type: "deletion" }] }));
  assert.ok(!validWfV1Args("wf_ruleset_create", { repo, name: "main protection" }));
  assert.ok(!validWfV1Args("wf_ruleset_create", { repo, enforcement: "active" }));
  assert.ok(!validWfV1Args("wf_ruleset_create", { repo, name: "x", enforcement: "active", ruleset_id: 42 }));
  assert.ok(validWfV1Response("wf_ruleset_create", { ruleset }, { repo, name: "main protection", enforcement: "active" }));
  assert.ok(!validWfV1Response("wf_ruleset_create", { ruleset }, { repo, name: "other", enforcement: "active" }));
  assert.ok(validWfV1Response("wf_org_ruleset_create", { ruleset: { ...ruleset, source_type: "Organization" } }, { repo, name: "main protection", enforcement: "active", target: "branch" }));
});
test("ruleset update args: at least one group, closed groups, partial carry", () => {
  const contexts = ["kit", "web", "kit-ios-tests", "android", "smoke", "ship-tooling", "gitleaks", "No env files",
    "apple (ContactLogoMacAppStore, platform=macOS, contactlogo-mac, SENTRY_DSN_MACOS, true)",
    "apple (ContactLogoMac, platform=macOS, contactlogo-mac, SENTRY_DSN_MACOS)",
    "apple (ContactLogoiOS, generic/platform=iOS Simulator, contactlogo, SENTRY_DSN)"];
  const rules = [{ type: "deletion" }, { type: "non_fast_forward" },
    { type: "pull_request", parameters: { required_approving_review_count: 0, required_review_thread_resolution: true, allowed_merge_methods: ["merge", "squash", "rebase"] } },
    { type: "required_status_checks", parameters: { required_status_checks: contexts.map((context) => ({ context })), strict_required_status_checks_policy: false, do_not_enforce_on_create: true } }];
  assert.ok(validWfV1Args("wf_ruleset_update", { repo, ruleset_id: 42, rules }));
  assert.ok(validWfV1Args("wf_ruleset_update", { repo, ruleset_id: 42, rules: [] }));
  assert.ok(validWfV1Args("wf_org_ruleset_update", { repo, ruleset_id: 42, name: "org protection" }));
  assert.ok(validWfV1Args("wf_ruleset_update", { repo, ruleset_id: 42, conditions: { ref_name: { include: ["~DEFAULT_BRANCH"], exclude: [] } }, bypass_actors: [] }));
  assert.ok(!validWfV1Args("wf_ruleset_update", { repo, ruleset_id: 42 }));
  assert.ok(!validWfV1Args("wf_org_ruleset_update", { repo, ruleset_id: 42 }));
  assert.ok(!validWfV1Args("wf_ruleset_update", { repo, ruleset_id: 42, rules, force: true }));
  assert.ok(!validWfV1Args("wf_ruleset_update", { repo, ruleset_id: 42, rules: [{ type: "pull_request", parameters: { bogus_key: 1 } }] }));
  assert.ok(!validWfV1Args("wf_ruleset_update", { repo, ruleset_id: 42, enforcement: "off" }));
});
test("args are closed: force update needs the rewrite intent and one ref kind", () => {
  assert.ok(validWfV1Args("wf_ref_force_update", { repo, branch: "scratch", sha, expected_sha: sha, rewrite: true }));
  assert.ok(validWfV1Args("wf_ref_force_update", { repo, tag: "v1", sha, expected_sha: sha, rewrite: true }));
  assert.ok(!validWfV1Args("wf_ref_force_update", { repo, branch: "scratch", sha, expected_sha: sha }));
  assert.ok(!validWfV1Args("wf_ref_force_update", { repo, branch: "scratch", sha, expected_sha: sha, rewrite: true, force: true }));
  assert.ok(validWfV1Args("wf_ruleset_enforcement_set", { repo, ruleset_id: 42, enforcement: "disabled", expected_enforcement: "active" }));
  assert.ok(!validWfV1Args("wf_ruleset_enforcement_set", { repo, ruleset_id: 42, enforcement: "off", expected_enforcement: "active" }));
  assert.ok(!validWfV1Args("wf_branch_protection_get", { repo }));
});
test("answers are shape-checked and bound to the call", () => {
  assert.ok(validWfV1Response("wf_branch_protection_get", { branch: "main", protection }, { repo, branch: "main" }));
  assert.ok(validWfV1Response("wf_branch_protection_get", { branch: "main", protection: null }, { repo, branch: "main" }));
  assert.ok(!validWfV1Response("wf_branch_protection_get", { branch: "main", protection }, { repo, branch: "other" }));
  assert.ok(!validWfV1Response("wf_branch_protection_get", { branch: "main", protection: { ...protection, token: "x" } }, { repo, branch: "main" }));
  assert.ok(validWfV1Response("wf_ruleset_get", { ruleset }, { repo, ruleset_id: 42 }));
  assert.ok(!validWfV1Response("wf_ruleset_get", { ruleset }, { repo, ruleset_id: 43 }));
  assert.ok(validWfV1Response("wf_ruleset_enforcement_set", { ruleset: { ...ruleset, enforcement: "disabled" } },
    { repo, ruleset_id: 42, enforcement: "disabled", expected_enforcement: "active" }));
  assert.ok(!validWfV1Response("wf_ruleset_enforcement_set", { ruleset },
    { repo, ruleset_id: 42, enforcement: "disabled", expected_enforcement: "active" }));
  assert.ok(validWfV1Response("wf_ref_force_update", { ref: "refs/heads/scratch", sha }, { repo, branch: "scratch", sha, expected_sha: "b".repeat(40), rewrite: true }));
  assert.ok(!validWfV1Response("wf_ref_force_update", { ref: "refs/tags/scratch", sha }, { repo, branch: "scratch", sha, expected_sha: "b".repeat(40), rewrite: true }));
  assert.ok(validWfV1Response("wf_ruleset_update", { ruleset: { ...ruleset, rules: [] } }, { repo, ruleset_id: 42, rules: [] }));
  assert.ok(!validWfV1Response("wf_ruleset_update", { ruleset }, { repo, ruleset_id: 42, rules: [] }));
  assert.ok(validWfV1Response("wf_ruleset_update", { ruleset: { ...ruleset, name: "renamed" } }, { repo, ruleset_id: 42, name: "renamed" }));
  assert.ok(!validWfV1Response("wf_ruleset_update", { ruleset }, { repo, ruleset_id: 42, name: "renamed" }));
  assert.ok(!validWfV1Response("wf_org_ruleset_update", { ruleset }, { repo, ruleset_id: 42, enforcement: "disabled" }));
  assert.ok(validWfV1Response("wf_org_ruleset_update", { ruleset: { ...ruleset, enforcement: "evaluate" } }, { repo, ruleset_id: 42, enforcement: "evaluate" }));
  // Sent groups bind the answer:  a returned ruleset that drops or changes a
  // sent bypass actor, condition or rule is not a success at the front.
  const sentRules = [{ type: "deletion" }, { type: "required_status_checks", parameters: { required_status_checks: [{ context: "kit" }, { context: "web" }] } }];
  const boundRuleset = { ...ruleset, rules: [{ type: "deletion", parameters: null },
    { type: "required_status_checks", parameters: { required_status_checks: [{ context: "kit", integration_id: null }, { context: "web", integration_id: null }], strict_required_status_checks_policy: false, do_not_enforce_on_create: false } }] };
  assert.ok(validWfV1Response("wf_ruleset_update", { ruleset: boundRuleset }, { repo, ruleset_id: 42, rules: sentRules }));
  assert.ok(!validWfV1Response("wf_ruleset_update", { ruleset }, { repo, ruleset_id: 42, rules: sentRules }));
  assert.ok(!validWfV1Response("wf_ruleset_update", { ruleset: boundRuleset }, { repo, ruleset_id: 42, bypass_actors: [{ actor_id: 7, actor_type: "Team", bypass_mode: "always" }] }));
  assert.ok(!validWfV1Response("wf_ruleset_create", { ruleset }, { repo, name: "main protection", enforcement: "active", conditions: { ref_name: { include: ["release/*"], exclude: [] } } }));
  assert.ok(validWfV1Response("wf_ruleset_create", { ruleset }, { repo, name: "main protection", enforcement: "active", conditions: { ref_name: { include: ["~DEFAULT_BRANCH"], exclude: [] } } }));
});
