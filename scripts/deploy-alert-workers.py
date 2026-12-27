"""Release only reviewed alert Workers after successful exact-main CI."""

import datetime
import glob
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request

spec = importlib.util.spec_from_file_location("mapped", "scripts/deploy-mapped-worker.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
# scripts/worker-targets.json is the one mapping; a Worker belongs to one pipeline.
TARGETS = {
    name: target
    for name, target in m.TARGETS.items()
    if target["deployer"] == "alert-workers-deploy"
}

# A commit in these needs a qualified review before a target release may ship it.
# They do not by themselves make a target change: that is each target's own "paths".
RELEASE_PATHS = [
    "scripts/deploy-alert-workers.py",
    "scripts/deploy-mapped-worker.py",
    "scripts/worker-targets.json",
    "scripts/infisical-fetch.mjs",
    "scripts/simple-tools-mcp/package.json",
    "scripts/simple-tools-mcp/package-lock.json",
    ".github/workflows/alert-workers-deploy.yml",
    "docs/releases/alert-credentials-qualified.json",
]

# What a credential qualification actually proved: how the workflow delivers the
# credential and reads with it.  The rest of the release source (a lockfile, an
# action bump, a target list) has no bearing on that proof and is covered by the
# per-commit review gate instead, so it must not void a receipt.
CREDENTIAL_WORKFLOW = ".github/workflows/alert-workers-deploy.yml"
CREDENTIAL_STEPS = (
    "Load existing scoped release credential",
    "Qualify existing credential delivery without deployment",
)
CREDENTIAL_PATHS = ["scripts/infisical-fetch.mjs"]
# Bumped when the receipt's meaning changes, so an older receipt cannot arm a release.
RECEIPT_GATE = 2

# Paths whose merge must still be Kody-qualified before an alert-worker release. The
# deploy tooling's package.json and lockfile stay in: `wrangler deploy` runs from the
# lockfile installed on the workflow head, so dependency bumps need the same review.
RELEASE_REVIEW_PATHS = [
    path for path in RELEASE_PATHS if path != "docs/releases/alert-credentials-qualified.json"
]

KODY_CHECK_NAME = "Kody Code Review"
KODY_APP_SLUG = "kody-ai"
# Stable numeric id behind the slug (slugs can be renamed, ids cannot), matching
# the auto-merge receipt contract's kody_app_id default.
KODY_APP_ID = 413034
KODY_CHECK_TITLE = "Code Review Complete"
KODY_CHECK_SUMMARY_PREFIX = "Review finished successfully"


def git(*args):
    return subprocess.check_output(["git", *args], text=True, timeout=30).strip()


def preflight_config(target, settings):
    # Existing runtime settings are not silently changed by a code-only release.
    config = tomllib.loads(pathlib.Path(target["config"]).read_text())
    for key in ("compatibility_date", "compatibility_flags", "logpush"):
        if key in config and config[key] != settings.get(key):
            raise RuntimeError("Runtime setting change requires manual reconciliation: " + key)
    live = {b["name"]: b for b in settings.get("bindings", [])}
    for binding in config.get("kv_namespaces", []):
        if live.get(binding["binding"], {}).get("namespace_id") != binding["id"]:
            raise RuntimeError("KV binding change is not an automatic code release")
    for binding in config.get("durable_objects", {}).get("bindings", []):
        found = live.get(binding["name"], {})
        if found.get("class_name") != binding["class_name"] or binding.get("script_name"):
            raise RuntimeError("Durable Object binding change requires manual reconciliation")
    if config.get("routes") or config.get("route"):
        raise RuntimeError("Route configuration is outside this code-only release")
    dropped = m.dropped_limits(settings.get("limits"), config.get("limits"))
    if dropped:
        raise RuntimeError("Release would drop live limits: " + ", ".join(dropped))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(url, token, data=None, timeout=30):
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": m.USER_AGENT,
        },
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as response:
            if 300 <= response.status < 400:
                raise RuntimeError("Redirect not allowed")
            return json.load(response)
    except urllib.error.HTTPError as exc:
        # Shared by GitHub and Cloudflare calls; name the URL, not a provider.
        raise RuntimeError("HTTP " + str(exc.code) + " for " + url) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("Request failed for " + url + ": " + str(exc.reason)) from exc


