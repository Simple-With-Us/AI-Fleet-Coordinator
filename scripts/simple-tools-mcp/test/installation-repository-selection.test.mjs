import test from 'node:test';
import assert from 'node:assert/strict';
import { WF_V1_TOOLS, WF_V1_READ_ACTIONS, validWfV1Args, validWfV1Response } from '../src/gr-workflow-v1.js';

const action = 'wf_installation_repository_selection';
const repo = 'Example-Org/Fixture-Repo';
const receipt = { selection: { app_slug: 'swu-fixture', installation_id: 34,
  account: { id: 56, login: 'Example-Org' }, mode: 'selected',
  repository_visibility: 'not_enumerated', suspended: false } };

test('selection is a closed read without arbitrary App or installation selectors', () => {
  assert.ok(WF_V1_READ_ACTIONS.includes(action));
  assert.ok(WF_V1_TOOLS.some(tool => tool.name === `gr_${action}`));
  assert.ok(validWfV1Args(action, { repo }));
  for (const key of ['seat', 'organization', 'app_slug', 'installation_id', 'repository_ids', 'url']) {
    assert.equal(validWfV1Args(action, { repo, [key]: 'other' }), false);
  }
});

test('selection proof does not invent or disclose a repository list', () => {
  for (const mode of ['all', 'selected', 'unavailable']) {
    assert.ok(validWfV1Response(action, { selection: { ...receipt.selection, mode } }));
  }
  for (const change of [{ mode: 'other' }, { repository_visibility: 'complete' },
    { repositories: [] }, { count: 0 }, { token: 'fixture' }]) {
    assert.equal(validWfV1Response(action, { selection: { ...receipt.selection, ...change } }), false);
  }
});

test('selection receipt binds the account to the requested repository owner', () => {
  assert.ok(validWfV1Response(action, receipt, { repo }));
  assert.ok(validWfV1Response(action, receipt, { repo: 'example-org/fixture-repo' }));
  assert.equal(validWfV1Response(action, receipt, { repo: 'Other/Fixture-Repo' }), false);
});
