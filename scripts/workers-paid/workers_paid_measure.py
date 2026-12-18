#!/usr/bin/env python3
"""Deterministic measurement for the Workers Paid downgrade decision.

Replaces the agent-interpreted measurement half of the
workers-paid-downgrade-reminder cron job.  It refreshes the Cloudflare OAuth
token through the cf CLI, reads the token from the cf config in-process (the
token is never printed), measures the last 28 full UTC days on the
Usage.Jays.Services account against the fixed Free-tier caps for every
metric that differs between the plans, and prints exactly one verdict as
its first line:

  VERDICT REPORT   the full all-metrics decision report follows
  VERDICT BLOCKED  a named source could not be read; the reason follows --
                   never a silent pass

Rules (from the job body, Jay, 2026-11-28 / 2026-11-30):

- Every Paid-vs-Free report covers EVERY metric that differs between the
  plans, with an explicit fit statement per metric: (1) Workers requests
  per day vs the Free 100,000/day hard cap; (2) Workers CPU time as the
  average CPU per invocation vs the Free 10 ms cap, naming days where the
  daily average alone exceeds 10 ms; (3) Durable Object requests per day
  vs 100,000/day; (4) Durable Object duration (GB-s per day) vs 13,000/day;
  (5) Durable Object storage vs 1 GB.  Observability is reported separately
  and last: it is a separate paid subscription that a Workers downgrade
  does not remove.
- The account id arrives as WORKERS_PAID_ACCOUNT_ID from the wrapper (this
  repo is public, so the id stays out of git; it is not a credential).
- The four primary datasets are strict: a dataset that returns no rows, a
  GraphQL error, or an unreadable token prints VERDICT BLOCKED.
- Durable Object storage follows the job body's own conditional ("measure
  storage if the dataset returns rows"): durableObjectsStorageGroups has
  returned no rows for this account on every check, so when it returns no
  rows the report says so in the open on the storage line instead of
  dropping the metric.  When it does return rows, the highest stored-bytes
  day is measured against the 1 GB cap like every other metric.
- A date inside the window with no row in a dataset counts as zero
  recorded activity for that dataset's totals.

The downgrade itself stays Jay's confirmation in chat; this script only
produces the comparison and asks for that confirmation.

Overrides (the cron job sets only WORKERS_PAID_ACCOUNT_ID):
  WORKERS_PAID_ACCOUNT_ID  Cloudflare account tag (required)
  WORKERS_PAID_CF_BIN      cf CLI binary (default ~/workspace/.tools/cf/bin/cf)
  WORKERS_PAID_CF_CONFIG   cf OAuth config (default ~/.config/cloudflare/config/default.json)
"""

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

GRAPHQL_URL = "https://api.cloudflare.com/client/v4/graphql"

FREE_WORKERS_REQUESTS_PER_DAY = 100_000
FREE_WORKERS_CPU_MS_PER_INVOCATION = 10.0
FREE_DO_REQUESTS_PER_DAY = 100_000
FREE_DO_DURATION_GBS_PER_DAY = 13_000.0
FREE_DO_STORAGE_BYTES = 1_000_000_000

WINDOW_DAYS = 28


def blocked(reason):
    print("VERDICT BLOCKED")
    print(f"Workers Paid downgrade measurement: {reason}")
    sys.exit(0)