def github(path, timeout=30):
    body = request_json(
        "https://api.github.com/repos/" + os.environ["GITHUB_REPOSITORY"] + path,
        os.environ["GH_TOKEN"],
        timeout=timeout,
    )
    if isinstance(body, dict) and "message" in body:
        raise RuntimeError("GitHub read rejected")
    return body


# A page shorter than the page size is the last one; the cap keeps the
# evidence bounded so an endless stream still fails closed instead of
# hanging the gate.
def github_paginated(path, message, cap_pages=10, budget_seconds=60):
    items = []
    separator = "&" if "?" in path else "?"
    page = 1
    # One absolute deadline for the whole walk: every page shares it, so a
    # slow or endless stream still exhausts the budget and fails closed
    # instead of getting a fresh timeout per request.
    deadline = time.monotonic() + budget_seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(message)
        body = github(path + separator + "per_page=100&page=" + str(page), timeout=remaining)
        if not isinstance(body, list):
            raise RuntimeError("Unexpected GitHub list evidence")
        items.extend(body)
        if len(body) < 100:
            return items
        page += 1
        if page > cap_pages:
            raise RuntimeError(message)


def cloudflare(path):
    body = request_json(
        "https://api.cloudflare.com/client/v4/accounts/" + m.ACCOUNT + path,
        os.environ["CLOUDFLARE_API_TOKEN"],
    )
    if not body.get("success"):
        raise RuntimeError("Cloudflare read rejected")
    return body["result"]


def current_main():
    return github("/git/ref/heads/main")["object"]["sha"]


def deployed_tag(name):
    return m.deployed_tag(name, cloudflare)


def guard_tripped(name):
    return m.guard_tripped(name, cloudflare)


# Canonical trigger shape, mirrored from .github/workflows/auto-merge-reusable.yml:
# tabs and repeated spaces between the mention and the verb still count as requests.
REVIEW_REQUEST_PATTERN = r"^[ \t]*@kody[ \t]+start-review([ \t\r\n]|$)"

# One check-run fetch per head per gate run: reviewed() can ask for the same
# head through several candidate PRs, and each fetch is an authenticated call.
_check_run_cache = {}

# Same for review-request history: reviewed() consults it for the
# review-object branch and kody_check_receipt() for the check-run receipt.
_review_request_cache = {}


def _epoch(value):
    """Parse a GitHub timestamp to epoch seconds, or None for a missing or invalid value.

    Lexical string comparison misorders fractional seconds ("...:00.5Z" sorts
    before "...:00Z"), so every freshness and ordering comparison parses first.
    """
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.UTC)
    return parsed.timestamp()


def _kody_run_pending(runs, head_sha):
    """Any Kody-owned run still queued or in progress on the head.

    The mirrored auto-merge contract blocks qualification while any such run
    exists, regardless of when it started, so both acceptance routes consult
    this before qualifying.
    """
    return any(
        isinstance(run, dict)
        and run.get("name") == KODY_CHECK_NAME
        and isinstance(run.get("app"), dict)
        and run["app"].get("id") == KODY_APP_ID
        and run.get("head_sha") == head_sha
        and run.get("status") in ("queued", "in_progress")
        for run in runs
    )


def _check_runs_for(head_sha):
    """Kody-named check runs on the head, or None when evidence is unavailable.

    The mirrored auto-merge contract filters server-side by check name and
    paginates: an unfiltered first page can truncate the Kody runs out of a
    busy commit's listing.  Any lookup or evidence failure for one head is no
    evidence for that head - it fails the head closed on both acceptance
    routes, without aborting qualification of the commit's other candidate
    PRs.
    """
    if head_sha in _check_run_cache:
        return _check_run_cache[head_sha]
    runs = []
    page = 1
    # One absolute deadline for the whole walk, matching github_paginated:
    # every page shares the remaining budget, so a slow or endless stream
    # fails closed instead of getting a fresh timeout per request.
    deadline = time.monotonic() + 60
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Kody check-run evidence exceeds bounded page limit")
            body = github(
                "/commits/"
                + head_sha
                + "/check-runs?per_page=100&check_name="
                + urllib.parse.quote(KODY_CHECK_NAME)
                + "&page="
                + str(page),
                timeout=remaining,
            )
            if not isinstance(body, dict):
                raise RuntimeError("check-runs evidence is not an object")
            batch = body.get("check_runs")
            if not isinstance(batch, list) or not all(isinstance(run, dict) for run in batch):
                raise RuntimeError("check-runs evidence is not shaped entries")
            runs.extend(batch)
            if len(batch) < 100:
                break
            page += 1
            if page > 10:
                raise RuntimeError("Kody check-run evidence exceeds bounded page limit")
    except (RuntimeError, OSError, ValueError):
        # A failed, malformed, non-JSON or oversized lookup proves nothing
        # about pending runs: the head cannot qualify on either route, but
        # the release gate's other candidate PRs are unaffected.
        _check_run_cache[head_sha] = None
        return None
    _check_run_cache[head_sha] = runs
    return runs


