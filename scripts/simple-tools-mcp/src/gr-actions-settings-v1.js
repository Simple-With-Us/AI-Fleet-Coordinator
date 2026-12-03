import {z} from 'zod';
// Contract for the relay Actions settings verbs (git-relay/git_relay/actions_settings_verbs.py).
// Only named fields are sent; the relay pre-reads, sends, then post-reads. Answers are the
// verified projections the relay returns after the call: a set answer must show every field the
// caller asked for. Declaring a verb here grants no authority; the seat policy decides.
const REPO = { type: 'string', pattern: '^(?!.*\\.\\.)[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$', description: 'owner/name' };
const obj = (required, properties) => ({ type: 'object', additionalProperties: false, required, properties });
const BOOL = { type: 'boolean' };
const DAYS = { type: 'integer', minimum: 0, maximum: 400 };
const ALLOWED_ACTIONS = ['all', 'local_only', 'selected'];
const ACCESS_LEVELS = ['none', 'user', 'organization'];
const APPROVAL_POLICIES = ['first_time_contributors_new_to_github', 'first_time_contributors', 'all_external_contributors'];
const WORKFLOW_PERMISSIONS = ['read', 'write'];
const PATTERN = '^[!-~]{1,200}$';
const FORK_KEYS = ['run_workflows_from_fork_pull_requests', 'send_write_tokens_to_workflows', 'send_secrets_and_variables', 'require_approval_for_fork_pr_workflows'];
const get = (what) => [`Read the repository ${what}. Administration read.`, obj(['repo'], { repo: REPO })];
export const ACTIONS_SETTINGS_SPECS = {
  wf_actions_permissions_get: get('Actions permissions: enabled, allowed_actions (null while Actions is disabled), sha_pinning_required'),
  wf_actions_permissions_set: ['Set named repository Actions permissions only (enabled, allowed_actions, sha_pinning_required). Omitted fields are preserved and verified unchanged by a fresh read. Administration write.', obj(['repo'], { repo: REPO, enabled: BOOL, allowed_actions: { type: 'string', enum: ALLOWED_ACTIONS }, sha_pinning_required: BOOL })],
  wf_actions_access_get: get('access level for workflows in other repositories (none, user, organization)'),
  wf_actions_access_set: ['Set the access level for workflows outside this repository. Verified by a fresh read. Administration write.', obj(['repo', 'access_level'], { repo: REPO, access_level: { type: 'string', enum: ACCESS_LEVELS } })],
  wf_actions_retention_get: get('artifact and log retention days and the maximum the organization allows'),
  wf_actions_retention_set: ['Set artifact and log retention days (0 to 400); refused when above the upstream maximum_allowed_days. Verified by a fresh read. Administration write.', obj(['repo', 'days'], { repo: REPO, days: DAYS })],
  wf_actions_fork_approval_get: get('approval policy for pull request workflows from outside contributors'),
  wf_actions_fork_approval_set: ['Set the approval policy for pull request workflows from outside contributors. Verified by a fresh read. Administration write.', obj(['repo', 'approval_policy'], { repo: REPO, approval_policy: { type: 'string', enum: APPROVAL_POLICIES } })],
  wf_actions_fork_workflows_get: get('fork pull request workflow settings for a private repository'),
  wf_actions_fork_workflows_set: ['Set named private-fork pull request workflow settings only. Omitted fields are preserved and verified unchanged. Administration write.', obj(['repo'], { repo: REPO, ...Object.fromEntries(FORK_KEYS.map((k) => [k, BOOL])) })],
  wf_actions_selected_actions_get: get('selected-actions allow list (GitHub-owned, verified creators, patterns)'),
  wf_actions_selected_actions_set: ['Set named selected-actions allow list fields. Refused with no change unless the repository allowed_actions policy is selected; it never flips the policy. Administration write.', obj(['repo'], { repo: REPO, github_owned_allowed: BOOL, verified_allowed: BOOL, patterns_allowed: { type: 'array', maxItems: 1000, items: { type: "string", minLength: 1, maxLength: 200 } } })],
  wf_actions_workflow_permissions_get: get('default workflow token permissions and whether workflows may approve pull request reviews'),
  wf_actions_workflow_permissions_set: ['Set named default workflow token permissions fields. An organization policy refusal is reported as is. Administration write.', obj(['repo'], { repo: REPO, default_workflow_permissions: { type: 'string', enum: WORKFLOW_PERMISSIONS }, can_approve_pull_request_reviews: BOOL })],
};
export const ACTIONS_SETTINGS_READ_ACTIONS = Object.keys(ACTIONS_SETTINGS_SPECS).filter((a) => a.endsWith('_get'));
export const isActionsSettingsAction = (action) => Object.hasOwn(ACTIONS_SETTINGS_SPECS, action);

const permissions = z.object({ enabled: z.boolean(), allowed_actions: z.enum(ALLOWED_ACTIONS).nullable(), sha_pinning_required: z.boolean() }).strict();
const access = z.object({ access_level: z.enum(ACCESS_LEVELS) }).strict();
const days = z.number().int().min(0).max(400);
const retention = z.object({ days, maximum_allowed_days: days }).strict();
const approval = z.object({ approval_policy: z.enum(APPROVAL_POLICIES) }).strict();
const forkWorkflows = z.object(Object.fromEntries(FORK_KEYS.map((k) => [k, z.boolean()]))).strict();
const selected = z.object({ github_owned_allowed: z.boolean(), verified_allowed: z.boolean(), patterns_allowed: z.array(z.string().regex(new RegExp(PATTERN))).max(1000) }).strict();
const workflowPermissions = z.object({ default_workflow_permissions: z.enum(WORKFLOW_PERMISSIONS), can_approve_pull_request_reviews: z.boolean() }).strict();
const KEY = {
  wf_actions_permissions: ['permissions', permissions], wf_actions_access: ['access', access], wf_actions_retention: ['retention', retention],
  wf_actions_fork_approval: ['approval', approval], wf_actions_fork_workflows: ['fork_workflows', forkWorkflows],
  wf_actions_selected_actions: ['selected_actions', selected], wf_actions_workflow_permissions: ['workflow_permissions', workflowPermissions],
};
export function validActionsSettingsResponse(action, body, args) {
  const family = action.replace(/_(get|set)$/, '');
  const entry = KEY[family];
  if (!entry || !isActionsSettingsAction(action)) return false;
  const [key, schema] = entry;
  if (!z.object({ [key]: schema }).strict().safeParse(body).success) return false;
  if (action.endsWith('_set') && args) {
    // a set answer must show what the caller asked for
    for (const name of Object.keys(args)) {
      if (name === 'repo') continue;
      const want = args[name], got = body[key][name];
      if (Array.isArray(want) ? JSON.stringify(got) !== JSON.stringify(want) : got !== want) return false;
    }
  }
  return true;
}
