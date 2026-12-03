import test from 'node:test';
import assert from 'node:assert/strict';
import {ACTIONS_SETTINGS_SPECS, validActionsSettingsResponse as ok} from '../src/gr-actions-settings-v1.js';
test('fourteen verbs, seven reads', () => {
  assert.equal(Object.keys(ACTIONS_SETTINGS_SPECS).length, 14);
});
test('get answers must match the documented projection exactly', () => {
  assert.ok(ok('wf_actions_permissions_get', { permissions: { enabled: true, allowed_actions: null, sha_pinning_required: false } }));
  assert.ok(!ok('wf_actions_permissions_get', { permissions: { enabled: true, allowed_actions: 'all' } }));
  assert.ok(!ok('wf_actions_access_get', { access: { access_level: 'public' } }));
  assert.ok(!ok('wf_actions_retention_get', { retention: { days: 500, maximum_allowed_days: 90 } }));
  assert.ok(!ok('wf_actions_access_get', { access: { access_level: 'none' }, extra: 1 }));
});
test('set answers must show what the caller asked for', () => {
  const body = { fork_workflows: { run_workflows_from_fork_pull_requests: true, send_write_tokens_to_workflows: false, send_secrets_and_variables: false, require_approval_for_fork_pr_workflows: true } };
  assert.ok(ok('wf_actions_fork_workflows_set', body, { repo: 'o/r', send_secrets_and_variables: false }));
  assert.ok(!ok('wf_actions_fork_workflows_set', body, { repo: 'o/r', send_secrets_and_variables: true }));
  const sel = { selected_actions: { github_owned_allowed: true, verified_allowed: false, patterns_allowed: ['a/b@*'] } };
  assert.ok(ok('wf_actions_selected_actions_set', sel, { repo: 'o/r', patterns_allowed: ['a/b@*'] }));
  assert.ok(!ok('wf_actions_selected_actions_set', sel, { repo: 'o/r', patterns_allowed: ['a/c@*'] }));
});
