// Why did git-relay refuse?  A closed, allowlisted `reason` for a relay 4xx.
//
// A relay refusal used to reach the caller as a bare relay_refused (or, on the
// workflow path, the flat workflow_request_refused), so Echo and Wise could
// not tell a seat-policy denial from a GitHub merge block or a head-fence
// mismatch (AFC-623, Nov 5-6 2026).  The relay already knows the cause and
// records it in its audit row:  `denied` for a seat-policy refusal,
// `bad_request` with a fixed reason string, `github_terminal` with GitHub's
// own status.  This module maps ONLY those exact, fixed relay strings (and the
// numeric github_status) to a small closed vocabulary.
//
// Rules (the same ones the credential_scan marker follows):
//  - the relay's prose is never reflected:  a string that is not matched
//    exactly (or by an anchored, bounded pattern) yields null, and the caller
//    keeps the flat answer it had before;
//  - the result is a member of REFUSAL_REASONS or null, nothing else;
//  - github_status is an integer 400..499, validated, never copied as text.
//
// The relay's error bodies carry no machine code of their own today and need
// none for this:  every class below is derivable from a fixed string or the
// existing numeric github_status, and the hosted front has to classify against
// the relay that is deployed now, not one that ships later.

/** relay string -> reason id, for the relay's fixed 400 verdicts. */
const BAD_REQUEST_REASONS = new Map([
  ["pull requests are not issue lifecycle targets", "bad_request_pr_not_issue_target"],
  ["default branch mutation refused", "bad_request_default_branch_protected"],
  ["default branch is not writable", "bad_request_default_branch_protected"],
  ["PR not open", "bad_request_pr_not_open"],
  ["a merged PR cannot change state", "bad_request_pr_merged"],
  ["workflow permission required for this path", "bad_request_workflow_path_permission"],
  ["only pending reviews may be deleted", "bad_request_review_not_pending"],
  ["only completed workflow attempts may be rerun", "bad_request_workflow_attempt_not_completed"],
  ["issue update requires a change", "bad_request_nothing_to_change"],
  ["nothing to edit", "bad_request_nothing_to_change"],
  ["invalid files", "bad_request_invalid_files"],
  ["invalid workflow arguments", "bad_request_invalid_arguments"],
  ["unexpected argument", "bad_request_invalid_arguments"],
  ["unsupported workflow action", "bad_request_unsupported_action"],
  ["invalid repository", "bad_request_invalid_repository"],
  ["repository owner is not allowed", "bad_request_owner_not_allowed"],
  ["files too large", "bad_request_content_too_large"],
  ["file too large", "bad_request_content_too_large"],
  ["file content budget exceeded", "bad_request_content_too_large"],
  ["commit comment exceeds supported text size", "bad_request_content_too_large"],
  ["issue body exceeds supported text size", "bad_request_content_too_large"],
  ["additive label does not exist", "bad_request_label_not_found"],
  ["additive label target not found", "bad_request_label_target_not_found"],
  ["additive label was not applied", "bad_request_label_not_applied"],
  ["auto-merge is not armed", "bad_request_auto_merge_not_armed"],
  ["auto-merge enable was refused", "bad_request_auto_merge_refused"],
  ["auto-merge was refused: required checks are not passing", "bad_request_auto_merge_checks_not_passing"],
  ["auto-merge was refused: the pull request is not mergeable", "bad_request_auto_merge_not_mergeable"],
  ["auto-merge was refused: the repository does not allow auto-merge", "bad_request_auto_merge_not_allowed"],
  ["auto-merge was refused: the base branch does not allow auto-merge", "bad_request_auto_merge_base_not_allowed"],
  ["auto-merge was refused: the pull request can be merged now", "bad_request_auto_merge_ready"],
  ["merge was refused and the pull request has unresolved review threads", "bad_request_merge_unresolved_threads"],
  ["auto-merge is armed with a different method", "bad_request_auto_merge_method_mismatch"],
  ["base file unverifiable", "bad_request_base_unverifiable"],
  ["base commit unverifiable", "bad_request_base_unverifiable"],
  ["patch path refused", "bad_request_workflow_path_permission"],
  ["invalid patch message", "bad_request_invalid_arguments"],
  ["GitHub declined the enqueue and the PR is not queued", "bad_request_merge_queue_declined"],
  ["GitHub declined the enqueue and the PR is still not queued", "bad_request_merge_queue_declined"],
  ["GitHub declined the dequeue and the PR is still queued", "bad_request_merge_queue_declined"],
  ["GitHub declined the dequeue and the PR is not queued", "bad_request_merge_queue_declined"],
  ["thread not in bounded repository PR membership page", "bad_request_thread_not_in_pr"],
]);

