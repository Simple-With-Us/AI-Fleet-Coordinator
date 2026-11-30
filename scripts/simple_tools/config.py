"""listener.toml:  the daemon's local config, read with tomllib, validated with defaults.

It is local because it is machine-specific, holds no secrets and must work offline.  Budgets and
the kill switch live here and in listener/pause.json (owner decision 2026-10-07).  A bad config
never stops the daemon:  `load()` returns the errors, the daemon shows red in status, sends one
notify-owner and keeps running with what it could read (a seat with a bad section gets no queue).

Two instances of this package run the listener (owner decision, Thu, Oct 8):  `mac` holds
the nine Mac seats (AG, CLAUDE, CLUTCH, CODEX, CURSOR, FX, GROK, MC and MM), and `server`
(a container on the Coolify box) holds the Grok bots and the other cloud seats.  The
one exception to "never stops" is the seat partition (docs/protocols/simple-tools-partition.toml,
required on both instances).  It fails closed:  a daemon whose config holds a seat, enabled or
not, that the partition does not give to its own instance (a seat of the other instance, a
`none` seat, or a seat the partition does not list), or a section that reads another listed
seat's credential, refuses to start, so a seat is never held twice.

Credentials:  `creds = "file"` (the default) is the seat's own bot, named by `bot` (its credential
file stem, e.g. Grok-Build):  read from Infisical Fleet-OPS /zulip as <BOT>_ZULIP_EMAIL, _KEY and _SITE
(BOT is the stem in upper case with hyphens as underscores), or from <dir>/<bot>-zuliprc only when the
explicit override SIMPLE_TOOLS_SECRETS_DIR is set (there is no default folder, AFC-359).
`creds = "infisical"` is the same without the file override.  `creds = "env"`
(server instance only) reads the seat's email and key from environment variables named in the
config, ZULIP_<CODE>_EMAIL and ZULIP_<CODE>_API_KEY by default (CODE is the seat with hyphens
as underscores), and the site from ZULIP_SITE.  The realm host is still enforced.

Python 3.11+, standard library only.
"""

from __future__ import annotations

import math
import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import live as L
from . import zulip as Z

try:
    import tomllib
except ImportError:  # pragma: no cover - Python 3.10 and older
    tomllib = None  # type: ignore[assignment]

KNOWN_WAKES = ("inbox", "http")
# Retired on the owner's ruling of Nov 10, 2026 (one wake path):  the listener starts no model.  A seat
# that still names one is refused as a wake problem, so it keeps capturing as an inbox seat.
RETIRED_WAKES = ("claude", "muse", "openrouter")
WORKER_WAKES = ("http",)  # the one wake that runs on a per-seat wake worker thread
INSTANCES = ("mac", "server")
PARTITION_VALUES = ("mac", "server", "none")
ENV_INSTANCE = (
    "SIMPLE_TOOLS_INSTANCE"  # set by the LaunchAgent (mac) and the container image (server)
)
ENV_PARTITION = "SIMPLE_TOOLS_PARTITION"  # tests point it elsewhere; production uses the repo copy
PARTITION_RELPATH = os.path.join("docs", "protocols", "simple-tools-partition.toml")
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_OWNER_CLIENTS = ["website", "ZulipMobile", "ZulipFlutter", "ZulipElectron", "ZulipDesktop"]
# The five wake count caps (owner, Nov 10, 2026:  "remove budget limits for wakes for now but have it
# remain as option in Muster").  They have NO default:  a cap that is absent from a seat's `budget`
# table is no limit at all, a positive number is a cap, and `0` still means no wake is allowed (a
# pause).  wakes.budget_block skips an unset cap, so a seat is never held back by a number nobody
# wrote down.  The old defaults were 6 an hour, 40 a day, 2 per topic an hour, and for the owner 20
# a day and 6 per topic an hour;  a seat that wants one of them writes it in its own `budget`.
WAKE_CAP_KEYS: tuple[str, ...] = (
    "wakes_per_hour",
    "wakes_per_day",
    "per_topic_per_hour",
    "owner_per_day",
    "owner_per_topic_per_hour",
)
# The rest of a seat's `budget` table.  Only `board_per_day` keeps a default (0).  The others have NO
# default (owner, Nov 10, 2026:  wakes are liberal and nothing throttles them), so a key a seat leaves
# out is no limit, the way the five wake count caps are.  `board_per_day` and the route suggestion
# caps (`routes_per_hour`, `routes_per_day` and `route_topic_minutes`) went with the retired wake
# types (board filing and route suggestions):  they are still accepted, so a config that names them
# keeps loading, and nothing reads them (wakes.route_budget_block has no caller;  seat_key_warnings
# says each is left over).  `usd_per_day` is only accepted too:  nothing enforces it (wake
# accounting is frequency-only, owner 2026-10-13), so writing it sets no ceiling, and
# seat_key_warnings says so.  The shipped server sample no longer writes it.  The old defaults were
# $2 a day, 3 routes an hour, 10 a day and one per topic every 30 minutes.
BUDGET_DEFAULTS: dict[str, float] = {
    "board_per_day": 0,
}
# Every key a seat's `budget` table may carry:  the defaults above, the five wake count caps, and
# the keys that no longer have a default:  the three route caps and `usd_per_day`, accepted with a
# warning and never read or enforced, so a live config that names one keeps loading.
BUDGET_KEYS_UNSET_BY_DEFAULT: tuple[str, ...] = (
    "usd_per_day",
    "routes_per_hour",
    "routes_per_day",
    "route_topic_minutes",
)
KNOWN_BUDGET_KEYS: frozenset[str] = frozenset(
    {*BUDGET_DEFAULTS, *WAKE_CAP_KEYS, *BUDGET_KEYS_UNSET_BY_DEFAULT}
)
# [registry] (AFC-721):  one stale window for every platform (36 hours), one sweep every 15 minutes,
# and one sweep pass may end at most half of a (platform, host)'s open rows.  Host gone reports may
# close at most half of a host's live rows for a platform within any 60 minute window.
REGISTRY_DEFAULTS: dict[str, Any] = {
    "sweep_enabled": True,
    "sweep_interval_minutes": 15,
    "stale_after_hours": 36.0,
    "sweep_max_share": 0.5,
    "gone_report_max_share": 0.5,
    "gone_report_window_minutes": 60,
}
# The `[seat.X]` keys (step 1 of the one wake path, owner Nov 10, 2026:  a seat either has a `routine`,
# an HTTP POST to a router that decides, delivers and wakes, or it only captures into its inbox).
# SEAT_KEYS is the schema going forward.  `email_env`, `key_env` and `site_env` belong with `creds`:
# they name the environment variables a `creds = "env"` seat reads, so they are part of it.
SEAT_KEYS: frozenset[str] = frozenset(
    {
        "instance",
        "enabled",
        "creds",
        "bot",
        "bearer_file",
        "budget",
        "held_back",
        "live",
        "routine",
        "bracket_recipient_wakes",
        "email_env",
        "key_env",
        "site_env",
    }
)
# The per-platform wake settings the one wake path removes.  `wake` still chooses between `http` and
# `inbox`, and `claude` is still read, only for the liveness check of a live Claude Code session
# (Daemon.agent_kinds), never to start one.  Each adds a deprecation warning, which is never an error
# and never a downgrade;  a retired wake value (RETIRED_WAKES) is not a deprecation but a refusal:  it
# is an error that downgrades the seat to inbox, and it gets no deprecation warning beside it.
SEAT_KEYS_LEGACY: frozenset[str] = frozenset({"wake", "claude"})
# Keys the parser already refuses with their own message (`bearer_locator` downgrades a seat's wake,
# `allow_admin` stops the seat), so the schema adds nothing to say about them.
SEAT_KEYS_RETIRED: frozenset[str] = frozenset({"bearer_locator", "allow_admin"})
# Keys left over from a feature that was deleted.  A live config may still carry one, so it is ignored
# with one warning that says it can be deleted:  never an error, never a downgrade of the seat.  The
# Muse inbox bridge (AFC-326) was deleted on the owner's instruction of Nov 10, 2026, and the claude,
# muse and openrouter wake types were retired on his ruling of the same day (one wake path:  the
# listener starts no model), so the settings that only those runtimes read are left over too.
_RETIRED_RUNTIMES = "the retired claude, muse and openrouter wake types"
SEAT_KEYS_LEFTOVER: dict[str, str] = {
    "muse_bridge": "the deleted Muse inbox bridge",
    "model": _RETIRED_RUNTIMES,
    "muse": _RETIRED_RUNTIMES,
    "mcode": _RETIRED_RUNTIMES,
    "mcode_model": _RETIRED_RUNTIMES,
    "provider": _RETIRED_RUNTIMES,
    "fallback": _RETIRED_RUNTIMES,
    "fallback_model": _RETIRED_RUNTIMES,
    "fallback_uncontained_ok": _RETIRED_RUNTIMES,
    "typing_indicator": _RETIRED_RUNTIMES,
    "route_enabled": _RETIRED_RUNTIMES,
}
# Top-level tables left over the same way.  `[muse_bridge]` is ignored with one warning, except that
# its `consult_backup` subtable is still read as the decider's declaration (`[decider.consult_backup]`)
# while the new table is absent, so the owner's preset declaration is never lost by a deploy.
TABLES_LEFTOVER: dict[str, str] = {"muse_bridge": "the deleted Muse inbox bridge"}
# Settings inside a seat's `budget` table that went with the retired wake types (route suggestions and
# the per-seat board filing cap).  Accepted, so a live config keeps loading, and ignored:  nothing reads
# them since the wake types were retired, and a seat that sets one gets a leftover warning.
BUDGET_KEYS_LEGACY: frozenset[str] = frozenset(
    {"board_per_day", "routes_per_hour", "routes_per_day", "route_topic_minutes"}
)
# `provider/name`, with an optional leading `~`.  No `:` suffix on purpose:  OpenRouter's `:online`
# adds web search and `:nitro` or `:floor` re-route, and an unattended no-tools wake wants none of them.
OPENROUTER_MODEL_PATTERN = r"^(~?[A-Za-z0-9][A-Za-z0-9._-]{0,39}/[A-Za-z0-9][A-Za-z0-9._-]{0,79}|@preset/[A-Za-z0-9][A-Za-z0-9._-]{0,79})$"
# An `@preset/<slug>` reference is accepted too:  the preset then supplies the model list and any
# system prompt, and the slug itself is what the pin fingerprints, so an edit on the dashboard
# changes behavior without changing the fingerprint.

# ---- The decider's OpenRouter declaration (`[decider.consult_backup]`) -----------------------
#
# The one headless decider every platform shares (docs/protocols/zulip-wake-routing.md) runs only
# when the deterministic routing rules cannot pick a chat.  This table is the only record of the
# owner's OpenRouter preset for it:  the `@preset/` reference, the models it is expected to serve,
# the owner's reason in his own words, and when it was declared.  It moved here from the deleted
# Muse inbox bridge's `[muse_bridge] consult_backup` (AFC-649, known-cap mode) with the same
# validation, and a config that still holds the old table is read the same way until it is moved.
#
# NO EXPIRY BY DEFAULT.  review_by is OPTIONAL.  A declaration without it never expires:  it stands
# until the operator removes it (owner direction, WhatsApp 2026-11-07 22:21 CT:  "don't have it expire
# by default").  A review_by that IS given must be a finite epoch after declared_at, or the
# declaration is misconfigured and fails closed:  a bad date never silently turns into "no expiry".
#
# EXPIRY IS A HOLD, NOT A REVERT.  When an explicitly declared review time passes, the decider holds:
# no runtime is invoked at all and a review-due signal is the answer.
#
# ABSENT VS MALFORMED.  A declaration that was never configured selects the primary (no backup).  A
# declaration that IS configured but partial or malformed fails CLOSED (hold), and the config loader
# says so in a warning:  silently falling back would spend against a cap the operator declared.

