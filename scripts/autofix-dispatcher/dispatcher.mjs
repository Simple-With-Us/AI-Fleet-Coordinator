#!/usr/bin/env node
// Autofix dispatcher (trial, owner 2026-10-21):  pick the oldest open fleet PR that has
// review-bot findings and no autofix marker from any bot, then start one run by posting
// the @pr-autofix tag as swu-echo[bot].  The run itself is the repo's existing
// pr-autofix lane;  the reusable owns the per-PR marker comment, so "tried" state stays
// in exactly one place.  One dispatch per tick, and no dispatch while any fleet autofix
// run is queued or in progress.  A JSONL tally on the autofix-dispatcher-state branch
// records every dispatch and is reconciled with run outcomes and cost on later ticks.
//
//   node scripts/autofix-dispatcher/dispatcher.mjs [--dry-run] [--json] [--repos a,b]
//
// Requires GH_TOKEN with cross-repo access (the swu-echo installation token).

import { execFileSync } from 'node:child_process';
import { parseArgs } from 'node:util';
import {
  DISPATCHER_MARKER_BOT,
  dispatchCommentBody,
  extractCostUsd,
  extractRunId,
  findDispatchComment,
  hasAnyAutofixMarker,
  hasReviewFindings,
  hasTallyRow,
  isFixablePr,
  markerBot,
  parseTally,
  pickOldest,
  reconcileTargets,
  tallyTotalUsd,
} from './lib.mjs';

const OWNER = 'Simple-With-Us';
const STATE_REPO = 'AI-Fleet-Coordinator';
const STATE_BRANCH = 'autofix-dispatcher-state';
const STATE_PATH = 'autofix-dispatcher/tally.jsonl';
// Every fleet workflow whose runs spend model tokens, including BotFleet's
// manual-dispatch paid pilot.  Run `path` values are the caller file names,
// never the reusables they call.
const AUTOFIX_WORKFLOW_FILES = new Set([
  '.github/workflows/autofix.yml',
  '.github/workflows/claude-code-autofix.yml',
  '.github/workflows/kody-fleet-autofix.yml',
  '.github/workflows/kody-autofix-pilot.yml',
]);
// At most this many tally entries are reconciled per tick, so a long backlog
// cannot stretch the scheduled job past its window.
const RECONCILE_CAP = 20;
// Every repo with a pr-autofix caller whose effective allowed_bots includes
// swu-echo[bot].  homebrew-tap's caller names an explicit list without it, so the
// tag would never fire there;  FleetLink has no pr-autofix caller.
const DEFAULT_SCAN_REPOS = [
  'AI-Fleet-Coordinator',
  'BotFleet',
  'Clutch',
  'CodeCaps',
  'Congress.Trade',
  'ContactLogo',
  'DealDex',
  'HogHunter',
  'Kodus-Config',
  'Personal-Site',
  'Simple-With-Us',
  'Socratic-Trade',
  'Usage-Monitor',
];
// Keep paused targets in the scan set for busy detection and tally recovery.
// Changing this list is explicit: a minutes reset does not change it automatically.
const PAUSED_DISPATCH_REPOS = new Set(['Kodus-Config'].map((repo) => repo.toLowerCase()));

const { values: args } = parseArgs({
  options: {
    'dry-run': { type: 'boolean', default: false },
    json: { type: 'boolean', default: false },
    repos: { type: 'string', default: '' },
  },
});

function gh(argv, input = null) {
  return execFileSync('gh', argv, {
    encoding: 'utf8',
    maxBuffer: 64 * 1024 * 1024,
    input: input == null ? undefined : input,
  });
}

// Every failed API call that decides whether to dispatch lands here.  main() aborts the
// tick when the list is non-empty before any dispatch decision: a silently empty scan
// would look like "no candidates" or, worse, "no marker yet" and double-spend a PR's one
// autofix run.  Reconcile failures (a deleted run, a renamed repo) only affect the
// bookkeeping, so they go to their own list and never block a dispatch.
const apiErrors = [];
const reconcileErrors = [];

function failureText(error) {
  return String(error?.stderr || error?.message || error).slice(0, 200);
}

