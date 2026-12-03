"""Protection verbs for the relay: classic branch protection read, full ruleset
reads (repository and organization), ruleset enforcement set, and the fenced
force update that moves a ref to a rewritten history.

These are the reads and writes the AFC-429 history purge (2026-12-02/03) proved
missing:  the purge's pushes were refused 26 times because no verb could show
that classic protection on the default branch carries allow_force_pushes:
false, rulesets were visible only as list metadata, and wf_branch_update
hardcodes force: false, so a rewritten ref could never move through the relay.

Every response is projected to a verified shape before it is reported:  a
field whose type deviates from the documented upstream shape fails the call
closed (502), and fields the projection does not document are dropped, never
passed through.  Writes are fenced on the current value read in the same run
and verified against a fresh read before success is reported.
"""

import re
from urllib.parse import quote

from .github_client import RelayGitHubError

ADMIN = "administration"

PROTECTION_SPECS = {
    "wf_branch_protection_get": ({ADMIN: "read"}, False),
    # The repo ruleset read mints administration at write, the enforcement
    # set's proven treatment:  GitHub answers this read 502 under an
    # administration:read mint (live-proven 2026-12-03, deterministic across
    # attempts) while the enforcement set's identical read succeeds under its
    # write mint.  The action itself stays a read - it mutates nothing.
    "wf_ruleset_get": ({ADMIN: "write"}, False),
    # The org ruleset read declares no mint permissions of its own, like the
    # org enforcement set below:  a repo-installation
    # organization_administration read mint is refused 403
    # resource_not_accessible by the org endpoint (live-proven 2026-12-03),
    # so the verb mints the fixed pair through token_for_namespace inside
    # the call, scoped to the owner org of the repo argument.
    "wf_org_ruleset_get": ({}, False),
    "wf_ruleset_enforcement_set": ({ADMIN: "write"}, True),
    # The org enforcement set declares no mint permissions of its own:  the
    # organization_administration write stays rejected by token_for (the
    # tested mint invariant), so the verb mints the fixed pair through
    # token_for_namespace inside the call - the create_repo route - scoped
    # to the owner org of the repo argument, and no other mint can produce
    # that pair.
    "wf_org_ruleset_enforcement_set": ({}, True),
    "wf_ref_force_update": ({"contents": "write"}, True),
}
PROTECTION_READS = tuple(a for a, (_, w) in PROTECTION_SPECS.items() if not w)

_ENFORCEMENTS = ("disabled", "active", "evaluate")
_RULESET_TARGETS = ("branch", "tag", "push")
_SOURCE_TYPES = ("Repository", "Organization")
_BYPASS_MODES = ("always", "exempt", "pull_request")
_ACTOR_TYPES = ("RepositoryRole", "Team", "Integration", "OrganizationAdmin", "DeployKey")
_BYPASS_ANSWERS = ("always", "never", "pull_request_only")
_MERGE_METHODS = ("merge", "squash", "rebase")
_PATTERN_OPERATORS = ("starts_with", "ends_with", "contains", "regex", "equal")
# Rule types whose documented shape carries no parameters object.  The
# update rule is not one of them:  it may carry update_allows_fetch_and_merge.
_NO_PARAM_RULES = (
    "creation",
    "deletion",
    "required_linear_history",
    "required_signatures",
    "non_fast_forward",
    "license_compliance_scanning",
)
_PATTERN_RULES = (
    "commit_message_pattern",
    "commit_author_email_pattern",
    "committer_email_pattern",
    "branch_name_pattern",
    "tag_name_pattern",
)
# Every rule type the upstream API documents (RULESETS.md).  A rule whose type
# is outside this list fails the read closed.
_RULE_TYPES = _NO_PARAM_RULES + _PATTERN_RULES + (
    "update",
    "pull_request",
    "required_status_checks",
    "required_deployments",
    "merge_queue",
    "workflows",
    "code_scanning",
    "code_quality",
    "code_coverage",
    "copilot_code_review",
    "file_path_restriction",
    "max_file_path_length",
    "file_extension_restriction",
    "max_file_size",
)
_NODE_ID = re.compile(r"[A-Za-z0-9_/=+-]{1,200}")
_LOGIN = re.compile(r"[A-Za-z0-9_-]{1,100}(?:\[bot\])?")
_MAX_RULES = 100
_MAX_ACTORS = 100
_MAX_PATTERNS = 100


