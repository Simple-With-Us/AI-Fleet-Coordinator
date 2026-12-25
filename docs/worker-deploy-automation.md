# Worker deploy automation

Two pipelines deploy this repository's Workers, and each Worker belongs to exactly one.  `scripts/worker-targets.json` is the one mapping: its `deployer` field names the pipeline and its `paths` name that Worker's own files.

| Worker | Pipeline | Gate |
| --- | --- | --- |
| `simple-tools-mcp` | `.github/workflows/worker-deploy.yml` | `WORKER_DEPLOY_ENABLED` and `SIMPLE_TOOLS_MCP_DEPLOY_ENABLED`, both `true` since 2026-11-27 |
| `alert-ingress` | `.github/workflows/alert-workers-deploy.yml` | A reviewed credential qualification receipt, plus the per-commit review gate |

`pr-conflict-watch` was the alert pipeline's second target until it was retired on 2026-11-06 at the owner's request.  It had posted no alert since Oct 21, and its source, its target entry and its Zulip cutover receipt gate were removed.  `alert-ingress` is now the alert pipeline's only target, and the pipeline keeps its multi-target handling for a future one.

Both pipelines test current main, serialize deployments, recheck main immediately before mutation, tag the Worker version with the exact SHA, verify 100% production routing to that version, then probe it.  The mapped publisher uploads an immutable version with `--keep-vars` and `--strict`, identifies exactly one newly uploaded version with the commit tag, rechecks main, the usage guard and the live deployment, then promotes that version at 100 percent without editing custom-domain routes. Upload and promotion each have a finite timeout. A failed promotion or receipt does not count as deployment proof.  Existing schema, bindings and migrations remain owned by each Worker's reviewed configuration.  Every probe and API request sends an explicit User-Agent, because Cloudflare answers error 1010 to Python's default one.  Neither workflow deletes a Worker secret.  The mapped pipeline lists secret drift by name and puts a secret only when `WORKER_SECRET_SYNC_APPLY` is exactly `true`.  That variable is unset in this repository, so a run does not rotate secrets unless the owner sets it.  The mapped publisher reads `CLOUDFLARE_ST_MCP_DEPLOY` from Fleet-OPS prod `/cloudflare`; its dedicated read-only service-token binding is `AFC_WORKER_DEPLOY_INFISICAL_TOKEN`. Alert publishing retains its separate release credential.  Do not widen access or publish private receipt data to satisfy a probe.

## What Makes A Deploy

A redeploy replaces every isolate and restarts the Worker's Durable Objects, which drops in-memory caches and unflushed buffers.  So a merge that touches none of a Worker's own files must not deploy it.

On every trigger, the script compares the live version's tag with main over that target's `paths`, minus its `ignore` globs (tests, READMEs).  No difference means no deploy, however many commits main has moved.  A change to a deploy script or workflow alone therefore deploys nothing; the push filter on `worker-deploy.yml` lets such a change run its tests.  Any doubt (no tag, a malformed tag, a tag that is not an ancestor of main) counts as changed.

The mapped pipeline applies the same comparison when main moves during a run.  The tests take minutes, so another merge often lands before the publish step.  If that merge changes none of the Worker's files, the run publishes the commit it tested, because that merge starts no run of its own (AFC-1100: on Dec 24 a run stopped for an unrelated merge, reported success and left a merged change undeployed).  If the merge does change them, or the new head cannot be fetched or compared, the run publishes nothing and asks the workflow for another run.  That chain is capped: the requeues wait 60, 120 and 240 seconds, and a fourth supersession asks for nothing, so the next scheduled tick is the next run.  After the upload it fails instead, and production stays on the old version.

A green run is not proof that anything was published.  A green run that leaves a change unpublished carries a `Nothing published` warning with the reason, and the warning says when the requeue cap was reached.  The proof is the live deployment's message, `main <sha>`.

A test walks every target's imports from its Wrangler `main` and fails if one falls outside that target's `paths`, because a missed path would leave a change undeployed.