function ghApiList(path, jq = '.[] | @json', errors = apiErrors) {
  let out;
  try {
    out = gh(['api', path, '--paginate', '--jq', jq]);
  } catch (error) {
    errors.push({ path, error: failureText(error) });
    return [];
  }
  return out
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => JSON.parse(line));
}

function ghApiObject(path, { notFoundOk = false, errors = apiErrors } = {}) {
  try {
    return JSON.parse(gh(['api', path]));
  } catch (error) {
    const text = String(error.stderr || error.message || error);
    if (notFoundOk && /HTTP 404|Not Found/.test(text)) return null;
    errors.push({ path, error: text.slice(0, 200) });
    return null;
  }
}

function autofixRunsActive(repos) {
  const active = [];
  for (const repo of repos) {
    for (const status of ['in_progress', 'queued']) {
      const data = ghApiObject(`repos/${OWNER}/${repo}/actions/runs?status=${status}&per_page=100`);
      for (const run of data?.workflow_runs || []) {
        if (AUTOFIX_WORKFLOW_FILES.has(run.path)) {
          active.push({ repo, run_id: run.id, status, path: run.path });
        }
      }
    }
  }
  return active;
}

// Returns the PRs a dispatch could pick (`candidates`) and the PRs that already carry a
// dispatch comment from this script (`tagged`).  A tagged PR is never a candidate: when
// the reusable declines a tag it writes no marker, so a tagged PR would otherwise stay
// the oldest candidate on every tick and block every PR behind it.
function findCandidates(repos) {
  const candidates = [];
  const tagged = [];
  for (const repo of repos) {
    const pulls = ghApiList(`repos/${OWNER}/${repo}/pulls?state=open&per_page=100`);
    for (const pr of pulls) {
      // A missing or unparseable created_at would sort to epoch 0 and look
      // like the oldest PR, so such candidates are skipped, never coerced.
      if (pr.draft || Number.isNaN(Date.parse(pr.created_at))) continue;
      if (!isFixablePr(pr)) continue;
      const issueComments = ghApiList(
        `repos/${OWNER}/${repo}/issues/${pr.number}/comments?per_page=100`,
        '.[] | {body, html_url, user: {login: .user.login}} | @json',
      );
      const dispatched = findDispatchComment(issueComments);
      if (dispatched) {
        tagged.push({ repo, number: pr.number, url: pr.html_url, comment_url: dispatched.html_url });
        continue;
      }
      if (PAUSED_DISPATCH_REPOS.has(repo.toLowerCase())) continue;
      if (hasAnyAutofixMarker(issueComments)) continue;
      const reviewComments = ghApiList(
        `repos/${OWNER}/${repo}/pulls/${pr.number}/comments?per_page=100`,
        '.[] | {body, user: {login: .user.login}} | @json',
      );
      if (!hasReviewFindings(reviewComments)) continue;
      candidates.push({ repo, number: pr.number, created_at: pr.created_at, url: pr.html_url });
    }
  }
  return { candidates, tagged };
}

// `ok` is false when a read failed for any reason but a missing branch or file.  A tally
// read that failed is not an empty tally, so main() must not write one back.
function loadTally() {
  const failuresBefore = apiErrors.length;
  const tally = readTally();
  return { ...tally, ok: apiErrors.length === failuresBefore };
}

function readTally() {
  const branch = ghApiObject(`repos/${OWNER}/${STATE_REPO}/git/refs/heads/${STATE_BRANCH}`, { notFoundOk: true });
  if (!branch) return { entries: [], sha: null };
  const file = ghApiObject(`repos/${OWNER}/${STATE_REPO}/contents/${STATE_PATH}?ref=${STATE_BRANCH}`, { notFoundOk: true });
  if (!file?.content) return { entries: [], sha: null };
  return { entries: parseTally(Buffer.from(file.content, 'base64').toString('utf8')), sha: file.sha };
}