def _bad(what):
    raise RelayGitHubError(502, f"{what} unverifiable")


def _is_int(value, low, high):
    return type(value) is int and low <= value <= high


def _is_bool(value):
    return type(value) is bool


def _text(value, maximum, what):
    if not isinstance(value, str) or "\x00" in value:
        _bad(what)
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        _bad(what)
    if not 1 <= size <= maximum:
        _bad(what)
    return value


def _opt_text(value, maximum, what):
    return None if value is None else _text(value, maximum, what)


def _str_list(value, maximum, what, limit=_MAX_PATTERNS):
    if not isinstance(value, list) or len(value) > limit:
        _bad(what)
    return [_text(item, maximum, what) for item in value]


def _bounded_json(value, what, depth=0):
    """A bounded structural pass for the two rule types whose parameters the
    fleet does not project field by field:  plain JSON values only, bounded
    size and nesting, so the receipt stays inside the read budget."""
    if depth > 4:
        _bad(what)
    if value is None or type(value) is bool or _is_int(value, -(10**15), 10**15):
        return value
    if isinstance(value, str):
        return _text(value, 4096, what)
    if isinstance(value, list):
        if len(value) > 100:
            _bad(what)
        return [_bounded_json(item, what, depth + 1) for item in value]
    if isinstance(value, dict):
        if len(value) > 50:
            _bad(what)
        out = {}
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 100:
                _bad(what)
            out[key] = _bounded_json(item, what, depth + 1)
        return out
    _bad(what)


def _actor_list(value, what):
    if not isinstance(value, list) or len(value) > _MAX_ACTORS:
        _bad(what)
    out = []
    for row in value:
        if not isinstance(row, dict):
            _bad(what)
        actor_id = row.get("actor_id")
        if actor_id is not None and not _is_int(actor_id, 1, 9007199254740991):
            _bad(what)
        if row.get("actor_type") not in _ACTOR_TYPES:
            _bad(what)
        if row.get("bypass_mode") not in _BYPASS_MODES:
            _bad(what)
        out.append(
            {
                "actor_id": actor_id,
                "actor_type": row["actor_type"],
                "bypass_mode": row["bypass_mode"],
            }
        )
    return out


def _name_conditions(value, what):
    if not isinstance(value, dict):
        _bad(what)
    return {
        "include": _str_list(value.get("include"), 1024, what),
        "exclude": _str_list(value.get("exclude"), 1024, what),
    }


def _conditions(value):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {
        "ref_name",
        "repository_name",
        "repository_id",
    }:
        _bad("ruleset conditions")
    out = {"ref_name": None, "repository_name": None, "repository_id": None}
    if value.get("ref_name") is not None:
        out["ref_name"] = _name_conditions(value["ref_name"], "ruleset conditions")
    if value.get("repository_name") is not None:
        named = _name_conditions(value["repository_name"], "ruleset conditions")
        protected = value["repository_name"].get("protected")
        if protected is not None and not _is_bool(protected):
            _bad("ruleset conditions")
        named["protected"] = protected
        out["repository_name"] = named
    if value.get("repository_id") is not None:
        ids = value["repository_id"]
        if not isinstance(ids, dict):
            _bad("ruleset conditions")
        rows = ids.get("repository_ids")
        if (
            not isinstance(rows, list)
            or len(rows) > 1000
            or not all(_is_int(row, 1, 9007199254740991) for row in rows)
        ):
            _bad("ruleset conditions")
        out["repository_id"] = {"repository_ids": list(rows)}
    return out


