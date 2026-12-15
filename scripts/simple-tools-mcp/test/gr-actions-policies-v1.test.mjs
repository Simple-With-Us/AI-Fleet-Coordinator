import test from 'node:test';
import assert from 'node:assert/strict';
import {ACTIONS_POLICIES_SPECS, ACTIONS_POLICIES_READ_ACTIONS, validActionsPoliciesResponse as ok} from '../src/gr-actions-policies-v1.js';

const PATH = '.github/workflows/hold-guard.yml';
const policy = (over = {}) => ({
  id: 4242,
  name: 'Allow pull_request_target for hold-guard',
  target: 'actions',
  source_type: 'Repository',
  source: 'Simple-With-Us/AI-Fleet-Coordinator',
  enforcement: 'active',
  node_id: 'RUL_kwDOExample',
  conditions: { workflow_path: { include: [PATH], exclude: [] } },
  rules: [{ type: 'restrict_action_events', parameters: { allowed_events: ['pull_request_target', 'workflow_run'] } }],
  created_at: '2026-12-14T00:00:00Z',
  updated_at: '2026-12-14T00:00:00Z',
  ...over,
});
const createArgs = { repo: 'Simple-With-Us/AI-Fleet-Coordinator', name: 'Allow pull_request_target for hold-guard', enforcement: 'active', workflow_path: PATH, allowed_events: ['pull_request_target', 'workflow_run'] };

test('four verbs, two reads', () => {
  assert.equal(Object.keys(ACTIONS_POLICIES_SPECS).length, 4);
  assert.deepEqual(ACTIONS_POLICIES_READ_ACTIONS, ['wf_actions_policies', 'wf_actions_policy_get']);
});

test('the create spec fences the workflow path to one exact file', () => {
  const pattern = new RegExp(ACTIONS_POLICIES_SPECS.wf_actions_policy_create[1].properties.workflow_path.pattern);
  assert.ok(pattern.test(PATH));
  assert.ok(pattern.test('.github/workflows/labeler.yaml'));
  for (const bad of ['.github/workflows/*.yml', '~ALL', '.github/workflows/', 'hold-guard.yml', '.github/workflows/hold-guard.txt', '.github/workflows/a/b.yml']) {
    assert.ok(!pattern.test(bad), bad);
  }
});

test('list answers: an empty list is valid, counts must agree', () => {
  assert.ok(ok('wf_actions_policies', { total_count: 0, policies: [] }));
  assert.ok(ok('wf_actions_policies', { total_count: 1, policies: [policy({ conditions: null, rules: null })] }));
  assert.ok(!ok('wf_actions_policies', { total_count: 2, policies: [policy()] }));
  assert.ok(!ok('wf_actions_policies', { total_count: 1, policies: [policy({ enforcement: 'loud' })] }));
  assert.ok(!ok('wf_actions_policies', { total_count: 1, policies: [policy({ target: 'branch' })] }));
});

test('get answers: a missing policy is policy null, a present one must be the asked id', () => {
  assert.ok(ok('wf_actions_policy_get', { policy: null }, { repo: 'o/r', policy_id: 9 }));
  assert.ok(ok('wf_actions_policy_get', { policy: policy() }, { repo: 'o/r', policy_id: 4242 }));
  assert.ok(!ok('wf_actions_policy_get', { policy: policy() }, { repo: 'o/r', policy_id: 7 }));
  assert.ok(!ok('wf_actions_policy_get', { policy: policy({ rules: [{ type: 'restrict_action_events', parameters: { allowed_events: ['teleport'] } }] }) }));
});

test('create answers must show exactly what was created', () => {
  assert.ok(ok('wf_actions_policy_create', { policy: policy() }, createArgs));
  // Event order and duplicates in the ask do not matter; the set does.
  assert.ok(ok('wf_actions_policy_create', { policy: policy() }, { ...createArgs, allowed_events: ['workflow_run', 'pull_request_target', 'workflow_run'] }));
  assert.ok(!ok('wf_actions_policy_create', { policy: policy({ name: 'Other' }) }, createArgs));
  assert.ok(!ok('wf_actions_policy_create', { policy: policy({ enforcement: 'disabled' }) }, createArgs));
  assert.ok(!ok('wf_actions_policy_create', { policy: policy({ source_type: 'Organization' }) }, createArgs));
  const widened = policy();
  widened.conditions = { workflow_path: { include: [PATH, '.github/workflows/other.yml'], exclude: [] } };
  assert.ok(!ok('wf_actions_policy_create', { policy: widened }, createArgs));
  const fewer = policy();
  fewer.rules = [{ type: 'restrict_action_events', parameters: { allowed_events: ['pull_request_target'] } }];
  assert.ok(!ok('wf_actions_policy_create', { policy: fewer }, createArgs));
  const extra = policy();
  extra.rules = [...extra.rules, { type: 'require_lockfile', parameters: null }];
  assert.ok(!ok('wf_actions_policy_create', { policy: extra }, createArgs));
});

test('delete answers: deleted shows the fenced policy, absent shows policy null', () => {
  const args = { repo: 'o/r', policy_id: 4242, expected_name: 'Allow pull_request_target for hold-guard', expected_enforcement: 'active' };
  assert.ok(ok('wf_actions_policy_delete', { policy: policy(), deleted: true }, args));
  assert.ok(ok('wf_actions_policy_delete', { policy: null, deleted: false }, args));
  assert.ok(!ok('wf_actions_policy_delete', { policy: policy({ name: 'Other' }), deleted: true }, args));
  assert.ok(!ok('wf_actions_policy_delete', { policy: policy(), deleted: false }, args));
  assert.ok(!ok('wf_actions_policy_delete', { policy: null, deleted: true }, args));
});