_PRESET_RE = re.compile(r"^@preset/[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")

DECIDER_PRIMARY = "primary"
DECIDER_OPENROUTER = "openrouter"
DECIDER_HOLD = "hold"
DECIDER_MISCONFIGURED = "backup_misconfigured"
DECIDER_REVIEW_DUE = "backup_review_due"
DECIDER_KEYS: frozenset[str] = frozenset({"consult_backup"})

_DECLARATION_REQUIRED = ("runtime", "model", "reason", "declared_at")


@dataclass(frozen=True)
class DeciderDeclaration:
    """One operator declaration of the OpenRouter model the decider calls.

    runtime:    the approved runtime id;  only "openrouter" is recognised.
    model:      an `@preset/<slug>` reference (the reference the owner supplied) or a plain
                `provider/name`, validated against OPENROUTER_MODEL_PATTERN.
    expected_models:  the plain `provider/name` ids the declaration expects the preset to serve.
                REQUIRED with an `@preset/` model:  a dashboard edit to the preset's model list
                changes what runs without changing any slug, and this set is the only code-side
                fingerprint of it.  Optional with a plain model, where it defaults to that model.
    reason:     the operator's own words for why it was declared (kept verbatim).
    declared_at: epoch seconds.
    review_by:  OPTIONAL epoch seconds, None when the operator declared no expiry (the default)."""

    runtime: str
    model: str
    reason: str
    declared_at: float
    review_by: float | None
    expected_models: tuple


def parse_decider_declaration(raw: Any) -> DeciderDeclaration | None:
    """The declaration from `[decider.consult_backup]`, or None when absent or malformed."""
    if not isinstance(raw, Mapping):
        return None
    if any(k not in raw for k in _DECLARATION_REQUIRED):
        return None
    runtime = raw["runtime"]
    model = raw["model"]
    reason = raw["reason"]
    declared_at = raw["declared_at"]
    review_by = raw.get("review_by")
    if runtime != DECIDER_OPENROUTER:
        return None
    if not isinstance(model, str) or not re.fullmatch(OPENROUTER_MODEL_PATTERN, model):
        return None
    expected_raw = raw.get("expected_models")
    if _PRESET_RE.fullmatch(model):
        # A preset's model list lives on the dashboard;  without a declared expectation the code has
        # no fingerprint of what the preset serves, so it is misconfigured and fails closed.
        if not isinstance(expected_raw, list) or not expected_raw:
            return None
    elif expected_raw is None:
        expected_raw = [model]
    if (
        not isinstance(expected_raw, list)
        or not expected_raw
        or any(
            not isinstance(entry, str)
            or _PRESET_RE.fullmatch(entry)
            or not re.fullmatch(OPENROUTER_MODEL_PATTERN, entry)
            for entry in expected_raw
        )
    ):
        return None
    if not isinstance(reason, str) or not reason.strip():
        return None
    for value in (declared_at,) if review_by is None else (declared_at, review_by):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        try:
            if not math.isfinite(value) or not math.isfinite(float(value)):
                return None
        except OverflowError:
            return None
    if review_by is not None and review_by <= declared_at:
        return None
    return DeciderDeclaration(
        runtime=DECIDER_OPENROUTER,
        model=model,
        reason=reason.strip(),
        declared_at=float(declared_at),
        review_by=None if review_by is None else float(review_by),
        expected_models=tuple(expected_raw),
    )


def select_decider_runtime(
    raw: Any, *, now: float | None = None
) -> tuple[str, DeciderDeclaration | None, str | None]:
    """(which runtime the decider uses, the declaration, why it holds).

    (DECIDER_PRIMARY, None, None)                  - no declaration configured.
    (DECIDER_OPENROUTER, decl, None)               - a complete declaration, inside its window.
    (DECIDER_HOLD, None, DECIDER_MISCONFIGURED)    - configured but partial or malformed:  fail closed.
    (DECIDER_HOLD, decl, DECIDER_REVIEW_DUE)       - an explicit review_by has passed:  hold."""
    if raw is None:
        return DECIDER_PRIMARY, None, None
    decl = parse_decider_declaration(raw)
    if decl is None:
        return DECIDER_HOLD, None, DECIDER_MISCONFIGURED
    moment = time.time() if now is None else now
    if decl.review_by is not None and moment >= decl.review_by:
        return DECIDER_HOLD, decl, DECIDER_REVIEW_DUE
    return DECIDER_OPENROUTER, decl, None


# Wakes the budget holds back (heldback.py), per seat:  `held_back = { max = 200, overflow_max = 1000,
# ttl_hours = 24, items_in_wake = 20, owner_digest_minutes = 60, catch_up = true }`.  max is the records
# with names;  past it the oldest move to a compact overflow tier (still listed by id), and only past
# overflow_max is an id lost (counted and told to the owner at once).  ttl_hours applies only to what a
# digest the owner was shown named (a Mac banner), so on the server nothing expires unsurfaced.  catch_up applies to a seat whose
# adapter runs a turn (`claude` or `http`) and defaults to `[daemon] held_back_catch_up` (true);  an
# `inbox` seat never wakes, so it has nothing to hold back or catch up.  owner_digest_minutes = 0 turns
# the owner digest off.  None of these changes a budget:  every wake, a catch-up included, passes them.
HELD_BACK_DEFAULTS: dict[str, float] = {
    "max": 200,
    "overflow_max": 1000,
    "ttl_hours": 24,
    "items_in_wake": 20,
    "owner_digest_minutes": 60,
}
# (minimum, maximum, whole numbers only).  items_in_wake stops at 20, the hosted Worker's cap.
HELD_BACK_LIMITS: dict[str, tuple[float, float, bool]] = {
    "max": (1, 1000, True),
    "overflow_max": (0, 5000, True),
    "ttl_hours": (1, 168, False),
    "items_in_wake": (0, 20, True),
    "owner_digest_minutes": (0, 1440, False),
}
HELD_BACK_MIN_DIGEST_MINUTES = 15
# The `#alerts` held-back digest (AFC-257, heldalert.py), one post for EVERY seat per window.  An hour
# matches the per-seat owner digest:  a hold is durable, so there is nothing to gain by saying it
# sooner than the window, and a seat one under its cap would otherwise post every 30s tick.
HELD_ALERT_DEFAULT_MINUTES = 60
HELD_ALERT_LIMITS: dict[str, tuple[float, float]] = {"held_alert_minutes": (0, 1440)}
# The peer-broadcast reminder (owner, Oct 27 2026, broadcast_audit.py):  how long a fleet bot has to
# explain its `@all` to the owner before the listener DMs the owner about it.  0 turns the reminder
# off;  the wake itself is untouched either way.
PEER_BROADCAST_REMINDER_DEFAULT_MINUTES = 10
PEER_BROADCAST_LIMITS: dict[str, tuple[float, float]] = {
    "peer_broadcast_reminder_minutes": (0, 1440)
}
# Seat tags whose bots are always eligible senders, on top of every tag the seat partition lists
# (fleet_tags).  Owner 2026-10-09:  "everyone should be able to DM to wake anyone else or tag to wake
# anyone else", so every fleet bot (Mac and cloud seats, GB bots, BF role bots) is eligible.
FLEET_SEATS = (
    "CLAUDE",
    "CODEX",
    "AG",
    "CURSOR",
    "GROK",
    "CLUTCH",
    "FX",
    "MM",
    "MC",
    "MA",
    "JET",
    "OPENCODE",
)
DEFAULT_SITE_ENV = "ZULIP_SITE"
# The CLI's single-seat triple.  A listener seat never reads it, so two seats cannot alias one bot.
GENERIC_ENV = frozenset({"ZULIP_EMAIL", "ZULIP_API_KEY", "ZULIP_RC"})
ROUTINE_AUTH = ("header", "bearer", "hmac-sha256", "body-token")
ROUTINE_PAYLOADS = ("wake", "zulip-webhook")
ROUTINE_METHODS = ("POST", "PUT", "PATCH")
ROUTINE_DEFAULT_HEADER = {
    "header": "X-Routine-Key",
    "bearer": "Authorization",
    "hmac-sha256": "X-Simple-Tools-Signature",
    "body-token": "X-Routine-Key",  # unused: the token travels in the Zulip-shaped body
}
ROUTINE_RESERVED_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "content-type",
        "transfer-encoding",
        "connection",
        "user-agent",
        "idempotency-key",
        "cookie",
    }
)
ROUTINE_TIMEOUT_DEFAULT = 15.0
# The one bearer the one wake router checks for every seat it serves (OPS-1048):  each router seat's
# routine names it as `key_env` with `auth = "bearer"`, and the listener's loader takes it from
# Infisical /wake-router (server/infisical_env.py, a stdlib-only script that keeps its own copy of the
# name;  a test holds the two equal).  The only variable two seats may share (_refuse_shared_env).
ROUTER_BEARER_ENV = "WAKE_ROUTER_KEY"
OUTGOING_WEBHOOK_DEFAULT_PORT = 8787
LISTENER_API_DEFAULT_PORT = 8788
_SEAT_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,31}$")
_BOT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_ENV_NAME_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,127}$")
_HEADER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
_PREFIX_RE = re.compile(r"^[A-Za-z0-9=:_.-]{0,32}$")


def env_code(seat: str) -> str:
    """GB-COMPILER -> GB_COMPILER, the CODE in ZULIP_<CODE>_EMAIL."""
    return re.sub(r"[^A-Z0-9]", "_", seat.upper())


class RoutineConfig:
    """Where a remote `http` wake goes:  the names of the environment variables that hold the
    routine URL and its sender key (never the values), the method, the header and auth mode."""

    def __init__(
        self,
        *,
        url_env: str,
        key_env: str,
        method: str,
        header: str,
        auth: str,
        timeout: float,
        cost_usd: float,
        signature_prefix: str,
        payload: str = "wake",
        bot_email_env: str | None = None,
    ) -> None:
        self.payload = payload
        self.bot_email_env = bot_email_env
        self.url_env = url_env
        self.key_env = key_env
        self.method = method
        self.header = header
        self.auth = auth
        self.timeout = timeout
        self.cost_usd = cost_usd
        self.signature_prefix = signature_prefix

    def describe(self) -> dict[str, Any]:
        return {
            "url_env": self.url_env,
            "key_env": self.key_env,
            "method": self.method,
            "header": self.header,
            "auth": self.auth,
            "timeout": self.timeout,
            "cost_usd": self.cost_usd,
            "payload": self.payload,
            "bot_email_env": self.bot_email_env,
        }