def _pull_request_params(params):
    if not isinstance(params, dict):
        _bad("pull_request rule")
    out = {}
    for key in (
        "dismiss_stale_reviews_on_push",
        "require_code_owner_review",
        "require_last_push_approval",
        "required_review_thread_resolution",
    ):
        if key in params:
            if not _is_bool(params[key]):
                _bad("pull_request rule")
            out[key] = params[key]
    if "required_approving_review_count" in params:
        if not _is_int(params["required_approving_review_count"], 0, 6):
            _bad("pull_request rule")
        out["required_approving_review_count"] = params["required_approving_review_count"]
    if "allowed_merge_methods" in params:
        methods = params["allowed_merge_methods"]
        if (
            not isinstance(methods, list)
            or not methods
            or len(methods) > 3
            or any(method not in _MERGE_METHODS for method in methods)
        ):
            _bad("pull_request rule")
        out["allowed_merge_methods"] = list(methods)
    if "required_reviewers" in params:
        reviewers = params["required_reviewers"]
        if reviewers is not None:
            if not isinstance(reviewers, list) or len(reviewers) > _MAX_ACTORS:
                _bad("pull_request rule")
            rows = []
            for row in reviewers:
                if not isinstance(row, dict) or not _is_int(row.get("minimum_approvals"), 0, 6):
                    _bad("pull_request rule")
                reviewer = row.get("reviewer")
                if (
                    not isinstance(reviewer, dict)
                    or not _is_int(reviewer.get("id"), 1, 9007199254740991)
                    or reviewer.get("type") != "Team"
                ):
                    _bad("pull_request rule")
                rows.append(
                    {
                        "minimum_approvals": row["minimum_approvals"],
                        "file_patterns": _str_list(row.get("file_patterns"), 1024, "pull_request rule"),
                        "reviewer": {"id": reviewer["id"], "type": "Team"},
                    }
                )
            reviewers = rows
        out["required_reviewers"] = reviewers
    return out


def _status_check_params(params):
    if not isinstance(params, dict):
        _bad("required_status_checks rule")
    checks = params.get("required_status_checks")
    if not isinstance(checks, list) or len(checks) > 100:
        _bad("required_status_checks rule")
    rows = []
    for row in checks:
        if not isinstance(row, dict):
            _bad("required_status_checks rule")
        integration = row.get("integration_id")
        if integration is not None and not _is_int(integration, 1, 9007199254740991):
            _bad("required_status_checks rule")
        rows.append(
            {
                "context": _text(row.get("context"), 255, "required_status_checks rule"),
                "integration_id": integration,
            }
        )
    out = {"required_status_checks": rows}
    for key in ("strict_required_status_checks_policy", "do_not_enforce_on_create"):
        value = params.get(key)
        if value is not None and not _is_bool(value):
            _bad("required_status_checks rule")
        out[key] = value
    return out


