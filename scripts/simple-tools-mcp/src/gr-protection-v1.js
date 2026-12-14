import {z} from 'zod';
// Contract for the relay protection verbs (git-relay/git_relay/protection_verbs.py):
// classic branch protection read, full ruleset reads, ruleset enforcement sets,
// partial ruleset updates and the fenced force update for rewritten refs.
// Answers are the verified projections
// the relay returns after the call; an enforcement set answer must show the
// enforcement the caller asked for, and a force update must name the exact ref.
const REPO = { type: 'string', pattern: '^(?!.*\\.\\.)[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$', description: 'owner/name; org-level verbs use its owner as the organization' };
const REF = { type: 'string', maxLength: 200, pattern: '^(?![/-])(?!.*[.][.])(?!.*(?:/|[.]lock)$)[A-Za-z0-9._/-]+$' };
const SHA = { type: 'string', pattern: '^[0-9a-f]{40}$' };
const ID = { type: 'integer', minimum: 1, maximum: 9007199254740991 };
const ENFORCEMENT = { type: 'string', enum: ['disabled', 'active', 'evaluate'] };
const obj = (required, properties) => ({ type: 'object', additionalProperties: false, required, properties });
const BOOL = { type: 'boolean' };
const STR = (maxLength) => ({ type: 'string', maxLength });
const INT = (minimum, maximum) => ({ type: 'integer', minimum, maximum });
const LIST = (items, maxItems = 100) => ({ type: 'array', maxItems, items });
const TARGET = { type: 'string', enum: ['branch', 'tag', 'push'] };
const ACTOR = obj(['actor_type', 'bypass_mode'], { actor_id: ID, actor_type: { type: 'string', enum: ['RepositoryRole', 'Team', 'Integration', 'OrganizationAdmin', 'DeployKey'] }, bypass_mode: { type: 'string', enum: ['always', 'exempt', 'pull_request'] } });
const NAME_CONDITIONS = obj([], { include: LIST(STR(1024)), exclude: LIST(STR(1024)) });
const CONDITIONS = obj([], {
  ref_name: NAME_CONDITIONS,
  repository_name: obj([], { include: LIST(STR(1024)), exclude: LIST(STR(1024)), protected: BOOL }),
  repository_id: obj([], { repository_ids: LIST(ID, 1000) }),
});
// The rule-parameter keys the relay's read projection can verify, in one
// closed union object:  a parameter the projection cannot carry (for example
// a pull_request required_reviewers entry, whose reviewer object sits below
// the front's input depth bound) is not sendable through this front;  the
// relay refuses any parameter key outside its verifiable set before writing.
// Parameterless rules omit the parameters key entirely.
const RULE_PARAMETERS = obj([], {
  update_allows_fetch_and_merge: BOOL,
  dismiss_stale_reviews_on_push: BOOL, require_code_owner_review: BOOL, require_last_push_approval: BOOL,
  required_review_thread_resolution: BOOL, required_approving_review_count: INT(0, 6),
  allowed_merge_methods: LIST({ type: 'string', enum: ['merge', 'squash', 'rebase'] }, 3),
  required_status_checks: LIST(obj(['context'], { context: { type: 'string', minLength: 1, maxLength: 255 }, integration_id: ID })),
  strict_required_status_checks_policy: BOOL, do_not_enforce_on_create: BOOL,
  name: STR(255), negate: BOOL, operator: { type: 'string', enum: ['starts_with', 'ends_with', 'contains', 'regex', 'equal'] }, pattern: STR(1024),
  required_deployment_environments: LIST(STR(255)),
  check_response_timeout_minutes: INT(0, 100000), max_entries_to_build: INT(0, 100000), max_entries_to_merge: INT(0, 100000),
  min_entries_to_merge: INT(0, 100000), min_entries_to_merge_wait_minutes: INT(0, 100000),
  grouping_strategy: { type: 'string', enum: ['ALLGREEN', 'HEADGREEN'] }, merge_method: { type: 'string', enum: ['merge', 'squash', 'rebase'] },
  workflows: LIST(obj(['path'], { path: STR(1024), repository_id: ID })),
  code_scanning_tools: LIST(obj(['tool'], { tool: STR(100), security_alerts_threshold: STR(50), alerts_threshold: STR(50) })),
  review_on_push: BOOL, review_draft_pull_requests: BOOL,
  restricted_file_paths: LIST(STR(1024)), restricted_file_extensions: LIST(STR(255)),
  max_file_path_length: INT(1, 100000), max_file_size: INT(1, 1000000000),
});
const RULE = obj(['type'], { type: { type: 'string', pattern: '^[a-z][a-z0-9_]{0,63}$' }, parameters: RULE_PARAMETERS });
const UPDATE_GROUPS = {
  name: { type: 'string', minLength: 1, maxLength: 255 }, enforcement: ENFORCEMENT, target: TARGET,
  bypass_actors: LIST(ACTOR), conditions: CONDITIONS, rules: LIST(RULE),
};
export const PROTECTION_SPECS = {
  wf_branch_protection_get: ['Read one branch\'s classic branch protection in full (required status checks, enforce_admins, pull request review requirements, push restrictions, and the toggle flags including allow_force_pushes). An unprotected branch answers protection null. Administration read.', obj(['repo', 'branch'], { repo: REPO, branch: REF })],
  wf_ruleset_get: ['Read one repository ruleset in full: enforcement, ref-name and repository conditions, bypass actors, and every rule with its parameters. Administration read.', obj(['repo', 'ruleset_id'], { repo: REPO, ruleset_id: ID })],
  wf_org_ruleset_get: ['Read one organization ruleset in full: enforcement, conditions, bypass actors, and every rule with its parameters. The organization is the owner of the repo argument. Organization Administration read.', obj(['repo', 'ruleset_id'], { repo: REPO, ruleset_id: ID })],
  wf_ruleset_enforcement_set: ['Set one repository ruleset\'s enforcement (disabled, active or evaluate), fenced on expected_enforcement and verified by a fresh read; the ruleset\'s other groups are carried unchanged. Administration write.', obj(['repo', 'ruleset_id', 'enforcement', 'expected_enforcement'], { repo: REPO, ruleset_id: ID, enforcement: ENFORCEMENT, expected_enforcement: ENFORCEMENT })],
  wf_org_ruleset_enforcement_set: ['Set one organization ruleset\'s enforcement (disabled, active or evaluate), fenced on expected_enforcement and verified by a fresh read; the ruleset\'s other groups are carried unchanged. The organization is the owner of the repo argument. The write mints the fixed Organization Administration pair through the namespace mint route, as create_repo does.', obj(['repo', 'ruleset_id', 'enforcement', 'expected_enforcement'], { repo: REPO, ruleset_id: ID, enforcement: ENFORCEMENT, expected_enforcement: ENFORCEMENT })],
  wf_ref_force_update: ['Force-move one branch or tag to a rewritten history: exactly one of branch or tag, the new sha, the expected_sha fence on the ref\'s current target, and rewrite must be true. Unlike wf_branch_update this may move the default branch; GitHub\'s own protections still apply. Expected SHA pre-read is not an atomic ref lock. Contents write.', obj(['repo', 'sha', 'expected_sha', 'rewrite'], { repo: REPO, branch: REF, tag: REF, sha: SHA, expected_sha: SHA, rewrite: { type: 'boolean' } })],
  wf_ruleset_create: ['Create one repository ruleset: name and enforcement (disabled, active or evaluate) are required; target (branch, tag or push), bypass_actors, conditions and rules are optional and only the sent groups are transmitted. Parameterless rules omit parameters. The created ruleset is verified against a fresh read in documented-defaults form. Administration write.', obj(['repo', 'name', 'enforcement'], { repo: REPO, ...UPDATE_GROUPS })],
  wf_org_ruleset_create: ['Create one organization ruleset: name and enforcement (disabled, active or evaluate) are required; target (branch, tag or push), bypass_actors, conditions and rules are optional and only the sent groups are transmitted. Parameterless rules omit parameters. The created ruleset is verified against a fresh read in documented-defaults form. The organization is the owner of the repo argument. The write mints the fixed Organization Administration pair through the namespace mint route, as create_repo does.', obj(['repo', 'name', 'enforcement'], { repo: REPO, ...UPDATE_GROUPS })],
  wf_ruleset_update: ['Partially update one repository ruleset: at least one group (name, enforcement, target, bypass_actors, conditions, rules) must be sent; omitted groups are never transmitted, so they cannot silently clear a protection, while an explicit empty rules array clears the rules. Parameterless rules omit parameters. Sent groups are verified against a fresh read in documented-defaults form, and unsent groups must still match the pre-read. Administration write.', obj(['repo', 'ruleset_id'], { repo: REPO, ruleset_id: ID, ...UPDATE_GROUPS })],
  wf_org_ruleset_update: ['Partially update one organization ruleset: at least one group (name, enforcement, target, bypass_actors, conditions, rules) must be sent; omitted groups are never transmitted, so they cannot silently clear a protection, while an explicit empty rules array clears the rules. Parameterless rules omit parameters. Sent groups are verified against a fresh read in documented-defaults form, and unsent groups must still match the pre-read. The organization is the owner of the repo argument. The write mints the fixed Organization Administration pair through the namespace mint route, as create_repo does.', obj(['repo', 'ruleset_id'], { repo: REPO, ruleset_id: ID, ...UPDATE_GROUPS })],
};
export const RULESET_UPDATE_GROUPS = ['name', 'enforcement', 'target', 'bypass_actors', 'conditions', 'rules'];
export const rulesetUpdateArgsOk = (action, args) => !['wf_ruleset_update', 'wf_org_ruleset_update'].includes(action)
  || RULESET_UPDATE_GROUPS.some((group) => Object.hasOwn(args, group));
