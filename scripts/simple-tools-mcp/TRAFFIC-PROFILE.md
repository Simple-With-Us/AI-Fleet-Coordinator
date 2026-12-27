# Worker Traffic Profile

Use `worker_traffic_sample` to find where the hosted Worker's requests go before claiming a Free-plan saving.  The profile samples the HTTP fetch handler, not cron or other non-HTTP invocations.  It emits no request bodies, tool names, raw URLs, headers, or caller identifiers.  It adds no extra body read.

## Check Sample Coverage

1. Verify the running Worker script and version.  Pull its invocation totals and sample logs for the same complete UTC hour or day, with the same version and traffic scope.  Exclude cron and other non-HTTP invocations from the matched sample denominator, but keep them in the account-wide budget.  If the query cannot align the scope, report that gap instead of estimating savings.
2. Include every eligible HTTP request in the denominator, including samples whose RPC category is `unclassified`.  The fast path can hand requests with browser Origin, absent or unusable Content-Length, or another unsupported shape to the SDK without parsing their RPC category.  That missingness is not random: never apply the classified-only proportions across all traffic.  Treat unknowns as zero verified avoidance, not as lifecycle traffic.
3. Compare observed sample yield with the provider's matched eligible HTTP count and the configured 1-in-32 draw.  Cloudflare Logs may apply its own adaptive sampling.  Account for that separately using the matched Cloudflare data; if effective inclusion or coverage is unknown, report counts and known gaps, not a projected account saving.

## Size Only Verified Avoidance

An `initialize`, `list`, `notification` or `ping` bucket describes an observed frame, not a removable request.  Only count the subset verified to disappear with a tested change for the same client behavior and workload.  Do not count requests merely moved within this same metered account, real tools lost to a throttle, or extra retries generated downstream.  Report the safely avoided requests, their share of all eligible HTTP, and the remaining unclassified share.  Subtract verified savings from account-wide totals separately on representative quiet and heavy days, using the conservative estimate where there is sampling uncertainty.

For the Dec 18 example, 160,010 account requests need 60,010 fewer to reach 100,000 with zero margin, or 75,010 fewer to reach the 85,000 readiness target.  A single good average is not a pass.  The existing [downgrade checklist](../../docs/cloudflare-workers.md#downgrade-checklist) requires sustained headroom plus a Free-limit rehearsal.  Worker CPU is per invocation; check the tail separately, and verify Durable Object requests, duration, rows and storage, KV operation peaks, and the other relevant service limits before making a plan decision.