/** The relay's two parameterised code-search refusals (wf_code_search,
 * OPS-1139):  the qualifier name is the caller's own input echoed back, so
 * the shape is matched anchored and bounded and the name itself is never
 * reflected - only the fixed reason id and the fixed text below, which
 * names the allowed and refused qualifier families from the relay source. */
const BAD_REQUEST_PATTERNS = [
  [/^search qualifier [A-Za-z0-9_.-]{1,32}: is not allowed$/, "bad_request_search_qualifier_not_allowed"],
  [/^invalid value for search qualifier [A-Za-z0-9_.-]{1,32}:$/, "bad_request_search_qualifier_value"],
];

/** The relay's fixed head, ref and identity fences:  the caller's expected
 * state no longer matches what the relay read just before the write. */
const FENCE_MISMATCH_ERRORS = new Set([
  "PR head not matched",
  "PR head moved",
  "PR base not matched",
  "PR head repo not matched",
  "pull request head changed",
  "pull request number/head not matched",
  "queue PR head or state changed",
  "branch head moved",
  "exact branch head not matched",
  "head branch not at expected sha",
  "ref changed",
  "commit not matched",
  "check identity or commit changed",
  "comment body changed",
  "default-branch blob sha does not match",
  "workflow identity, attempt or state not matched",
  "label identity does not match",
  "release asset does not match expected_name",
]);

/** Seat-policy denials (the relay's `denied` audit outcome).  The two
 * parameterised strings are policy.py's `action {action!r} ...` and
 * `repo {repo!r} ...`, anchored and bounded so a near-match stays unmapped. */
const SEAT_POLICY_ERRORS = new Set([
  "unknown seat",
  "seat permission ceiling insufficient",
  "own App required",
  "action or repository denied",
  "action or repository not authorized for this handle",
]);
const SEAT_POLICY_PATTERNS = [
  /^action '[A-Za-z0-9_]{1,64}' not allowed for this seat$/,
  /^repo '[A-Za-z0-9._\/-]{1,200}' not allowed for this seat$/,
  /^seat ceiling does not cover permission '[A-Za-z0-9_:-]{1,64}'$/,
];
const SEAT_RATE_LIMIT_ERRORS = new Set([
  "hourly rate limit reached for this seat",
  "hourly write limit reached for this seat",
]);

const REFUSAL_BASE_REASONS = Object.freeze([
  "credential_scan",
  "seat_policy",
  "seat_rate_limit",
  "github_refused",
  "fence_mismatch",
  "unauthenticated",
  "seat_not_in_policy",
  "bearer_rejected",
  "verifier_unavailable",
  "no_app_credential",
  "repository_moved",
  "read_too_large",
  "check_name_not_own_app",
]);

/** The relay's two fixed refusals of a check name or commit-status context
 * that is not exactly the seat's own App slug plus /report.  Both are the same
 * caller mistake, so both map to one reason. */
const REPORT_NAME_ERRORS = new Set([
  "check name must be own App report namespace",
  "status context must be own App report namespace",
]);

/** An own-App report name, strictly:  the only shape a relay `expected_report_name`
 * may take (an App slug is swu- and up to 89 more characters, which keeps the whole
 * name within the 100 characters the check verbs accept).  The relay builds it from
 * the authenticated seat alone, never from the caller's input.  A refusal field is
 * clipped at 60 characters, so a longer name travels in the message text only
 * (REPORT_NAME_FIELD_MAX), and the message must still fit MESSAGE_LIMIT with it. */
export const REPORT_NAME_RE = /^swu-[a-z0-9-]{1,89}\/report$/;
export const REPORT_NAME_FIELD_MAX = 60;

/** The validated expected report name of a relay body, as the one field it may
 * travel in, or an empty object.  Anything else is dropped, never reflected. */