export const PROTECTION_READ_ACTIONS = ['wf_branch_protection_get', 'wf_ruleset_get', 'wf_org_ruleset_get'];
export const isProtectionAction = (action) => Object.hasOwn(PROTECTION_SPECS, action);

const s = (n) => z.string().max(n);
const ns = (n) => z.string().max(n).nullable();
const pos = z.number().int().positive().max(Number.MAX_SAFE_INTEGER);
const nameList = z.array(z.string().regex(/^[A-Za-z0-9_-]{1,100}(?:\[bot\])?$/)).max(100).nullable();
const actorGroups = z.object({ users: nameList, teams: nameList, apps: nameList }).strict().nullable();
const protection = z.object({
  required_status_checks: z.object({
    strict: z.boolean(),
    contexts: z.array(s(255)).max(100),
    checks: z.array(z.object({ context: s(255), app_id: z.number().int().min(-1).max(Number.MAX_SAFE_INTEGER).nullable() }).strict()).max(100).nullable(),
  }).strict().nullable(),
  enforce_admins: z.boolean(),
  required_pull_request_reviews: z.object({
    required_approving_review_count: z.number().int().min(0).max(6),
    dismiss_stale_reviews: z.boolean(),
    require_code_owner_reviews: z.boolean(),
    require_last_push_approval: z.boolean(),
    dismissal_restrictions: actorGroups,
    bypass_pull_request_allowances: actorGroups,
  }).strict().nullable(),
  restrictions: actorGroups,
  required_linear_history: z.boolean(),
  allow_force_pushes: z.boolean(),
  allow_deletions: z.boolean(),
  block_creations: z.boolean(),
  required_conversation_resolution: z.boolean(),
  lock_branch: z.boolean(),
  allow_fork_syncing: z.boolean(),
}).strict();
const nameConditions = z.object({ include: z.array(s(1024)).max(100), exclude: z.array(s(1024)).max(100) }).strict();
const conditions = z.object({
  ref_name: nameConditions.nullable(),
  repository_name: nameConditions.extend({ protected: z.boolean().nullable() }).nullable(),
  repository_id: z.object({ repository_ids: z.array(pos).max(1000) }).strict().nullable(),
}).strict().nullable();
const ruleset = z.object({
  id: pos,
  name: s(255),
  target: z.enum(['branch', 'tag', 'push']),
  source_type: z.enum(['Repository', 'Organization']),
  source: s(255),
  enforcement: z.enum(['disabled', 'active', 'evaluate']),
  node_id: ns(200),
  current_user_can_bypass: z.enum(['always', 'never', 'pull_request_only']).nullable(),
  conditions,
  bypass_actors: z.array(z.object({
    actor_id: pos.nullable(),
    actor_type: z.enum(['RepositoryRole', 'Team', 'Integration', 'OrganizationAdmin', 'DeployKey']),
    bypass_mode: z.enum(['always', 'exempt', 'pull_request']),
  }).strict()).max(100),
  rules: z.array(z.object({ type: s(60), parameters: z.record(z.string().max(100), z.unknown()).nullable() }).strict()).max(100),
  created_at: ns(64),
  updated_at: ns(64),
}).strict();
const SCHEMAS = {
  wf_branch_protection_get: z.object({ branch: s(200), protection: protection.nullable() }).strict(),
  wf_ruleset_get: z.object({ ruleset }).strict(),
  wf_org_ruleset_get: z.object({ ruleset }).strict(),
  wf_ruleset_enforcement_set: z.object({ ruleset }).strict(),
  wf_org_ruleset_enforcement_set: z.object({ ruleset }).strict(),
  wf_ruleset_update: z.object({ ruleset }).strict(),
  wf_org_ruleset_update: z.object({ ruleset }).strict(),
  wf_ruleset_create: z.object({ ruleset }).strict(),
  wf_org_ruleset_create: z.object({ ruleset }).strict(),
  wf_ref_force_update: z.object({ ref: s(500), sha: z.string().regex(/^[0-9a-f]{40}$/) }).strict(),
};
// Rule parameters are projected per type by the relay; the front bounds their
// encoded size instead of re-declaring every rule type's parameter shape.
const boundedParameters = (body) => !body.ruleset || body.ruleset.rules.every((rule) => {
  if (rule.parameters === null) return true;
  try { return JSON.stringify(rule.parameters).length <= 65536; } catch { return false; }
});
// Sent-group binding for create and update answers:  every group the caller
// sent must be visible in the returned ruleset, compared in the
// documented-defaults form.  Rule parameters compare per sent key (the
// relay's projection returns the full parameter set, so an unsent key is
// not the front's to judge;  the relay verifies the full list server-side).
const _actorForm = (a) => JSON.stringify({ actor_id: a.actor_id ?? null, actor_type: a.actor_type, bypass_mode: a.bypass_mode });
const _actorsMatch = (sent, got) => Array.isArray(got)
  && sent.map(_actorForm).sort().join('\n') === got.map(_actorForm).sort().join('\n');