def _newest_review_request(number, at_or_before=None):
    """Newest manual review-request timestamp on the PR, or None in auto mode.

    at_or_before caps the walk: requests posted after that instant (a start
    review on an already-merged PR, for example) do not count toward
    freshness, while earlier requests keep their full force.
    """
    cache_key = (number, at_or_before)
    if cache_key in _review_request_cache:
        return _review_request_cache[cache_key]
    comments = github_paginated(
        "/issues/" + str(number) + "/comments",
        "Review-request history exceeds bounded page limit",
    )
    newest = None
    for comment in comments:
        if not isinstance(comment, dict):
            raise RuntimeError("Invalid review-request evidence")
        # Canonical parity: the auto-merge receipt contract counts EVERY issue
        # comment carrying the invocation on its own line, with no author
        # filter (.github/workflows/auto-merge-reusable.yml request flag), so
        # this script applies none either. A spurious match only resets
        # freshness and delays qualification - the fail-safe direction.
        body = comment.get("body")
        created = comment.get("created_at")
        # Only a line whose stripped form STARTS with the invocation counts as
        # a request: quoted or mid-sentence mentions must not reset freshness,
        # while a legitimate invocation on its own line still matches
        # case-insensitively.
        if isinstance(body, str) and any(
            re.match(REVIEW_REQUEST_PATTERN, line.strip(), re.IGNORECASE)
            for line in body.split("\n")
        ):
            epoch = _epoch(created)
            if epoch is None:
                raise RuntimeError("Invalid review-request evidence")
            if at_or_before is not None and epoch > at_or_before:
                continue
            if newest is None or epoch > newest:
                newest = epoch
    _review_request_cache[cache_key] = newest
    return newest


def kody_check_receipt(head_sha, number=None, merged_at_epoch=None):
    """A completed Kody check on the PR head, when manual mode leaves no PR review object.

    Freshness follows the auto-merge receipt contract: the numeric app id (not
    only the renamable slug) must own the check, and after a manual review
    request the check must have started at or after the newest request, so a
    stale success cannot qualify a head whose re-review is queued or failed.

    A request posted after the PR merged is ignored (merged_at_epoch): a
    closed PR can still collect a start-review comment, but its head no
    longer moves, so no qualifying re-review can ever answer it and honoring
    the request would block the gate forever.  Requests from before the
    merge keep their full force: the newest of them still defines freshness.
    """
    runs = _check_runs_for(head_sha)
    if runs is None:
        return False
    # A Kody-owned run still queued or in progress on this head supersedes any
    # completed success, whenever it started; qualification waits for it.
    if _kody_run_pending(runs, head_sha):
        return False
    requested = (
        _newest_review_request(number, at_or_before=merged_at_epoch) if number is not None else None
    )
    for run in runs:
        app = run.get("app") if isinstance(run.get("app"), dict) else {}
        output = run.get("output") if isinstance(run.get("output"), dict) else {}
        title = output.get("title") or ""
        summary = output.get("summary") or ""
        started = _epoch(run.get("started_at"))
        completed = _epoch(run.get("completed_at"))
        if (
            run.get("name") == KODY_CHECK_NAME
            and app.get("slug") == KODY_APP_SLUG
            and app.get("id") == KODY_APP_ID
            and run.get("status") == "completed"
            and run.get("conclusion") == "success"
            and title == KODY_CHECK_TITLE
            and summary.startswith(KODY_CHECK_SUMMARY_PREFIX)
            and run.get("head_sha") == head_sha
            and started is not None
            and completed is not None
            and completed >= started
            and (requested is None or started >= requested)
        ):
            return True
    return False