class SeatConfig:
    def __init__(
        self,
        seat: str,
        bot: str,
        wake: str,
        budget: dict[str, float],
        live: dict[str, int],
        claude: str | None,
        *,
        instance: str = "mac",
        enabled: bool = True,
        creds: str = "file",
        email_env: str | None = None,
        key_env: str | None = None,
        site_env: str = DEFAULT_SITE_ENV,
        routine: RoutineConfig | None = None,
        held_back: dict[str, Any] | None = None,
        bracket_recipient_wakes: bool = False,
        bearer_file: str | None = None,
        config_problems: list[str] | None = None,
    ) -> None:
        self.seat = seat
        self.bot = bot
        self.wake = wake
        self.budget = budget
        self.live = live
        # An absolute path to the claude binary, else resolved on the wake PATH.  Read only by the
        # lease-liveness probe (Daemon.agent_kinds):  the listener starts no model.
        self.claude = claude
        self.instance = instance
        self.enabled = enabled
        self.creds = creds  # "file", "infisical" or "env"
        # The seat's own simple-board bearer FILE:  an absolute path to that seat's private 0600 bearer
        # file (never the bearer itself), from this trusted daemon config only.  The listener files no
        # board item since board filing went with the retired wake types;  the MCP server
        # (mcp/stdio.py) still reads it.  None = no bearer file.
        self.bearer_file = bearer_file
        self.email_env = email_env
        self.key_env = key_env
        self.site_env = site_env
        self.routine = routine
        # Wake-config problems found in this seat's section (AFC-358).  The seat connects and captures
        # anyway;  its wake was downgraded to inbox, and status shows the seat red until they are fixed.
        self.config_problems: list[str] = list(config_problems or [])
        # The per-seat switch for bracket-recipient wakes.  Off by default:  a post whose leading
        # header names the seat in its recipient list (after the arrow) then counts as addressing
        # the seat the way its own mention does, so the seat wakes without an @.  Only the
        # recipient list counts - never the header's sender tag, and never code or quotes - and
        # every wake guard (loop guard, budgets, coalescing) applies unchanged.
        self.bracket_recipient_wakes = bracket_recipient_wakes
        self.held_back: dict[str, Any] = (
            held_back if held_back is not None else held_back_defaults(wake)
        )

    @property
    def mode(self) -> str:
        """The one wake path's two shapes:  "routine" when the seat has a `routine` (an HTTP POST to a
        router that decides, delivers and wakes), else "capture" (it only fills its inbox).  Derived
        from the routine alone, so no setting can disagree with it.  `wake` stays as the older name
        for the same choice (`http` or `inbox`);  every existing caller still reads it."""
        return "routine" if self.routine is not None else "capture"

    @property
    def wake_max_usd(self) -> float:
        """What one wake may cost, reserved against usd_per_day:  a routine's configured cost
        (default 0:  the daemon spends nothing;  the routine's platform bills its own run), and
        nothing for an inbox seat, which never wakes.  The COUNT caps (WAKE_CAP_KEYS) are what bound
        a seat;  usd_per_day is accepted with a warning and never enforced (owner 2026-10-13)."""
        if self.wake == "http" and self.routine is not None:
            return self.routine.cost_usd
        return 0.0

    def __repr__(self) -> str:
        return "SeatConfig(%s, bot=%s, wake=%s, creds=%s)" % (
            self.seat,
            self.bot,
            self.wake,
            self.creds,
        )


class Config:
    def __init__(self) -> None:
        self.raw: dict[str, Any] = {}
        self.operator_settings_revision: str | None = None
        self.operator_settings_document: dict | None = None
        self.operator_settings_source: str | None = None
        self.operator_settings_error = False
        self.operator_settings_snapshot_revision: str | None = None
        # `[decider.consult_backup]`:  the decider's OpenRouter declaration as written (None when the
        # file has none), its parsed form (None when absent or malformed), and the table it was read
        # from ("decider", or "muse_bridge" for a config that still holds the old location).
        self.decider_consult_backup: dict[str, Any] | None = None
        self.decider_declaration: DeciderDeclaration | None = None
        self.decider_source: str | None = None
        self.errors: list[str] = []
        # Things worth fixing that change nothing today:  a deprecated seat setting that still works, and
        # a seat key nothing reads.  They never raise, never downgrade a seat and never turn status red;
        # `simple-chat daemon check-config` prints them and still exits 0 when warnings are all it has.
        self.warnings: list[str] = []
        # Seats a config problem kept out entirely (AFC-358):  seat -> why.  They have no runner, so
        # status shows them as a red row instead of letting them vanish.
        self.skipped_seats: dict[str, list[str]] = {}
        self.instance = "mac"
        self.owner_user_id = 0
        # The Operator service bot's own Zulip user id, pinned in this host's listener.toml the
        # same way the owner's is.  A production user id is private inventory, so none is
        # committed:  the host pins it and the runtime reads it (Kody review on AFC-473).  Without
        # it a seat cannot be told "the Operator opened this DM" from "a seat opened it", and the
        # runtime refuses by name instead of guessing.
        self.operator_user_id = 0
        self.operator_email = ""
        self.eligible_user_ids: set[int] = set()
        # `daemon.wake_all_senders` (off by default):  any bot or human sender but the seat itself may wake it (incoming-webhook integrations are still dropped by route()), so a tag from a
        # person, a webhook or an integration wakes the seat as a peer.  The owner account used through a non-human
        # client stays ineligible (`owner_api`), and the loop guard, the stale rule and the budgets still apply.
        self.wake_all_senders = False
        # `[operator] dm_allow`:  the user ids besides the pinned owner that the Operator may hand a
        # tagged address's candidate list to (AFC-412).  The list carries internal session ids and
        # titles, so it is empty by default and only the owner is served.
        self.operator_dm_allow: frozenset[int] = frozenset()
        self.owner_clients: set[str] = set(DEFAULT_OWNER_CLIENTS)
        self.stale_after = float(L.STALE_AFTER_DEFAULT)
        # The topic loop guard is OFF unless the config turns it on (owner, Nov 10, 2026:  wakes are
        # liberal and nothing throttles them).
        self.wake_loop_prevention = False
        self.coalesce_seconds = 20.0
        self.coalesce_max_seconds = 90.0
        self.owner_coalesce_seconds = 5.0
        self.presence: list[tuple[str, str]] = [(c, t) for c, t in L.DEFAULT_PRESENCE]
        self.claude_seat: str | None = None
        self.rewake_verified_cli = False
        self.rewake_verified_desktop = False
        self.seats: dict[str, SeatConfig] = {}
        self.disabled: dict[
            str, SeatConfig
        ] = {}  # parsed and checked, but no queue (enabled = false)
        self.seat_instances: dict[
            str, str | None
        ] = {}  # every [seat.X] section:  its own instance key, if any
        self.notify_banners = True
        # daemon.route_enabled:  still parsed so an old config loads;  nothing reads it since route
        # suggestions went with the retired wake types (owner ruling, Nov 10, 2026).
        self.route_enabled = True
        self.held_back_catch_up = (
            True  # the default for every seat's held_back.catch_up (heldback.py)
        )
        # The `#alerts` held-back digest (AFC-257, heldalert.py).  `held_alert_minutes` is the
        # instance-wide window:  at most one post for EVERY seat, so the volume is bounded by the
        # window rather than the fleet size.  0 turns it off.  `held_alert_seat` is still parsed so an
        # old config loads, but it no longer names anything: the Operator bot carries the post, never
        # a seat's bot (owner ruling, Oct 30 2026; operator_post.py).
        self.held_alert_minutes = float(HELD_ALERT_DEFAULT_MINUTES)
        self.held_alert_seat: str | None = None
        # The peer-broadcast reminder (owner, Oct 27 2026).  How long a fleet bot's `@all` may go
        # unexplained before the listener DMs the owner about it;  0 turns the reminder off.
        self.peer_broadcast_reminder_minutes = float(PEER_BROADCAST_REMINDER_DEFAULT_MINUTES)
        self.auto_subscribe = (
            True  # daemon.auto_subscribe:  held seats join every public channel (owner 2026-10-10)
        )
        self.outgoing_webhook_enabled = False
        self.outgoing_webhook_bind = "127.0.0.1"
        self.outgoing_webhook_port = OUTGOING_WEBHOOK_DEFAULT_PORT
        # The signed read API for the hosted Worker's listener_* tools (AFC-330, listener_api.py).
        self.listener_api_enabled = False
        # The Operator's Apple Notes queue (AFC-486, notes_queue.py), served under /notes/v1/ by the listener API:
        # the server instance only.  `worker_seats` and `server_seats` are the seats the WORKER and SERVER principals
        # may act for.  The [notes_relay] section of AFC-331 is retired and ignored.
        self.notes_queue_enabled = False
        self.notes_queue_worker_seats: frozenset[str] = frozenset()
        self.notes_queue_server_seats: frozenset[str] = frozenset()
        # The Linear project webhook (AFC-565, linear_projects_hook.py), served under
        # /linear/v1/ by the listener API.  Off by default;  the server instance only.
        self.linear_projects_enabled = False
        # The Operator's Zulip -> Linear living comments (operator_linear.py), hosted by
        # the daemon in place of the retired standalone relay process.  Off by default;
        # the server instance only, so two instances can never stack comments.
        self.linear_comments_enabled = False
        # [linear_comments] infisical_token_file:  where the scoped read-only Infisical
        # service token for the Operator's Linear developer token lives.  The consumer's
        # own store is the only source:  the environment is never a source (owner ruling,
        # November 22, 2026).  "" means operator_linear's default.
        self.linear_comments_infisical_token_file = ""
        # [registry] (AFC-721):  the Eavesdropper's one stale sweeper and its gone-report guard.
        # They apply only where the registry lives (the server instance);  the defaults live here,
        # so a listener.toml with no [registry] table runs the sweeper as below.
        self.registry_sweep_enabled = REGISTRY_DEFAULTS["sweep_enabled"]
        self.registry_sweep_interval_minutes = REGISTRY_DEFAULTS["sweep_interval_minutes"]
        self.registry_stale_after_hours = REGISTRY_DEFAULTS["stale_after_hours"]
        self.registry_sweep_max_share = REGISTRY_DEFAULTS["sweep_max_share"]
        self.registry_gone_report_max_share = REGISTRY_DEFAULTS["gone_report_max_share"]
        self.registry_gone_report_window_minutes = REGISTRY_DEFAULTS["gone_report_window_minutes"]
        self.listener_api_bind = "127.0.0.1"
        self.listener_api_port = LISTENER_API_DEFAULT_PORT
        # Mac-only wake backpressure during host saturation (OPS-950).  It only ever held a claude or
        # muse wake, so since those wake types were retired (owner ruling, Nov 10, 2026) nothing reads
        # these:  the four [daemon] host_wake_* keys are still parsed, so a config (and Muster, which
        # edits host_wake_load_per_core) keeps loading.
        self.host_wake_defer = False
        self.host_wake_load_per_core = 3.0
        self.host_wake_defer_max_minutes = 20.0
        self.host_wake_max_running = 0

    @property
    def rewake_verified(self) -> bool:
        """True only when both surfaces are verified (the blanket answer for an unnamed surface)."""
        return self.rewake_verified_cli and self.rewake_verified_desktop

    @property
    def ok(self) -> bool:
        return not self.errors


def _number(value: Any, name: str, errors: list[str], *, minimum: float = 0) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < minimum:
        errors.append("%s must be a number of at least %g" % (name, minimum))
        return None
    return float(value)


def held_back_defaults(wake: str, catch_up: bool = True) -> dict[str, Any]:
    held: dict[str, Any] = {
        k: (int(v) if HELD_BACK_LIMITS[k][2] else float(v)) for k, v in HELD_BACK_DEFAULTS.items()
    }
    held["catch_up"] = bool(catch_up) and wake in WORKER_WAKES
    return held