export function expectedReportName(body) {
  if (!body || typeof body !== "object" || Array.isArray(body)) return {};
  return typeof body.expected_report_name === "string" && REPORT_NAME_RE.test(body.expected_report_name)
    ? { expected_report_name: body.expected_report_name }
    : {};
}

/** Caller-facing text for a refused check name or status context:  ours, built
 * only from the validated name (the seat's own App slug plus /report), never from
 * anything the caller sent. */
export function reportNameText({ expected_report_name: name } = {}) {
  const must = name
    ? `Use exactly ${name}, your own GitHub App's slug plus /report (not always your seat tag).`
    : "Use exactly your own GitHub App's slug plus /report (swu-<your app>/report, not always your seat tag).";
  return `git-relay refused the check name or commit-status context.  ${must}  Nothing was written.  This is not a missing permission.`;
}

/** The relay's fixed strings for a renamed or transferred repository (GitHub
 * redirected the slug, OPS-1036) and for a well-formed read answer over the
 * relay's size bound.  Both are definite:  nothing ran upstream, and a retry
 * of the same call gets the same answer. */
const REPOSITORY_MOVED_ERROR = "repository moved";
const READ_TOO_LARGE_ERROR = "workflow read result too large";

/** The relay's fixed strings for a single read item over its own size cap
 * (a blob, a referenced blob or a PR discussion page).  Same caller meaning
 * as READ_TOO_LARGE_ERROR:  definite, nothing ran upstream. */
const READ_SIZE_ERRORS = new Set([
  "blob exceeds supported text size",
  "binary blob exceeds supported size",
  "binary blob exceeds supported response size",
  "referenced blob exceeds supported response size",
  "PR discussion page exceeds supported text size",
]);

/** A GitHub owner/name, strictly:  the only shape a relay `moved_to` may take. */
export const MOVED_SLUG_RE = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/(?!.*\.\.)[A-Za-z0-9_.-]{1,100}$/;

/** The validated move details of a relay body:  `moved_to` only as a strict
 * owner/name, `repository_id` only as a positive safe integer.  Anything else
 * is dropped, never reflected. */
export function movedRepository(body) {
  const out = {};
  if (!body || typeof body !== "object" || Array.isArray(body)) return out;
  if (typeof body.moved_to === "string" && MOVED_SLUG_RE.test(body.moved_to)) out.moved_to = body.moved_to;
  if (Number.isSafeInteger(body.repository_id) && body.repository_id > 0) out.repository_id = body.repository_id;
  return out;
}

/** Caller-facing text for a moved repository:  ours, built only from the validated details. */
export function repositoryMovedText({ moved_to: movedTo, repository_id: repositoryId } = {}) {
  if (movedTo) return `This repository moved to ${movedTo} (it was renamed or transferred, and GitHub redirects the old name).  Call again with repo "${movedTo}".  Nothing ran upstream.`;
  const id = repositoryId ? ` (GitHub repository id ${repositoryId})` : "";
  return `This repository moved${id}:  it was renamed or transferred, and GitHub redirects the old name.  Its current owner/name could not be read or is outside this seat's relay policy.  Call again with the current owner/name.  Nothing ran upstream.`;
}

/** Every reason this module can produce, in a stable order. */
export const REFUSAL_REASONS = Object.freeze([
  ...REFUSAL_BASE_REASONS,
  ...[...new Set([...BAD_REQUEST_REASONS.values(), ...BAD_REQUEST_PATTERNS.map(([, id]) => id)])].sort(),
]);

const REASON_SET = new Set(REFUSAL_REASONS);

/** Is `value` one of the closed reason ids?  Anything else - a string a relay
 * made up, a wrong type - is not a reason. */
export function isRefusalReason(value) {
  return typeof value === "string" && REASON_SET.has(value);
}

/** `value` when it is a terminal GitHub client-error status, else undefined. */
export function githubRefusalStatus(value) {
  return Number.isInteger(value) && value >= 400 && value <= 499 && value !== 429 ? value : undefined;
}

/** The relay scanner's stable category identifiers (git-relay's
 * secret_scan.category_id):  the only scan detail a refusal may carry.  A
 * category is trusted only as a member of this closed set, extracted from
 * the relay's anchored scanner-refusal shape - never reflected prose, and
 * never the matched content, which no refusal carries in the first place. */
