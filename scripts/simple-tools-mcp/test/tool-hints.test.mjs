import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ADDITIVE_WRITE_TOOLS, withToolHints } from '../src/tool-hints.js';
import { HOSTED_TOOL_LIST, HOSTED_TOOLS_BY_NAME, HOSTED_READ_TOOLS, HOSTED_WRITE_TOOLS } from '../src/hosted-tools.js';
import { toolListFor } from '../src/delegated-identities.js';

const assertHinted = (tool) => {
  assert.equal(typeof tool.annotations?.readOnlyHint, 'boolean', tool.name);
  assert.equal(typeof tool.annotations?.destructiveHint, 'boolean', tool.name);
  assert.equal(typeof tool.annotations?.openWorldHint, 'boolean', tool.name);
  // whatsapp_read sits in the read set for its OAuth scope, and it does change state:  what it
  // returns is marked seen, and an acknowledgement erases the text a day later.
  const reads = HOSTED_READ_TOOLS.has(tool.name) && tool.name !== 'whatsapp_read';
  assert.equal(tool.annotations.readOnlyHint, reads, tool.name);
  if (tool.annotations.readOnlyHint) assert.equal(tool.annotations.destructiveHint, false, tool.name);
};

test('every hosted tool states its hints and readOnlyHint follows the read set', () => {
  for (const tool of HOSTED_TOOL_LIST) assertHinted(tool);
});

test('the served list, with identities, guide and catalog, keeps the hints', () => {
  const { list } = toolListFor('CLAUDE', { grWorkflowEnabled: true, grTypedEnabled: true });
  for (const name of ['identities', 'guide', 'catalog']) assert.ok(list.some((t) => t.name === name), name);
  for (const tool of list) assertHinted(tool);
});

test('every additive allowlist name is a served write marked not destructive', () => {
  for (const name of ADDITIVE_WRITE_TOOLS) {
    assert.ok(HOSTED_TOOLS_BY_NAME[name], name);
    assert.ok(HOSTED_WRITE_TOOLS.has(name), name);
    assert.equal(HOSTED_TOOLS_BY_NAME[name].annotations.destructiveHint, false, name);
  }
});

test('dangerous GitHub tools are destructive', () => {
  for (const name of ['gr_wf_branch_create', 'gr_wf_repo_delete', 'gr_wf_ref_force_update', 'gr_merge_pr', 'gr_wf_secret_put_repo_actions', 'gr_workflow_dispatch']) {
    assert.equal(HOSTED_TOOLS_BY_NAME[name]?.annotations.destructiveHint, true, name);
    assert.equal(HOSTED_TOOLS_BY_NAME[name].annotations.openWorldHint, true, name);
  }
});

test('declared values are kept and only missing ones are filled', () => {
  const declared = { readOnlyHint: false, destructiveHint: true, idempotentHint: true, openWorldHint: false };
  assert.deepEqual(withToolHints({ name: 'gr_comment_pr', annotations: declared }, new Set()).annotations, declared);
  assert.deepEqual(withToolHints({ name: 'x', annotations: { destructiveHint: false } }, new Set()).annotations,
    { readOnlyHint: false, destructiveHint: false, openWorldHint: true });
  assert.deepEqual(withToolHints({ name: 'gr_new_write' }, new Set()).annotations,
    { readOnlyHint: false, destructiveHint: true, openWorldHint: true });
});