function reconcileEntry(entry) {
  if (entry.run_id == null) {
    const comments = ghApiList(
      `repos/${OWNER}/${entry.repo}/issues/${entry.number}/comments?per_page=100`,
      '.[] | {body} | @json',
      reconcileErrors,
    );
    const marker = comments.find(
      (comment) => markerBot(comment.body) === DISPATCHER_MARKER_BOT && extractRunId(comment.body),
    );
    if (marker) entry.run_id = extractRunId(marker.body);
  }
  if (entry.run_id != null && entry.conclusion == null) {
    const run = ghApiObject(`repos/${OWNER}/${entry.repo}/actions/runs/${entry.run_id}`, { errors: reconcileErrors });
    if (run?.status === 'completed') {
      entry.conclusion = run.conclusion;
      entry.run_url = run.html_url;
      try {
        const logs = gh(['run', 'view', String(entry.run_id), '--repo', `${OWNER}/${entry.repo}`, '--log']);
        entry.cost_usd = extractCostUsd(logs);
      } catch {
        entry.cost_usd = null;
      }
    }
  }
  return entry;
}

function saveTally(entries, existingSha) {
  const content = Buffer.from(entries.map((entry) => JSON.stringify(entry)).join('\n') + '\n').toString('base64');
  const main = ghApiObject(`repos/${OWNER}/${STATE_REPO}/git/refs/heads/main`);
  if (!main?.object?.sha) throw new Error('cannot read the main ref of the state repo');
  try {
    gh(['api', '-X', 'POST', `repos/${OWNER}/${STATE_REPO}/git/refs`, '-f', `ref=refs/heads/${STATE_BRANCH}`, '-f', `sha=${main.object.sha}`]);
  } catch (createError) {
    // The create usually fails because the branch exists, but the same catch
    // also swallows auth and network failures - verify the ref landed, and keep
    // the create failure in the message so a failed verify does not read as
    // "the branch does not exist".
    const verifyErrors = [];
    const ref = ghApiObject(`repos/${OWNER}/${STATE_REPO}/git/refs/heads/${STATE_BRANCH}`, { errors: verifyErrors });
    if (!ref) {
      throw new Error(
        `state branch ${STATE_BRANCH} could not be created or verified: create failed with `
        + `${failureText(createError)}; verify failed with ${verifyErrors[0]?.error ?? 'no response'}`,
      );
    }
  }
  const body = { message: 'autofix dispatcher tally', content, branch: STATE_BRANCH };
  if (existingSha) body.sha = existingSha;
  gh(['api', '-X', 'PUT', `repos/${OWNER}/${STATE_REPO}/contents/${STATE_PATH}`, '--input', '-'], JSON.stringify(body));
}

