import {z} from 'zod';
// Contract for the relay Actions policy verbs (git-relay/git_relay/actions_policies_verbs.py):
// list, read, create and delete on the repository Actions policies routes - the controls the
// Dec 13, 2026 public pull_request_target audit found missing. Answers are the verified
// projections the relay returns after the call: a create answer must show exactly the policy
// the caller asked for (one workflow file, the named events), and a delete answer must show
// the fenced policy it removed. Declaring a verb here grants no authority; the seat policy
// decides, and preparing a policy for approval never applies it.
const REPO = { type: 'string', pattern: '^(?!.*\\.\\.)[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$', description: 'owner/name' };
const obj = (required, properties) => ({ type: 'object', additionalProperties: false, required, properties });
const ID = { type: 'integer', minimum: 1, maximum: 9007199254740991 };
const BOOL = { type: 'boolean' };
const ENFORCEMENT = { type: 'string', enum: ['disabled', 'active', 'evaluate'] };
const NAME = { type: 'string', minLength: 1, maxLength: 255 };
// One exact workflow file: no glob, no ~ALL, no directory. This pattern is the create fence.
const WORKFLOW_PATH = { type: 'string', pattern: '^\\.github/workflows/[A-Za-z0-9][A-Za-z0-9._-]*\\.ya?ml$', description: 'exactly one workflow file, named in full' };
const EVENTS = ['branch_protection_rule', 'check_run', 'check_suite', 'create', 'delete', 'deployment', 'deployment_status', 'discussion', 'discussion_comment', 'fork', 'gollum', 'image_version', 'issue_comment', 'issues', 'label', 'merge_group', 'milestone', 'page_build', 'project', 'project_card', 'project_column', 'public', 'pull_request', 'pull_request_review', 'pull_request_review_comment', 'pull_request_target', 'push', 'registry_package', 'release', 'repository_dispatch', 'schedule', 'status', 'watch', 'workflow_call', 'workflow_dispatch', 'workflow_run'];
const ALLOWED_EVENTS = { type: 'array', minItems: 1, maxItems: EVENTS.length, items: { type: 'string', enum: EVENTS } };
export const ACTIONS_POLICIES_SPECS = {
  wf_actions_policies: ['List the repository Actions policies, its own and (unless has_parents is false) the inherited organization and enterprise ones, projected to the verified shape. An empty list is a definite answer: no policies apply. Every endpoint in this family documents Administration write, this read included.', obj(['repo'], { repo: REPO, has_parents: BOOL })],
  wf_actions_policy_get: ['Read one repository Actions policy in full: enforcement, workflow_path and repository conditions, and every rule with its parameters. A missing policy answers policy null. Administration write (the family documents write for its reads).', obj(['repo', 'policy_id'], { repo: REPO, policy_id: ID })],
  wf_actions_policy_create: ['Create one repository Actions policy allowing the named events for exactly one workflow file: the workflow_path condition is built from the single named file with an empty exclude list, so no call can widen a policy to a second file or to all workflows. Verified against a fresh read before the answer returns. Administration write. Creating a policy is applying it - it needs its own approval; preparing one never does.', obj(['repo', 'name', 'enforcement', 'workflow_path', 'allowed_events'], { repo: REPO, name: NAME, enforcement: ENFORCEMENT, workflow_path: WORKFLOW_PATH, allowed_events: ALLOWED_EVENTS })],
  wf_actions_policy_delete: ['Delete one repository Actions policy, fenced on expected_name and expected_enforcement read in the same run, and verified by a fresh read that must answer 404. A policy that is already absent answers deleted false and deletes nothing. Administration write.', obj(['repo', 'policy_id', 'expected_name', 'expected_enforcement'], { repo: REPO, policy_id: ID, expected_name: NAME, expected_enforcement: ENFORCEMENT })],
};
export const ACTIONS_POLICIES_READ_ACTIONS = ['wf_actions_policies', 'wf_actions_policy_get'];
export const isActionsPoliciesAction = (action) => Object.hasOwn(ACTIONS_POLICIES_SPECS, action);