def outstanding_requests(reviews):
    # COMMENTED does not clear a formal request. Only a later decisive review
    # by that same reviewer supersedes its prior decision; never mutate history.
    decisions = {}
    decisive = [
        r
        for r in reviews
        if isinstance(r, dict) and r.get("state") in ("APPROVED", "CHANGES_REQUESTED")
    ]
    if any(type(r.get("id")) is not int for r in decisive):
        raise RuntimeError("Missing formal review sequence")
    for review in sorted(decisive, key=lambda r: r["id"]):
        state = review.get("state")
        if state in ("APPROVED", "CHANGES_REQUESTED"):
            user = review.get("user")
            reviewer = user.get("id") if isinstance(user, dict) else None
            if type(reviewer) is not int:
                raise RuntimeError("Missing formal reviewer identity")
            decisions[reviewer] = state
    return any(state == "CHANGES_REQUESTED" for state in decisions.values())


# Thread resolution is read by cursor until the server says there is no next page, so a PR with more
# than one page of threads is judged on every thread, not on the first 100.  The walk is bounded (page
# cap and one absolute deadline) and fails closed: an error, a malformed page, a missing cursor, a
# repeated cursor, a cap or deadline hit, or any unresolved thread refuses the gate.
THREAD_PAGE_SIZE = 100
THREAD_PAGE_CAP = 30
THREAD_BUDGET_SECONDS = 90
THREAD_QUERY = (
    "query($owner:String!,$repo:String!,$number:Int!,$after:String){repository(owner:$owner,name:$repo)"
    "{pullRequest(number:$number){reviewThreads(first:" + str(THREAD_PAGE_SIZE) + ",after:$after)"
    "{pageInfo{hasNextPage endCursor} nodes{isResolved}}}}}"
)