def _held_back(
    seat: str, wake: str, given: Any, problems: list[str], *, catch_up: bool = True
) -> dict[str, Any]:
    """The seat's `held_back` table over the defaults (catch_up from `[daemon] held_back_catch_up`).  A
    bad value is an error like a bad budget."""
    held = held_back_defaults(wake, catch_up)
    if not isinstance(given, dict):
        problems.append("seat.%s.held_back must be a table" % seat)
        return held
    for key, value in given.items():
        name = "seat.%s.held_back.%s" % (seat, key)
        if key == "catch_up":
            if not isinstance(value, bool):
                problems.append("%s must be true or false" % name)
            elif value and wake not in WORKER_WAKES:
                problems.append(
                    '%s applies only to wake = "http" (an inbox seat never wakes)' % name
                )
            else:
                held["catch_up"] = value
            continue
        if key not in HELD_BACK_LIMITS:
            problems.append("%s is not a known held_back setting" % name)
            continue
        low, high, whole = HELD_BACK_LIMITS[key]
        number = _number(value, name, problems, minimum=low)
        if number is None:
            continue
        if number > high or (whole and number != int(number)):
            problems.append(
                "%s must be a%s number from %g to %g" % (name, " whole" if whole else "", low, high)
            )
            continue
        if key == "owner_digest_minutes" and 0 < number < HELD_BACK_MIN_DIGEST_MINUTES:
            problems.append(
                "%s must be 0 (off) or at least %d" % (name, HELD_BACK_MIN_DIGEST_MINUTES)
            )
            continue
        held[key] = int(number) if whole else number
    return held


def _env_name(value: Any, name: str, problems: list[str]) -> str | None:
    if not isinstance(value, str) or not _ENV_NAME_RE.match(value):
        problems.append(
            "%s must be an environment variable name (upper case letters, digits and _)" % name
        )
        return None
    if value in GENERIC_ENV:
        problems.append(
            "%s may not be %s: that is the CLI's single-seat variable, and two seats reading it would "
            "alias one bot" % (name, value)
        )
        return None
    return value


def _routine(seat: str, given: Any, problems: list[str]) -> RoutineConfig | None:
    if not isinstance(given, dict):
        problems.append(
            'seat.%s.routine must be a table (url_env, key_env, method, header, auth) when wake = "http"'
            % seat
        )
        return None
    known = {
        "url_env",
        "key_env",
        "method",
        "header",
        "auth",
        "timeout_seconds",
        "cost_usd",
        "signature_prefix",
        "payload",
        "bot_email_env",
    }
    for key in sorted(set(given) - known):
        problems.append("seat.%s.routine.%s is not a known routine setting" % (seat, key))
    code = env_code(seat)
    # A zulip-webhook route has its own names, so the seat's <CODE>_ROUTINE_URL/KEY (the HMAC route and the
    # listener read key) stay untouched.
    hook = given.get("payload") == "zulip-webhook"
    url_env = _env_name(
        given.get("url_env", code + ("_WEBHOOK_URL" if hook else "_ROUTINE_URL")),
        "seat.%s.routine.url_env" % seat,
        problems,
    )
    key_env = _env_name(
        given.get("key_env", code + ("_WEBHOOK_TOKEN" if hook else "_ROUTINE_KEY")),
        "seat.%s.routine.key_env" % seat,
        problems,
    )
    method = str(given.get("method", "POST")).upper()
    if method not in ROUTINE_METHODS:
        problems.append(
            "seat.%s.routine.method must be one of %s" % (seat, ", ".join(ROUTINE_METHODS))
        )
    auth = given.get("auth", "bearer")
    if auth not in ROUTINE_AUTH:
        problems.append("seat.%s.routine.auth must be one of %s" % (seat, ", ".join(ROUTINE_AUTH)))
        auth = "bearer"
    header = given.get("header", ROUTINE_DEFAULT_HEADER[auth])
    if (
        not isinstance(header, str)
        or not _HEADER_RE.match(header)
        or header.casefold() in ROUTINE_RESERVED_HEADERS
    ):
        problems.append(
            "seat.%s.routine.header must be an HTTP header name (letters, digits and -) other than %s"
            % (seat, ", ".join(sorted(ROUTINE_RESERVED_HEADERS)))
        )
    prefix = given.get("signature_prefix", "")
    if not isinstance(prefix, str) or not _PREFIX_RE.match(prefix):
        problems.append(
            "seat.%s.routine.signature_prefix must be up to 32 letters, digits or =:_.-" % seat
        )
        prefix = ""
    elif prefix and auth != "hmac-sha256":
        problems.append(
            'seat.%s.routine.signature_prefix applies only to auth = "hmac-sha256"' % seat
        )
    timeout = _number(
        given.get("timeout_seconds", ROUTINE_TIMEOUT_DEFAULT),
        "seat.%s.routine.timeout_seconds" % seat,
        problems,
        minimum=1,
    )
    if timeout is not None and timeout > 60:
        problems.append("seat.%s.routine.timeout_seconds must be 60 or less" % seat)
    payload = given.get("payload", "wake")
    if payload not in ROUTINE_PAYLOADS:
        problems.append(
            "seat.%s.routine.payload must be one of %s" % (seat, ", ".join(ROUTINE_PAYLOADS))
        )
        payload = "wake"
    bot_email_env = None
    if payload == "zulip-webhook":
        if auth != "body-token":
            problems.append(
                'seat.%s.routine.payload "zulip-webhook" needs auth = "body-token"' % seat
            )
        bot_email_env = _env_name(
            given.get("bot_email_env", code + "_BOT_EMAIL"),
            "seat.%s.routine.bot_email_env" % seat,
            problems,
        )
    else:
        if auth == "body-token":
            problems.append(
                'seat.%s.routine.auth "body-token" applies only to payload = "zulip-webhook"' % seat
            )
        if "bot_email_env" in given:
            problems.append(
                'seat.%s.routine.bot_email_env applies only to payload = "zulip-webhook"' % seat
            )
    if bot_email_env and bot_email_env in (url_env, key_env):
        problems.append("seat.%s.routine.bot_email_env must differ from url_env and key_env" % seat)
    cost = _number(given.get("cost_usd", 0.0), "seat.%s.routine.cost_usd" % seat, problems)
    if url_env and key_env and url_env == key_env:
        problems.append("seat.%s.routine.url_env and key_env must be different variables" % seat)
    if not (url_env and key_env and timeout is not None and cost is not None):
        return None
    return RoutineConfig(
        url_env=url_env,
        key_env=key_env,
        method=method,
        header=str(header),
        auth=str(auth),
        timeout=timeout,
        cost_usd=cost,
        signature_prefix=prefix,
        payload=payload,
        bot_email_env=bot_email_env,
    )


def seat_key_warnings(seat: str, section: Mapping[str, Any]) -> list[str]:
    """What is worth saying about the keys of one `[seat.X]` section, in a stable order.  Warnings only:
    a deprecated key keeps working exactly as before, and an unknown key is ignored as it always was.
    A `budget.usd_per_day` is accepted and enforces nothing, so it is said too.  The seat's `live`
    table is checked as well:  a `live` that is not a table, a key that is not a known live limit,
    or a live limit that is not a whole number of at least 0 is ignored by live.live_limits, and
    with no live default behind it that limit is off, so it is said here.  None of these may
    downgrade the seat or drop its `routine`, so the caller puts them in `Config.warnings` and
    nowhere else (a wake problem would rewrite the seat to inbox)."""
    found: list[str] = []
    for key in sorted(section, key=str):
        if key in SEAT_KEYS or key in SEAT_KEYS_RETIRED:
            continue
        if key in SEAT_KEYS_LEFTOVER:
            found.append(
                "seat.%s.%s is left over from %s and is ignored;  it can be deleted"
                % (seat, key, SEAT_KEYS_LEFTOVER[key])
            )
        elif key == "wake" and section.get("wake") in RETIRED_WAKES:
            continue  # refused with its own error at load (a retired wake type)
        elif key.startswith("routes_"):
            found.append(
                "seat.%s.%s is left over from the retired wake types (route suggestions) and is "
                "ignored;  it can be deleted" % (seat, key)
            )
        elif key in SEAT_KEYS_LEGACY:
            found.append(
                "seat.%s.%s is deprecated:  it still works as before, and goes away when seats move "
                "to the one wake path (a routine, or capture only)" % (seat, key)
            )
            claude = section.get("claude") if key == "claude" else None
            if key == "claude" and (not isinstance(claude, str) or not os.path.isabs(claude)):
                found.append(
                    "seat.%s.claude must be an absolute path;  it is ignored, so the liveness "
                    "check of a live Claude Code session asks no binary" % seat
                )
        else:
            found.append("seat.%s.%s is not a known seat setting and is ignored" % (seat, key))
    budget = section.get("budget")
    if isinstance(budget, dict):
        for key in sorted(budget, key=str):
            if key in BUDGET_KEYS_LEGACY:
                found.append(
                    "seat.%s.budget.%s is left over from the retired wake types (board filing and "
                    "route suggestions) and is ignored;  it can be deleted" % (seat, key)
                )
            elif key == "usd_per_day":
                found.append(
                    "seat.%s.budget.usd_per_day is accepted but sets no ceiling:  nothing enforces "
                    "a dollar limit (wake accounting is frequency-only, owner 2026-10-13)" % seat
                )
    live = section.get("live")
    if live is not None and not isinstance(live, dict):
        found.append(
            "seat.%s.live must be a table;  it is ignored, so no live limit applies" % seat
        )
    elif isinstance(live, dict):
        for key in sorted(live, key=str):
            value = live[key]
            if key not in L.LIVE_LIMIT_KEYS:
                found.append(
                    "seat.%s.live.%s is not a known live limit;  it is ignored, so that limit is off"
                    % (seat, key)
                )
            elif isinstance(value, bool) or not isinstance(value, int) or value < 0:
                found.append(
                    "seat.%s.live.%s must be a whole number of at least 0;  it is ignored, so that "
                    "limit is off" % (seat, key)
                )
    return found


def _decider_from_dict(cfg: Config, raw: Mapping[str, Any]) -> None:
    """`[decider]`, and the leftover `[muse_bridge]` table it replaces.

    A leftover table is never an error:  it is ignored with one warning that names it and says it can
    be deleted.  Its `consult_backup` subtable is the one part still read, and only while
    `[decider.consult_backup]` is absent, so a config written before the move keeps its declaration;
    when both are there the new table wins.  A declaration that is configured but malformed is a
    warning, not an error (the decider fails closed on it), exactly as it was under the bridge."""
    leftover = raw.get("muse_bridge")
    leftover_backup = leftover.get("consult_backup") if isinstance(leftover, dict) else None
    decider = raw.get("decider")
    if decider is None:
        decider = {}
    elif not isinstance(decider, dict):
        cfg.errors.append("[decider] must be a table")
        decider = {}
    unknown = sorted(str(k) for k in decider if k not in DECIDER_KEYS)
    if unknown:
        cfg.errors.append("[decider] has unknown setting(s): %s" % ", ".join(unknown))
    backup: Any = None
    if "consult_backup" in decider:
        backup, cfg.decider_source = decider["consult_backup"], "decider"
    elif leftover_backup is not None:
        backup, cfg.decider_source = leftover_backup, "muse_bridge"
    if "muse_bridge" in raw:
        name = TABLES_LEFTOVER["muse_bridge"]
        if cfg.decider_source == "muse_bridge":
            cfg.warnings.append(
                "[muse_bridge] is left over from %s and is ignored, except that its consult_backup is read "
                "as [decider.consult_backup];  move that table there, and then [muse_bridge] can be deleted"
                % name
            )
        else:
            cfg.warnings.append(
                "[muse_bridge] is left over from %s and is ignored;  it can be deleted" % name
            )
    if backup is None:
        return
    # A non-table value is kept as an empty table, so it reads as configured and malformed (a hold),
    # never as absent (which would silently select the primary).
    cfg.decider_consult_backup = backup if isinstance(backup, dict) else {}
    cfg.decider_declaration = parse_decider_declaration(cfg.decider_consult_backup)
    if cfg.decider_declaration is None:
        cfg.warnings.append(
            "%s is misconfigured, so the decider holds instead of calling OpenRouter:  it needs runtime = "
            '"openrouter", model, reason and declared_at, and an @preset/ model also needs expected_models'
            % (
                "decider.consult_backup"
                if cfg.decider_source == "decider"
                else "muse_bridge.consult_backup"
            )
        )