export const SCAN_CATEGORIES = Object.freeze([
  "credential",
  "github_fine_grained_pat",
  "github_token",
  "private_key_block",
  "infisical_service_token",
  "aws_access_key_id",
  "slack_token",
  "jwt",
  "bearer_credential",
  "anthropic_or_openai_key",
  "gitlab_token",
  "google_api_key",
  "stripe_key",
  "linear_api_key",
  "linear_client_secret",
  "sentry_token",
  "xai_key",
  "infisical_credential",
  "cloudflare_token",
  "coolify_token",
  "assigned_credential",
  "assigned_secret",
  "zulip_api_key",
  "loaded_credential",
]);

const SCAN_CATEGORY_SET = new Set(SCAN_CATEGORIES);

/** Is `value` one of the closed scan category ids? */
export function isScanCategory(value) {
  return typeof value === "string" && SCAN_CATEGORY_SET.has(value);
}

const SCAN_REFUSAL_SHAPE = /^[^\n]{1,200} looks like it contains a credential \(([A-Za-z0-9_]{1,60})\); refusing to relay it$/;

/** The vouched scan category in a relay scanner refusal, or null:  the
 * anchored shape must match exactly and the captured id must be a member
 * of the closed set, so a category the relay invented stays hidden. */
export function scanCategoryFromError(error) {
  if (typeof error !== "string") return null;
  const match = SCAN_REFUSAL_SHAPE.exec(error);
  return match && isScanCategory(match[1]) ? match[1] : null;
}

/**
 * Classify one relay refusal.  `error` is the relay's own string (already
 * length-checked by the caller's schema) and `githubStatus` its numeric
 * github_status.  Returns {reason, github_status?} or null.  credential_scan
 * is decided by the caller, which owns the vouched-family check.
 */
export function classifyRelayRefusal(error, githubStatus) {
  if (typeof error !== "string") return null;
  if (error === "github refused the request") {
    const status = githubRefusalStatus(githubStatus);
    return status === undefined ? null : { reason: "github_refused", github_status: status };
  }
  if (error === "unauthenticated") return { reason: "unauthenticated" };
  if (error === "seat_not_in_policy") return { reason: "seat_not_in_policy" };
  if (error === "bearer_rejected") return { reason: "bearer_rejected" };
  if (error === "verifier_unavailable") return { reason: "verifier_unavailable" };
  if (error === "no_app_credential") return { reason: "no_app_credential" };
  if (error === REPOSITORY_MOVED_ERROR) return { reason: "repository_moved" };
  if (error === READ_TOO_LARGE_ERROR) return { reason: "read_too_large" };
  if (REPORT_NAME_ERRORS.has(error)) return { reason: "check_name_not_own_app" };
  if (READ_SIZE_ERRORS.has(error)) return { reason: "read_too_large" };
  if (SEAT_RATE_LIMIT_ERRORS.has(error)) return { reason: "seat_rate_limit" };
  if (SEAT_POLICY_ERRORS.has(error) || SEAT_POLICY_PATTERNS.some((re) => re.test(error))) return { reason: "seat_policy" };
  if (FENCE_MISMATCH_ERRORS.has(error)) return { reason: "fence_mismatch" };
  const badRequest = BAD_REQUEST_REASONS.get(error);
  if (badRequest) return { reason: badRequest };
  for (const [pattern, id] of BAD_REQUEST_PATTERNS) {
    if (pattern.test(error)) return { reason: id };
  }
  return null;
}