def _rule_params(rule_type, params):
    if rule_type in _NO_PARAM_RULES:
        if params is not None:
            _bad(f"{rule_type} rule")
        return None
    if rule_type == "update":
        if params is None:
            return None
        if not isinstance(params, dict):
            _bad("update rule")
        value = params.get("update_allows_fetch_and_merge")
        if value is not None and not _is_bool(value):
            _bad("update rule")
        return {"update_allows_fetch_and_merge": value}
    if params is None:
        _bad(f"{rule_type} rule")
    if rule_type == "pull_request":
        return _pull_request_params(params)
    if rule_type == "required_status_checks":
        return _status_check_params(params)
    if rule_type in _PATTERN_RULES:
        if not isinstance(params, dict) or params.get("operator") not in _PATTERN_OPERATORS:
            _bad(f"{rule_type} rule")
        out = {
            "name": _opt_text(params.get("name"), 255, f"{rule_type} rule"),
            "negate": params.get("negate"),
            "operator": params["operator"],
            "pattern": _text(params.get("pattern"), 1024, f"{rule_type} rule"),
        }
        if out["negate"] is not None and not _is_bool(out["negate"]):
            _bad(f"{rule_type} rule")
        return out
    if rule_type == "required_deployments":
        if not isinstance(params, dict):
            _bad("required_deployments rule")
        return {
            "required_deployment_environments": _str_list(
                params.get("required_deployment_environments"), 255, "required_deployments rule"
            )
        }
    if rule_type == "merge_queue":
        if not isinstance(params, dict):
            _bad("merge_queue rule")
        out = {}
        for key in (
            "check_response_timeout_minutes",
            "max_entries_to_build",
            "max_entries_to_merge",
            "min_entries_to_merge",
            "min_entries_to_merge_wait_minutes",
        ):
            value = params.get(key)
            if value is not None and not _is_int(value, 0, 100000):
                _bad("merge_queue rule")
            out[key] = value
        grouping = params.get("grouping_strategy")
        if grouping is not None and grouping not in ("ALLGREEN", "HEADGREEN"):
            _bad("merge_queue rule")
        out["grouping_strategy"] = grouping
        method = params.get("merge_method")
        if method is not None and method not in _MERGE_METHODS:
            _bad("merge_queue rule")
        out["merge_method"] = method
        return out
    if rule_type == "workflows":
        if not isinstance(params, dict) or not isinstance(params.get("workflows"), list):
            _bad("workflows rule")
        rows = []
        for row in params["workflows"]:
            if not isinstance(row, dict):
                _bad("workflows rule")
            repo_id = row.get("repository_id")
            if repo_id is not None and not _is_int(repo_id, 1, 9007199254740991):
                _bad("workflows rule")
            rows.append(
                {
                    "path": _text(row.get("path"), 1024, "workflows rule"),
                    "repository_id": repo_id,
                }
            )
        if len(rows) > 100:
            _bad("workflows rule")
        return {"workflows": rows}
    if rule_type == "code_scanning":
        if not isinstance(params, dict) or not isinstance(params.get("code_scanning_tools"), list):
            _bad("code_scanning rule")
        rows = []
        for row in params["code_scanning_tools"]:
            if not isinstance(row, dict):
                _bad("code_scanning rule")
            rows.append(
                {
                    "tool": _text(row.get("tool"), 100, "code_scanning rule"),
                    "security_alerts_threshold": _opt_text(
                        row.get("security_alerts_threshold"), 50, "code_scanning rule"
                    ),
                    "alerts_threshold": _opt_text(
                        row.get("alerts_threshold"), 50, "code_scanning rule"
                    ),
                }
            )
        if len(rows) > 100:
            _bad("code_scanning rule")
        return {"code_scanning_tools": rows}
    if rule_type == "copilot_code_review":
        if not isinstance(params, dict):
            _bad("copilot_code_review rule")
        out = {}
        for key in ("review_on_push", "review_draft_pull_requests"):
            value = params.get(key)
            if value is not None and not _is_bool(value):
                _bad("copilot_code_review rule")
            out[key] = value
        return out
    if rule_type == "file_path_restriction":
        if not isinstance(params, dict):
            _bad("file_path_restriction rule")
        return {
            "restricted_file_paths": _str_list(
                params.get("restricted_file_paths"), 1024, "file_path_restriction rule"
            )
        }
    if rule_type == "file_extension_restriction":
        if not isinstance(params, dict):
            _bad("file_extension_restriction rule")
        return {
            "restricted_file_extensions": _str_list(
                params.get("restricted_file_extensions"), 255, "file_extension_restriction rule"
            )
        }
    if rule_type == "max_file_path_length":
        if not isinstance(params, dict) or not _is_int(params.get("max_file_path_length"), 1, 100000):
            _bad("max_file_path_length rule")
        return {"max_file_path_length": params["max_file_path_length"]}
    if rule_type == "max_file_size":
        if not isinstance(params, dict) or not _is_int(params.get("max_file_size"), 1, 10**9):
            _bad("max_file_size rule")
        return {"max_file_size": params["max_file_size"]}
    # code_quality and code_coverage: projected structurally (bounded JSON).
    if not isinstance(params, dict):
        _bad(f"{rule_type} rule")
    return _bounded_json(params, f"{rule_type} rule")


def _ruleset_view(data):
    if not isinstance(data, dict) or not _is_int(data.get("id"), 1, 9007199254740991):
        _bad("ruleset")
    if data.get("target") not in _RULESET_TARGETS:
        _bad("ruleset")
    if data.get("source_type") not in _SOURCE_TYPES:
        _bad("ruleset")
    if data.get("enforcement") not in _ENFORCEMENTS:
        _bad("ruleset")
    node_id = data.get("node_id")
    if node_id is not None and not (isinstance(node_id, str) and _NODE_ID.fullmatch(node_id)):
        _bad("ruleset")
    bypass = data.get("current_user_can_bypass")
    if bypass is not None and bypass not in _BYPASS_ANSWERS:
        _bad("ruleset")
    rules = data.get("rules")
    if not isinstance(rules, list) or len(rules) > _MAX_RULES:
        _bad("ruleset")
    projected_rules = []
    for row in rules:
        if not isinstance(row, dict) or row.get("type") not in _RULE_TYPES:
            _bad("ruleset rule")
        projected_rules.append(
            {"type": row["type"], "parameters": _rule_params(row["type"], row.get("parameters"))}
        )
    return {
        "id": data["id"],
        "name": _text(data.get("name"), 255, "ruleset"),
        "target": data["target"],
        "source_type": data["source_type"],
        "source": _text(data.get("source"), 255, "ruleset"),
        "enforcement": data["enforcement"],
        "node_id": node_id,
        "current_user_can_bypass": bypass,
        "conditions": _conditions(data.get("conditions")),
        "bypass_actors": _actor_list(data.get("bypass_actors"), "ruleset"),
        "rules": projected_rules,
        "created_at": _opt_text(data.get("created_at"), 64, "ruleset"),
        "updated_at": _opt_text(data.get("updated_at"), 64, "ruleset"),
    }