def _parse_registry(raw: Mapping[str, Any], cfg: Config, errors: list[str]) -> None:
    """[registry]:  sweep_enabled, sweep_interval_minutes, stale_after_hours, gone_report_max_share.

    A missing table keeps the defaults (REGISTRY_DEFAULTS).  A bad value is an error and keeps that
    setting's default;  an unknown setting is an error, like the other tables.  The settings are read
    on every instance and used only where the registry lives (the server)."""
    section = raw.get("registry", {})
    if not isinstance(section, dict):
        errors.append("[registry] must be a table")
        return
    unknown = set(section) - set(REGISTRY_DEFAULTS)
    if unknown:
        errors.append("[registry] has unknown setting(s): %s" % ", ".join(sorted(unknown)))
    enabled = section.get("sweep_enabled", REGISTRY_DEFAULTS["sweep_enabled"])
    if not isinstance(enabled, bool):
        errors.append("registry.sweep_enabled must be true or false")
    else:
        cfg.registry_sweep_enabled = enabled
    interval = section.get("sweep_interval_minutes", REGISTRY_DEFAULTS["sweep_interval_minutes"])
    if isinstance(interval, bool) or not isinstance(interval, int) or not 1 <= interval <= 1440:
        errors.append("registry.sweep_interval_minutes must be a whole number from 1 to 1440")
    else:
        cfg.registry_sweep_interval_minutes = interval
    stale = section.get("stale_after_hours", REGISTRY_DEFAULTS["stale_after_hours"])
    if (
        isinstance(stale, bool)
        or not isinstance(stale, (int, float))
        or not math.isfinite(stale)
        or not 1 <= stale <= 24 * 30
    ):
        errors.append("registry.stale_after_hours must be a number of hours from 1 to 720")
    else:
        cfg.registry_stale_after_hours = float(stale)
    for name in ("sweep_max_share", "gone_report_max_share"):
        share = section.get(name, REGISTRY_DEFAULTS[name])
        if (
            isinstance(share, bool)
            or not isinstance(share, (int, float))
            or not math.isfinite(share)
            or not 0 < share <= 1
        ):
            errors.append("registry.%s must be a number above 0 and at most 1" % name)
        else:
            setattr(cfg, "registry_" + name, float(share))
    window = section.get(
        "gone_report_window_minutes", REGISTRY_DEFAULTS["gone_report_window_minutes"]
    )
    if isinstance(window, bool) or not isinstance(window, int) or not 1 <= window <= 1440:
        errors.append("registry.gone_report_window_minutes must be a whole number from 1 to 1440")
    else:
        cfg.registry_gone_report_window_minutes = window