def require_threads_resolved(number):
    owner, repo = os.environ["GITHUB_REPOSITORY"].split("/")
    deadline = time.monotonic() + THREAD_BUDGET_SECONDS
    cursor = None
    seen = set()
    for _ in range(THREAD_PAGE_CAP):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        body = request_json(
            "https://api.github.com/graphql",
            os.environ["GH_TOKEN"],
            json.dumps(
                {
                    "query": THREAD_QUERY,
                    "variables": {
                        "owner": owner,
                        "repo": repo,
                        "number": int(number),
                        "after": cursor,
                    },
                }
            ).encode(),
            timeout=remaining,
        )
        if not isinstance(body, dict) or body.get("errors"):
            raise RuntimeError("Incomplete review thread evidence")
        try:
            threads = body["data"]["repository"]["pullRequest"]["reviewThreads"]
            info = threads["pageInfo"]
            nodes = threads["nodes"]
            has_next = info["hasNextPage"]
        except (KeyError, TypeError):
            raise RuntimeError("Incomplete review thread evidence") from None
        if (
            type(has_next) is not bool
            or not isinstance(nodes, list)
            or len(nodes) > THREAD_PAGE_SIZE
            or any(not isinstance(t, dict) or type(t.get("isResolved")) is not bool for t in nodes)
        ):
            raise RuntimeError("Incomplete review thread evidence")
        if any(not t["isResolved"] for t in nodes):
            raise RuntimeError("Unresolved or incomplete review thread evidence")
        if not has_next:
            return
        cursor = info.get("endCursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise RuntimeError("Incomplete review thread evidence")
        seen.add(cursor)
    raise RuntimeError("Review thread evidence exceeds bounded page limit")


def reviewed(sha):
    # A target-changing commit must be the merge of a real, non-draft PR.
    prs = github_paginated(
        "/commits/" + sha + "/pulls", "Commit PR association evidence exceeds bounded page limit"
    )
    for pr in prs:
        if not pr.get("merged_at") or pr.get("draft") or pr.get("merge_commit_sha") != sha:
            continue
        number = str(pr["number"])
        reviews = github_paginated(
            "/pulls/" + number + "/reviews", "Review evidence exceeds bounded page limit"
        )
        if outstanding_requests(reviews):
            raise RuntimeError("Changes-requested review needs explicit resolution")
        head = pr.get("head", {}).get("sha")
        if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head):
            continue
        # Freshness counts only requests made at or before the merge: a
        # start-review comment posted after the merge can never be answered by
        # a qualifying re-review, because the PR is closed and its head no
        # longer moves, so honoring it would block the gate forever.  None
        # keeps today's fail-closed behavior when the merge time is unreadable.
        merged_at_epoch = _epoch(pr.get("merged_at"))
        # Only fully shaped review objects are evidence: a malformed entry is
        # not a candidate (and never crashes the gate), while well-formed
        # candidates are unaffected.
        candidates = [
            r
            for r in reviews
            if isinstance(r, dict)
            and type(r.get("id")) is int
            and isinstance(r.get("user"), dict)
            and type(r["user"].get("id")) is int
            and r["user"].get("login") == KODY_APP_SLUG + "[bot]"
            and r.get("state") in ("APPROVED", "COMMENTED")
            and isinstance(r.get("commit_id"), str)
        ]
        matching = [r for r in candidates if r["commit_id"] == head]
        if matching:
            # A review predating the newest review request is stale: only
            # reviews submitted at or after it qualify, matching the
            # freshness rule in the check-run receipt branch.  The request
            # walk itself caps at the merge, so pre-merge requests keep their
            # force and post-merge ones never count.
            requested = _newest_review_request(number, at_or_before=merged_at_epoch)
            fresh = [
                r
                for r in matching
                if requested is None
                or (
                    _epoch(r.get("submitted_at")) is not None
                    and _epoch(r.get("submitted_at")) >= requested
                )
            ]
            # The review-object path is blocked by a pending Kody run exactly
            # like the receipt path; an unavailable check-run list proves
            # nothing, so it cannot qualify either.
            runs = _check_runs_for(head)
            kody_qualified = (
                bool(fresh) and runs is not None and not _kody_run_pending(runs, head)
            ) or kody_check_receipt(head, number, merged_at_epoch=merged_at_epoch)
        else:
            kody_qualified = kody_check_receipt(head, number, merged_at_epoch=merged_at_epoch)
        if not kody_qualified:
            continue
        # GraphQL includes actual thread resolution, unlike review state.
        require_threads_resolved(number)
        return
    raise RuntimeError("Target commit lacks qualified merged Kody-reviewed PR: " + sha)


def probe(target):
    req = urllib.request.Request(target["health"], headers={"User-Agent": m.USER_AGENT})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as response:
            raw = response.read(65537)
            if response.status != 200 or len(raw) > 65536:
                raise RuntimeError("Health failed or oversized")
        if target.get("ok") and json.loads(raw).get("ok") is not True:
            raise RuntimeError("Health not ready")
        if target.get("text") and raw.decode().strip() != target["text"]:
            raise RuntimeError("Invalid health response")
    except (urllib.error.URLError, ValueError, UnicodeError) as exc:
        raise RuntimeError("Health validation failed") from exc


def qualify_credentials():
    # Named delivery is required, but values never enter logs or artifacts.
    if not os.environ.get("CLOUDFLARE_API_TOKEN") or not os.environ.get("GH_TOKEN"):
        raise RuntimeError("Existing release credential delivery missing")
    current_main()
    for name, target in TARGETS.items():
        # A receipt is accepted as proof the credential reads the live targets, so this read
        # must succeed for a stopped Worker too.
        settings = cloudflare("/workers/scripts/" + name + "/settings")
        stopped = guard_tripped(name)
        # This step runs before the release step on every trigger, so failing here stops the
        # other target's release as well.  A stopped Worker is not released, so its release
        # preconditions cannot do that, and it fails its probe by design.  The release step
        # still refuses it and fails the run.
        try:
            preflight_config(target, settings)
            tag = deployed_tag(name)
            if not isinstance(tag, str) or not re.fullmatch(r"[0-9a-f]{40}", tag):
                raise RuntimeError("Missing qualified live version baseline")
            # Bounded live-state evidence for release review: the exact
            # deployed ref per target - worker name and commit sha only, the
            # same value a real release prints in its verification line.
            print("Baseline: " + name + " " + tag)
        except (RuntimeError, OSError, KeyError, ValueError):
            if not stopped:
                raise
            print("Stopped by the budget guard; release preconditions unproven: " + name)
            continue
        if stopped:
            print("Stopped by the budget guard; probe skipped: " + name)
            continue
        probe(target)
    print("Existing credential delivery and scoped live reads qualified; no deployment")


