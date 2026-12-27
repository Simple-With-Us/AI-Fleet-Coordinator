// MCP tool annotations (AFC-1085).  A client reads a missing hint as "destructive write", so every
// served tool states both.  A value the tool already declares is kept.

// Writes that only add:  they remove and overwrite nothing.  A write that is not listed here (or
// that declares nothing itself) is marked destructive, so when unsure, leave it off.
//
// Known and accepted:  a comment or a new pull request can start a bot or CI (@kody, @pr-autofix,
// auto-merge).  That is the fleet's ordinary way of working, and the cloud hook approves the same
// calls (plugins/fleet-cloud/hooks/cloud_session.py).  Creating a branch is left off:  one that
// holds a workflow edit runs it with the repository's secrets.
export const ADDITIVE_WRITE_TOOLS = Object.freeze(new Set([
  "letter_request",
  "peer_actions_log",
  "secret_consumers_log",
  "gr_open_pr",
  "gr_comment_pr",
  "gr_reply_thread",
  "gr_wf_issue_create",
  "gr_wf_issue_comment",
  "gr_wf_commit_comment_create",
  "gr_wf_review_comment_reply",
  "gr_wf_review_inline",
  "gr_wf_review_requests_add",
  "gr_wf_review_requests_rerequest",
  "gr_wf_reviewers_request",
  "gr_wf_assignees_add",
  "gr_wf_labels_add",
  "gr_wf_label_create",
  "gr_wf_milestone_create",
  "gr_wf_issue_dependency_add",
  "gr_wf_git_blob_create",
  "gr_wf_git_tree_create",
  "gr_wf_git_commit_create",
  "gr_wf_release_asset_upload",
  "gr_wf_release_asset_upload_binary",
]));

export function withToolHints(tool, readTools) {
  const read = readTools.has(tool.name);
  const annotations = {
    readOnlyHint: read,
    destructiveHint: !read && !ADDITIVE_WRITE_TOOLS.has(tool.name),
    // Only GitHub tools reach here without a declaration;  the protocol's own default is true.
    openWorldHint: true,
    ...tool.annotations,
  };
  return { ...tool, annotations };
}