def from_dict(raw: Mapping[str, Any]) -> Config:
    cfg = Config()
    cfg.raw = dict(raw)
    errors = cfg.errors
    _decider_from_dict(cfg, raw)
    daemon = raw.get("daemon") or {}
    if not isinstance(daemon, dict):
        errors.append("[daemon] must be a table")
        daemon = {}
    instance = daemon.get("instance", "mac")
    if instance not in INSTANCES:
        errors.append("daemon.instance must be one of %s" % ", ".join(INSTANCES))
    else:
        cfg.instance = instance
    owner = daemon.get("owner_user_id", 0)
    if isinstance(owner, bool) or not isinstance(owner, int) or owner < 0:
        errors.append("daemon.owner_user_id must be a user id (0 means not pinned yet)")
    else:
        cfg.owner_user_id = owner
    operator = daemon.get("operator_user_id", 0)
    if isinstance(operator, bool) or not isinstance(operator, int) or operator < 0:
        errors.append("daemon.operator_user_id must be a user id (0 means not pinned yet)")
    else:
        cfg.operator_user_id = operator
    # The Operator bot's address, pinned beside its id so the voice can tell the pinned bot
    # without an environment variable (a LaunchAgent that does not carry one still speaks).  Like
    # the id it is per-host inventory, so none is committed;  "" means not pinned.
    operator_email = daemon.get("operator_email", "")
    if not isinstance(operator_email, str) or (
        operator_email.strip() and "@" not in operator_email
    ):
        errors.append("daemon.operator_email must be the Operator bot's address (or empty)")
    else:
        cfg.operator_email = operator_email.strip().casefold()
    eligible = daemon.get("eligible_user_ids", [])
    if not isinstance(eligible, list) or not all(
        isinstance(i, int) and not isinstance(i, bool) for i in eligible
    ):
        errors.append("daemon.eligible_user_ids must be a list of user ids")
    else:
        cfg.eligible_user_ids = set(eligible)
    wake_all = daemon.get("wake_all_senders", False)
    if not isinstance(wake_all, bool):
        errors.append("daemon.wake_all_senders must be true or false")
    else:
        cfg.wake_all_senders = wake_all
    clients = daemon.get("owner_clients", DEFAULT_OWNER_CLIENTS)
    if not isinstance(clients, list) or not all(isinstance(c, str) for c in clients):
        errors.append("daemon.owner_clients must be a list of client names")
    else:
        cfg.owner_clients = set(clients)
    for name, attr, scale in (
        ("stale_after_minutes", "stale_after", 60.0),
        ("coalesce_seconds", "coalesce_seconds", 1.0),
        ("coalesce_max_seconds", "coalesce_max_seconds", 1.0),
        ("owner_coalesce_seconds", "owner_coalesce_seconds", 1.0),
    ):
        if name in daemon:
            value = _number(daemon[name], "daemon." + name, errors)
            if value is not None:
                setattr(cfg, attr, value * scale)
    # macOS banners on the Mac; the server has no display, so it keeps only the owner queue.
    cfg.notify_banners = (
        daemon["notify_banners"] is True if "notify_banners" in daemon else cfg.instance == "mac"
    )
    route_on = daemon.get("route_enabled", True)
    if not isinstance(route_on, bool):
        errors.append("daemon.route_enabled must be true or false")
    else:
        cfg.route_enabled = route_on
    loop_prevention = daemon.get("wake_loop_prevention", False)
    if not isinstance(loop_prevention, bool):
        errors.append("daemon.wake_loop_prevention must be true or false")
    else:
        cfg.wake_loop_prevention = loop_prevention
    catch_up = daemon.get("held_back_catch_up", True)
    if not isinstance(catch_up, bool):
        errors.append("daemon.held_back_catch_up must be true or false")
    else:
        cfg.held_back_catch_up = catch_up
    # The `#alerts` held-back digest (AFC-257).  One post for every seat per window, so a busy fleet
    # does not turn a loud trigger into a flood;  0 turns it off.
    if "held_alert_minutes" in daemon:
        value = _number(daemon["held_alert_minutes"], "daemon.held_alert_minutes", errors)
        if value is not None:
            low, high = HELD_ALERT_LIMITS["held_alert_minutes"]
            if not low <= value <= high:
                errors.append("daemon.held_alert_minutes must be between %g and %g" % (low, high))
            else:
                cfg.held_alert_minutes = value
    # The peer-broadcast reminder (owner, Oct 27 2026).  Ten minutes by default;  0 turns it off.
    if "peer_broadcast_reminder_minutes" in daemon:
        value = _number(
            daemon["peer_broadcast_reminder_minutes"],
            "daemon.peer_broadcast_reminder_minutes",
            errors,
        )
        if value is not None:
            low, high = PEER_BROADCAST_LIMITS["peer_broadcast_reminder_minutes"]
            if not low <= value <= high:
                errors.append(
                    "daemon.peer_broadcast_reminder_minutes must be between %g and %g" % (low, high)
                )
            else:
                cfg.peer_broadcast_reminder_minutes = value
    # Which seat's bot carries the digest.  Optional:  the daemon falls back to the claude seat, then
    # to the first enabled seat, so an unset value still posts rather than silently going quiet.
    if "held_alert_seat" in daemon:
        alert_seat = daemon["held_alert_seat"]
        if not isinstance(alert_seat, str) or not _SEAT_RE.match(alert_seat.upper()):
            errors.append("daemon.held_alert_seat must be a seat name such as JET")
        else:
            cfg.held_alert_seat = alert_seat.upper()
    auto_sub = daemon.get("auto_subscribe", True)
    if not isinstance(auto_sub, bool):
        errors.append("daemon.auto_subscribe must be true or false")
    else:
        cfg.auto_subscribe = auto_sub
    host_defer = daemon.get("host_wake_defer")
    if host_defer is None:
        cfg.host_wake_defer = cfg.instance == "mac"
    elif not isinstance(host_defer, bool):
        errors.append("daemon.host_wake_defer must be true or false")
    else:
        cfg.host_wake_defer = host_defer
    if "host_wake_load_per_core" in daemon:
        value = _number(
            daemon["host_wake_load_per_core"], "daemon.host_wake_load_per_core", errors, minimum=0
        )
        if value is not None:
            if value > 100:
                errors.append("daemon.host_wake_load_per_core must be at most 100")
            else:
                cfg.host_wake_load_per_core = value
    if "host_wake_defer_max_minutes" in daemon:
        value = _number(
            daemon["host_wake_defer_max_minutes"],
            "daemon.host_wake_defer_max_minutes",
            errors,
            minimum=0,
        )
        if value is not None:
            if value > 720:
                errors.append("daemon.host_wake_defer_max_minutes must be at most 720")
            else:
                cfg.host_wake_defer_max_minutes = value
    if "host_wake_max_running" in daemon:
        value = daemon["host_wake_max_running"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 32:
            errors.append(
                "daemon.host_wake_max_running must be a whole number from 0 to 32 (0 means no cap)"
            )
        else:
            cfg.host_wake_max_running = value
    elif cfg.host_wake_defer:
        cfg.host_wake_max_running = 2
    # daemon.outgoing_webhook_seats is still validated, though nothing reads its value:  sender
    # classification no longer consults it (router.classify).  The check stays until the email-wake
    # path that replaces the outgoing webhooks is live and verified, and is then removed in a change
    # of its own.
    webhook_seats = daemon.get("outgoing_webhook_seats", [])
    if not isinstance(webhook_seats, list) or not all(
        isinstance(value, str) for value in webhook_seats
    ):
        errors.append("daemon.outgoing_webhook_seats must be a list of seat names")
    else:
        normalized = [value.upper() for value in webhook_seats]
        invalid = [value for value in normalized if not _SEAT_RE.fullmatch(value)]
        if invalid:
            errors.append("daemon.outgoing_webhook_seats contains an invalid seat name")
        elif len(set(normalized)) != len(normalized):
            errors.append("daemon.outgoing_webhook_seats must not contain duplicates")
    webhook = raw.get("outgoing_webhook") or {}
    if not isinstance(webhook, dict):
        errors.append("[outgoing_webhook] must be a table")
        webhook = {}
    unknown_webhook = set(webhook) - {"enabled", "bind", "port"}
    if unknown_webhook:
        errors.append(
            "[outgoing_webhook] has unknown setting(s): %s" % ", ".join(sorted(unknown_webhook))
        )
    webhook_enabled = webhook.get("enabled", False)
    if not isinstance(webhook_enabled, bool):
        errors.append("outgoing_webhook.enabled must be true or false")
    else:
        cfg.outgoing_webhook_enabled = webhook_enabled
    webhook_bind = webhook.get("bind", "127.0.0.1")
    if not isinstance(webhook_bind, str) or not webhook_bind or len(webhook_bind) > 253:
        errors.append("outgoing_webhook.bind must be a host or IP address")
    else:
        cfg.outgoing_webhook_bind = webhook_bind
    webhook_port = webhook.get("port", OUTGOING_WEBHOOK_DEFAULT_PORT)
    if (
        isinstance(webhook_port, bool)
        or not isinstance(webhook_port, int)
        or not 1 <= webhook_port <= 65535
    ):
        errors.append("outgoing_webhook.port must be an integer from 1 to 65535")
    else:
        cfg.outgoing_webhook_port = webhook_port
    api = raw.get("listener_api") or {}
    if not isinstance(api, dict):
        errors.append("[listener_api] must be a table")
        api = {}
    unknown_api = set(api) - {"enabled", "bind", "port"}
    if unknown_api:
        errors.append("[listener_api] has unknown setting(s): %s" % ", ".join(sorted(unknown_api)))
    if not isinstance(api.get("enabled", False), bool):
        errors.append("listener_api.enabled must be true or false")
    else:
        cfg.listener_api_enabled = api.get("enabled", False)
    api_bind = api.get("bind", "127.0.0.1")
    if not isinstance(api_bind, str) or not api_bind or len(api_bind) > 253:
        errors.append("listener_api.bind must be a host or IP address")
    else:
        cfg.listener_api_bind = api_bind
    api_port = api.get("port", LISTENER_API_DEFAULT_PORT)
    if isinstance(api_port, bool) or not isinstance(api_port, int) or not 1 <= api_port <= 65535:
        errors.append("listener_api.port must be an integer from 1 to 65535")
    elif (
        cfg.outgoing_webhook_enabled
        and cfg.listener_api_enabled is True
        and api_port == cfg.outgoing_webhook_port
    ):
        errors.append("listener_api.port must differ from outgoing_webhook.port")
    else:
        cfg.listener_api_port = api_port
    operator = raw.get("operator") or {}
    if not isinstance(operator, dict):
        errors.append("[operator] must be a table")
        operator = {}
    unknown_operator = set(operator) - {"dm_allow"}
    if unknown_operator:
        errors.append("[operator] has unknown setting(s): %s" % ", ".join(sorted(unknown_operator)))
    dm_allow = operator.get("dm_allow", [])
    if not isinstance(dm_allow, list) or not all(
        isinstance(i, int) and not isinstance(i, bool) and i > 0 for i in dm_allow
    ):
        # A malformed entry is an error the owner sees, never a silent drop:  the allowlist then
        # stays empty, so a bad section fails closed to the owner alone.
        errors.append("operator.dm_allow must be a list of user ids")
    else:
        cfg.operator_dm_allow = frozenset(dm_allow)
    queue_errors_before = len(errors)
    queue_section = raw.get("notes_queue") or {}
    if not isinstance(queue_section, dict):
        errors.append("[notes_queue] must be a table")
        queue_section = {}
    unknown_queue = set(queue_section) - {"enabled", "worker_seats", "server_seats"}
    if unknown_queue:
        errors.append("[notes_queue] has unknown setting(s): %s" % ", ".join(sorted(unknown_queue)))
    if not isinstance(queue_section.get("enabled", False), bool):
        errors.append("notes_queue.enabled must be true or false")
    else:
        cfg.notes_queue_enabled = queue_section.get("enabled", False)
    for name in ("worker_seats", "server_seats"):
        seats_list = queue_section.get(name, [])
        if not isinstance(seats_list, list) or not all(
            isinstance(s, str) and _SEAT_RE.match(s.upper()) for s in seats_list
        ):
            errors.append("notes_queue.%s must be a list of seat names such as CLAUDE" % name)
        else:
            setattr(cfg, "notes_queue_%s" % name, frozenset(s.upper() for s in seats_list))
    if len(errors) > queue_errors_before:
        cfg.notes_queue_enabled = False  # a section with a problem never turns the queue on
    if cfg.notes_queue_enabled and cfg.instance != "server":
        errors.append(
            "notes_queue.enabled applies to the server instance only:  the Mac writes its own notes directly"
        )
        cfg.notes_queue_enabled = False
    linear_errors_before = len(errors)
    linear_section = raw.get("linear_projects", {})
    if not isinstance(linear_section, dict):
        errors.append("[linear_projects] must be a table")
        linear_section = {}
    unknown_linear = set(linear_section) - {"enabled"}
    if unknown_linear:
        errors.append(
            "[linear_projects] has unknown setting(s): %s" % ", ".join(sorted(unknown_linear))
        )
    if not isinstance(linear_section.get("enabled", False), bool):
        errors.append("linear_projects.enabled must be true or false")
    else:
        cfg.linear_projects_enabled = linear_section.get("enabled", False)
    if len(errors) > linear_errors_before:
        cfg.linear_projects_enabled = False  # a section with a problem never turns the hook on
    comments_errors_before = len(errors)
    comments_section = raw.get("linear_comments", {})
    if not isinstance(comments_section, dict):
        errors.append("[linear_comments] must be a table")
        comments_section = {}
    unknown_comments = set(comments_section) - {"enabled", "infisical_token_file"}
    if unknown_comments:
        errors.append(
            "[linear_comments] has unknown setting(s): %s" % ", ".join(sorted(unknown_comments))
        )
    if not isinstance(comments_section.get("enabled", False), bool):
        errors.append("linear_comments.enabled must be true or false")
    else:
        cfg.linear_comments_enabled = comments_section.get("enabled", False)
    token_file = comments_section.get("infisical_token_file", "")
    if not isinstance(token_file, str):
        errors.append("linear_comments.infisical_token_file must be a string")
    else:
        cfg.linear_comments_infisical_token_file = token_file.strip()
    if len(errors) > comments_errors_before:
        cfg.linear_comments_enabled = False  # a section with a problem never turns the engine on
    if cfg.linear_comments_enabled and cfg.instance != "server":
        errors.append(
            "linear_comments.enabled applies to the server instance only:  one instance "
            "writes the topics' Linear comments, so they can never be stacked"
        )
        cfg.linear_comments_enabled = False
    _parse_registry(raw, cfg, errors)
    cfg.presence = L.presence_topics(raw)
    platform = (
        ((raw.get("platform") or {}).get("claude-code") or {})
        if isinstance(raw.get("platform"), dict)
        else {}
    )
    seat = platform.get("seat") if isinstance(platform, dict) else None
    if seat is not None:
        if isinstance(seat, str) and _SEAT_RE.match(seat.upper()):
            cfg.claude_seat = seat.upper()
        else:
            errors.append("platform.claude-code.seat must be a seat name such as CLAUDE")
    cfg.rewake_verified_cli, cfg.rewake_verified_desktop = L.rewake_flags(raw)
    for key in L.REWAKE_SURFACE_KEYS:
        if key in platform and not isinstance(platform[key], bool):
            # Fail soft:  the flag is False for that surface (never the legacy value) and the seat keeps
            # capturing;  the problem shows in status and raises the config banner.
            errors.append("platform.claude-code.%s must be true or false;  treated as false" % key)
    seats = raw.get("seat") or {}
    if not isinstance(seats, dict):
        errors.append("[seat.X] sections must be tables")
        seats = {}
    for name, section in seats.items():
        seat_name = str(name).upper()
        if not _SEAT_RE.match(seat_name) or not isinstance(section, dict):
            errors.append("seat.%s is not a valid seat section" % name)
            if _SEAT_RE.match(seat_name):  # an unsafe name never becomes a path or a status key
                cfg.skipped_seats[seat_name] = ["not a valid seat section"]
            continue
        # Two kinds of problem (AFC-358).  `problems` stop the seat:  without a valid instance, credential
        # and environment names there is no bot to connect as, so nothing can be captured.
        # `wake_problems` concern only how the seat is WOKEN (the wake type, its binaries, the model,
        # a routine, the budgets):  the seat still connects and still queues every message, and only
        # its wake drops to inbox.  A typo in a wake key once cost a seat 41 minutes of mentions.
        problems: list[str] = []
        wake_problems: list[str] = []
        # Schema notes for this section (warnings only:  nothing below reads them back).
        cfg.warnings.extend(seat_key_warnings(seat_name, section))
        seat_instance = section.get("instance")
        if seat_instance is not None and seat_instance not in INSTANCES:
            problems.append(
                "seat.%s.instance must be one of %s" % (seat_name, ", ".join(INSTANCES))
            )
            seat_instance = None
        cfg.seat_instances[seat_name] = seat_instance
        enabled = section.get("enabled", True)
        if not isinstance(enabled, bool):
            problems.append("seat.%s.enabled must be true or false" % seat_name)
            enabled = True
        bracket_recipient_wakes = section.get("bracket_recipient_wakes", False)
        if not isinstance(bracket_recipient_wakes, bool):
            wake_problems.append(
                "seat.%s.bracket_recipient_wakes must be true or false" % seat_name
            )
            bracket_recipient_wakes = False
        if "bearer_locator" in section:
            wake_problems.append(
                "seat.%s.bearer_locator is retired:  name bearer_file instead, an absolute path to the "
                "seat's own private bearer file (never the bearer itself)" % seat_name
            )
        bearer_file = section.get("bearer_file")
        if bearer_file is not None and (
            not isinstance(bearer_file, str) or not bearer_file.startswith("/")
        ):
            wake_problems.append(
                "seat.%s.bearer_file must be an absolute path to the seat's private bearer file "
                "(no secret value)" % seat_name
            )
            bearer_file = None
        creds = section.get("creds", "file")
        if creds not in ("file", "infisical", "env"):
            problems.append(
                'seat.%s.creds must be "file" (the bot\'s own credential:  Infisical /zulip, or a zuliprc '
                'in SIMPLE_TOOLS_SECRETS_DIR), "infisical" or "env" (environment variables)'
                % seat_name
            )
            creds = "file"
        if creds == "env" and cfg.instance != "server":
            problems.append(
                'seat.%s.creds = "env" is for the server instance only; the Mac instance reads each '
                "seat's own bot from Infisical /zulip" % seat_name
            )
        bot = section.get("bot")
        if creds in ("file", "infisical") or bot is not None:
            if not isinstance(bot, str) or not _BOT_RE.match(bot):
                problems.append(
                    "seat.%s.bot must be the credential file code (e.g. Claude for Claude-zuliprc)"
                    % seat_name
                )
        else:
            bot = Z.credential_file_name(seat_name)[
                : -len("-zuliprc")
            ]  # a display name only:  no file is read
        email_env = key_env = None
        site_env = DEFAULT_SITE_ENV
        if creds == "env":
            code = env_code(seat_name)
            email_env = _env_name(
                section.get("email_env", "ZULIP_%s_EMAIL" % code),
                "seat.%s.email_env" % seat_name,
                problems,
            )
            key_env = _env_name(
                section.get("key_env", "ZULIP_%s_API_KEY" % code),
                "seat.%s.key_env" % seat_name,
                problems,
            )
            site_given = section.get("site_env", DEFAULT_SITE_ENV)
            if not isinstance(site_given, str) or not _ENV_NAME_RE.match(site_given):
                problems.append("seat.%s.site_env must be an environment variable name" % seat_name)
            else:
                site_env = site_given
        else:
            for key in ("email_env", "key_env", "site_env"):
                if key in section:
                    problems.append('seat.%s.%s applies only to creds = "env"' % (seat_name, key))
        wake = section.get("wake", "inbox")
        if seat_name == "OPERATOR" and (
            creds != "infisical" or wake != "inbox" or bot != "Operator"
        ):
            problems.append("OPERATOR service requires bot=Operator, creds=infisical, wake=inbox")
        if wake in RETIRED_WAKES:
            # First, because the daily banner and the status line show config_problems[0].
            wake_problems.insert(
                0,
                'seat.%s.wake = "%s" is retired:  the listener starts no model (owner, Nov 10, '
                '2026);  write wake = "http" with a routine, or wake = "inbox" to capture only;  '
                "until then the seat only captures" % (seat_name, wake),
            )
            wake = "inbox"
        elif wake not in KNOWN_WAKES:
            wake_problems.append(
                "seat.%s.wake must be one of %s" % (seat_name, ", ".join(KNOWN_WAKES))
            )
        routine = None
        if wake == "http":
            routine = _routine(seat_name, section.get("routine"), wake_problems)
        elif "routine" in section:
            wake_problems.append('seat.%s.routine applies only to wake = "http"' % seat_name)
        # `claude` is still read:  it names the binary Daemon.agent_kinds asks whether a live Claude
        # Code session is interactive.  The other runtime settings (`model`, `muse`, `mcode`,
        # `fallback` and the rest) are left over and ignored with a warning (seat_key_warnings).
        claude = section.get("claude")
        if claude is not None and (not isinstance(claude, str) or not os.path.isabs(claude)):
            # Only the liveness check reads it, so a bad path is a warning (seat_key_warnings) and the
            # check asks no binary:  an unrelated setting must never cost a seat its routine.
            claude = None
        budget = dict(BUDGET_DEFAULTS)
        given = section.get("budget", {})
        if not isinstance(given, dict):
            wake_problems.append("seat.%s.budget must be a table" % seat_name)
            given = {}
        for key, value in given.items():
            if key not in KNOWN_BUDGET_KEYS:
                wake_problems.append("seat.%s.budget.%s is not a known budget" % (seat_name, key))
                continue
            number = _number(value, "seat.%s.budget.%s" % (seat_name, key), wake_problems)
            if number is not None:
                budget[key] = number
        held_back = _held_back(
            seat_name,
            str(wake),
            section.get("held_back", {}),
            wake_problems,
            catch_up=cfg.held_back_catch_up,
        )
        if "allow_admin" in section:
            problems.append(
                "seat.%s.allow_admin is not supported: the key is retired because administrator, "
                "moderator and member bot keys are all accepted; only owner keys are refused "
                "(owner decision 2026-11-28)" % seat_name
            )
        used = [
            name
            for name in (
                email_env,
                key_env,
                site_env if creds == "env" else None,
                routine.url_env if routine else None,
                routine.key_env if routine else None,
            )
            if name
        ]
        routine_names = {routine.url_env, routine.key_env} if routine else set()
        for name in sorted({n for n in used if used.count(n) > 1}):
            message = (
                "seat.%s uses %s for more than one setting; its Zulip email, key and site and its routine "
                "URL and key must be separate variables (a shared one could send the bot key to the "
                "routine)" % (seat_name, name)
            )
            (wake_problems if name in routine_names else problems).append(message)
        if routine is not None and DEFAULT_SITE_ENV in (routine.url_env, routine.key_env):
            wake_problems.append(
                "seat.%s.routine may not read %s, the Zulip site variable"
                % (seat_name, DEFAULT_SITE_ENV)
            )
        outgoing_token_env = outgoing_webhook_token_env(seat_name)
        if routine is not None and outgoing_token_env in (routine.url_env, routine.key_env):
            wake_problems.append(
                "seat.%s.routine may not read %s, the Zulip outgoing-webhook token variable"
                % (seat_name, outgoing_token_env)
            )
        if problems:
            errors.extend(problems)
            errors.extend(wake_problems)
            cfg.skipped_seats[seat_name] = problems + wake_problems
            continue
        if wake_problems:
            # Fail soft:  keep the seat connected and capturing, wake it by inbox only, and say why.
            errors.extend(wake_problems)
            wake, routine, held_back = "inbox", None, None
        seat_cfg = SeatConfig(
            seat_name,
            bot,
            wake,
            budget,
            L.live_limits(raw, seat_name),
            claude,
            instance=seat_instance or cfg.instance,
            enabled=enabled,
            creds=creds,
            email_env=email_env,
            key_env=key_env,
            site_env=site_env,
            routine=routine,
            held_back=held_back,
            bracket_recipient_wakes=bracket_recipient_wakes,
            bearer_file=bearer_file,
            config_problems=wake_problems,
        )
        (cfg.seats if enabled else cfg.disabled)[seat_name] = seat_cfg
    _refuse_shared_env(cfg)
    return cfg


def listener_api_key_env(seat: str, routine: RoutineConfig | None) -> str:
    """The variable that holds a seat's read-API key (daemon.listener_api_keys):  its routine key
    when the routine is hmac-sha256 (the key the Worker holds as WAKE_HMAC_KEY_<SEAT>), else
    <CODE>_ROUTINE_KEY, whether or not the seat's config names that variable."""
    if routine is not None and routine.auth == "hmac-sha256":
        return routine.key_env
    return env_code(seat) + "_ROUTINE_KEY"


def routes_to_router(routine: RoutineConfig | None) -> bool:
    """Whether a seat's wakes go to the one wake router:  its routine sends the router's bearer
    (`key_env` is ROUTER_BEARER_ENV with `auth = "bearer"`, the one role _refuse_shared_env lets
    that name have).  Decided from the config alone, never from the seat's name, so every seat the
    router serves is treated alike (daemon.receipt_pass reads its receipts)."""
    return routine is not None and routine.key_env == ROUTER_BEARER_ENV and routine.auth == "bearer"


def router_routine(seat: str, sent: Any) -> RoutineConfig | None:
    """The router routine a wake was sent with, rebuilt from the `receipt_routine` its `done` row
    recorded (daemon.run_routine):  the router's bearer as a `bearer` key, with the recorded URL
    variable, header and timeout, each checked as a seat's routine is (_routine).  None when the
    record is not a mapping or any part of it fails a check (daemon._recover_receipts)."""
    if not isinstance(sent, Mapping):
        return None
    given = {
        "url_env": sent.get("url_env"),
        "key_env": ROUTER_BEARER_ENV,
        "auth": "bearer",
        "header": sent.get("header"),
        "timeout_seconds": sent.get("timeout"),
    }
    problems: list[str] = []
    routine = _routine(seat, given, problems)
    return routine if routine is not None and not problems else None


def outgoing_webhook_token_env(seat: str) -> str:
    """The variable that holds a seat's Zulip outgoing-webhook token
    (daemon._configure_outgoing_webhook), ZULIP_OUTGOING_<CODE>_TOKEN, read for a seat though no
    setting of the seat names it.  The server loader exports it for every server seat
    (server/infisical_env.py)."""
    return "ZULIP_OUTGOING_%s_TOKEN" % env_code(seat)


def _refuse_shared_env(cfg: Config) -> None:
    """Two seats reading the same variable would alias one bot (or send one seat's wakes to
    another's routine, or one seat's read-API key to another's):  every seat that shares a name is
    dropped with an error.  A seat's names are its Zulip `email_env` and `key_env`, its routine's
    `url_env` and `key_env`, the variable its read-API key is read from (listener_api_key_env),
    which a seat on the router's bearer still reads though its config no longer names it, and its
    Zulip outgoing-webhook token ZULIP_OUTGOING_<CODE>_TOKEN (outgoing_webhook_token_env), which no
    setting of the seat names either and which the server loader exports for every server seat.
    Enabled and disabled seats are checked alike.

    One exception, ROUTER_BEARER_ENV, the one wake router's bearer (One Operator rule:  one router,
    one bearer, nothing per seat).  Any number of seats may name it as `routine.key_env` with
    `auth = "bearer"`, and that is the only role it may have.  The router checks the bearer and
    routes by the seat in the path of each seat's own URL, and a wake whose body names another seat
    is refused, so a shared bearer cannot send one seat's wakes to another's routine;  that is why
    every seat's `routine.url_env` must still be its own.  In any other role (a seat's Zulip
    `email_env`, `key_env` or `site_env`, a `routine.url_env`, or the key of a `header` or
    `hmac-sha256` routine, which for hmac-sha256 is also that seat's read-API key) the name would
    send the router's bearer somewhere other than the router.  So a seat that reads it that way is
    dropped even when no other seat names it, and when other seats name it too, every one of them
    is dropped with the shared-name error, as before."""
    users: dict[str, set[str]] = {}
    own_webhook_token: dict[str, str] = {}
    shareable: dict[str, bool] = {}
    for seat_cfg in list(cfg.seats.values()) + list(cfg.disabled.values()):
        routine = seat_cfg.routine
        uses = [
            (seat_cfg.email_env, False),
            (seat_cfg.key_env, False),
            (listener_api_key_env(seat_cfg.seat, routine), False),
        ]
        # The loader exports every server seat's outgoing-webhook token, so no other
        # seat may name it and send it out.  Only a seat's own token is ever its own.
        uses.append((outgoing_webhook_token_env(seat_cfg.seat), False))
        # The same holds for the per-seat webhook-route token (<CODE>_WEBHOOK_TOKEN), exported
        # for every server seat by server/infisical_env.py whether or not its owner is on the route yet.
        uses.append((env_code(seat_cfg.seat) + "_WEBHOOK_TOKEN", False))
        own_webhook_token[env_code(seat_cfg.seat) + "_WEBHOOK_TOKEN"] = seat_cfg.seat
        if seat_cfg.site_env == ROUTER_BEARER_ENV:
            # Every env seat reads the one ZULIP_SITE, so the site name meets only the bearer rule.
            uses.append((seat_cfg.site_env, False))
        if routine is not None:
            router_bearer = routine.key_env == ROUTER_BEARER_ENV and routine.auth == "bearer"
            uses += [(routine.url_env, False), (routine.key_env, router_bearer)]
        for name, may_share in uses:
            if name:
                users.setdefault(name, set()).add(seat_cfg.seat)
                shareable[name] = shareable.get(name, True) and may_share
    for name, seats in sorted(users.items()):
        if shareable[name]:
            continue
        # A seat's implicit claim on its own webhook token is the legitimate one:  a seat that names
        # it as well is the one refused, never its owner.
        if own_webhook_token.get(name) in seats and len(seats) > 1:
            seats = seats - {own_webhook_token[name]}
        if len(seats) > 1:
            error = (
                "environment variable %s is named by more than one seat (%s); a seat's variables "
                "must be its own, so none of them gets a queue" % (name, ", ".join(sorted(seats)))
            )
            reason = "environment variable %s is shared with another seat" % name
        elif name == ROUTER_BEARER_ENV:
            error = (
                "environment variable %s is the wake router's bearer and may be named only as a "
                'routine key_env with auth = "bearer"; seat %s names it in another role, so it '
                "gets no queue" % (name, next(iter(seats)))
            )
            reason = (
                "environment variable %s is the wake router's bearer, named in another role" % name
            )
        elif (
            name.endswith("_WEBHOOK_TOKEN")
            and name != env_code(next(iter(seats))) + "_WEBHOOK_TOKEN"
        ):
            error = (
                "environment variable %s is another seat's webhook-route token; seat %s may name only "
                "its own, so it gets no queue" % (name, next(iter(seats)))
            )
            reason = "environment variable %s is another seat's webhook token" % name
        else:
            continue
        cfg.errors.append(error)
        for seat in seats:
            cfg.seats.pop(seat, None)
            cfg.disabled.pop(seat, None)
            cfg.skipped_seats.setdefault(seat, []).append(reason)


def load(root: str, path: str | None = None, *, environ=None) -> Config:
    path = path or os.path.join(root, L.CONFIG_NAME)
    raw, error = L.load_config(root, path)
    runtime_raw = raw
    settings_metadata = None
    settings_error = False
    env = os.environ if environ is None else environ
    if not error and env.get("OPERATOR_SETTINGS_INFISICAL_READ_TOKEN"):
        from .server import operator_settings

        try:
            raw, settings_metadata = operator_settings.load_runtime(raw, path, environ=env)
        except (operator_settings.SettingsError, operator_settings.editor.Refusal, OSError) as exc:
            error = "canonical Operator settings unavailable; no verified configuration was loaded"
            required = (
                exc.required_binding if isinstance(exc, operator_settings.SettingsError) else None
            )
            if not env.get(operator_settings.PROJECT):
                required = operator_settings.PROJECT
            if required:
                error += ": " + required
            settings_error = True
    cfg = from_dict(raw)
    cfg.operator_settings_error = settings_error
    if settings_metadata:
        cfg.operator_settings_revision = settings_metadata["revision"]
        cfg.operator_settings_document = settings_metadata["document"]
        cfg.operator_settings_source = settings_metadata["source"]
    if cfg.operator_settings_source == "verified-copy":
        cfg.warnings.append(
            "Operator settings refresh failed; using the verified last-known-good copy"
        )
    if error:
        cfg.errors.insert(0, error)
    elif not raw:
        cfg.errors.insert(0, "no %s; run simple-chat daemon install (it writes a sample)" % path)
    if cfg.owner_user_id == 0 and raw:
        cfg.errors.append(
            "daemon.owner_user_id is 0 (not pinned): nothing is treated as the owner and nothing wakes; "
            "run simple-chat daemon init"
        )
    if cfg.instance == "server" and not cfg.errors:
        from .server import operator_settings

        try:
            snapshot = operator_settings.accepted_snapshot(
                runtime_raw, operator_settings._manifest()
            )
            cfg.operator_settings_snapshot_revision = operator_settings.revision(snapshot)
        except (operator_settings.SettingsError, operator_settings.editor.Refusal, OSError):
            # Existing listeners remain usable before migration; initialization
            # refuses when no complete schema-valid accepted snapshot exists.
            pass
    return cfg


# --------------------------------------------------------------------------------------------
# Credentials
# --------------------------------------------------------------------------------------------


def seat_credentials(
    seat_cfg: SeatConfig, env: Mapping[str, str], secrets_dir: str | None
) -> Z.Credentials:
    """The one place a listener seat's credentials are read:  its own bot's keys in Infisical /zulip
    (named by `bot`), its zuliprc in `secrets_dir` (only the explicit SIMPLE_TOOLS_SECRETS_DIR override,
    never a default), or (creds = "env") the environment variables its config names.  Never ZULIP_RC
    or the CLI's triple."""
    if seat_cfg.seat == "OPERATOR":
        from .service_identity import operator_credentials

        if seat_cfg.creds != "infisical":
            raise Z.CredentialError(
                "OPERATOR service requires creds=infisical; no file/env fallback"
            )
        return operator_credentials(env)
    if seat_cfg.creds == "env":
        assert seat_cfg.email_env and seat_cfg.key_env
        return Z.env_credentials(
            env,
            email_env=seat_cfg.email_env,
            key_env=seat_cfg.key_env,
            site_env=seat_cfg.site_env,
            label=seat_cfg.seat,
        )
    if seat_cfg.creds == "file" and secrets_dir:
        return Z.read_zuliprc(os.path.join(secrets_dir, seat_cfg.bot + "-zuliprc"))
    return Z.infisical_credentials(
        seat_cfg.seat,
        env=env,
        home=Path(env.get("HOME") or os.path.expanduser("~")),
        stem=seat_cfg.bot,
    )


def seat_credential_present(
    seat_cfg: SeatConfig, env: Mapping[str, str], secrets_dir: str | None
) -> bool:
    """Whether the seat's credential exists (names only, never a value):  the override file, or its
    three /zulip names in Infisical, or (creds = "env") its variables."""
    if seat_cfg.creds == "env":
        return all(
            (env.get(n) or "").strip()
            for n in (seat_cfg.email_env, seat_cfg.key_env, seat_cfg.site_env)
            if n
        )
    if seat_cfg.creds == "file" and secrets_dir:
        return os.path.isfile(os.path.join(secrets_dir, seat_cfg.bot + "-zuliprc"))
    names = Z.infisical_names(env)
    return all(n in names for n in Z.infisical_key_names_for_stem(seat_cfg.bot))


# --------------------------------------------------------------------------------------------
# Seat partition (mac or server)
# --------------------------------------------------------------------------------------------


def partition_path(env: Mapping[str, str], repo_root: str = REPO_ROOT) -> str:
    return os.path.expanduser(env.get(ENV_PARTITION) or os.path.join(repo_root, PARTITION_RELPATH))


def load_partition(path: str) -> tuple[dict[str, str] | None, str | None]:
    """(seat -> instance, error).  The file is required on both instances (the Mac reads the
    checkout's copy, the image carries one), so a missing file is an error like an unreadable one
    or a bad entry:  the partition fails closed and no seat is held without it."""
    if tomllib is None:  # pragma: no cover
        return None, "Python 3.11 or newer is needed to read %s" % path
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        return None, (
            "the seat partition %s is missing (it ships with the package; %s may point at another copy)"
            % (path, ENV_PARTITION)
        )
    except (OSError, ValueError) as exc:
        return None, "cannot read the seat partition %s: %s" % (path, exc)
    seats = data.get("seats")
    if not isinstance(seats, dict):
        return None, "the seat partition %s has no [seats] table" % path
    found: dict[str, str] = {}
    for name, value in seats.items():
        seat = str(name).upper()
        if not _SEAT_RE.match(seat) or value not in PARTITION_VALUES:
            return None, "the seat partition %s has a bad entry for %s (instances: %s)" % (
                path,
                name,
                ", ".join(PARTITION_VALUES),
            )
        found[seat] = value
    return found, None


def fleet_tags(partition: Mapping[str, str] | None) -> frozenset[str]:
    """Every seat tag whose bot is an eligible sender:  each seat the partition lists, whatever its
    instance (`none` seats such as the BF role bots and GROK-BUILD count too), plus FLEET_SEATS.
    The partition also lists the deterministic service identities (service_identity.SERVICE_SEATS,
    such as OPERATOR); those hold no agent and never wake one, so they stay out of the eligible set
    and out of every `route.seat`."""
    from .service_identity import SERVICE_SEATS

    listed = frozenset(FLEET_SEATS) | frozenset(str(seat).upper() for seat in (partition or {}))
    return listed - SERVICE_SEATS


_DEFAULT_ENV_RE = re.compile(r"^ZULIP_([A-Z0-9_]+)_(EMAIL|API_KEY)$")


def credential_aliases(seat_cfg: SeatConfig, known: set[str]) -> list[tuple[str, str]]:
    """(what, other seat) for each credential this section reads that belongs to another known
    seat by name:  a `bot` file stem (GB-Compiler-zuliprc is GB-COMPILER's), or an `email_env` or
    `key_env` in another seat's default pattern (ZULIP_GB_COMPILER_API_KEY).  Custom names that
    match no known seat pass here; the connect-time users/me check still refuses them."""
    found: list[tuple[str, str]] = []
    if seat_cfg.creds in ("file", "infisical"):
        owner = Z.seat_from_rc_path(seat_cfg.bot + "-zuliprc")
        if owner and owner != seat_cfg.seat and owner in known:
            found.append(("bot = %r (%s-zuliprc)" % (seat_cfg.bot, seat_cfg.bot), owner))
    else:
        for name in (seat_cfg.email_env, seat_cfg.key_env):
            match = _DEFAULT_ENV_RE.match(name or "")
            if not match or match.group(1) == env_code(seat_cfg.seat):
                continue
            for other in sorted(known):
                if other != seat_cfg.seat and env_code(other) == match.group(1):
                    found.append(("%s" % name, other))
    return found


def partition_errors(
    cfg: Config,
    partition: Mapping[str, str] | None,
    *,
    partition_file: str = "",
    env_instance: str | None = None,
) -> list[str]:
    """Why this config must not run on this instance, or [].  Every [seat.X] section counts,
    enabled or not.  It fails closed:  a seat the partition does not give to this instance (one
    of the other instance, a `none` seat, or one it does not list) is refused, and so is a
    section that reads another known seat's credential, so aliasing a name cannot hold a bot
    twice.  `partition` None (no readable file) refuses every seat."""
    problems: list[str] = []
    where_file = partition_file or "the partition"
    if env_instance and env_instance != cfg.instance:
        problems.append(
            "this listener runs as the %r instance (%s) but its config says daemon.instance = %r"
            % (env_instance, ENV_INSTANCE, cfg.instance)
        )
    assigned_all = dict(partition or {})
    for seat, declared in sorted(cfg.seat_instances.items()):
        if declared and declared != cfg.instance:
            problems.append(
                "seat %s is marked instance = %r, but this is the %r listener; a seat must never be "
                "configured in both instances" % (seat, declared, cfg.instance)
            )
            continue
        assigned = assigned_all.get(seat)
        if assigned is None:
            problems.append(
                "seat %s is configured here (the %r listener), but %s does not list it; a seat that "
                "is not listed is held by no instance (assign it in a PR, with the owner's OK)"
                % (seat, cfg.instance, where_file)
            )
        elif assigned != cfg.instance:
            where = (
                "no listener instance holds it"
                if assigned == "none"
                else "it belongs to the %r instance" % assigned
            )
            problems.append(
                "seat %s is configured here (the %r listener), but %s per %s; a seat must never be "
                "configured in both instances" % (seat, cfg.instance, where, where_file)
            )
    known = set(assigned_all) | set(cfg.seat_instances)
    for seat_cfg in sorted(
        list(cfg.seats.values()) + list(cfg.disabled.values()), key=lambda c: c.seat
    ):
        for what, other in credential_aliases(seat_cfg, known):
            problems.append(
                "seat %s reads %s, which is the credential of seat %s; a seat holds only its own bot, "
                "so one bot is never held twice" % (seat_cfg.seat, what, other)
            )
    return problems