def workflow_credential_steps(text):
    """The text of the workflow steps that deliver and qualify the credential."""
    lines = text.splitlines()
    blocks = []
    for name in CREDENTIAL_STEPS:
        starts = [i for i, line in enumerate(lines) if line.strip() == "- name: " + name]
        if len(starts) != 1:
            raise RuntimeError("Credential step not found: " + name)
        indent = len(lines[starts[0]]) - len(lines[starts[0]].lstrip())
        block = [lines[starts[0]]]
        for line in lines[starts[0] + 1 :]:
            depth = len(line) - len(line.lstrip())
            if line.strip() and depth <= indent:
                break
            block.append(line)
        blocks.append("\n".join(block).rstrip())
    return blocks


def credential_source_changed(source):
    # A credential-unrelated edit keeps the proof; a change to how the credential is
    # fetched, scoped or qualified voids it until a new nondeployment run is recorded.
    try:
        return _credential_source_diff(source)
    except subprocess.CalledProcessError:
        # The qualified source can sit outside this checkout's history: a
        # deployed commit orphaned by a later rewrite reads as "bad object",
        # and that bare git crash killed every scheduled run (AFC-1017).
        # Fetch that one commit and judge again.  A source that still cannot
        # be seen is a refusal that says so: never a pass, never a crash.
        try:
            git("fetch", "--no-tags", "origin", source)
        except subprocess.CalledProcessError:
            pass
        try:
            return _credential_source_diff(source)
        except subprocess.CalledProcessError:
            raise RuntimeError(
                "Credential qualification source "
                + source
                + " is not visible in this checkout and could not be fetched; "
                "refusing to treat it as unchanged"
            )


def _credential_source_diff(source):
    if git("diff", "--name-only", source, "HEAD", "--", *CREDENTIAL_PATHS):
        return True
    qualified = git("show", source + ":" + CREDENTIAL_WORKFLOW)
    current = git("show", "HEAD:" + CREDENTIAL_WORKFLOW)
    return workflow_credential_steps(qualified) != workflow_credential_steps(current)


def credential_receipt():
    path = pathlib.Path("docs/releases/alert-credentials-qualified.json")
    if not path.exists():
        return False
    receipt = json.loads(path.read_text())
    run_id = receipt.get("run_id")
    source = receipt.get("source_sha", "")
    if type(run_id) is not int or run_id <= 0 or not re.fullmatch(r"[0-9a-f]{40}", source):
        raise RuntimeError("Invalid credential qualification receipt")
    if receipt.get("gate") != RECEIPT_GATE:
        raise RuntimeError("Credential qualification receipt predates this gate; record a new one")
    run = github("/actions/runs/" + str(run_id))
    if (
        receipt.get("nondeployment") is not True
        or run.get("event") != "workflow_dispatch"
        or run.get("conclusion") != "success"
        or run.get("status") != "completed"
        or run.get("head_sha") != source
        or run.get("head_branch") != "main"
        or run.get("path") != ".github/workflows/alert-workers-deploy.yml"
    ):
        raise RuntimeError("Unqualified credential delivery run")
    jobs = github("/actions/runs/" + str(run_id) + "/jobs?per_page=100")
    jobs_list = jobs.get("jobs")
    if not isinstance(jobs_list, list) or jobs.get("total_count") != len(jobs_list):
        raise RuntimeError("Incomplete qualification job evidence")
    steps = [step for job in jobs_list for step in job.get("steps", [])]
    qualification = [
        step
        for step in steps
        if step.get("name") == "Qualify existing credential delivery without deployment"
    ]
    release = [
        step
        for step in steps
        if step.get("name") == "Verify reviews and release exact alert targets"
    ]
    if (
        len(qualification) != 1
        or qualification[0].get("conclusion") != "success"
        or len(release) != 1
        or release[0].get("conclusion") != "skipped"
    ):
        raise RuntimeError("Run did not prove nondeployment qualification")
    # Receipt itself arrives in a separately reviewed follow-up; the source that
    # delivers the credential must still match what the receipt qualified.
    if credential_source_changed(source):
        raise RuntimeError("Credential qualification source changed")
    return True