def refresh_and_read_token(cf_bin, cf_config):
    """Force the cf CLI to refresh its OAuth token, then read it in-process."""
    env = {k: v for k, v in os.environ.items() if k != "CLOUDFLARE_API_TOKEN"}
    try:
        proc = subprocess.run(
            [cf_bin, "auth", "whoami"],
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
    except Exception as exc:
        blocked(
            f"the cf CLI could not be run to refresh the Cloudflare OAuth token ({exc}).  The measurement did not run."
        )
    if proc.returncode != 0:
        blocked(
            "the cf CLI OAuth check failed, so the Cloudflare token could not be refreshed.  The measurement did not run."
        )
    try:
        whoami = json.loads(proc.stdout)
    except Exception:
        blocked(
            "the cf CLI OAuth check returned output that could not be parsed.  The measurement did not run."
        )
    if not isinstance(whoami, dict):
        blocked(
            "the cf CLI OAuth check returned output that was not a JSON object.  The measurement did not run."
        )
    if not whoami.get("authenticated") or not whoami.get("tokenValid"):
        blocked(
            "the cf CLI reports the Cloudflare OAuth login is not authenticated.  The measurement did not run."
        )
    try:
        with open(cf_config) as fh:
            config = json.load(fh)
        token = config["oauth_token"]
    except Exception:
        blocked(
            "the Cloudflare OAuth token could not be read from the cf config after refresh.  The measurement did not run."
        )
    if not token:
        blocked(
            "the cf config holds no oauth_token value after refresh.  The measurement did not run."
        )
    return token


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects, so the bearer <redacted> is never forwarded to another origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def gql(token, dataset, selection, account_id, start, end):
    query = (
        "query($tag: String!, $start: Date!, $end: Date!) { viewer { accounts("
        "filter: { accountTag: $tag }) { "
        f"{dataset}(limit: 10000, filter: {{ date_geq: $start, date_leq: $end }}) "
        f"{{ {selection} dimensions {{ date }} }} }} }} }}"
    )
    body = json.dumps(
        {
            "query": query,
            "variables": {"tag": account_id, "start": start, "end": end},
        }
    ).encode()
    req = urllib.request.Request(
        GRAPHQL_URL,
        data=body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(req, timeout=120) as resp:
            payload = json.load(resp)
    except urllib.error.HTTPError as exc:
        blocked(
            f"the Cloudflare GraphQL request for {dataset} was refused (HTTP {exc.code}).  The measurement is incomplete, so no report was produced."
        )
    except Exception as exc:
        blocked(
            f"the Cloudflare GraphQL request for {dataset} failed ({exc}).  The measurement is incomplete, so no report was produced."
        )
    if payload.get("errors"):
        message = payload["errors"][0].get("message", "unknown error")
        blocked(
            f"the Cloudflare GraphQL request for {dataset} returned an error ({message}).  The measurement is incomplete, so no report was produced."
        )
    try:
        return payload["data"]["viewer"]["accounts"][0][dataset]
    except Exception:
        blocked(
            f"the Cloudflare GraphQL answer for {dataset} did not have the expected shape.  The measurement is incomplete, so no report was produced."
        )


def by_date(rows, field, agg, dataset):
    out = {}
    for index, row in enumerate(rows):
        date = None
        value = None
        if isinstance(row, dict):
            dimensions = row.get("dimensions")
            aggregate = row.get(agg)
            if isinstance(dimensions, dict) and isinstance(aggregate, dict):
                date = dimensions.get("date")
                value = aggregate.get(field)
        if (
            not isinstance(date, str)
            or not isinstance(value, (int, float))
            or isinstance(value, bool)
        ):
            blocked(
                f"the Cloudflare GraphQL answer for {dataset} held a malformed row at index {index}.  The measurement is incomplete, so no report was produced."
            )
        out[date] = value
    return out


def fmt_int(value):
    return f"{int(round(value)):,}"


def fmt_date(iso):
    return datetime.strptime(iso, "%Y-%m-%d").strftime("%b %d, %Y")


def over_days(series, cap, dates):
    return [(d, series[d]) for d in dates if series.get(d, 0) > cap]


def requests_metric_lines(label, series, total, cap, dates):
    over = over_days(series, cap, dates)
    lines = []
    if over:
        named = "; ".join(f"{fmt_date(d)} at {fmt_int(v)}" for d, v in over)
        lines.append(
            f"Does not fit on {len(over)} day(s), over the {fmt_int(cap)}/day cap: {named}."
        )
    else:
        peak_date = max(dates, key=lambda d: series.get(d, 0))
        lines.append(
            f"Fits inside the Free tier on all {len(dates)} days; the highest day was "
            f"{fmt_date(peak_date)} at {fmt_int(series.get(peak_date, 0))}."
        )
    lines.append(f"Total for the window: {fmt_int(total)}.")
    return lines


def main():
    account_id = os.environ.get("WORKERS_PAID_ACCOUNT_ID", "").strip()
    if not account_id:
        blocked(
            "WORKERS_PAID_ACCOUNT_ID is not set, so the account to measure is unknown.  The measurement did not run."
        )
    cf_bin = os.environ.get(
        "WORKERS_PAID_CF_BIN", os.path.expanduser("~/workspace/.tools/cf/bin/cf")
    )
    cf_config = os.environ.get(
        "WORKERS_PAID_CF_CONFIG", os.path.expanduser("~/.config/cloudflare/config/default.json")
    )

    token = refresh_and_read_token(cf_bin, cf_config)

    today_utc = datetime.now(UTC).date()
    end = today_utc - timedelta(days=1)
    start = end - timedelta(days=WINDOW_DAYS - 1)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(WINDOW_DAYS)]
    start_s, end_s = dates[0], dates[-1]

    workers_rows = gql(
        token,
        "workersInvocationsAdaptive",
        "sum { requests cpuTimeUs }",
        account_id,
        start_s,
        end_s,
    )
    if not workers_rows:
        blocked(
            "the workersInvocationsAdaptive dataset returned no rows for the window.  The measurement is incomplete, so no report was produced."
        )
    do_req_rows = gql(
        token,
        "durableObjectsInvocationsAdaptiveGroups",
        "sum { requests }",
        account_id,
        start_s,
        end_s,
    )
    if not do_req_rows:
        blocked(
            "the durableObjectsInvocationsAdaptiveGroups dataset returned no rows for the window.  The measurement is incomplete, so no report was produced."
        )
    do_dur_rows = gql(
        token, "durableObjectsPeriodicGroups", "sum { duration }", account_id, start_s, end_s
    )
    if not do_dur_rows:
        blocked(
            "the durableObjectsPeriodicGroups dataset returned no rows for the window.  The measurement is incomplete, so no report was produced."
        )
    storage_rows = gql(
        token, "durableObjectsStorageGroups", "max { storedBytes }", account_id, start_s, end_s
    )

    w_requests = by_date(workers_rows, "requests", "sum", "workersInvocationsAdaptive")
    w_cpu_us = by_date(workers_rows, "cpuTimeUs", "sum", "workersInvocationsAdaptive")
    do_requests = by_date(
        do_req_rows, "requests", "sum", "durableObjectsInvocationsAdaptiveGroups"
    )
    do_duration = by_date(do_dur_rows, "duration", "sum", "durableObjectsPeriodicGroups")

    w_req_total = sum(w_requests.get(d, 0) for d in dates)
    w_cpu_total = sum(w_cpu_us.get(d, 0) for d in dates)
    do_req_total = sum(do_requests.get(d, 0) for d in dates)
    do_dur_total = sum(do_duration.get(d, 0.0) for d in dates)

    # Per-day average CPU per invocation in ms; days with no invocations
    # have no average and cannot breach the per-invocation cap.
    cpu_avg = {}
    for d in dates:
        reqs = w_requests.get(d, 0)
        if reqs:
            cpu_avg[d] = w_cpu_us.get(d, 0) / reqs / 1000.0
    cpu_over = [
        (d, cpu_avg[d])
        for d in dates
        if d in cpu_avg and cpu_avg[d] > FREE_WORKERS_CPU_MS_PER_INVOCATION
    ]
    overall_cpu_avg = (w_cpu_total / w_req_total / 1000.0) if w_req_total else 0.0

    out = []
    out.append("VERDICT REPORT")
    out.append("Workers Paid Downgrade Decision — Usage.Jays.Services")
    out.append("")
    out.append(
        "Jay's direction (Nov 28, 2026): remove Workers Paid and return to Free; "
        "keep-Paid is not settled.  This report carries the fresh all-metrics "
        "measurement for the Dec 24, 2026 decision.  The current Paid period runs "
        "Nov 27 – Dec 27, 2026 and was already billed on Nov 27, so this decision "
        "decides whether Paid continues past the Dec 27 period end, three days later."
    )
    out.append("")
    out.append(
        f"Measurement window: the last {WINDOW_DAYS} full UTC days, "
        f"{fmt_date(start_s)} – {fmt_date(end_s)}."
    )
    out.append("")
    out.append("Per-Metric Fit Against the Free Tier")
    out.append("")

    out.append("1. Workers Requests (Free cap: 100,000 per day, hard cap)")
    for line in requests_metric_lines(
        "workers", w_requests, w_req_total, FREE_WORKERS_REQUESTS_PER_DAY, dates
    ):
        out.append(line)
    out.append("")

    out.append("2. Workers CPU Time (Free cap: 10 ms average per invocation)")
    out.append(
        f"Average CPU per invocation across the window: {overall_cpu_avg:.2f} ms "
        f"(from {fmt_int(w_cpu_total)} µs of CPU over {fmt_int(w_req_total)} invocations)."
    )
    if cpu_over:
        named = "; ".join(f"{fmt_date(d)} at {v:.2f} ms" for d, v in cpu_over)
        out.append(
            f"Does not fit on {len(cpu_over)} day(s), where the daily average alone "
            f"exceeded 10 ms: {named}."
        )
    elif cpu_avg:
        peak_date = max(cpu_avg, key=lambda d: cpu_avg[d])
        out.append(
            f"Fits inside the Free tier on all {WINDOW_DAYS} days; the highest daily "
            f"average was {cpu_avg[peak_date]:.2f} ms on {fmt_date(peak_date)}."
        )
    out.append("")

    out.append("3. Durable Object Requests (Free cap: 100,000 per day, hard cap)")
    for line in requests_metric_lines(
        "do", do_requests, do_req_total, FREE_DO_REQUESTS_PER_DAY, dates
    ):
        out.append(line)
    out.append("")

    out.append("4. Durable Object Duration (Free cap: 13,000 GB-s per day)")
    dur_over = over_days(do_duration, FREE_DO_DURATION_GBS_PER_DAY, dates)
    peak_date = max(dates, key=lambda d: do_duration.get(d, 0.0))
    if dur_over:
        named = "; ".join(f"{fmt_date(d)} at {fmt_int(v)} GB-s" for d, v in dur_over)
        out.append(
            f"Does not fit on {len(dur_over)} day(s), over the 13,000 GB-s/day cap: {named}."
        )
    else:
        out.append(
            f"Fits inside the Free tier on all {WINDOW_DAYS} days; the highest day was "
            f"{fmt_date(peak_date)} at {fmt_int(do_duration.get(peak_date, 0.0))} GB-s."
        )
    out.append(f"Total for the window: {fmt_int(do_dur_total)} GB-s.")
    out.append("")

    out.append("5. Durable Object Storage (Free cap: 1 GB)")
    if storage_rows:
        storage = by_date(
            storage_rows, "storedBytes", "max", "durableObjectsStorageGroups"
        )
        peak_date = max(storage, key=lambda d: storage[d])
        peak = storage[peak_date]
        fit = "fits inside" if peak <= FREE_DO_STORAGE_BYTES else "exceeds"
        out.append(
            f"Highest stored bytes in the window: {fmt_int(peak)} bytes "
            f"({peak / 1_000_000_000:.2f} GB) on {fmt_date(peak_date)} — {fit} the 1 GB Free cap."
        )
    else:
        out.append(
            "The storage dataset (durableObjectsStorageGroups) returned no rows for "
            "this window, so Durable Object storage is not measured here; it has "
            "returned no rows for this account on every check so far.  Every other "
            "metric in this report is measured."
        )
    out.append("")

    out.append("What the Numbers Mean")
    out.append("")
    out.append(
        "The deciding metrics are Workers requests and Durable Object requests "
        "against the Free plan's 100,000/day hard caps.  A normal day runs about "
        "20,000 Durable Object requests; every past exceedance was a "
        "things-going-wrong day, which is exactly when SeatGate is most needed.  "
        "Downgrading accepts that hard-cutoff risk on spike days in exchange for "
        "ending all uncapped metered exposure.  Downgrading would save the $5/mo "
        "base plus projected overage of roughly $0.15."
    )
    out.append("")
    out.append(
        "Jay set $5.00 Spend limits (Beta) on Nov 27, 2026 for the Workers and "
        "Durable Objects product families (Nov 27 – Dec 26 cycle, alerts at $1 and "
        "$4 over).  The $5 is overage-only — it caps spending above Paid's included "
        "amounts, not total spend.  Per Cloudflare's Nov 13, 2026 Spend Management "
        "changelog, spend limits exist only for Workers and Durable Objects."
    )
    out.append("")
    out.append("Observability (Separate — Not Part of the Workers Downgrade)")
    out.append("")
    out.append(
        "Observability is Cloudflare's Workers logs/traces ingestion and storage "
        "product, a separate paid subscription (observability_paid) that a Workers "
        "downgrade does not remove, and it is not covered by the $5 spend limits.  "
        "It started metering on this Paid account on Dec 1, 2026 (50 GB ingestion / "
        "10 GB-month storage included, then $0.25/GB ingested and $0.10/GB-month "
        "stored), so it is an uncapped meter for as long as the account stays "
        "Paid.  Measured volume is about 0.53 GB per 31-day cycle against the 50 GB "
        "included pool, so it bills $0.00 at current volume; the exposure is a "
        "volume spike, not today's usage."
    )
    out.append("")
    out.append("Decision Asked")
    out.append("")
    out.append(
        "Please confirm: downgrade the Usage.Jays.Services account from Workers "
        "Paid to Free.  On your confirmation, you or a follow-up task performs the "
        "downgrade — this report does not change the plan on its own."
    )
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