/** The fixed sentence a caller sees for a reason:  ours, never the relay's. */
const REASON_TEXT = Object.freeze({
  credential_scan: "git-relay refused the write:  the content looks like it contains a credential.  Nothing was written.  If it is not real (a fixture or example), add scan:allow(reason) on that line or the line above and resend;  it is logged and Jay is notified.",
  seat_policy: "git-relay's seat policy does not allow this action or repository for this seat (or the seat is unknown or its App ceiling is too low).  Retrying will not help;  the seat's relay policy has to change.",
  seat_rate_limit: "This seat reached its git-relay hourly call or write quota.  Wait for the quota window, then retry.",
  github_refused: "GitHub itself refused the request (see github_status:  403 is permission or a branch rule, 405 is a merge block, 422 is a rejected change).  The relay passed it on;  fix the cause on GitHub, not in the seat policy.",
  fence_mismatch: "The pull request, branch, comment or check no longer matches the head, base or state the call expected.  Read the current state, then send the call again with the fresh value.",
  unauthenticated: "git-relay did not accept this seat's credential.  Nothing was written.",
  seat_not_in_policy: "git-relay has no shared seat for the identity this credential names.  The loaded seat policy has to include that seat.  Nothing was written.",
  bearer_rejected: "git-relay knows this seat, and the credential check did not confirm this bearer.  Nothing was written.",
  verifier_unavailable: "git-relay could not ask the credential checker, so this bearer was not confirmed.  Nothing was written.  Try again shortly.",
  no_app_credential: "git-relay authenticated this seat, but its GitHub App id or private key is missing or unusable.  Nothing was written.",
  repository_moved: repositoryMovedText(),
  check_name_not_own_app: reportNameText(),
  read_too_large: "GitHub's answer to this read is larger than git-relay's read bound.  Ask for less per call:  a smaller per_page, or the paged verb (for example gr_wf_pr_reviews_page, gr_wf_pr_comments_page or gr_wf_compare_commits_page).  One blob: gr_wf_git_blob_get, allow_large_text: true, cap 700 KiB.",
  bad_request_pr_not_issue_target: "The target is a pull request, not an issue.  Use the pull-request tool for it.",
  bad_request_default_branch_protected: "The relay refuses to write the default branch, except wf_file_put and wf_file_delete for an exact path in that seat's default_branch_paths.  Anything else stays on a feature branch and a pull request.",
  bad_request_pr_not_open: "The pull request is not open.",
  bad_request_pr_merged: "The pull request is already merged and cannot change state.",
  bad_request_workflow_path_permission: "The change touches a workflow path and this call was not granted the workflow permission.  Workflow files can be written with wf_file_put, wf_files_put, wf_file_patch or wf_git_tree_create when the seat ceiling includes workflows;  other verbs refuse workflow paths.",
  bad_request_merge_queue_declined: "GitHub declined the merge-queue change and the queue state did not change.  Usual causes:  the minted token lacks the merge_queues permission, the pull request's checks or the repository's queue rules do not allow it yet, or the head moved.  Read the pull request and its checks, then retry.",
  bad_request_thread_not_in_pr: "The thread id does not belong to that pull request's review threads.  The relay checked the pull request's review threads (paged, bounded) and did not find it.  Check the repo, number and thread_id.",
  bad_request_review_not_pending: "Only a pending review can be deleted.",
  bad_request_workflow_attempt_not_completed: "Only completed workflow attempts may be rerun.  Read the current run or job status before retrying.",
  bad_request_nothing_to_change: "The call would change nothing.  Send at least one field that differs.",
  bad_request_invalid_files: "The files argument is not acceptable.  Check each path and content.",
  bad_request_invalid_arguments: "The relay rejected the arguments as invalid or unexpected.  Check the tool's schema.",
  bad_request_unsupported_action: "The relay does not support this workflow action.",
  bad_request_invalid_repository: "The repository is not a valid owner/name.",
  bad_request_owner_not_allowed: "That repository owner is outside the accounts this relay can create under.  Use Simple-With-Us or jaywedgeworth22.",
  bad_request_content_too_large: "The content is over the relay's size or budget limit.  Send less per call.",
  bad_request_label_not_found: "That label is not in the repository yet.  Create the fleet hold label, then send the call again.",
  bad_request_label_target_not_found: "That number is not a pull request this call can label.",
  bad_request_label_not_applied: "The label is still absent after the pull-request path.  Nothing further was written.",
  bad_request_auto_merge_not_armed: "A follow-up read shows squash, merge, or rebase auto-merge is off.  Sending the call again is safe.",
  bad_request_auto_merge_refused: "GitHub refused the enable, and a follow-up read shows auto-merge is off.  If the pull request can already be merged, there is nothing for auto-merge to wait for: merge it with the guarded merge.  If it was just marked ready for review, read it again and send the call once more.",
  bad_request_auto_merge_checks_not_passing: "GitHub refused the enable because required checks are not passing.  Wait for the checks, then enable auto-merge again.",
  bad_request_auto_merge_not_mergeable: "GitHub refused the enable because the pull request is not mergeable.  Resolve the conflict or bring the base up, then enable auto-merge again.",
  bad_request_auto_merge_not_allowed: "GitHub refused the enable because this repository does not allow auto-merge.  Turn the setting on in the repository, or merge the pull request another way.",
  bad_request_auto_merge_base_not_allowed: "GitHub refused the enable because the base branch does not allow auto-merge.  Turn the setting on for that branch, or merge the pull request another way.",
  bad_request_auto_merge_ready: "GitHub refused the enable because the pull request can be merged now, so there is nothing for auto-merge to wait for.  Merge it with the guarded merge instead of arming it.",
  bad_request_merge_unresolved_threads: "GitHub refused the merge, and the pull request has unresolved review threads.  Resolve the open ones (read every page of gr_wf_review_threads).  If none are open, the refusal has another cause: read the pull request and its checks.",
  bad_request_auto_merge_method_mismatch: "A follow-up read shows auto-merge is on with a different merge method.  Read the pull request before enabling again.",
  bad_request_search_qualifier_not_allowed: "git-relay refused the code search:  that search qualifier is not allowed.  Only the narrowing qualifiers path:, filename:, extension: and language: may be used;  widening qualifiers (repo:, org:, user:) are refused, because the search is already scoped to the repository in the call.",
  bad_request_search_qualifier_value: "git-relay refused the code search:  the value after a search qualifier is not an allowed shape.  Use plain path, file name, extension or language text (letters, digits, _ . / - and *), with no .. sequence.",
  bad_request_base_unverifiable: "The base the call pins (file, blob or commit) could not be verified:  the head moved, the blob id does not match, or the base is unreadable at that pin.  Read the current state, then send the call again with the fresh value.  Nothing was written.",
});