### Finding The Live Tag

`wrangler secret put` creates an untagged version holding the same code, so the scripts walk back past those to the tag they copied.  They stop at any other untagged version, because a hand or API upload may hold different code.  The version they reach must also be the one deployed before the secret change.  After a rollback or an upload that was never deployed the next lower number is not the code that was live, so the answer is unknown.  The alert pipeline then refuses with "No exact release baseline" until a tagged deploy sets one, and the mapped pipeline treats the Worker as changed.

### Live Limits

An upload that does not declare `limits` removes live CPU and subrequest limits:  on Nov 4 at 8:25 PM an API upload with no limits removed the ones live on `simple-tools-mcp`.  Both pipelines therefore refuse a deploy when the live Worker has a limit its config does not declare, so declare it in the config first.  A changed value in the config is allowed by the mapped pipeline.  In the alert pipeline any `wrangler.toml` change stays a manual reconciliation, as it was.

## The Budget Guard

The account watchdog stops a Worker by leaving a `workers/message` that starts with `GUARD-TRIPPED`.  Reconciling to main would silently undo that, so both pipelines read the live deployment and version first, and again just before upload, then refuse with a failed run.  In the alert pipeline any other target still proceeds, because qualification does not fail on a stopped Worker's probe.  The settings read must still succeed, so a receipt shows the credential reached it.  Its config and tag baseline are checked but cannot fail the step, because a stopped Worker is not released, and its probe is skipped.  Re-arming is manual:  fix the cause, then deploy by hand with a normal message or run the watchdog's `rearm`, and the next run reconciles as usual.  The refusal reads only the newest deployment.  Any later deployment clears it, including a `wrangler secret put`, so do not change a stopped Worker's secrets by hand before you mean to re-arm it.

## Alert Worker Receipts

The alert pipeline needs `docs/releases/alert-credentials-qualified.json` before its first release.  It records one successful nondeployment run, proving the credential reaches the workflow and reads each target, with the release step skipped.

The receipt is void only when what it proved changes: the workflow's two credential steps (matched by name) or `scripts/infisical-fetch.mjs`.  A lockfile, an action bump or a target list change leaves it valid.  Those are not left unguarded: every commit in the release range that touches `RELEASE_PATHS` must still be a merged pull request with a qualified Kody review and resolved threads, or the release refuses.

To record a receipt:

1. Dispatch `Deploy reviewed alert Workers` on main with `qualify_only` true.
2. Open a pull request setting `run_id`, `source_sha` (the run's head), `nondeployment: true` and `gate: 2` in the receipt file, and merge it after review.

`gate` must match `RECEIPT_GATE` in `scripts/deploy-alert-workers.py`, so a receipt recorded before the gate narrowed cannot arm a release by itself.

## Arming `simple-tools-mcp`

Autonomous deploy-on-merge is approved for all maintained Workers. Activation still requires working credential delivery, preserved settings and authenticated functional proof.

CI reads the service-only MCP canary bearer from Infisical Fleet-OPS prod `/cloudflare` through its dedicated finite read-only service token. No seat bearer is delivered to CI. The canary authenticates on the real MCP route, initializes, lists the single `deploy_canary` tool and calls it for a fixed read-only answer. It grants no seat, upstream, storage or delegation capability. Missing credentials or failed proof block publishing. The same service proof runs before upload and after exact promotion, including no-change runs.

The old live Worker does not implement this service path. Its one-time bootstrap is separate from routine CI: the operator proves existing live MCP through its own working transport, verifies current reviewed main, limits and guard, publishes exactly that main with the reviewed immutable-receipt publisher, then proves the dedicated service canary against the exact100percent live version. Only successful postproof permits arming `WORKER_DEPLOY_ENABLED` and `SIMPLE_TOOLS_MCP_DEPLOY_ENABLED`. Previews remain disabled. An operator preproof does not certify the old live publisher canary path.  That arming is done: both variables were set to `true` on 2026-11-27, the Deploy mapped Workers run 46940971394 succeeded on 2026-12-02 with the deploy step green, and the Worker was deployed that day.

Once armed, a deploy waits if the Worker was deployed in the last hour, and the next scheduled run retries, so a burst of merges cannot restart Durable Objects repeatedly. A failed postproof fails the run and leaves the version live for deliberate recovery, never a blind rollback over an external writer. Secret drift remains a separate disabled-by-default gate.

## Rollback And Roll-Forward

While a pipeline is on, a dashboard or `wrangler rollback` of a Worker whose files differ from main is replaced within about 30 minutes.  To hold a manual rollback of `simple-tools-mcp`, first set `SIMPLE_TOOLS_MCP_DEPLOY_ENABLED` to anything other than `true`, then roll back.  To hold one of an alert Worker, disable `Deploy reviewed alert Workers`, then roll back.  The durable rollback is a revert pull request on main, which the pipeline deploys and verifies like any other merge.

The pre-deploy probe is deliberately fail-closed: neither pipeline mutates a Worker whose live version is unhealthy or whose probe credentials are missing.  Recovering a broken live Worker is an operator action (pause as above, then `wrangler rollback` or a manual `wrangler deploy --tag <sha>` of the fix).

No public health bypass is introduced.  Ambiguous `start-jays-services`, `fleet-share-api` and the BotFleet broker are not included.  No iOS workflow is changed.

CI reads the mapped Cloudflare token from Fleet-OPS prod `/cloudflare` using `AFC_WORKER_DEPLOY_INFISICAL_TOKEN`. The separate alert publisher reads its credential from `/alert-workers-release` using `AFC_ALERT_WORKERS_INFISICAL_TOKEN`. Readers are exact-folder and read-only, never root-wide. See `worker-deploy-service-credentials.md` for renewal and source locators.

The source migration also requires explicit project configuration before activation.  Telemetry snippet generation requires the component-specific `INFISICAL_TELEMETRY_CONFIG_PROJECT_ID` alongside `INFISICAL_TELEMETRY_CONFIG_READ_TOKEN`; the generic `INFISICAL_PROJECT_ID` never supplies this bootstrap.  Before running the telemetry generator, stage and read back the exact project's dedicated selector and reader binding together.  Wise relay execution requires `INFISICAL_FLEET_OPS_PROJECT_ID` alongside `WISE_RELAY_INFISICAL_TOKEN`.  Missing or malformed project configuration fails before network access, and token metadata must match the independently configured project.

The reusable Wise workflow retains the secret-based project configuration route used by the alert-worker deploy job.  A caller with an explicit secrets map must forward `wise_infisical_project_id: ${{ secrets.INFISICAL_FLEET_OPS_PROJECT_ID }}` and `wise_infisical_token`; a caller using `secrets: inherit` may supply the canonical `INFISICAL_FLEET_OPS_PROJECT_ID` and `WISE_RELAY_INFISICAL_TOKEN` names.  Before enabling `use_wise_relay` or updating its pinned reusable revision, stage the exact consuming repository's project and reader bindings, verify names-only delivery metadata, and run the bounded grant/project readback in the activation plan.  Source review does not establish these live bindings, install credentials, or activate a runtime.

Provisioning and registering either token is a separate setup step.  This code change
does not establish that either GitHub secret has been configured; deployment remains
off until the token binding and registry scope are verified.

The fleet-facts and needs-owner standalone installers carry the shared scoped client (`fleet_infisical.py`) alongside fleet_knobs.  They do not install a reader CLI.  Before activating either consumer, install its reviewed stable copy and stage its dedicated `FLEET_KNOBS_INFISICAL_TOKEN` reader with the established AI Fleet Coordinator project, prod environment, exact root folder, and read-only permission.  The explicit reader is still checked against that independent expected authority before any named secret read; no ambient project selector or machine login supplies a fallback.
