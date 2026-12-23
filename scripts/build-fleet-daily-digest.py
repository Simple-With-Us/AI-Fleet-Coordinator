#!/usr/bin/env python3
"""Build a public day-by-day activity digest: Markdown, HTML, and all-day ICS.

Sources (verified-public repositories only):
  - Merged GitHub pull requests
  - Linear issues opened / closed (completed, canceled, or duplicate) for mapped public teams
  - GitHub issues opened / closed (if any)

Outputs (under site/ and calendar/):
  site/index.html          — browsable day outline
  site/digest.md           — same content as Markdown
  calendar/daily-digest.ics — one all-day VEVENT per day (subscribe in Apple/Google)

Env:
  GITHUB_TOKEN / FLEET_GITHUB_TOKEN
  LINEAR_API_KEY (optional override; CI instead loads the MA Linear app pair
    LINEAR_APP_CLIENT_ID / LINEAR_APP_CLIENT_SECRET via scripts/infisical-fetch.mjs
    from prod:/fleet-activity and the script mints an app token per run with the
    app's own scope string (see _mint_linear_app_token for why the string matters))
  FLEET_OWNER (default Simple-With-Us)
  FLEET_REPOS (comma list)
  DIGEST_LOOKBACK_DAYS (default 120 — always covers the past 3 calendar months)
  DIGEST_TZ (default America/Chicago)  — day bucketing only
  SITE_OUT (default site)
  ICS_OUT (default calendar/daily-digest.ics)
  SITE_BASE_URL (optional, e.g. https://simple-with-us.github.io/AI-Fleet-Coordinator/)
"""

from __future__ import annotations

import html
import http.client
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

# Allow `python3 scripts/build-fleet-daily-digest.py` from repo root
sys.path.insert(0, str(Path(__file__).resolve().parent))
import how_the_fleet_works as how_page
from ics_utils import ics_escape, join_ics
from public_activity_repos import DEFAULT_FLEET_OWNER, PUBLIC_REPOS, select_public_repos

DEFAULT_REPOS = PUBLIC_REPOS
DEFAULT_APPS_PATH = Path(__file__).resolve().parent.parent / "fleet-apps.json"
LINEAR_GRAPHQL = "https://api.linear.app/graphql"
DEFAULT_LINEAR_DEADLINE_SECONDS = 600.0  # headroom for the 200-page budget at a 100-day window
_LINEAR_REQUEST_ID_HEADERS = ("x-linear-request-id", "x-request-id", "request-id")
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,128}$")
_SAFE_ERROR_CODE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_LINEAR_ISSUES_QUERY = """
query($cursor: String, $since: DateTimeOrDuration!, $teamKeys: [String!]!) {
  issues(
    first: 100
    after: $cursor
    orderBy: updatedAt
    filter: {
      team: { key: { in: $teamKeys } }
      updatedAt: { gte: $since }
    }
  ) {
    nodes {
      identifier
      number
      title
      url
      createdAt
      completedAt
      canceledAt
      state { name type }
      team { key }
      delegate { name }
      creator { name }
      labels(first: 20) { nodes { name } }
    }
    pageInfo { hasNextPage endCursor }
  }
}
""".strip()


@dataclass
class DayBucket:
    day: date
    merged_prs: list[dict[str, Any]] = field(default_factory=list)
    issues_opened: list[dict[str, Any]] = field(default_factory=list)
    issues_closed: list[dict[str, Any]] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.merged_prs or self.issues_opened or self.issues_closed)

    def counts_line(self) -> str:
        return (
            f"{len(self.merged_prs)} PRs merged · "
            f"{len(self.issues_opened)} issues opened · "
            f"{len(self.issues_closed)} issues closed"
        )


def env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


def token() -> str:
    t = (
        os.environ.get("FLEET_GITHUB_TOKEN", "").strip()
        or os.environ.get("GITHUB_TOKEN", "").strip()
    )
    if not t:
        raise SystemExit("error: set GITHUB_TOKEN or FLEET_GITHUB_TOKEN")
    return t


# The MA app's own scope string — identical to SEAT_MINT_SCOPES["MA"] in
# scripts/simple-tools-mcp/src/linear.js.  Never narrow this to "read":
# a client-credentials mint carrying a different scope string revokes every
# token the app holds (see _mint_linear_app_token).
LINEAR_APP_MINT_SCOPE = "comments:create,issues:create,read,write"