def main():
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, timeout=30).strip()
    if current_main() != sha:
        # A superseded run has nothing to deploy; it must exit cleanly even when
        # the checkout predates a valid credential receipt.
        print("Superseded")
        return
    if not credential_receipt():
        raise RuntimeError("Missing credential qualification receipt; deployment blocked")
    runs = github(
        "/actions/workflows/ci.yml/runs?branch=main&event=push&head_sha=" + sha + "&per_page=100"
    )["workflow_runs"]
    if not any(
        r["head_sha"] == sha and r["status"] == "completed" and r["conclusion"] == "success"
        for r in runs
    ):
        raise RuntimeError("Exact-main CI has not passed")
    tripped = []
    for name, target in TARGETS.items():
        # Never reconcile over the budget guard, and let the other target proceed.
        if guard_tripped(name):
            print("Stopped by the budget guard; re-arm by hand: " + name)
            tripped.append(name)
            continue
        live = deployed_tag(name)
        if not isinstance(live, str) or not re.fullmatch(r"[0-9a-f]{40}", live):
            raise RuntimeError("No exact release baseline for " + name)
        subprocess.run(["git", "cat-file", "-e", live + "^{commit}"], check=True, timeout=300)
        # Only this Worker's own files make it a release: a redeploy restarts its
        # Durable Object, so an unrelated merge must leave it alone.
        if not m.worker_changed(live, sha, target):
            probe(target)
            continue
        subprocess.run(["git", "merge-base", "--is-ancestor", live, sha], check=True, timeout=300)
        if git("diff", "--name-only", live, sha, "--", target["config"]):
            raise RuntimeError("Deployment configuration change requires manual reconciliation")
        commits = subprocess.check_output(
            [
                "git",
                "rev-list",
                "--first-parent",
                live + ".." + sha,
                "--",
                target["root"],
                *RELEASE_REVIEW_PATHS,
            ],
            text=True,
            timeout=30,
        ).splitlines()
        if not commits:
            raise RuntimeError("Changed source without reviewable commit evidence")
        if len(commits) > 50:
            raise RuntimeError("Release range exceeds bounded review limit")
        for commit in commits:
            reviewed(commit)
        # Automated code releases cannot provision bindings: see preflight_config.
        settings = cloudflare("/workers/scripts/" + name + "/settings")
        preflight_config(target, settings)
        tests = glob.glob(target["root"] + "src/*.test.js")
        if not tests:
            raise RuntimeError("Missing enforced target tests")
        subprocess.run(["node", "--test", *tests], check=True, timeout=300)
        probe(target)
        if current_main() != sha:
            print("Superseded before release")
            return
        if guard_tripped(name):
            print("Stopped by the budget guard; re-arm by hand: " + name)
            tripped.append(name)
            continue
        subprocess.run(
            [
                "scripts/simple-tools-mcp/node_modules/.bin/wrangler",
                "deploy",
                "--config",
                target["config"],
                "--keep-vars",
                "--strict",
                "--tag",
                sha,
                "--message",
                "reviewed main " + sha,
            ],
            check=True,
            timeout=600,
            env={
                **os.environ,
                "CLOUDFLARE_ACCOUNT_ID": m.ACCOUNT,
                "WRANGLER_SEND_METRICS": "false",
            },
        )
        after = cloudflare("/workers/scripts/" + name + "/settings")
        for key in set(settings) | set(after):
            if key != "annotations" and settings.get(key) != after.get(key):
                raise RuntimeError("Unexpected settings change: " + key)
        if deployed_tag(name) != sha:
            raise RuntimeError("Wrong version receipt")
        probe(target)
        print("Verified exact release: " + name + " " + sha)
    if tripped:
        raise RuntimeError("Release refused, budget guard tripped: " + ", ".join(tripped))


if __name__ == "__main__":
    if sys.argv[1:] == ["--qualify-only"]:
        qualify_credentials()
    elif sys.argv[1:]:
        raise SystemExit("Unknown release arguments")
    else:
        main()