const _conditionsMatch = (sent, got) => Object.entries(sent).every(([key, value]) => {
  const theirs = got?.[key];
  if (theirs === null || theirs === undefined) return false;
  if (key === 'repository_id') return JSON.stringify(theirs.repository_ids) === JSON.stringify(value.repository_ids);
  if (JSON.stringify(theirs.include) !== JSON.stringify(value.include)) return false;
  if (JSON.stringify(theirs.exclude) !== JSON.stringify(value.exclude)) return false;
  if (key === 'repository_name') return (theirs.protected ?? null) === (value.protected ?? null);
  return true;
});
const _paramValueMatch = (type, key, want, got) => {
  if (type === 'required_status_checks' && key === 'required_status_checks') {
    return Array.isArray(got) && want.length === got.length && want.every((row, i) =>
      row.context === got[i].context && (row.integration_id ?? null) === (got[i].integration_id ?? null));
  }
  if (type === 'required_status_checks' && (key === 'strict_required_status_checks_policy' || key === 'do_not_enforce_on_create')) return (got ?? false) === want;
  if (type === 'update' && key === 'update_allows_fetch_and_merge') return (got ?? false) === want;
  if (key === 'negate') return (got ?? false) === want;
  return JSON.stringify(got) === JSON.stringify(want);
};
const _rulesMatch = (sent, got) => Array.isArray(got) && sent.length === got.length && sent.every((rule, i) => {
  if (rule.type !== got[i].type) return false;
  if (rule.parameters === undefined) return got[i].parameters === null;
  if (got[i].parameters === null || typeof got[i].parameters !== 'object') return false;
  return Object.entries(rule.parameters).every(([key, want]) => _paramValueMatch(rule.type, key, want, got[i].parameters[key]));
});
const _sentGroupsMatch = (args, ruleset) => {
  if (args.bypass_actors !== undefined && !_actorsMatch(args.bypass_actors, ruleset.bypass_actors)) return false;
  if (args.conditions !== undefined && !_conditionsMatch(args.conditions, ruleset.conditions)) return false;
  if (args.rules !== undefined && !_rulesMatch(args.rules, ruleset.rules)) return false;
  return true;
};
export function validProtectionResponse(action, body, args) {
  const schema = SCHEMAS[action];
  if (!schema || !schema.safeParse(body).success) return false;
  if (!boundedParameters(body)) return false;
  if (!args) return true;
  if (action === 'wf_branch_protection_get') return body.branch === args.branch;
  if (action === 'wf_ref_force_update') {
    const want = args.branch ? `refs/heads/${args.branch}` : `refs/tags/${args.tag}`;
    return body.ref === want && body.sha === args.sha;
  }
  if (action === 'wf_ruleset_create' || action === 'wf_org_ruleset_create') {
    if (body.ruleset.name !== args.name || body.ruleset.enforcement !== args.enforcement) return false;
    if (args.target !== undefined && body.ruleset.target !== args.target) return false;
    return _sentGroupsMatch(args, body.ruleset);
  }
  if (body.ruleset.id !== args.ruleset_id) return false;
  if (action.endsWith('_enforcement_set')) return body.ruleset.enforcement === args.enforcement;
  if (action === 'wf_ruleset_update' || action === 'wf_org_ruleset_update') {
    if (args.name !== undefined && body.ruleset.name !== args.name) return false;
    if (args.enforcement !== undefined && body.ruleset.enforcement !== args.enforcement) return false;
    if (args.target !== undefined && body.ruleset.target !== args.target) return false;
    return _sentGroupsMatch(args, body.ruleset);
  }
  return true;
}