def _mint_linear_app_token() -> str:
    """Mint an app token for the MA seat's own Linear app.

    CI loads the app's client pair (LINEAR_APP_CLIENT_ID /
    LINEAR_APP_CLIENT_SECRET) from Infisical prod:/fleet-activity via the
    scoped loader; the OAuth client-credentials grant returns a short-lived
    app token, so no static API key is stored anywhere and no person's
    personal API key is ever used.  Fail-soft: returns "" and the caller
    warns, so a Linear outage never blocks the PR digest.

    The scope MUST be the app's own string (LINEAR_APP_MINT_SCOPE, identical
    to SEAT_MINT_SCOPES["MA"] in scripts/simple-tools-mcp/src/linear.js):
    Linear revokes every token an app holds when a client-credentials mint
    carries a different scope string.  This mint used to ask for "read"
    only, which revoked the hosted server's cached MA token on every digest
    run — four times a day — and turned each revocation into a day-long
    Linear write outage once the server's one daily recovery mint was spent
    (Dec 2026).  The digest only reads, but it must mint with the app's
    exact string; a narrower string is not least-privilege here, it is a
    revocation of the app's other tokens.
    """
    client_id = os.environ.get("LINEAR_APP_CLIENT_ID", "").strip()
    client_secret = os.environ.get("LINEAR_APP_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        return ""
    try:
        req = urllib.request.Request(
            "https://api.linear.app/oauth/token",
            data=urllib.parse.urlencode(
                {
                    "grant_type": "client_credentials",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "scope": LINEAR_APP_MINT_SCOPE,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return str(payload.get("access_token") or "").strip()
    except Exception as exc:  # mint must never kill the digest build
        print(f"warn: Linear app-token mint failed: {exc}", file=sys.stderr)
        return ""


def linear_token() -> str:
    """LINEAR_API_KEY if injected directly, else a minted MA-app token.

    Both are populated in CI from Infisical prod:/fleet-activity (the key by
    the scoped loader step, the app pair likewise).  A static key is kept as
    an override for local runs; CI uses the app pair so the credential
    self-renews every run.
    """
    token = os.environ.get("LINEAR_API_KEY", "").strip()
    if token:
        return token
    return _mint_linear_app_token()


def _linear_headers(tok: str) -> dict[str, str]:
    auth = f"Bearer {tok}" if tok.startswith("lin_oauth_") else tok
    return {
        "Authorization": auth,
        "Content-Type": "application/json",
        "User-Agent": "AI-Fleet-Coordinator-daily-digest",
    }


def _safe_linear_request_id(headers: Any) -> str:
    if not headers or not hasattr(headers, "get"):
        return ""
    for name in _LINEAR_REQUEST_ID_HEADERS:
        raw = headers.get(name)
        if isinstance(raw, str):
            val = raw.strip()
            if _SAFE_REQUEST_ID_RE.match(val):
                return val
    return ""


def _safe_linear_error_codes(errors: Any) -> list[str]:
    codes: list[str] = []
    if not isinstance(errors, list):
        return codes
    for err in errors[:5]:
        if not isinstance(err, dict):
            continue
        ext = err.get("extensions")
        if not isinstance(ext, dict):
            continue
        code = ext.get("code")
        if isinstance(code, str) and _SAFE_ERROR_CODE_RE.match(code) and code not in codes:
            codes.append(code)
    return codes


def linear_graphql(
    query: str,
    variables: dict[str, Any],
    tok: str,
    *,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Execute a Linear GraphQL query with bounded transient retries and shared deadline."""
    payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    headers = _linear_headers(tok)
    last_exc: Exception | None = None
    for attempt in range(3):
        timeout = 60.0
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Linear GraphQL deadline exhausted")
            timeout = min(60.0, remaining)
        req = urllib.request.Request(LINEAR_GRAPHQL, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            req_id = _safe_linear_request_id(exc.headers)
            exc.close()
            suffix = f" (request_id={req_id})" if req_id else ""
            last_exc = RuntimeError(f"Linear GraphQL HTTP {exc.code}{suffix}")
            if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                delay = float(attempt + 1)
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= delay:
                        raise RuntimeError("Linear GraphQL deadline exhausted") from exc
                time.sleep(delay)
                continue
            raise last_exc from exc
        except (
            urllib.error.URLError,
            TimeoutError,
            json.JSONDecodeError,
            http.client.HTTPException,
            ConnectionError,
        ) as exc:
            last_exc = RuntimeError(f"Linear GraphQL request failed ({type(exc).__name__})")
            if attempt < 2:
                delay = float(attempt + 1)
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= delay:
                        raise RuntimeError("Linear GraphQL deadline exhausted") from exc
                time.sleep(delay)
                continue
            raise last_exc from exc
        if not isinstance(data, dict):
            raise RuntimeError("Linear GraphQL returned non-object response")
        if data.get("errors"):
            codes = _safe_linear_error_codes(data.get("errors"))
            count = len(data["errors"]) if isinstance(data["errors"], list) else 1
            detail = f" codes={','.join(codes)}" if codes else ""
            raise RuntimeError(f"Linear GraphQL returned {count} error(s){detail}")
        result = data.get("data")
        if not isinstance(result, dict):
            raise RuntimeError("Linear GraphQL missing data payload")
        return result
    raise last_exc or RuntimeError("Linear GraphQL failed")


def load_public_team_map(repos: list[str], apps_path: Path | None = None) -> dict[str, str]:
    """Map uppercase Linear team keys to verified-public GitHub repo names."""
    path = apps_path or DEFAULT_APPS_PATH
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    public_by_lower = {r.casefold(): r for r in repos}
    mapping: dict[str, str] = {}
    for app in data.get("apps", []):
        if not isinstance(app, dict):
            continue
        repo_name = str(app.get("repo") or "").strip()
        acronym = str(app.get("acronym") or "").strip().upper()
        if not repo_name or not acronym:
            continue
        canonical = public_by_lower.get(repo_name.casefold())
        if canonical:
            mapping[acronym] = canonical
    return mapping


def gh_get(url: str, tok: str) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {tok}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "AI-Fleet-Coordinator-daily-digest",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def gh_list(url: str, tok: str, max_pages: int = 8) -> list[dict[str, Any]]:
    """Paginate a GitHub list endpoint (Link headers optional; stop on short page)."""
    items: list[dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        sep = "&" if "?" in url else "?"
        page_url = f"{url}{sep}page={page}&per_page=100"
        try:
            data = gh_get(page_url, tok)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")[:300]
            print(f"warn: list HTTP {e.code}: {body}", file=sys.stderr)
            break
        except Exception as e:  # noqa: BLE001
            print(f"warn: list failed: {e}", file=sys.stderr)
            break
        if not isinstance(data, list):
            break
        items.extend(data)
        if len(data) < 100:
            break
    return items


def parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def to_local_day(dt: datetime, tz: ZoneInfo) -> date:
    return dt.astimezone(tz).date()


def fetch_merged_prs(
    owner: str, repos: list[str], since: date, tok: str, tz: ZoneInfo
) -> list[tuple[date, dict[str, Any]]]:
    """List closed PRs via REST (avoids Search API secondary rate limits)."""
    out: list[tuple[date, dict[str, Any]]] = []
    since_dt = datetime.combine(since, datetime.min.time(), tzinfo=tz)
    for repo in repos:
        url = (
            f"https://api.github.com/repos/{owner}/{repo}/pulls"
            f"?state=closed&sort=updated&direction=desc"
        )
        for it in gh_list(
            url, tok, max_pages=40
        ):  # 100-day window: page past 1,000 closed PRs per repo
            merged = parse_iso(it.get("merged_at"))
            if not merged:
                continue
            if merged < since_dt.astimezone(UTC) and to_local_day(merged, tz) < since:
                # list is updated-desc; once we are well before since on updated_at, stop
                updated = parse_iso(it.get("updated_at"))
                if updated and to_local_day(updated, tz) < since:
                    break
                continue
            if to_local_day(merged, tz) < since:
                continue
            out.append(
                (
                    to_local_day(merged, tz),
                    {
                        "repo": repo,
                        "number": it.get("number"),
                        "title": (it.get("title") or "").strip(),
                        "url": f"https://github.com/{owner}/{repo}/pull/{it.get('number')}",
                        "user": ((it.get("user") or {}).get("login") or ""),
                        "when": merged,
                    },
                )
            )
    return out


def fetch_issue_churn(
    owner: str, repos: list[str], since: date, tok: str, tz: ZoneInfo
) -> tuple[list[tuple[date, dict[str, Any]]], list[tuple[date, dict[str, Any]]]]:
    """List issues via REST since= (created/updated filter); bucket by created/closed day."""
    opened: list[tuple[date, dict[str, Any]]] = []
    closed: list[tuple[date, dict[str, Any]]] = []
    since_iso = datetime.combine(since, datetime.min.time(), tzinfo=UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    for repo in repos:
        url = (
            f"https://api.github.com/repos/{owner}/{repo}/issues"
            f"?state=all&since={since_iso}&sort=updated&direction=desc"
        )
        for it in gh_list(url, tok, max_pages=40):
            if it.get("pull_request"):
                continue
            created = parse_iso(it.get("created_at"))
            closed_at = parse_iso(it.get("closed_at"))
            base = {
                "repo": repo,
                "number": it.get("number"),
                "title": (it.get("title") or "").strip(),
                "url": f"https://github.com/{owner}/{repo}/issues/{it.get('number')}",
                "state": it.get("state") or "",
            }
            if created and to_local_day(created, tz) >= since:
                opened.append((to_local_day(created, tz), {**base, "when": created}))
            if closed_at and to_local_day(closed_at, tz) >= since:
                closed.append((to_local_day(closed_at, tz), {**base, "when": closed_at}))
    return opened, closed


def _validate_linear_issue_node(node: Any) -> dict[str, Any]:
    """Validate required fields and types on a Linear GraphQL issue node."""
    if not isinstance(node, dict):
        raise ValueError("invalid Linear issue node shape: node must be a dict")
    for field_name in ("identifier", "url", "createdAt"):
        val = node.get(field_name)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"invalid Linear issue node shape: missing {field_name}")
    if not isinstance(node.get("title"), str):
        raise ValueError("invalid Linear issue node shape: invalid title")
    num = node.get("number")
    if not isinstance(num, int) or isinstance(num, bool):
        raise ValueError("invalid Linear issue node shape: invalid number")
    for opt_ts in ("completedAt", "canceledAt"):
        val = node.get(opt_ts)
        if val is not None and not isinstance(val, str):
            raise ValueError(f"invalid Linear issue node shape: invalid {opt_ts}")
    team = node.get("team")
    if not isinstance(team, dict) or not isinstance(team.get("key"), str):
        raise ValueError("invalid Linear issue node shape: invalid team")
    state = node.get("state")
    if (
        not isinstance(state, dict)
        or not isinstance(state.get("name"), str)
        or not isinstance(state.get("type"), str)
    ):
        raise ValueError("invalid Linear issue node shape: invalid state")
    for opt_actor in ("delegate", "creator"):
        actor = node.get(opt_actor)
        if actor is not None and not isinstance(actor, dict):
            raise ValueError(f"invalid Linear issue node shape: invalid {opt_actor}")
    labels = node.get("labels")
    if labels is not None:
        if not isinstance(labels, dict) or not isinstance(labels.get("nodes"), list):
            raise ValueError("invalid Linear issue node shape: invalid labels")
        if any(not isinstance(lbl, dict) for lbl in labels["nodes"]):
            raise ValueError("invalid Linear issue node shape: invalid label entry")
    return node


def fetch_linear_issue_churn(
    repos: list[str],
    since: date,
    tok: str,
    tz: ZoneInfo,
    apps_path: Path | None = None,
    max_pages: int = 200,
    timeout_budget: float = DEFAULT_LINEAR_DEADLINE_SECONDS,
) -> tuple[list[tuple[date, dict[str, Any]]], list[tuple[date, dict[str, Any]]]]:
    """Fetch Linear issues opened or closed since `since` for verified-public repos."""
    team_map = load_public_team_map(repos, apps_path)
    if not team_map:
        return [], []
    if max_pages < 1:
        raise RuntimeError("Linear pagination max_pages must be positive")

    opened: list[tuple[date, dict[str, Any]]] = []
    closed: list[tuple[date, dict[str, Any]]] = []
    since_iso = (
        datetime.combine(since, datetime.min.time(), tzinfo=tz)
        .astimezone(UTC)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    team_keys = sorted(team_map.keys())
    cursor: str | None = None
    seen_cursors: set[str] = set()
    deadline = time.monotonic() + timeout_budget
    completed_pagination = False

    for page_idx in range(max_pages):
        if deadline - time.monotonic() <= 0:
            raise RuntimeError("Linear pagination deadline exhausted")
        data = linear_graphql(
            _LINEAR_ISSUES_QUERY,
            {"cursor": cursor, "since": since_iso, "teamKeys": team_keys},
            tok,
            deadline=deadline,
        )
        issues_conn = data.get("issues")
        if not isinstance(issues_conn, dict):
            raise RuntimeError("Linear GraphQL missing issues connection")
        nodes = issues_conn.get("nodes")
        if not isinstance(nodes, list):
            raise RuntimeError("Linear GraphQL missing issues nodes list")
        for raw_node in nodes:
            # Establish the public boundary before validating fields we will never publish.
            raw_team = raw_node.get("team") if isinstance(raw_node, dict) else None
            raw_key = raw_team.get("key") if isinstance(raw_team, dict) else None
            team_key = raw_key.strip().upper() if isinstance(raw_key, str) else ""
            repo = team_map.get(team_key)
            if not repo:
                continue
            # Mapped public nodes still fail closed on every malformed required field.
            node = _validate_linear_issue_node(raw_node)
            identifier = node["identifier"].strip()
            number = node["number"]
            title = node["title"].strip()
            url = node["url"].strip()
            state_obj = node["state"]
            state_name = state_obj["name"].strip()
            state_type = state_obj["type"].strip().lower()
            created = parse_iso(node["createdAt"])
            completed = parse_iso(node.get("completedAt"))
            canceled = parse_iso(node.get("canceledAt"))
            base = {
                "repo": repo,
                "number": number,
                "identifier": identifier,
                "title": title,
                "url": url,
                "state": state_name,
                "state_type": state_type,
                "source": "linear",
            }
            if created and to_local_day(created, tz) >= since:
                opened.append(
                    (
                        to_local_day(created, tz),
                        {
                            **base,
                            "when": created,
                            "agents": _linear_issue_agents(node, closed=False),
                        },
                    )
                )
            closed_candidates = [ts for ts in (completed, canceled) if ts is not None]
            closed_at = max(closed_candidates) if closed_candidates else None
            if closed_at and to_local_day(closed_at, tz) >= since:
                closed.append(
                    (
                        to_local_day(closed_at, tz),
                        {
                            **base,
                            "when": closed_at,
                            "agents": _linear_issue_agents(node, closed=True),
                        },
                    )
                )
        page_info = issues_conn.get("pageInfo")
        if not isinstance(page_info, dict):
            raise RuntimeError("Linear pagination malformed pageInfo")
        has_next = page_info.get("hasNextPage")
        if not isinstance(has_next, bool):
            raise RuntimeError("Linear pagination malformed hasNextPage")
        if has_next is False:
            completed_pagination = True
            break
        next_cursor = page_info.get("endCursor")
        if not isinstance(next_cursor, str) or not next_cursor.strip():
            raise RuntimeError("Linear pagination missing endCursor while hasNextPage is true")
        if next_cursor in seen_cursors:
            raise RuntimeError("Linear pagination repeated cursor")
        if page_idx + 1 >= max_pages:
            raise RuntimeError(f"Linear pagination exceeded max_pages budget ({max_pages})")
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    if not completed_pagination:
        raise RuntimeError(f"Linear pagination exceeded max_pages budget ({max_pages})")

    return opened, closed


def bucket_all(
    prs: list[tuple[date, dict[str, Any]]],
    opened: list[tuple[date, dict[str, Any]]],
    closed: list[tuple[date, dict[str, Any]]],
) -> dict[date, DayBucket]:
    buckets: dict[date, DayBucket] = {}

    def b(d: date) -> DayBucket:
        if d not in buckets:
            buckets[d] = DayBucket(day=d)
        return buckets[d]

    for d, item in prs:
        b(d).merged_prs.append(item)
    for d, item in opened:
        b(d).issues_opened.append(item)
    for d, item in closed:
        b(d).issues_closed.append(item)

    def sort_key(x: dict[str, Any]) -> tuple[str, str, int]:
        return (str(x.get("repo") or ""), str(x.get("source") or ""), int(x.get("number") or 0))

    for day in buckets.values():
        day.merged_prs.sort(key=sort_key)
        day.issues_opened.sort(key=sort_key)
        day.issues_closed.sort(key=sort_key)
    return buckets


def day_summary_title(day: DayBucket) -> str:
    n = len(day.merged_prs)
    o = len(day.issues_opened)
    c = len(day.issues_closed)
    return f"Fleet: {n} merged · {o} opened · {c} closed"


# Short badge label + CSS class for each fleet repo
REPO_BADGE: dict[str, tuple[str, str]] = {
    "Socratic-Trade": ("ST", "repo-st"),
    "Socratic.Trade": ("ST", "repo-st"),
    "Congress.Trade": ("CT", "repo-ct"),
    "Usage-Monitor": ("UM", "repo-um"),
    "congress-trading-shared": ("CTS", "repo-shared"),
    "DealDex": ("DD", "repo-dd"),
    "Personal-Site": ("PS", "repo-ps"),
    "Autorotate": ("AR", "repo-ar"),
    "ContactLogo": ("CL", "repo-cl"),
    "AI-Fleet-Coordinator": ("AFC", "repo-fleet"),
    "BotFleet": ("BF", "repo-bf"),
    "HogHunter": ("HH", "repo-hh"),
    "Clutch": ("C", "repo-clutch"),
    "codecaps": ("CC", "repo-cc"),
    "FleetLink": ("FL", "repo-fl"),
    "Simple-With-Us": ("SWU", "repo-swu"),
}

# Latest product app icons (copied into site/agent-logos/ with agent marks)
REPO_APP_ICON: dict[str, str] = {
    "Socratic-Trade": "agent-logos/app-st.svg",  # offset ST logo
    "Socratic.Trade": "agent-logos/app-st.svg",  # offset ST logo
    "Congress.Trade": "agent-logos/app-ct.png",  # latest CT iOS app icon
    "Usage-Monitor": "agent-logos/app-um.png",  # latest Usage Monitor client icon
    "DealDex": "agent-logos/app-dd.png",  # DealDex favicon (card/ask mark)
    "Autorotate": "agent-logos/app-ar.png",  # Autorotate shield/lock icon
    "ContactLogo": "agent-logos/app-cl.png",  # ContactLogo crest mark
    "Personal-Site": "agent-logos/app-ps.png",  # Jay's headshot for jays.services
    "BotFleet": "agent-logos/app-bf.png",  # BotFleet app icon
    "HogHunter": "agent-logos/app-hh.png",
    "Clutch": "agent-logos/app-clutch.svg",
    "codecaps": "agent-logos/app-cc.png",
    "AI-Fleet-Coordinator": "agent-logos/app-afc.png",
    "FleetLink": "agent-logos/app-fl.png",  # FleetLink iOS app icon (chain + bolt)
    "Simple-With-Us": "agent-logos/app-swu.png",  # Simple With Us org mark
}

# Aliases used only to strip *redundant leading* labels that duplicate the badge.
# Mid-title mentions and other-repo names are left alone.
REPO_STRIP_ALIASES: dict[str, tuple[str, ...]] = {
    "Socratic-Trade": (
        "Socratic-Trade",
        "socratic-trade",
        "Socratic Trade",
        "SocraticTrade.com",
        "Socratic.Trade",
        "Socratic.Trade.com",
        "socratic.trade",
        "API-Socratic",  # rare
        "ST",
    ),
    "Socratic.Trade": (
        "Socratic.Trade",
        "Socratic.Trade.com",
        "socratic.trade",
        "Socratic-Trade",
        "socratic-trade",
        "Socratic Trade",
        "API-Socratic",  # rare
        "ST",
    ),
    "Congress.Trade": (
        "Congress.Trade",
        "congress.trade",
        "Congress-Trade",
        "congress-trade",
        "Congress Trade",
        "CT",
    ),
    "Usage-Monitor": (
        "Usage-Monitor",
        "Usage Monitor",
        "usage-monitor",
        "API-usage-monitor",
        "API-usage-Monitor",
        "api-usage-monitor",
        "AUM",
        "UM",
    ),
    "congress-trading-shared": (
        "congress-trading-shared",
        "Congress-trading-shared",
        "congress-shared",
        "shared dependency",
        "shared",
        "CTS",
    ),
    "DealDex": (
        "DealDex.net",
        "DealDex",
        "dealdex",
        "Deal Dex",
        "DD",
    ),
    "Personal-Site": (
        "Personal-Site",
        "personal-site",
        "Personal Site",
        "PS",
        "jays.services",
    ),
    "Autorotate": (
        "Autorotate.Codes",
        "Autorotate",
        "autorotate",
        "AR",
    ),
    "ContactLogo": (
        "ContactLogo",
        "contactlogo",
        "ContactLogo.com",
        "contact-logo",
        "CL",
    ),
    "AI-Fleet-Coordinator": (
        "AI Fleet Coordinator",
        "AI-Fleet-Coordinator",
        "fleet-coordinator",
        "fleet-infra",
        "fleet",
        "AFC",
        "AFC",
    ),
    "BotFleet": (
        "BotFleet.app",
        "BotFleet",
        "botfleet",
        "BF",
    ),
    "Clutch": (
        "Clutch",
        "clutch",
        "C",
        "CLUTCH",
        # Retired names.  Every fetched item is now assigned repo "Clutch", so the
        # old Harness prefixes on historical titles must strip under this key.
        # "C" is the app acronym (owner 2026-10-23, AFC-333).  "CLUTCH" and "CK"
        # are retired acronyms:  historical titles must still strip.
        "CK",
        "Harness",
        "harness",
        "HR",
    ),
    "codecaps": (
        "CodeCaps",
        "codecaps",
        "CC",
    ),
}


def repo_badge(repo: str) -> tuple[str, str]:
    """Return (short_label, css_class)."""
    if repo in REPO_BADGE:
        return REPO_BADGE[repo]
    # fallback: slug
    slug = re.sub(r"[^a-z0-9]+", "-", repo.lower()).strip("-") or "repo"
    return (repo, f"repo-{slug}")


def _alias_pattern(aliases: tuple[str, ...]) -> re.Pattern[str]:
    # Longest first so "Socratic.Trade" wins over "ST"
    parts = sorted(aliases, key=len, reverse=True)
    escaped = [re.escape(a) for a in parts]
    return re.compile("|".join(escaped), re.IGNORECASE)


def strip_redundant_repo_label(text: str, repo: str) -> str:
    """Remove leading repo labels that only repeat the badge (not mid-title focus).

    Strips forms like:
      [Socratic.Trade][CODEX] foo  →  [CODEX] foo
      [Socratic.Trade] foo         →  foo
      Socratic.Trade: foo          →  foo
      (Usage-Monitor) foo          →  foo

    Leaves mid-string names, other-repo names, and short titles where the repo
    *is* the subject (nothing left to show after strip would keep original).
    """
    if not text or not repo:
        return text
    aliases = REPO_STRIP_ALIASES.get(repo)
    if not aliases:
        aliases = (repo,)
    alias_re = _alias_pattern(aliases)
    original = text
    s = text.strip()

    # Repeat: multiple leading [Repo] / (Repo) / Repo: tokens
    changed = True
    while changed:
        changed = False
        # [Repo] or [Repo/sub] at start
        m = re.match(r"^\[([^\]]+)\]\s*", s)
        if m and alias_re.fullmatch(m.group(1).strip()):
            s = s[m.end() :].lstrip(" :-–—|/")
            changed = True
            continue
        # (Repo)
        m = re.match(r"^\(([^)]+)\)\s*", s)
        if m and alias_re.fullmatch(m.group(1).strip()):
            s = s[m.end() :].lstrip(" :-–—|/")
            changed = True
            continue
        # bare Repo: or Repo - (preserve issue keys like BF-2559 or ST-4600)
        if not re.match(r"^(?:" + alias_re.pattern + r")-\d+\b", s, re.IGNORECASE):
            m = re.match(r"^(" + alias_re.pattern + r")\s*[:\-–—|/]\s*", s, re.IGNORECASE)
            if m:
                s = s[m.end() :].lstrip()
                changed = True
                continue
        # bare Repo followed by whitespace then non-empty rest (not the whole title)
        m = re.match(r"^(" + alias_re.pattern + r")\s+", s, re.IGNORECASE)
        if m and len(s) > m.end() + 3:
            # only if what follows looks like a real title (not just a date)
            rest = s[m.end() :]
            if rest and not re.match(r"^\d{4}-\d{2}-\d{2}\s*$", rest):
                s = rest
                changed = True
                continue

    s = re.sub(r"\s{2,}", " ", s).strip(" :-–—|/")
    # If strip ate everything, keep original (repo *is* the title focus)
    if len(s) < 4:
        return original
    return s


# Agent seat tags → logo slug + human label (logo files in agent-logos/<slug>.svg)
AGENT_LOGO: dict[str, tuple[str, str]] = {
    "grok": ("grok", "Grok"),
    "grok-bot": ("grok-bot", "Grok Bot"),
    "codex": ("codex", "Codex"),
    "claude": ("claude", "Claude"),
    "cursor": ("cursor", "Cursor"),
    "ag": ("ag", "Antigravity"),
    "antigravity": ("ag", "Antigravity"),
    "gemini": ("gemini", "Gemini"),
    "minimax": ("minimax", "MiniMax"),
    "mm": ("minimax", "MiniMax"),
    "deepseek": ("deepseek", "DeepSeek"),
    "dsh": ("deepseek", "DeepSeek"),
    "kimi": ("kimi", "Kimi"),
    "muse": ("muse-assist", "Muse Assist"),
    "mc": ("muse", "Muse Code"),
    "muse-code": ("muse", "Muse Code"),
    "ma": ("muse-assist", "Muse Assist"),
    "muse-assist": ("muse-assist", "Muse Assist"),
    "sentry": ("sentry", "Sentry"),
    "opencode": ("opencode", "OpenCode"),
    "echo": ("instinct", "Instinct"),
    "wise": ("instinct", "Instinct"),
    "instinct": ("instinct", "Instinct"),
    "zc": ("zcode", "Z Code"),
    "zcode": ("zcode", "Z Code"),
    "fx": ("fx", "Fx"),
    "clutch": ("app-clutch", "Clutch"),
    "amp": ("amp", "Amp"),
    "jet": ("chatgpt", "ChatGPT"),
    "chatgpt": ("chatgpt", "ChatGPT"),
    "botfleet": ("app-bf", "BotFleet"),
    # Monet / Renoir / Fable seats collapse to Claude logo + label
    "monet": ("claude", "Claude"),
    "renoir": ("claude", "Claude"),
    "fable": ("claude", "Claude"),
    # owner/Jay signature lives at agent-logos/owner.svg for future use, but is
    # intentionally NOT a digest chip: OWNER tags mean human follow-up, not a
    # coding seat, and must not look like "Jay did this alone".
}

# Core seat names; optional version/wave suffixes: GROK4, GROK3-B7, CODEX-REVIEW
# OWNER is deliberately omitted — keep "OWNER ACTION" text, no person/Jay chip.
_AGENT_IMPLICIT_ALT = (
    r"GB-[A-Za-z][A-Za-z0-9]*|BF-[A-Za-z][A-Za-z0-9]*"
    r"|GROK\s+BOT|GROK-BOT|GROK-WEB|GROK-BUILD"
    r"|GROK\d*(?:-[A-Za-z0-9]+)?"
    r"|CODEX(?:-[A-Za-z0-9]+)?"
    r"|CLAUDE(?:\s+CODE)?"
    r"|CURSOR"
    r"|MINIMAX(?:\s+CODE)?|MM"
    r"|DEEPSEEK|DSH"
    r"|KIMI(?:\s+CODE)?|MUSE(?:[ -](?:CODE|ASSIST))?|MC|MA"
    r"|SENTRY"
    r"|AG|ANTIGRAVITY|GEMINI|MONET|RENOIR|FABLE"
)
# New product names are attribution only inside explicit tags.  For example,
# "Fix Clutch connection settings" describes the product, not the author.
_AGENT_ALT = _AGENT_IMPLICIT_ALT + (
    r"|OPENCODE|ECHO|WISE|INSTINCT|Z[ -]?CODE|ZC|FX|CLUTCH|AMP|JET(?:-CHAT)?|CHATGPT"
)
# One or more slash-separated seat tokens (CURSOR/AG, Codex/Claude/Monet/AG/Cursor)
_AGENT_CHAIN = rf"(?:{_AGENT_ALT})(?:\s*/\s*(?:{_AGENT_ALT}))*"
# Match [GROK], [AG], [CURSOR/AG], [CODEX/AG], [Claude Code], etc.
_AGENT_BRACKET = re.compile(rf"\[({_AGENT_CHAIN})\]", re.IGNORECASE)
# Accept historical chains as well as single-seat session/folder envelopes.
_AGENT_ENVELOPE = re.compile(
    rf"(?:👀)?\[({_AGENT_CHAIN})(?:"
    rf":\s*[A-Z]{{2}}\.\d+\.[MSCA](?:\s*[📁📂][^\]\n]*|\s*(?:→|->)[^\]\n]*)?"
    rf"|\s*[📁📂][^\]\n]*"
    rf"|\s*(?:→|->)[^\]\n]*"
    rf")\]",
    re.IGNORECASE,
)
_AGENT_BARE_PREFIX = re.compile(
    rf"^(?:by\s+)?({_AGENT_IMPLICIT_ALT})\b[,:\s\-–—]*",
    re.IGNORECASE,
)
# Issue titles: "2026-08-03 — GROK — COMPLETED …"
_AGENT_EMDASH = re.compile(
    rf"(?:\s*[\-–—]\s*|\s+)({_AGENT_IMPLICIT_ALT})(?:\s*[\-–—]\s*|\s+)",
    re.IGNORECASE,
)
# Effort trailers: (CODEX/HERSCHEL, L) or (CODEX-REVIEW, S) or truncated (CODEX...
# Also multi-seat: (CODEX/AG, L)
_AGENT_PAREN = re.compile(
    rf"\(({_AGENT_CHAIN})(?:/[^),]*)?(?:,[^)]*)?(?:\)|\.\.\.|$)",
    re.IGNORECASE,
)
# Slash chains outside brackets: "Post-Codex/AG consolidation", "Codex/Claude/AG"
# Requires ≥2 seat tokens so lone path segments (ag/client) stay intact.
_AGENT_SLASH_CHAIN = re.compile(
    rf"(?<![A-Za-z0-9_])((?:{_AGENT_ALT})(?:\s*/\s*(?:{_AGENT_ALT}))+)(?![A-Za-z0-9_/])",
    re.IGNORECASE,
)
# Standalone seat words. Allow trailing punctuation (AG... / AG.) but not path
# continuations (ag/client, .codex/). Lookbehind blocks mid-identifier matches.
_AGENT_STANDALONE = re.compile(
    rf"(?<![A-Za-z0-9_./])({_AGENT_IMPLICIT_ALT})(?![A-Za-z0-9_/])",
    re.IGNORECASE,
)


def _normalize_agent_token(raw: str) -> str:
    t = re.sub(r"\s+", " ", raw.strip().lower())
    if t.startswith("bf-"):
        return "botfleet"
    if t.startswith("gb-"):
        return "grok-bot"
    if t in ("jet", "jet-chat"):
        return "jet"
    if t in ("z code", "z-code"):
        return "zcode"
    # strip wave/version suffixes: grok4, grok3-b7, codex-review → base seat
    if t.startswith("grok-bot") or t == "grok bot":
        return "grok-bot"
    if t.startswith("grok"):
        return "grok"
    if t.startswith("codex"):
        return "codex"
    if t.startswith("claude"):
        return "claude"
    if t.startswith("cursor"):
        return "cursor"
    if t.startswith("monet"):
        return "claude"
    if t.startswith("renoir"):
        return "claude"
    # exact "ag" only — do not use startswith("ag") (would swallow "agent")
    if t in ("antigravity", "ag") or t.startswith("antigravity"):
        return "ag"
    if t.startswith("gemini"):
        return "gemini"
    if t.startswith("fable"):
        return "claude"
    if t.startswith("minimax") or t == "mm":
        return "minimax"
    if t.startswith("deepseek") or t == "dsh":
        return "deepseek"
    if t.startswith("kimi"):
        return "kimi"
    if t in ("mc", "muse-code", "muse code") or t.startswith("muse-code"):
        return "mc"
    if t in ("ma", "muse-assist", "muse assist") or t.startswith("muse-assist"):
        return "ma"
    if t.startswith("muse"):
        return "ma"
    if t.startswith("sentry"):
        return "sentry"
    return t


def _split_agent_chain(raw: str) -> list[str]:
    """Split 'CURSOR/AG' or 'Codex / Claude' into individual seat tokens."""
    parts = re.split(r"\s*/\s*", (raw or "").strip())
    return [p for p in parts if p]


def _normalize_linear_actor(raw: str) -> str:
    """Resolve a Linear seat label or app display name to an AGENT_LOGO slug (or '')."""
    s = (raw or "").strip()
    if not s:
        return ""
    low = s.lower()
    for prefix in ("claimed:", "seat:"):
        if low.startswith(prefix):
            s = s[len(prefix) :].strip()
            low = s.lower()
            break
    # Linear app names look like 'Echo (Instinct)', 'Antigravity (AG)', 'Jet (OpenAI dot)'.
    base = re.sub(r"\s*\([^)]*\)\s*$", "", s).strip()
    for candidate in (base, s):
        if not candidate:
            continue
        low_cand = candidate.lower()
        if low_cand.startswith("echo") or low_cand.startswith("wise"):
            key = "instinct"
        elif low_cand.startswith("jet"):
            key = "jet"
        else:
            key = _normalize_agent_token(candidate)
        if key in AGENT_LOGO:
            return AGENT_LOGO[key][0]
    return ""


def _dedupe_slugs(slugs: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for slug in slugs:
        if slug and slug not in seen:
            seen.add(slug)
            out.append(slug)
    return out


def _linear_issue_agents(node: dict[str, Any], *, closed: bool) -> list[str]:
    """Extract coding-seat slugs from Linear labels, delegate, and creator."""
    claimed: list[str] = []
    seat_labels: list[str] = []
    labels = (node.get("labels") or {}).get("nodes") or []
    for lbl in labels:
        if not isinstance(lbl, dict):
            continue
        name = str(lbl.get("name") or "").strip()
        low = name.lower()
        if low.startswith("claimed:"):
            slug = _normalize_linear_actor(name)
            if slug:
                claimed.append(slug)
        elif low.startswith("seat:"):
            slug = _normalize_linear_actor(name)
            if slug:
                seat_labels.append(slug)

    delegate_slug = _normalize_linear_actor(str((node.get("delegate") or {}).get("name") or ""))
    creator_slug = _normalize_linear_actor(str((node.get("creator") or {}).get("name") or ""))

    if not closed:
        return [creator_slug] if creator_slug else []
    primary = _dedupe_slugs(claimed + ([delegate_slug] if delegate_slug else []))
    if primary:
        return primary
    return _dedupe_slugs(seat_labels + ([creator_slug] if creator_slug else []))


def _extract_item_agents_and_clean(item: dict[str, Any]) -> tuple[list[str], str]:
    title_agents, clean = extract_agents_and_clean(
        str(item.get("title") or ""), str(item.get("repo") or "")
    )
    extra = [str(s) for s in (item.get("agents") or []) if s]
    return _dedupe_slugs(title_agents + extra), clean


def _issue_state_note(item: dict[str, Any]) -> str:
    if item.get("state_type") in ("canceled", "duplicate") and item.get("state"):
        return str(item["state"])
    if (
        item.get("source") == "linear"
        and item.get("state_type") not in ("completed", "canceled", "duplicate")
        and item.get("state")
    ):
        return "closed that day; now " + str(item["state"])
    return ""


def extract_agents_and_clean(text: str, repo: str = "") -> tuple[list[str], str]:
    """Pull agent seat tags out of text; strip them + redundant repo label.

    Returns (agent_slugs_in_order, cleaned_title). Agent *names* are removed from
    the visible string so the HTML page can show logos instead.

    Recognizes all-caps seat tags, [bracket] tags (including multi-seat
    [CURSOR/AG]), and slash chains of seat names.
    """
    s = re.sub(r"\*+", "", text or "").strip()
    # drop our own effort status prefixes first
    s = re.sub(r"^\[(?:done|wip)\]\s*", "", s, flags=re.IGNORECASE)
    if repo:
        s = strip_redundant_repo_label(s, repo)

    agents: list[str] = []
    seen: set[str] = set()

    def add_agent(raw: str) -> None:
        key = _normalize_agent_token(raw)
        if key not in AGENT_LOGO:
            return
        slug = AGENT_LOGO[key][0]
        if slug not in seen:
            seen.add(slug)
            agents.append(slug)

    def add_chain(raw: str) -> None:
        for part in _split_agent_chain(raw):
            add_agent(part)

    for m in _AGENT_ENVELOPE.finditer(s):
        add_chain(m.group(1))
    s = _AGENT_ENVELOPE.sub(" ", s)

    # Collect all bracketed agents (incl. multi-seat), then remove them
    for m in _AGENT_BRACKET.finditer(s):
        add_chain(m.group(1))
    s = _AGENT_BRACKET.sub(" ", s)

    # (CODEX/AG, L) / (CODEX/HERSCHEL, L) style trailers
    for m in _AGENT_PAREN.finditer(s):
        add_chain(m.group(1))
    s = _AGENT_PAREN.sub(" ", s)

    # Slash chains: Post-Codex/AG …, Codex/Claude/Monet/AG/Cursor
    for m in list(_AGENT_SLASH_CHAIN.finditer(s)):
        add_chain(m.group(1))
    s = _AGENT_SLASH_CHAIN.sub(" ", s)

    # Leading bare seat name
    m = _AGENT_BARE_PREFIX.match(s)
    if m:
        add_agent(m.group(1))
        s = s[m.end() :]

    # Mid-title " — GROK — " / " - CODEX - " attributions
    def _emdash_sub(match: re.Match[str]) -> str:
        add_agent(match.group(1))
        return " — "

    s = _AGENT_EMDASH.sub(_emdash_sub, s)

    # Remaining standalone seat words (not path segments like .codex/ or codex/)
    for m in list(_AGENT_STANDALONE.finditer(s)):
        add_agent(m.group(1))
    s = _AGENT_STANDALONE.sub(" ", s)

    # Repo label may now be leading after agent tokens were removed
    if repo:
        s = strip_redundant_repo_label(s, repo)

    s = re.sub(r"\s*[\-–—]\s*[\-–—]\s*", " — ", s)
    # Orphaned "Post-" / "pre-" left when "Post-Codex/AG …" lost its seat chain
    s = re.sub(r"(?<![A-Za-z0-9])Post-\s+", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s{2,}", " ", s)
    s = re.sub(r"\s+\.\.\.(?=\s|$)", "", s)
    s = s.strip(" :-–—|/.,")
    return agents, s


def display_title(title: str, repo: str) -> str:
    _agents, clean = extract_agents_and_clean(title or "", repo)
    return clean or (title or "")


def _agent_label(slug: str) -> str:
    for s, lab in AGENT_LOGO.values():
        if s == slug:
            return lab
    return slug


LOGO_DIR = Path(__file__).resolve().parent.parent / "agent-logos"


def logo_file(slug: str) -> str:
    """<slug>.svg if present, else <slug>.png.

    Most seat marks are SVG, but Cursor and Grok Bot are supplied as PNGs, so
    the filename cannot be assumed.  An empty result uses a readable text
    badge when an authentic platform mark is not available.
    """
    for ext in ("svg", "png"):
        if (LOGO_DIR / f"{slug}.{ext}").is_file():
            return f"{slug}.{ext}"
    return ""


def agent_icons_html(agents: list[str], *, eager: bool = False) -> str:
    """White-tile logo chips; title attribute keeps accessible name."""
    if not agents:
        return ""
    parts: list[str] = []
    labels: list[str] = []
    loading = "eager" if eager else "lazy"
    for slug in agents:
        label = _agent_label(slug)
        labels.append(label)
        lab = html.escape(label)
        filename = logo_file(slug)
        if not filename:
            parts.append(f'<span class="agent agent-text" title="{lab}">{lab}</span>')
            continue
        src = html.escape(f"agent-logos/{filename}")
        parts.append(
            f'<span class="agent" title="{lab}">'
            f'<img src="{src}" alt="{lab}" width="14" height="14" loading="{loading}" decoding="async" />'
            f"</span>"
        )
    aria = html.escape(", ".join(labels))
    return f'<span class="agents" aria-label="Agents: {aria}">' + "".join(parts) + "</span>"


def agent_legend_html() -> str:
    """Use the activity-row platform table for the legend too."""
    items = []
    for slug in dict.fromkeys(slug for slug, _label in AGENT_LOGO.values()):
        label = html.escape(_agent_label(slug))
        chip = agent_icons_html([slug])
        # A text badge already carries its full label.
        suffix = f'<span class="legend-label">{label}</span>' if logo_file(slug) else ""
        items.append(f'<span class="legend-item">{chip}{suffix}</span>')
    return "".join(items)


def repo_legend_html() -> str:
    """Describe each allowlisted public surface from the shared repository list."""
    display = {
        "Socratic-Trade": "Socratic.Trade",
        "Usage-Monitor": "Usage Monitor",
        "DealDex": "DealDex.net",
        "Autorotate": "Autorotate.Codes",
        "Personal-Site": "Personal Site",
        "AI-Fleet-Coordinator": "Muster / AI Fleet Coordinator",
        "BotFleet": "BotFleet.app",
        "HogHunter": "Hog Hunter",
        "codecaps": "CodeCaps",
        "Simple-With-Us": "Simple With Us",
    }
    items = []
    for repo in PUBLIC_REPOS:
        label = html.escape(display.get(repo, repo))
        short, css = repo_badge(repo)
        icon = REPO_APP_ICON.get(repo)
        if icon:
            badge = (
                f'<span class="repo repo-with-icon repo-icon-only {css}" title="{label}">'
                f'<img class="repo-app-icon" src="{icon}" alt="{label}" width="14" height="14" /></span>'
            )
        else:
            badge = f'<span class="repo {css}">{html.escape(short)}</span>'
        items.append(
            f'<span class="legend-item">{badge}<span class="legend-label">{label}</span></span>'
        )
    return "".join(items)


def agent_icons_md(agents: list[str]) -> str:
    if not agents:
        return ""
    # Markdown: short tokens (HTML carries the real logos).
    return " ".join(f"`{_agent_label(slug)}`" for slug in agents)


def day_description(day: DayBucket) -> str:
    lines = [day.counts_line(), ""]
    if day.merged_prs:
        lines.append("Merged PRs:")
        for p in day.merged_prs[:40]:
            agents, title = extract_agents_and_clean(
                str(p.get("title") or ""), str(p.get("repo") or "")
            )
            agent_bit = f" ({', '.join(agents)})" if agents else ""
            lines.append(f"- [{p['repo']}#{p['number']}]{agent_bit} {title}")
        if len(day.merged_prs) > 40:
            lines.append(f"  … +{len(day.merged_prs) - 40} more")
        lines.append("")
    if day.issues_closed:
        lines.append("Issues closed:")
        for p in day.issues_closed[:30]:
            agents, title = _extract_item_agents_and_clean(p)
            agent_bit = f" ({', '.join(agents)})" if agents else ""
            ref = str(p.get("identifier") or f"{p['repo']}#{p['number']}")
            state_note = _issue_state_note(p)
            state_bit = f" ({state_note})" if state_note else ""
            lines.append(f"- [{ref}]{agent_bit} {title}{state_bit}")
        if len(day.issues_closed) > 30:
            lines.append(f"  … +{len(day.issues_closed) - 30} more")
        lines.append("")
    if day.issues_opened:
        lines.append("Issues opened:")
        for p in day.issues_opened[:30]:
            agents, title = _extract_item_agents_and_clean(p)
            agent_bit = f" ({', '.join(agents)})" if agents else ""
            ref = str(p.get("identifier") or f"{p['repo']}#{p['number']}")
            lines.append(f"- [{ref}]{agent_bit} {title}")
        if len(day.issues_opened) > 30:
            lines.append(f"  … +{len(day.issues_opened) - 30} more")
        lines.append("")
    return "\n".join(lines).strip()


def build_markdown(days: list[DayBucket], generated: datetime, tz: ZoneInfo, base_url: str) -> str:
    lines = [
        "# Jay's Daily Coding-Related Activities",
        "",
        f"_Generated {generated.astimezone(tz).strftime('%Y-%m-%d %H:%M %Z')} · timezone {tz.key}_",
        "",
        "Sources: merged PRs and issues opened/closed (Linear and GitHub) in verified public repositories.",
        "Agent names are stripped from titles; HTML site shows logos instead.",
        "",
    ]
    if base_url:
        lines.append(f"- **HTML:** {base_url.rstrip('/')}/")
        lines.append(f"- **ICS (daily outline):** {base_url.rstrip('/')}/calendar/daily-digest.ics")
        lines.append(
            f"- **ICS (per-commit activity):** {base_url.rstrip('/')}/calendar/agent-activity.ics"
        )
        lines.append("")
    for day in days:
        if day.is_empty():
            continue
        lines.append(f"## {day.day.isoformat()}")
        lines.append("")
        lines.append(f"*{day.counts_line()}*")
        lines.append("")
        if day.merged_prs:
            lines.append("### Merged PRs")
            lines.append("")
            for p in day.merged_prs:
                repo = str(p.get("repo") or "")
                agents, title = extract_agents_and_clean(str(p.get("title") or ""), repo)
                agent_md = agent_icons_md(agents)
                prefix = f"{agent_md} " if agent_md else ""
                short, _cls = repo_badge(repo)
                lines.append(
                    f"- **{short}** {prefix}[#{p['number']}]({p['url']}): {title}"
                    + (f" _(by {p['user']})_" if p.get("user") else "")
                )
            lines.append("")
        if day.issues_closed:
            lines.append("### Issues closed")
            lines.append("")
            for p in day.issues_closed:
                repo = str(p.get("repo") or "")
                agents, title = _extract_item_agents_and_clean(p)
                agent_md = agent_icons_md(agents)
                prefix = f"{agent_md} " if agent_md else ""
                short, _cls = repo_badge(repo)
                ref = str(p.get("identifier") or f"#{p['number']}")
                state_note = _issue_state_note(p)
                state_suffix = f" _({state_note})_" if state_note else ""
                lines.append(f"- **{short}** {prefix}[{ref}]({p['url']}): {title}{state_suffix}")
            lines.append("")
        if day.issues_opened:
            lines.append("### Issues opened")
            lines.append("")
            for p in day.issues_opened:
                repo = str(p.get("repo") or "")
                agents, title = _extract_item_agents_and_clean(p)
                agent_md = agent_icons_md(agents)
                prefix = f"{agent_md} " if agent_md else ""
                short, _cls = repo_badge(repo)
                ref = str(p.get("identifier") or f"#{p['number']}")
                lines.append(f"- **{short}** {prefix}[{ref}]({p['url']}): {title}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# The Activity page and the Fleet Operations page share one shell:  these
# head links, this CSS, this header and the footer's page links.  A page one
# folder down passes root="../" so its favicon resolves.
SITE_SHARED_CSS = """    :root {
      color-scheme: only light;
      --bg: #fafafa;
      --subtle: #f1f1f3;
      --card: #ffffff;
      --text: #141417;
      --muted: #52525b;
      --accent: #18181b;
      --link: #2563eb;
      --border: #e4e4e7;
      --st: #2563eb;
      --ct: #7c3aed;
      --um: #c2410c;
      --dd: #b45309;
      --ps: #be123c;
      --ar: #047857;
      --cl: #4f46e5;
      --shared: #0f766e;
      --fleet: #475569;
      --bf: #0369a1;
      --hh: #92400e;
      --clutch: #0e7490;
      --cc: #0f766e;
      --fl: #155e75;
      --swu: #4b5563;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: "Lato", ui-sans-serif, system-ui, -apple-system, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    .site-header {
      position: sticky;
      top: 0;
      z-index: 10;
      border-bottom: 1px solid var(--border);
      background: rgb(250 250 250 / 95%);
      backdrop-filter: blur(12px);
    }
    .site-frame { max-width: 64rem; margin-inline: auto; padding-inline: 1rem; }
    .site-header-inner { display: flex; align-items: center; justify-content: space-between; gap: 0.75rem; min-height: 4rem; }
    .site-brand {
      color: var(--text);
      font-size: clamp(1.35rem, 6vw, 2.05rem);
      line-height: 1.15;
      letter-spacing: -0.03em;
      font-weight: 700;
      white-space: nowrap;
    }
    .site-brand:not(:hover), .site-nav a:not(:hover) { text-decoration-color: transparent; }
    .site-nav { display: flex; align-items: center; gap: 0.25rem; }
    .site-nav a, .site-menu summary {
      display: inline-flex;
      min-height: 44px;
      align-items: center;
      padding: 0 0.75rem;
      border-radius: 8px;
      color: var(--muted);
      font-size: 0.875rem;
    }
    .site-nav a:hover, .site-nav [aria-current], .site-menu summary:hover {
      background: var(--subtle);
      color: var(--text);
    }
    .site-nav [aria-current] { font-weight: 700; }
    .site-nav a { gap: 0.35rem; white-space: nowrap; }
    .site-nav svg { flex: none; }
    .site-nav .nav-out { margin-left: -0.15rem; color: #71717a; }
    .nav-divider { flex: none; width: 1px; height: 1.25rem; margin-inline: 0.25rem; background: #d4d4d8; }
    .desktop-nav { display: none; }
    .site-menu { position: relative; flex: none; }
    .site-menu summary { cursor: pointer; list-style: none; }
    .site-menu summary::-webkit-details-marker { display: none; }
    .site-menu[open] .site-nav {
      position: absolute;
      top: calc(100% + 0.35rem);
      right: 0;
      display: flex;
      flex-direction: column;
      align-items: stretch;
      width: min(14rem, calc(100vw - 2rem));
      max-height: calc(100dvh - 5rem);
      overflow-y: auto;
      padding: 0.25rem;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      box-shadow: 0 8px 24px rgb(15 23 42 / 8%);
    }
    .site-menu .nav-divider { width: auto; height: 1px; margin: 0.25rem 0.75rem; }
    .site-menu summary:focus-visible { outline: 2px solid var(--link); outline-offset: 3px; }
    .skip-link { position: absolute; clip-path: inset(50%); }
    .skip-link:focus { z-index: 20; top: 0.5rem; left: 1rem; clip-path: none; background: var(--card); padding: 0.5rem; }
    .activity-main { padding-block: 2rem 3rem; scroll-margin-top: 5rem; }
    .eyebrow { color: #71717a; font-size: 0.75rem; letter-spacing: 0.14em; text-transform: uppercase; margin: 0 0 0.5rem; }
    @media (min-width: 768px) {
      .site-frame { padding-inline: 1.5rem; }
      .site-header-inner { min-height: 4.25rem; }
      .site-brand { font-size: 2.35rem; }
      .activity-main { padding-top: 2.5rem; }
    }
    /* The menu needs the full 64rem frame to stay on one row.  Narrower screens get the Menu button. */
    @media (min-width: 1080px) {
      .desktop-nav { display: flex; gap: 0; }
      .desktop-nav a { padding-inline: 0.625rem; }
      .site-menu { display: none; }
    }
    h1 { font-size: clamp(1.875rem, 4vw, 2.5rem); margin: 0 0 0.35rem; letter-spacing: -0.03em; line-height: 1.15; }
    h2 { font-size: 1.2rem; margin: 0 0 0.35rem; color: var(--accent); }
    h3 { font-size: 0.8rem; margin: 1rem 0 0.4rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.05em; font-weight: 600; }
    .lede { color: var(--muted); margin: 0 0 2rem; }
    .links { display: flex; flex-wrap: wrap; gap: 0.75rem 1.25rem; margin-bottom: 1.75rem; font-size: 0.95rem; }
    a { color: var(--link); text-decoration: underline; }
    a:hover { text-decoration-thickness: 2px; }
    a:focus-visible { outline: 2px solid var(--link); outline-offset: 2px; border-radius: 2px; }
    .site-pages { display: flex; flex-wrap: wrap; gap: 0.25rem 1rem; margin: 0.75rem 0 0; font-size: 0.9rem; }
    .site-pages [aria-current] { color: var(--text); font-weight: 700; text-decoration-color: transparent; }"""


def site_head_links(root: str = "") -> str:
    return (
        '  <link rel="preconnect" href="https://fonts.googleapis.com" />\n'
        '  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />\n'
        '  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Lato:wght@400;700&amp;display=swap" />\n'
        f'  <link rel="icon" type="image/png" href="{root}agent-logos/app-afc.png" />\n'
        f'  <link rel="icon" type="image/webp" href="{root}agent-logos/app-afc-dark.webp" media="(prefers-color-scheme: dark)" />'
    )


# The numbers are spaced out because a run such as 7.59.4.07 looks like an IP address to the privacy test.
GITHUB_MARK = (
    '<svg viewBox="0 0 16 16" width="16" height="16" fill="currentColor" aria-hidden="true"><path d="'
    "M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59 .4 .07 .55-.17 .55-.38 0-.19-.01-.82"
    "-.01-1.49-2.01 .37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53"
    " .63-.01 1.08 .58 1.23 .82 .72 1.21 1.87 .87 2.33 .66 .07-.52 .28-.87 .51-1.07-1.78-.2"
    "-3.64-.89-3.64-3.95 0-.87 .31-1.59 .82-2.15-.08-.2-.36-1.02 .08-2.12 0 0 .67-.21 2.2"
    " .82 .64-.18 1.32-.27 2-.27 .68 0 1.36 .09 2 .27 1.53-1.04 2.2-.82 2.2-.82 .44 1.1 .16"
    " 1.92 .08 2.12 .51 .56 .82 1.27 .82 2.15 0 3.07-1.87 3.75-3.65 3.95 .29 .25 .54 .73 .54"
    " 1.48 0 1.07-.01 1.93-.01 2.2 0 .21 .15 .46 .55 .38A8.013 8.013 0 0016 8c0-4.42-3.58-8"
    "-8-8z"
    '"/></svg>'
)
# Drawn, not typed:  a typed arrow turns into an emoji on some phones.
OUT_ARROW = (
    '<svg class="nav-out" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M7 7h10v10M7 17 17 7"/></svg>'
)


def site_nav_links(*, current: str) -> str:
    # Mirror Personal-Site's primary navigation and light editorial tokens.
    # Keep URLs canonical so the same generated page works on either host.
    pages = (
        ("home", "https://jays.services/", "Home"),
        ("about", "https://jays.services/#about", "About"),
        ("work", "https://jays.services/#work", "Work"),
        ("apps", "https://jays.services/#apps", "Apps"),
        ("activity", "https://activity.jays.services/", "Activity"),
        ("how", how_page.PAGE_URL, how_page.PAGE_TITLE),
    )
    links = []
    for key, href, label in pages:
        mark = ' aria-current="page"' if key == current else ""
        links.append(f'<a href="{href}"{mark}>{html.escape(label)}</a>')
    links.append(
        '<span class="nav-divider" aria-hidden="true"></span>'
        f'<a href="https://github.com/Simple-With-Us" rel="noopener">{GITHUB_MARK}GitHub{OUT_ARROW}</a>'
        f'<a href="https://simplewithus.com/" rel="noopener">Simple With Us{OUT_ARROW}</a>'
    )
    return "".join(links)


def site_header_html(*, current: str, main_id: str = "activity-main") -> str:
    nav_links = site_nav_links(current=current)
    return f"""  <a class="skip-link" href="#{main_id}">Skip to Content</a>
  <header class="site-header">
    <div class="site-frame site-header-inner">
      <a class="site-brand" href="https://jays.services/">Jay Wedgeworth</a>
      <nav class="site-nav desktop-nav" aria-label="Primary">{nav_links}</nav>
      <details class="site-menu">
        <summary>Menu</summary>
        <nav class="site-nav" aria-label="Primary">{nav_links}</nav>
      </details>
    </div>
  </header>"""


def site_pages_html(root: str, *, current: str) -> str:
    """Footer links between the site's own pages (relative, so either host works)."""
    pages = (("activity", "", "Activity"), ("how", f"{how_page.PAGE_DIR}/", how_page.PAGE_TITLE))
    links = []
    for key, path, label in pages:
        mark = ' aria-current="page"' if key == current else ""
        href = f"{root}{path}" or "./"
        links.append(f'<a href="{href}"{mark}>{html.escape(label)}</a>')
    return f'<nav class="site-pages" aria-label="Site pages">{"".join(links)}</nav>'


def build_how_page_html() -> str:
    """The Fleet Operations page, in the Activity page's shell."""
    root = "../"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="color-scheme" content="light" />
  <title>{html.escape(how_page.PAGE_TITLE)} | Jay Wedgeworth</title>
  <meta name="description" content="How the AI coding agents behind the activity log are woken, routed and kept in line." />
{site_head_links(root)}
  <style>
{SITE_SHARED_CSS}
    footer {{ margin-top: 2rem; color: var(--muted); font-size: 0.85rem; }}
{how_page.PAGE_CSS}
  </style>
</head>
<body>
{site_header_html(current="how", main_id="how-main")}
  <main class="site-frame activity-main how" id="how-main" tabindex="-1">
{how_page.main_html()}
  <footer>
    {site_pages_html(root, current="how")}
  </footer>
  </main>
</body>
</html>
"""


def build_moved_page_html() -> str:
    """The page left at how-the-fleet-works/:  it forwards to Fleet Operations and keeps the #section.

    The meta refresh sits in <noscript>, because a browser that ran both could let the refresh win
    and lose the #section.
    """
    target = f"../{how_page.PAGE_DIR}/"
    title = html.escape(how_page.PAGE_TITLE)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="color-scheme" content="light" />
  <title>{title} | Jay Wedgeworth</title>
  <link rel="canonical" href="{how_page.PAGE_URL}" />
  <script>
    location.replace("{target}" + location.search + location.hash);
  </script>
  <noscript><meta http-equiv="refresh" content="0; url={target}" /></noscript>
</head>
<body style="margin: 2rem 1rem; font-family: 'Lato', ui-sans-serif, system-ui, sans-serif; background: #fafafa; color: #141417;">
  <p>This page is now called <a href="{target}">{title}</a>.</p>
</body>
</html>
"""


def _format_day_heading(d: date) -> str:
    """Human day heading, e.g. 'August 10, 2026' (no leading zero on day)."""
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def _format_created_lede(generated: datetime, tz: ZoneInfo) -> str:
    """Subheading timestamp, e.g. 'Created: Aug 9, 2026 at 10:22pm'."""
    local = generated.astimezone(tz)
    hour12 = local.hour % 12 or 12
    ampm = "am" if local.hour < 12 else "pm"
    return (
        f"Created: {local.strftime('%b')} {local.day}, {local.year} "
        f"at {hour12}:{local.strftime('%M')}{ampm}"
    )


def build_html(days: list[DayBucket], generated: datetime, tz: ZoneInfo, base_url: str) -> str:
    esc = html.escape
    created_lede = esc(_format_created_lede(generated, tz))
    ics_daily = esc(
        (base_url.rstrip("/") + "/calendar/daily-digest.ics")
        if base_url
        else "calendar/daily-digest.ics"
    )
    ics_act = esc(
        (base_url.rstrip("/") + "/calendar/agent-activity.ics")
        if base_url
        else "../calendar/agent-activity.ics"
    )
    md_href = "digest.md"

    def item_row(
        repo: str,
        title_raw: str,
        *,
        number: Any = None,
        identifier: str = "",
        url: str = "",
        extra_agents: list[str] | None = None,
        state_note: str = "",
        eager_logos: bool = False,
    ) -> str:
        title_agents, clean = extract_agents_and_clean(title_raw, repo)
        agents = _dedupe_slugs(title_agents + [str(s) for s in (extra_agents or []) if s])
        short, css = repo_badge(repo)
        icons = agent_icons_html(agents, eager=eager_logos)
        loading = "eager" if eager_logos else "lazy"
        title_t = esc(clean)
        app_icon = REPO_APP_ICON.get(repo)
        if app_icon:
            # Icon-only for product apps (no ST/CT/UM text); full name in title/alt
            repo_html = (
                f'<span class="repo repo-with-icon repo-icon-only {esc(css)}" title="{esc(repo)}">'
                f'<img class="repo-app-icon" src="{esc(app_icon)}" alt="{esc(repo)}" '
                f'width="16" height="16" loading="{loading}" decoding="async" /></span>'
            )
        else:
            repo_html = f'<span class="repo {esc(css)}" title="{esc(repo)}">{esc(short)}</span>'
        ref = identifier or (f"#{number}" if number is not None else "")
        if ref and url:
            link = f'<a href="{esc(url)}">{esc(ref)}</a>'
            mid = f"{link}: " if clean else f"{link}"
        else:
            mid = ""
        state_html = f' <span class="issue-state">({esc(state_note)})</span>' if state_note else ""
        # lead stacks repo above agent logos so the body keeps more horizontal width
        lead = f'<span class="item-lead">{repo_html}{icons}</span>'
        body = f'<span class="item-body">{mid}{title_t}{state_html}</span>'
        return f"<li>{lead}{body}</li>"

    def list_block(title: str, items: list[dict[str, Any]], kind: str, *, eager_logos: bool) -> str:
        if not items:
            return ""
        rows = [
            item_row(
                str(p.get("repo") or ""),
                str(p.get("title") or ""),
                number=p.get("number"),
                identifier=str(p.get("identifier") or ""),
                url=str(p.get("url") or ""),
                extra_agents=p.get("agents"),
                state_note=_issue_state_note(p) if kind == "closed" else "",
                eager_logos=eager_logos,
            )
            for p in items
        ]
        return f'<h3>{esc(title)}</h3><ul class="{kind}">' + "".join(rows) + "</ul>"

    sections: list[str] = []
    first = True
    for day in days:
        if day.is_empty():
            continue
        # Start the expanded day's image requests before the reader scrolls.
        # Dates behind a disclosure still defer their row images.
        blocks = (
            list_block("Merged PRs", day.merged_prs, "prs", eager_logos=first),
            list_block("Issues closed", day.issues_closed, "closed", eager_logos=first),
            list_block("Issues opened", day.issues_opened, "opened", eager_logos=first),
        )
        day_label = esc(_format_day_heading(day.day))
        if first:
            first = False
            sections.append(
                f'<section class="day" id="{day.day.isoformat()}">'
                f"<h2>{day_label}</h2>"
                f'<p class="meta">{esc(day.counts_line())}</p>' + "".join(blocks) + "</section>"
            )
        else:
            # Older days collapse so the page stays scannable; content is
            # still in the DOM (and search-indexed) without rendering cost.
            sections.append(
                f'<details class="day" id="{day.day.isoformat()}">'
                f"<summary><h2>{day_label}</h2>"
                f'<p class="meta">{esc(day.counts_line())}</p></summary>'
                + "".join(blocks)
                + "</details>"
            )

    body = "\n".join(sections) if sections else "<p>No activity in the lookback window.</p>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="color-scheme" content="light" />
  <title>Activity | Jay Wedgeworth</title>
{site_head_links()}
  <style>
{SITE_SHARED_CSS}
    .day {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 1rem 1.15rem 1.15rem;
      margin-bottom: 1rem;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    }}
    details.day > summary {{ cursor: pointer; }}
    .meta {{ color: var(--muted); font-size: 0.9rem; margin: 0 0 0.5rem; }}
    .issue-state {{ color: var(--muted); font-size: 0.85em; }}
    ul {{ margin: 0.25rem 0 0; padding-left: 0; list-style: none; }}
    li {{
      margin: 0.35rem 0;
      padding: 0.35rem 0.5rem;
      border-radius: 8px;
      display: flex;
      flex-wrap: wrap;
      align-items: flex-start;
      gap: 0.35rem 0.55rem;
      line-height: 1.4;
    }}
    li:nth-child(even) {{ background: var(--bg); }}
    .item-lead {{
      display: inline-flex;
      flex-direction: column;
      align-items: center;
      gap: 0.2rem;
      flex-shrink: 0;
      min-width: 1.5rem;
      max-width: 100%;
    }}
    .item-body {{
      flex: 1 1 14rem;
      min-width: min(100%, 12rem);
      overflow-wrap: anywhere;
    }}
    .repo {{
      display: inline-flex;
      align-items: center;
      font-size: 0.7rem;
      font-weight: 700;
      letter-spacing: 0.02em;
      color: #fff;
      border-radius: 4px;
      padding: 0.12rem 0.45rem;
      vertical-align: middle;
      flex-shrink: 0;
    }}
    .repo-st {{ background: var(--st); }}
    .repo-ct {{ background: var(--ct); }}
    .repo-um {{ background: var(--um); }}
    .repo-dd {{ background: var(--dd); }}
    .repo-ps {{ background: var(--ps); }}
    .repo-ar {{ background: var(--ar); }}
    .repo-cl {{ background: var(--cl); }}
    .repo-shared {{ background: var(--shared); }}
    .repo-fleet {{ background: var(--fleet); }}
    .repo-bf {{ background: var(--bf); }}
    .repo-hh {{ background: var(--hh); }}
    .repo-clutch {{ background: var(--clutch); }}
    .repo-cc {{ background: var(--cc); }}
    .repo-fl {{ background: var(--fl); }}
    .repo-swu {{ background: var(--swu); }}
    .repo.repo-with-icon {{
      gap: 0;
      padding: 0.1rem;
      background: #fff;
      color: #0f172a;
      border: 1px solid var(--border);
      font-weight: 700;
    }}
    .repo.repo-icon-only {{
      padding: 0.08rem;
      border-radius: 5px;
    }}
    .repo-app-icon {{
      width: 1.15rem;
      height: 1.15rem;
      border-radius: 4px;
      object-fit: cover;
      display: block;
      flex-shrink: 0;
      background: #fff;
    }}
    .agents {{
      display: inline-flex;
      flex-wrap: wrap;
      max-width: 100%;
      align-items: center;
      justify-content: center;
      gap: 0.2rem;
      flex-shrink: 0;
    }}
    .agent {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 1.15rem;
      height: 1.15rem;
      border-radius: 5px;
      border: 1px solid var(--border);
      background: #fff;
      padding: 1px;
    }}
    .agent img {{
      width: 100%;
      height: 100%;
      object-fit: contain;
      display: block;
    }}
    footer {{ margin-top: 2rem; color: var(--muted); font-size: 0.85rem; }}
    code {{ font-size: 0.85em; background: #e2e8f0; padding: 0.1em 0.35em; border-radius: 4px; color: #0f172a; }}
    /* Hidden 2-col table: left = Repos/Agents labels; right = chips (wrap stays indented) */
    .legend {{
      display: flex;
      flex-direction: column;
      gap: 0.85rem;
      margin: 0 0 1.25rem;
      font-size: 0.8rem;
      color: var(--muted);
    }}
    .legend-section {{
      display: grid;
      grid-template-columns: 4.75rem minmax(0, 1fr);
      column-gap: 0.9rem;
      align-items: start;
    }}
    .legend-heading {{
      font-weight: 600;
      color: #475569;
      line-height: 1.35rem;
      padding-top: 0.05rem;
      flex-shrink: 0;
    }}
    .legend-items {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.45rem 1.05rem;
      min-width: 0;
    }}
    .legend-item {{
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      white-space: nowrap;
      line-height: 1.2;
    }}
    .legend-item .legend-label {{ color: var(--muted); }}
    .legend .agent {{ width: 1.15rem; height: 1.15rem; }}
    .agent.agent-text {{ width: auto; min-width: 1.15rem; padding: 0 0.3rem; font-size: 0.65rem; color: var(--text); }}
  </style>
</head>
<body>
{site_header_html(current="activity")}
  <main class="site-frame activity-main" id="activity-main" tabindex="-1">
  <p class="eyebrow">Activity</p>
  <h1>Jay's Daily Log</h1>
  <p class="lede">{created_lede}</p>
  <nav class="links" aria-label="Where to go next, and downloads">
    <a href="{how_page.PAGE_DIR}/">{esc(how_page.PAGE_TITLE)}</a>
    <a href="https://github.com/Simple-With-Us">Code On GitHub</a>
    <a href="https://simplewithus.com/">Simple With Us</a>
    <a href="{md_href}">Markdown</a>
    <a href="{ics_daily}">ICS - daily</a>
    <a href="{ics_act}">ICS - per commit</a>
  </nav>
  <div class="legend" aria-label="Legend">
    <div class="legend-section" aria-label="Repositories">
      <span class="legend-heading">Repos</span>
      <div class="legend-items">
        {repo_legend_html()}
      </div>
    </div>
    <div class="legend-section" aria-label="Agents">
      <span class="legend-heading">Agents</span>
      <div class="legend-items">
        {agent_legend_html()}
      </div>
    </div>
  </div>
  {body}
  <footer>
    Built by <code>scripts/build-fleet-daily-digest.py</code> in
    <code>AI-Fleet-Coordinator</code>. Agent seat names (Grok/Codex/Claude/…) are
    shown with platform marks or text badges. Owner/Jay is not badged (not a coding seat). Subscribe
    to the daily ICS in Apple Calendar (Add Subscription Calendar) or Google
    Calendar (From URL).
    {site_pages_html("", current="activity")}
  </footer>
  </main>
</body>
</html>
"""


def build_daily_ics(days: list[DayBucket], now: datetime, base_url: str) -> str:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Jay Wedgeworth//Daily Coding Activities//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:Jay's Daily Coding-Related Activities",
        "X-WR-CALDESC:One all-day entry per day: merged PRs and Linear/GitHub issues opened/closed for public repositories. Hosted by AI-Fleet-Coordinator.",
        "X-WR-TIMEZONE:America/Chicago",
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
        "X-PUBLISHED-TTL:PT6H",
    ]
    for day in days:
        if day.is_empty():
            continue
        d = day.day
        next_d = d + timedelta(days=1)
        # VALUE=DATE all-day: DTEND is exclusive next day
        uid = f"fleet-daily-{d.isoformat()}@AI-Fleet-Coordinator"
        url = f"{base_url.rstrip('/')}/#{d.isoformat()}" if base_url else ""
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{now.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')}",
                f"DTSTART;VALUE=DATE:{d.strftime('%Y%m%d')}",
                f"DTEND;VALUE=DATE:{next_d.strftime('%Y%m%d')}",
                f"SUMMARY:{ics_escape(day_summary_title(day))}",
                f"DESCRIPTION:{ics_escape(day_description(day))}",
            ]
        )
        if url:
            lines.append(f"URL:{url}")
        lines.extend(
            [
                "CATEGORIES:fleet-daily,agent-activity",
                "STATUS:CONFIRMED",
                "TRANSP:TRANSPARENT",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return join_ics(lines)


def main() -> int:
    owner = os.environ.get("FLEET_OWNER", DEFAULT_FLEET_OWNER).strip() or DEFAULT_FLEET_OWNER
    repos_raw = os.environ.get("FLEET_REPOS", "").strip()
    requested = [r.strip() for r in repos_raw.split(",") if r.strip()] or list(DEFAULT_REPOS)
    lookback = env_int("DIGEST_LOOKBACK_DAYS", 120)
    tz_name = os.environ.get("DIGEST_TZ", "America/Chicago").strip() or "America/Chicago"
    tz = ZoneInfo(tz_name)
    site_out = Path(os.environ.get("SITE_OUT", "site"))
    ics_out = Path(os.environ.get("ICS_OUT", "calendar/daily-digest.ics"))
    base_url = os.environ.get("SITE_BASE_URL", "").strip()
    # Default GitHub Pages URL if not set
    if not base_url:
        base_url = f"https://{owner.lower()}.github.io/AI-Fleet-Coordinator"

    tok = token()
    repos = select_public_repos(owner, requested, tok)
    now = datetime.now(UTC)
    since = now.astimezone(tz).date() - timedelta(days=lookback)

    print(f"owner={owner} repos={repos} since={since} tz={tz_name}")
    print("fetching merged PRs…")
    prs = fetch_merged_prs(owner, repos, since, tok, tz)
    print(f"  {len(prs)} merged PRs")
    print("fetching GitHub issue churn…")
    gh_opened, gh_closed = fetch_issue_churn(owner, repos, since, tok, tz)
    print(f"  {len(gh_opened)} GitHub opened, {len(gh_closed)} GitHub closed")
    ltok = linear_token()
    if ltok:
        print("fetching Linear issue churn…")
        lin_opened, lin_closed = fetch_linear_issue_churn(repos, since, ltok, tz)
        print(f"  {len(lin_opened)} Linear opened, {len(lin_closed)} Linear closed")
    else:
        print(
            "warn: no Linear credential (LINEAR_API_KEY or the MA app pair); "
            "skipping Linear issues",
            file=sys.stderr,
        )
        lin_opened, lin_closed = [], []
    opened = gh_opened + lin_opened
    closed = gh_closed + lin_closed
    buckets = bucket_all(prs, opened, closed)
    days = sorted(buckets.values(), key=lambda d: d.day, reverse=True)

    site_out.mkdir(parents=True, exist_ok=True)
    ics_out.parent.mkdir(parents=True, exist_ok=True)

    md = build_markdown(days, now, tz, base_url)
    html_doc = build_html(days, now, tz, base_url)
    how_doc = build_how_page_html()
    ics_body = build_daily_ics(days, now, base_url)

    (site_out / "digest.md").write_text(md, encoding="utf-8")
    (site_out / "index.html").write_text(html_doc, encoding="utf-8")
    how_dir = site_out / how_page.PAGE_DIR
    how_dir.mkdir(parents=True, exist_ok=True)
    (how_dir / "index.html").write_text(how_doc, encoding="utf-8")
    # The old address is linked from other sites, so it forwards instead of failing.
    moved_dir = site_out / how_page.OLD_PAGE_DIR
    moved_dir.mkdir(parents=True, exist_ok=True)
    (moved_dir / "index.html").write_text(build_moved_page_html(), encoding="utf-8")
    # GitHub Pages: disable Jekyll so dotted paths / raw ICS serve as-is
    (site_out / ".nojekyll").write_text("", encoding="utf-8")
    ics_out.write_bytes(ics_body.encode("utf-8"))

    # Agent logo assets (Grok/Codex/Claude/…) — required for HTML chips.
    # Copy only the basenames the generated page actually references so the
    # published tree stays small when the source folder grows.
    logos_src = Path(__file__).resolve().parent.parent / "agent-logos"
    if logos_src.is_dir():
        logos_dst = site_out / "agent-logos"
        if logos_dst.exists():
            shutil.rmtree(logos_dst)
        logos_dst.mkdir(parents=True, exist_ok=True)
        referenced = set(
            re.findall(r"agent-logos/([A-Za-z0-9][A-Za-z0-9_.-]*)", html_doc + how_doc)
        )
        for name in sorted(referenced):
            src = logos_src / name
            if src.is_file():
                shutil.copy2(src, logos_dst / name)

    # Copies under site/ so Pages hosts HTML + both ICS feeds from one root
    cal_site = site_out / "calendar"
    cal_site.mkdir(parents=True, exist_ok=True)
    (cal_site / "daily-digest.ics").write_bytes(ics_body.encode("utf-8"))
    agent_ics = Path("calendar/agent-activity.ics")
    if agent_ics.is_file():
        (cal_site / "agent-activity.ics").write_bytes(agent_ics.read_bytes())

    n_days = sum(1 for d in days if not d.is_empty())
    print(f"wrote {site_out / 'index.html'}")
    print(f"wrote {site_out / 'digest.md'}")
    print(f"wrote {how_dir / 'index.html'}")
    print(f"wrote {moved_dir / 'index.html'}")
    print(f"wrote {ics_out} ({n_days} day events)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