/** Fixed caller-facing text for a reason id, or null when there is none. */
export function refusalReasonText(reason) {
  return isRefusalReason(reason) ? (REASON_TEXT[reason] ?? null) : null;
}

// Same allowlist git_relay/github_client.py safe_error_diagnostics keeps.
// A present field that fails the shape drops the whole object.  message is
// never a field here, so GitHub's refusal prose cannot ride along.
const DIAGNOSTIC_CATEGORIES = new Set([
  "resource_not_accessible",
  "rate_limit",
  "bad_credentials",
  "not_found",
  "run_not_approvable",
  "pr_not_mergeable",
  "base_branch_modified",
  "head_branch_modified",
  "unknown",
]);
const DIAGNOSTIC_PERMISSIONS = new Set([
  "actions",
  "administration",
  "checks",
  "contents",
  "issues",
  "metadata",
  "pull_requests",
  "statuses",
  "workflows",
]);
const REQUEST_ID_RE = /^[0-9A-Fa-f]{4,8}(?::[0-9A-Fa-f]{4,8}){3}$/;

function permissionMap(value) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const out = {};
  for (const [name, level] of Object.entries(value)) {
    if (!DIAGNOSTIC_PERMISSIONS.has(name) || (level !== "read" && level !== "write")) return null;
    out[name] = level;
  }
  return Object.keys(out).length ? out : null;
}

/** Allowlisted github_diagnostics, or null.  Unknown keys are ignored. */
export function allowlistedGithubDiagnostics(value) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  if (!DIAGNOSTIC_CATEGORIES.has(value.category)) return null;
  const out = { category: value.category };
  if (value.request_id !== undefined) {
    if (typeof value.request_id !== "string" || !REQUEST_ID_RE.test(value.request_id)) return null;
    out.request_id = value.request_id;
  }
  const hasPermissions = value.accepted_permissions !== undefined;
  const hasSets = value.accepted_permission_sets !== undefined;
  if (hasPermissions && hasSets) return null;
  if (hasPermissions) {
    const permissions = permissionMap(value.accepted_permissions);
    if (!permissions) return null;
    out.accepted_permissions = permissions;
  }
  if (hasSets) {
    if (!Array.isArray(value.accepted_permission_sets)) return null;
    if (value.accepted_permission_sets.length < 1 || value.accepted_permission_sets.length > 4) return null;
    const sets = value.accepted_permission_sets.map(permissionMap);
    if (sets.some((item) => item === null)) return null;
    out.accepted_permission_sets = sets;
  }
  return out;
}