def _actor_names(value, key, pattern, what):
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > _MAX_ACTORS:
        _bad(what)
    out = []
    for row in value:
        if not isinstance(row, dict) or not isinstance(row.get(key), str) or not pattern.fullmatch(row[key]):
            _bad(what)
        out.append(row[key])
    return out


def _flag(data, key, what):
    row = data.get(key)
    if not isinstance(row, dict) or not _is_bool(row.get("enabled")):
        _bad(what)
    return row["enabled"]


def _protection_view(data):
    if not isinstance(data, dict):
        _bad("branch protection")
    checks = data.get("required_status_checks")
    if checks is not None:
        if not isinstance(checks, dict) or not _is_bool(checks.get("strict")):
            _bad("branch protection")
        rows = checks.get("checks")
        if rows is not None:
            if not isinstance(rows, list) or len(rows) > 100:
                _bad("branch protection")
            projected = []
            for row in rows:
                if not isinstance(row, dict):
                    _bad("branch protection")
                app_id = row.get("app_id")
                if app_id is not None and not _is_int(app_id, -1, 9007199254740991):
                    _bad("branch protection")
                projected.append(
                    {
                        "context": _text(row.get("context"), 255, "branch protection"),
                        "app_id": app_id,
                    }
                )
            rows = projected
        checks = {
            "strict": checks["strict"],
            "contexts": _str_list(checks.get("contexts"), 255, "branch protection", 100),
            "checks": rows,
        }
    reviews = data.get("required_pull_request_reviews")
    if reviews is not None:
        if not isinstance(reviews, dict):
            _bad("branch protection")
        count = reviews.get("required_approving_review_count")
        if not _is_int(count, 0, 6):
            _bad("branch protection")
        projected_reviews = {"required_approving_review_count": count}
        for key in (
            "dismiss_stale_reviews",
            "require_code_owner_reviews",
            "require_last_push_approval",
        ):
            if not _is_bool(reviews.get(key)):
                _bad("branch protection")
            projected_reviews[key] = reviews[key]
        for group, key, pattern in (
            ("dismissal_restrictions", "login", _LOGIN),
            ("bypass_pull_request_allowances", "login", _LOGIN),
        ):
            block = reviews.get(group)
            if block is None:
                projected_reviews[group] = None
                continue
            if not isinstance(block, dict):
                _bad("branch protection")
            projected_reviews[group] = {
                "users": _actor_names(block.get("users"), "login", _LOGIN, "branch protection"),
                "teams": _actor_names(block.get("teams"), "slug", _LOGIN, "branch protection"),
                "apps": _actor_names(block.get("apps"), "slug", _LOGIN, "branch protection"),
            }
        reviews = projected_reviews
    restrictions = data.get("restrictions")
    if restrictions is not None:
        if not isinstance(restrictions, dict):
            _bad("branch protection")
        restrictions = {
            "users": _actor_names(restrictions.get("users"), "login", _LOGIN, "branch protection"),
            "teams": _actor_names(restrictions.get("teams"), "slug", _LOGIN, "branch protection"),
            "apps": _actor_names(restrictions.get("apps"), "slug", _LOGIN, "branch protection"),
        }
    return {
        "required_status_checks": checks,
        "enforce_admins": _flag(data, "enforce_admins", "branch protection"),
        "required_pull_request_reviews": reviews,
        "restrictions": restrictions,
        "required_linear_history": _flag(data, "required_linear_history", "branch protection"),
        "allow_force_pushes": _flag(data, "allow_force_pushes", "branch protection"),
        "allow_deletions": _flag(data, "allow_deletions", "branch protection"),
        "block_creations": _flag(data, "block_creations", "branch protection"),
        "required_conversation_resolution": _flag(
            data, "required_conversation_resolution", "branch protection"
        ),
        "lock_branch": _flag(data, "lock_branch", "branch protection"),
        "allow_fork_syncing": _flag(data, "allow_fork_syncing", "branch protection"),
    }