function print(result, asJson) {
  if (asJson) {
    process.stdout.write(JSON.stringify(result, null, 2) + '\n');
    return;
  }
  process.stdout.write(`busy: ${result.busy.length} active autofix run(s)\n`);
  for (const run of result.busy) process.stdout.write(`  ${run.repo} run ${run.run_id} ${run.status}\n`);
  for (const repo of result.paused) {
    process.stdout.write(`  ${repo}: excluded from new dispatch picks (paused)\n`);
  }
  process.stdout.write(`candidates: ${result.candidate_count}\n`);
  process.stdout.write(`pick: ${result.pick ? `${result.pick.repo}#${result.pick.number} (${result.pick.created_at})` : 'none'}\n`);
  process.stdout.write(`dispatched: ${result.dispatched}\n`);
  if (result.tally_total_usd != null) process.stdout.write(`tally total: $${result.tally_total_usd.toFixed(4)} across ${result.tally_runs} dispatch(es)\n`);
  else if (result.tally_unavailable) process.stdout.write('tally total: unavailable (the tally could not be read)\n');
}

function newTallyRow(repo, number, prUrl, commentUrl) {
  return {
    ts: new Date().toISOString(),
    repo,
    number,
    pr_url: prUrl,
    comment_url: commentUrl,
    run_id: null,
    run_url: null,
    conclusion: null,
    cost_usd: null,
  };
}

function main() {
  const repos = args.repos
    ? args.repos.split(',').map((name) => name.trim()).filter(Boolean)
    : DEFAULT_SCAN_REPOS;
  const paused = repos.filter((repo) => PAUSED_DISPATCH_REPOS.has(repo.toLowerCase()));
  const result = { busy: [], paused, candidate_count: 0, pick: null, dispatched: false };
  // A dry run neither reads nor writes the tally, so it reports no totals: an empty
  // stand-in would print a false $0.0000 over a state branch that holds real spend.
  const tally = args['dry-run'] ? { entries: [], sha: null, ok: false } : loadTally();

  try {
    // Reconcile a bounded, rotating slice of the unreconciled dispatches on every tick.
    // Before this ran only on dispatch ticks, so a run started on the last dispatch stayed
    // unreconciled until the next dispatch - possibly never.
    if (!args['dry-run']) {
      for (const index of reconcileTargets(tally.entries, RECONCILE_CAP)) {
        const entry = reconcileEntry(tally.entries[index]);
        entry.checked_at = new Date().toISOString();
        tally.entries[index] = entry;
      }
    }

    const active = autofixRunsActive(repos);
    result.busy = active;

    // Fail closed: any API failure during the tally load or the scans makes
    // "no active runs" and "no marker yet" untrustworthy, so skip dispatch.
    if (active.length === 0 && apiErrors.length === 0) {
      const { candidates, tagged } = findCandidates(repos);
      result.candidate_count = candidates.length;

      // A tag comment this script posted whose tally row was never saved (the tick died
      // between the two) is recorded now; the PR is no longer a candidate, so the
      // dispatch path below would never see it again.
      if (!args['dry-run']) {
        for (const entry of tagged) {
          if (!hasTallyRow(tally.entries, entry.repo, entry.number)) {
            tally.entries.push(newTallyRow(entry.repo, entry.number, entry.url, entry.comment_url));
          }
        }
      }

      const pick = pickOldest(candidates);
      result.pick = pick;

      if (pick && !args['dry-run'] && apiErrors.length === 0) {
        // Recheck immediately before spending: a run started between the scan
        // and now wins.  One scan, reused for the condition and the report.
        const recheck = autofixRunsActive(repos);
        if (recheck.length > 0 || apiErrors.length > 0) {
          result.busy = recheck;
        } else {
          // Idempotency: a tag posted between the scan and now, or by a tick that
          // died before saving, is found here and not posted twice.
          const prior = findDispatchComment(ghApiList(
            `repos/${OWNER}/${pick.repo}/issues/${pick.number}/comments?per_page=100`,
            '.[] | {body, html_url, user: {login: .user.login}} | @json',
          ));
          let commentUrl = prior?.html_url || null;
          if (!prior && apiErrors.length === 0) {
            const posted = JSON.parse(
              gh([
                'api', '-X', 'POST', `repos/${OWNER}/${pick.repo}/issues/${pick.number}/comments`,
                '-f', `body=${dispatchCommentBody({ owner: OWNER, repo: pick.repo, number: pick.number })}`,
              ]),
            );
            commentUrl = posted.html_url;
            result.dispatched = true;
            result.comment_url = posted.html_url;
          }
          // Only a PR that really carries the dispatch comment gets a row: a failed
          // lookup must not leave a phantom row that the real dispatch then skips.
          if (commentUrl && !hasTallyRow(tally.entries, pick.repo, pick.number)) {
            tally.entries.push(newTallyRow(pick.repo, pick.number, pick.url, commentUrl));
          }
        }
      }
    }
  } finally {
    // Save whatever reconcile learned even when a later step failed: losing it
    // would re-spend lookups every tick and, without the idempotency check
    // above, risk a second tag on the same PR.  Never save a tally that was not
    // read: it would be an empty one standing in for the real one.
    if (!args['dry-run'] && tally.ok) saveTally(tally.entries, tally.sha);
  }

  // A tally that could not be read has no total:  its stand-in is empty, and summing it
  // would report a false $0.0000 over a state branch that holds real spend.
  if (!args['dry-run'] && tally.ok) {
    result.tally_total_usd = tallyTotalUsd(tally.entries);
    result.tally_runs = tally.entries.length;
  } else if (!args['dry-run']) {
    result.tally_unavailable = true;
  }
  print(result, args.json);
  for (const failure of reconcileErrors) {
    process.stderr.write(`warning: reconcile lookup failed (bookkeeping only, dispatch not blocked): ${failure.path}: ${failure.error}\n`);
  }
  if (apiErrors.length > 0) {
    process.stderr.write(`aborted: ${apiErrors.length} GitHub API call(s) failed; refused to act on partial data\n`);
    for (const failure of apiErrors) process.stderr.write(`  ${failure.path}: ${failure.error}\n`);
    process.exit(1);
  }
}

main();