const s = (n) => z.string().min(1).max(n);
const ns = (n) => z.string().max(n).nullable();
const pos = z.number().int().min(1).max(9007199254740991);
const nameConditions = z.object({
  include: z.array(s(1024)).max(100),
  exclude: z.array(s(1024)).max(100),
  protected: z.boolean().optional(),
}).strict();
const propertyRows = z.array(z.object({
  name: s(255),
  property_values: z.array(s(1024)).max(100),
  source: ns(64),
}).strict()).max(100).nullable();
const conditions = z.object({
  workflow_path: nameConditions.optional(),
  repository_name: nameConditions.optional(),
  organization_name: nameConditions.optional(),
  repository_id: z.object({ repository_ids: z.array(pos).max(100) }).strict().optional(),
  repository_property: z.object({ include: propertyRows, exclude: propertyRows }).strict().optional(),
}).strict().nullable();
const ACTOR_TYPES = ['User', 'Bot', 'Team', 'BusinessTeam', 'EnterpriseTeam', 'IntegrationInstallation', 'App', 'RepositoryRole'];
const rule = z.object({
  type: z.enum(['restrict_action_events', 'restrict_actions_actors', 'require_lockfile']),
  parameters: z.union([
    z.object({ allowed_events: z.array(z.enum(EVENTS)).min(1).max(EVENTS.length) }).strict(),
    z.object({ allowed_actors: z.array(z.object({ id: pos, type: z.enum(ACTOR_TYPES) }).strict()).max(100) }).strict(),
  ]).nullable(),
}).strict();
const policy = z.object({
  id: pos,
  name: s(255),
  target: z.literal('actions'),
  source_type: z.enum(['Repository', 'Organization', 'Enterprise']),
  source: s(255),
  enforcement: z.enum(['disabled', 'active', 'evaluate']),
  node_id: ns(200),
  conditions,
  rules: z.array(rule).max(100).nullable(),
  created_at: ns(64),
  updated_at: ns(64),
}).strict();
const SCHEMAS = {
  wf_actions_policies: z.object({ total_count: z.number().int().min(0).max(1000), policies: z.array(policy).max(1000) }).strict(),
  wf_actions_policy_get: z.object({ policy: policy.nullable() }).strict(),
  wf_actions_policy_create: z.object({ policy }).strict(),
  wf_actions_policy_delete: z.object({ policy: policy.nullable(), deleted: z.boolean() }).strict(),
};
const _sorted = (rows) => [...rows].sort();
export function validActionsPoliciesResponse(action, body, args) {
  const schema = SCHEMAS[action];
  if (!schema || !schema.safeParse(body).success) return false;
  if (action === 'wf_actions_policies') return body.policies.length === body.total_count;
  if (!args) return true;
  if (action === 'wf_actions_policy_get') return body.policy === null || body.policy.id === args.policy_id;
  if (action === 'wf_actions_policy_create') {
    const created = body.policy;
    if (created.source_type !== 'Repository' || created.name !== args.name || created.enforcement !== args.enforcement) return false;
    const condition = created.conditions?.workflow_path;
    if (!condition || JSON.stringify(condition.include) !== JSON.stringify([args.workflow_path])) return false;
    if (JSON.stringify(condition.exclude) !== JSON.stringify([])) return false;
    if (!created.rules || created.rules.length !== 1 || created.rules[0].type !== 'restrict_action_events') return false;
    const got = created.rules[0].parameters?.allowed_events;
    if (!Array.isArray(got)) return false;
    return JSON.stringify(_sorted(got)) === JSON.stringify(_sorted([...new Set(args.allowed_events)]));
  }
  if (action === 'wf_actions_policy_delete') {
    if (!body.deleted) return body.policy === null;
    return body.policy !== null && body.policy.id === args.policy_id
      && body.policy.name === args.expected_name && body.policy.enforcement === args.expected_enforcement;
  }
  return true;
}