class ProtectionVerbsMixin:
    """Mixed into WorkflowVerbs: self._get, self.client and self.bearer come from it."""

    # -- classic branch protection read ------------------------------------

    def wf_branch_protection_get(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo", "branch"))
        branch = wv._ref(args, "branch")
        try:
            data = self._get(f"/repos/{repo}/branches/{quote(branch, safe='/')}/protection")
        except RelayGitHubError as exc:
            if exc.status == 404:
                # No classic protection on this branch:  a definite answer, and
                # the one a push diagnosis most often needs.
                return {"branch": branch, "protection": None}
            if exc.status in (0, 408) or exc.status >= 500:
                raise wv.PreReadUnavailable(
                    "branch protection pre-read unavailable"
                ) from None
            raise
        return {"branch": branch, "protection": _protection_view(data)}

    # -- ruleset reads ------------------------------------------------------

    def _ruleset_read(self, path, bearer=None):
        from . import workflow_verbs as wv

        try:
            return self.client._call("GET", path, None, bearer=bearer or self.bearer)
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise wv.PreReadUnavailable("ruleset pre-read unavailable") from None
            raise

    def _ruleset_verify_read(self, path, bearer=None):
        """The read after a write:  any failure leaves the outcome unknown
        (502), never a pre-read refusal - the write may already have landed."""
        try:
            return self.client._call("GET", path, None, bearer=bearer or self.bearer)
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise RelayGitHubError(502, "ruleset enforcement unverifiable") from None
            raise

    def wf_ruleset_get(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo", "ruleset_id"))
        ruleset_id = wv._int(args, "ruleset_id")
        view = _ruleset_view(self._ruleset_read(f"/repos/{repo}/rulesets/{ruleset_id}"))
        if view["source_type"] != "Repository":
            _bad("ruleset")
        return {"ruleset": view}

    def wf_org_ruleset_get(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo", "ruleset_id"))
        ruleset_id = wv._int(args, "ruleset_id")
        owner = repo.split("/")[0]
        view = _ruleset_view(
            self._ruleset_read(
                f"/orgs/{owner}/rulesets/{ruleset_id}",
                bearer=self._org_ruleset_bearer(repo),
            )
        )
        if view["source_type"] != "Organization":
            _bad("ruleset")
        return {"ruleset": view}

    # -- ruleset enforcement set -------------------------------------------

    def _ruleset_enforcement_set(self, path, source_type, args, bearer=None):
        from . import workflow_verbs as wv

        bearer = bearer or self.bearer
        enforcement = wv._enum(args, "enforcement", _ENFORCEMENTS)
        expected = wv._enum(args, "expected_enforcement", _ENFORCEMENTS)
        raw = self._ruleset_read(path, bearer)
        current = _ruleset_view(raw)
        if current["source_type"] != source_type:
            _bad("ruleset")
        if current["enforcement"] == enforcement:
            # The desired state already holds (a reapply after an unknown
            # outcome lands here):  report it, write nothing.
            return {"ruleset": current}
        if current["enforcement"] != expected:
            raise wv.Refused("ruleset changed")
        # The upstream update is partial per group, but the write carries the
        # current groups verbatim alongside the one changed value, so no
        # reading of the contract can clear a protection the caller never
        # named:  only enforcement differs from what the read returned.
        body = {"name": raw["name"], "enforcement": enforcement}
        for key in ("target", "bypass_actors", "conditions", "rules"):
            if raw.get(key) is not None:
                body[key] = raw[key]
        self.client._call("PUT", path, body, bearer=bearer)
        view = _ruleset_view(self._ruleset_verify_read(path, bearer))
        if (
            view["id"] != current["id"]
            or view["name"] != current["name"]
            or view["enforcement"] != enforcement
        ):
            raise RelayGitHubError(502, "ruleset enforcement unverifiable")
        return {"ruleset": view}

    def wf_ruleset_enforcement_set(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo", "ruleset_id", "enforcement", "expected_enforcement"))
        ruleset_id = wv._int(args, "ruleset_id")
        return self._ruleset_enforcement_set(
            f"/repos/{repo}/rulesets/{ruleset_id}", "Repository", args
        )

    def _org_ruleset_bearer(self, repo):
        """The bearer for an org ruleset call, read or write.

        organization_administration at write is outside the seat mint
        ceiling on purpose (token_for rejects it; the invariant is tested),
        so the call mints the one fixed pair through token_for_namespace -
        the create_repo route - scoped to the repo's owner organization.
        Direct construction (tests, dry runs) has no minter and uses the
        handle's own bearer, like the ref-move elevation.
        """
        from . import workflow_verbs as wv

        elevation = getattr(self, "_elevation", None)
        if elevation is None:
            return self.bearer
        minter, app_slug, _ceiling = elevation
        owner = repo.split("/")[0]
        try:
            return minter.token_for_namespace(app_slug, owner, "org")
        except Exception:
            raise wv.Unknown("token mint failed") from None

    def wf_org_ruleset_enforcement_set(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo", "ruleset_id", "enforcement", "expected_enforcement"))
        ruleset_id = wv._int(args, "ruleset_id")
        owner = repo.split("/")[0]
        return self._ruleset_enforcement_set(
            f"/orgs/{owner}/rulesets/{ruleset_id}",
            "Organization",
            args,
            bearer=self._org_ruleset_bearer(repo),
        )

    # -- fenced force update -------------------------------------------------

    @staticmethod
    def _workflows_subtree_sha(read, repo, tree_sha):
        """The tree sha of .github/workflows under one root tree, or None
        when the path is absent at either level.

        The root tree sha comes from _commit_of, which bound it to the
        requested commit;  each tree answer here must name its tree
        untruncated.  A .github or workflows entry that is not a tree (a blob
        or gitlink at that path) cannot be shown untouched, so it raises the
        same unverifiable refusal as a truncated read.
        """
        from . import workflow_verbs as wv

        current = tree_sha
        for part in (".github", "workflows"):
            data = read(f"/repos/{repo}/git/trees/{current}")
            if (
                not isinstance(data, dict)
                or data.get("sha") != current
                or data.get("truncated") is not False
                or not isinstance(data.get("tree"), list)
            ):
                raise wv.Refused(wv.TOO_LARGE_TO_VERIFY)
            entry = None
            for row in data["tree"]:
                if isinstance(row, dict) and row.get("path") == part:
                    entry = row
                    break
            if entry is None:
                return None
            if (
                entry.get("type") != "tree"
                or not isinstance(entry.get("sha"), str)
                or not wv._SHA.fullmatch(entry["sha"])
            ):
                raise wv.Refused(wv.TOO_LARGE_TO_VERIFY)
            current = entry["sha"]
        return current

    def _bearer_for_ref_rewrite(self, repo, base_sha, head_sha):
        """Bearer for a wf_ref_force_update move base_sha -> head_sha.

        Same elevation rule as the fast-forward path, with a proof shaped
        for a rewrite:  the compare the sibling path starts from cannot
        bound what a non-fast-forward push lands, and a recursive whole-tree
        diff is bounded by the tree read size.  The question the proof
        answers is boolean - does any path under .github/workflows differ
        between the old tip and the new head - and the .github/workflows
        subtree sha answers it exactly at any repository size:  equal
        subtree shas mean no workflow path differs, and different ones mean
        one does.  Fail closed:  an unverifiable proof writes nothing.
        """
        from . import workflow_verbs as wv

        elevation = getattr(self, "_elevation", None)
        if elevation is None:
            return self.bearer
        minter, app_slug, ceiling = elevation

        def read(path):
            try:
                return self._get(path)
            except RelayGitHubError as exc:
                if exc.code == "response_too_large":
                    raise wv.Refused(wv.TOO_LARGE_TO_VERIFY) from None
                if exc.status in (0, 408) or exc.status >= 500:
                    raise wv.PreReadUnavailable(
                        "ref rewrite pre-read unavailable; no write attempted"
                    ) from None
                raise

        _base_commit, base_tree = self._commit_of(read, repo, base_sha)
        _head_commit, head_tree = self._commit_of(read, repo, head_sha)
        touches = self._workflows_subtree_sha(
            read, repo, base_tree
        ) != self._workflows_subtree_sha(read, repo, head_tree)
        if not touches:
            return self.bearer
        required = dict(wv.SPECS[self.action][0])
        required["workflows"] = "write"
        required.setdefault("metadata", "read")
        if wv._perm_within_ceiling(required, ceiling):
            raise wv.CeilingDenied("seat permission ceiling insufficient")
        try:
            token, _ = minter.token_for(app_slug, repo, required)
        except RelayGitHubError as exc:
            if exc.code == "repository_moved":
                raise
            raise wv.Unknown("own App credential unavailable") from None
        except wv.AppTokenError:
            raise
        except Exception:
            raise wv.Unknown("own App credential unavailable") from None
        return token

    @staticmethod
    def _commit_of(read, repo, sha):
        """The commit a ref target names, as (commit sha, root tree sha):
        the target itself, or the commit an annotated tag object points at
        (chased at most four levels)."""
        from . import workflow_verbs as wv

        current = sha
        for _ in range(5):
            try:
                commit = read(f"/repos/{repo}/git/commits/{current}")
            except RelayGitHubError as exc:
                if exc.status != 404:
                    raise
                commit = None
            if isinstance(commit, dict) and commit.get("sha") == current:
                tree = commit.get("tree")
                tree_sha = tree.get("sha") if isinstance(tree, dict) else None
                if not isinstance(tree_sha, str) or not wv._SHA.fullmatch(tree_sha):
                    raise wv.Refused(wv.TOO_LARGE_TO_VERIFY)
                return current, tree_sha
            try:
                tag = read(f"/repos/{repo}/git/tags/{current}")
            except RelayGitHubError as exc:
                if exc.status != 404:
                    raise
                raise wv.Refused(wv.TOO_LARGE_TO_VERIFY) from None
            target = tag.get("object") if isinstance(tag, dict) else None
            if (
                not isinstance(target, dict)
                or target.get("type") not in ("commit", "tag")
                or not isinstance(target.get("sha"), str)
                or not wv._SHA.fullmatch(target["sha"])
            ):
                raise wv.Refused(wv.TOO_LARGE_TO_VERIFY)
            current = target["sha"]
        raise wv.Refused(wv.TOO_LARGE_TO_VERIFY)

    def wf_ref_force_update(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo", "branch", "tag", "sha", "expected_sha", "rewrite"))
        if args.get("rewrite") is not True:
            raise wv.Refused("history rewrite intent required: pass rewrite as true")
        sha = wv._sha(args, "sha")
        expected_sha = wv._sha(args, "expected_sha")
        branch = wv._ref(args, "branch", required=False)
        tag = wv._ref(args, "tag", required=False)
        if (branch is None) == (tag is None):
            raise wv.Refused("name exactly one of branch or tag")
        kind = "heads" if branch is not None else "tags"
        name = branch if branch is not None else tag
        path = f"/repos/{repo}/git/refs/{kind}/{quote(name, safe='/')}"
        # The workflow proof runs BEFORE the fence read, so the fence check
        # sits immediately before the PATCH:  the provider offers no
        # compare-and-swap for ref updates (the same documented limit as
        # wf_branch_update), and this order keeps the unguarded window down
        # to that one read and the write itself.
        bearer = self._bearer_for_ref_rewrite(repo, expected_sha, sha)
        try:
            prior = wv._obj(
                self._get(f"/repos/{repo}/git/ref/{kind}/{quote(name, safe='/')}")
            )
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise wv.PreReadUnavailable(
                    "ref pre-read unavailable; no write attempted"
                ) from None
            raise
        # The provider's own answer decides which ref this is, not the
        # caller's spelling:  the full ref must be exactly the one named.
        if prior.get("ref") != f"refs/{kind}/{name}":
            raise wv.Refused("ref changed")
        if wv._sub(prior, "object").get("sha") != expected_sha:
            raise wv.Refused("ref changed")
        data = self.client._call("PATCH", path, {"sha": sha, "force": True}, bearer=bearer)
        result = wv._obj(data)
        got_sha = wv._sub(result, "object").get("sha")
        if (
            result.get("ref") != f"refs/{kind}/{name}"
            or not isinstance(got_sha, str)
            or not wv._SHA.fullmatch(got_sha)
            or got_sha != sha
        ):
            raise RelayGitHubError(502, "ref outcome unverifiable")
        return {"ref": result["ref"], "sha": got_sha}
