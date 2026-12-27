"""Repository Actions policy verbs for the relay (ACTIONS-POLICIES.md).

List, read, create and delete on the repository Actions policies routes:
the controls the Dec 13, 2026 public pull_request_target audit found
missing.  Since Dec 2, 2026 GitHub blocks pull_request_target in public
repositories unless an Actions event policy allows it, and the relay had
no verb that could list, create or read back such a policy, so a blocked
workflow could not be restored through the relay even with the owner's
approval.

Every endpoint in this family documents Administration (write) as its
permission, the reads included, so every verb mints administration at
write, the wf_ruleset_get treatment;  the read actions themselves mutate
nothing.  Every response is projected to a verified shape before it is
reported:  a field whose type deviates from the documented upstream shape
fails the call closed (502), and fields the projection does not document
are dropped, never passed through.

The create is fenced to exactly one workflow file:  the caller names one
workflow_path, the verb builds the workflow_path condition from that
single path with an empty exclude list, and no argument can widen the
policy to a second file or to all workflows.  The create verifies the new
policy against a fresh read before success is reported.  The delete is
fenced on the policy's current name and enforcement, read in the same
run, and verified by a fresh read that must answer 404.

Declaring capability grants no invocation authority:  an event policy
decides which workflows may run, so each create or delete needs its own
seat-level authority before use.  Preparing a policy for the owner's
approval never applies it.
"""

import re

from .github_client import RelayGitHubError

ADMIN = "administration"

ACTIONS_POLICIES_SPECS = {
    # The list and read mint administration at write, like wf_ruleset_get:
    # GitHub documents Administration (write) for every endpoint in this
    # family, reads included.  The actions themselves stay reads - they
    # mutate nothing.
    "wf_actions_policies": ({ADMIN: "write"}, False),
    "wf_actions_policy_get": ({ADMIN: "write"}, False),
    "wf_actions_policy_create": ({ADMIN: "write"}, True),
    "wf_actions_policy_delete": ({ADMIN: "write"}, True),
}
ACTIONS_POLICIES_READS = tuple(
    action for action, (_, is_write) in ACTIONS_POLICIES_SPECS.items() if not is_write
)

_ENFORCEMENTS = ("disabled", "active", "evaluate")
_SOURCE_TYPES = ("Repository", "Organization", "Enterprise")
# The events the upstream rule documents (ACTIONS-POLICIES.md):  an event
# outside this list fails the read closed and is refused on create.
_EVENTS = (
    "branch_protection_rule",
    "check_run",
    "check_suite",
    "create",
    "delete",
    "deployment",
    "deployment_status",
    "discussion",
    "discussion_comment",
    "fork",
    "gollum",
    "image_version",
    "issue_comment",
    "issues",
    "label",
    "merge_group",
    "milestone",
    "page_build",
    "project",
    "project_card",
    "project_column",
    "public",
    "pull_request",
    "pull_request_review",
    "pull_request_review_comment",
    "pull_request_target",
    "push",
    "registry_package",
    "release",
    "repository_dispatch",
    "schedule",
    "status",
    "watch",
    "workflow_call",
    "workflow_dispatch",
    "workflow_run",
)
_ACTOR_TYPES = (
    "User",
    "Bot",
    "Team",
    "BusinessTeam",
    "EnterpriseTeam",
    "IntegrationInstallation",
    "App",
    "RepositoryRole",
)
_RULE_TYPES = ("restrict_action_events", "restrict_actions_actors", "require_lockfile")
# One exact workflow file:  no glob, no ~ALL, no parent traversal.  This
# pattern is the create fence - a path outside it is refused before any
# read or write.
_WORKFLOW_PATH = re.compile(r"\.github/workflows/[A-Za-z0-9][A-Za-z0-9._-]*\.ya?ml")
_NODE_ID = re.compile(r"[A-Za-z0-9_/=+-]{1,200}")
_MAX_POLICIES = 1000
_MAX_PAGES = 10
_MAX_EVENTS = len(_EVENTS)
_MAX_ACTORS = 100
_MAX_PATTERNS = 100


def _bad(what):
    raise RelayGitHubError(502, f"{what} unverifiable")


def _is_int(value, low, high):
    return type(value) is int and low <= value <= high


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


def _name_conditions(value, what):
    if not isinstance(value, dict) or set(value) - {"include", "exclude", "protected"}:
        _bad(what)
    out = {
        "include": _str_list(value.get("include"), 1024, what),
        "exclude": _str_list(value.get("exclude"), 1024, what),
    }
    if "protected" in value:
        if type(value["protected"]) is not bool:
            _bad(what)
        out["protected"] = value["protected"]
    return out


def _property_conditions(value, what):
    if not isinstance(value, dict) or set(value) - {"include", "exclude"}:
        _bad(what)
    out = {}
    for key in ("include", "exclude"):
        rows = value.get(key)
        if rows is None:
            out[key] = None
            continue
        if not isinstance(rows, list) or len(rows) > _MAX_PATTERNS:
            _bad(what)
        projected = []
        for row in rows:
            if not isinstance(row, dict) or set(row) - {"name", "property_values", "source"}:
                _bad(what)
            projected.append(
                {
                    "name": _text(row.get("name"), 255, what),
                    "property_values": _str_list(row.get("property_values"), 1024, what),
                    "source": _opt_text(row.get("source"), 64, what),
                }
            )
        out[key] = projected
    return out


def _conditions(value):
    """The documented conditions shape.  A repository policy carries only
    workflow_path;  inherited policies in a repository list may also carry
    the repository and organization selectors.  An unknown key fails the
    read closed."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {
        "workflow_path",
        "repository_name",
        "repository_id",
        "repository_property",
        "organization_name",
    }:
        _bad("actions policy conditions")
    out = {}
    if "workflow_path" in value:
        out["workflow_path"] = _name_conditions(value["workflow_path"], "actions policy conditions")
    if "repository_name" in value:
        out["repository_name"] = _name_conditions(
            value["repository_name"], "actions policy conditions"
        )
    if "organization_name" in value:
        out["organization_name"] = _name_conditions(
            value["organization_name"], "actions policy conditions"
        )
    if "repository_id" in value:
        block = value["repository_id"]
        if not isinstance(block, dict) or set(block) - {"repository_ids"}:
            _bad("actions policy conditions")
        ids = block.get("repository_ids")
        if (
            not isinstance(ids, list)
            or len(ids) > _MAX_PATTERNS
            or any(not _is_int(item, 1, 9007199254740991) for item in ids)
        ):
            _bad("actions policy conditions")
        out["repository_id"] = {"repository_ids": list(ids)}
    if "repository_property" in value:
        out["repository_property"] = _property_conditions(
            value["repository_property"], "actions policy conditions"
        )
    return out


def _rule_view(row):
    if not isinstance(row, dict) or set(row) - {"type", "parameters"}:
        _bad("actions policy rule")
    rule_type = row.get("type")
    if rule_type not in _RULE_TYPES:
        _bad("actions policy rule")
    params = row.get("parameters")
    if rule_type == "require_lockfile":
        if params is not None and params != {}:
            _bad("actions policy rule")
        return {"type": rule_type, "parameters": None}
    if not isinstance(params, dict):
        _bad("actions policy rule")
    if rule_type == "restrict_action_events":
        if set(params) - {"allowed_events"}:
            _bad("actions policy rule")
        events = params.get("allowed_events")
        if (
            not isinstance(events, list)
            or not 1 <= len(events) <= _MAX_EVENTS
            or any(event not in _EVENTS for event in events)
        ):
            _bad("actions policy rule")
        return {"type": rule_type, "parameters": {"allowed_events": list(events)}}
    if set(params) - {"allowed_actors"}:
        _bad("actions policy rule")
    actors = params.get("allowed_actors")
    if not isinstance(actors, list) or len(actors) > _MAX_ACTORS:
        _bad("actions policy rule")
    projected = []
    for actor in actors:
        if not isinstance(actor, dict) or set(actor) - {"id", "type"}:
            _bad("actions policy rule")
        if not _is_int(actor.get("id"), 1, 9007199254740991) or actor.get("type") not in _ACTOR_TYPES:
            _bad("actions policy rule")
        projected.append({"id": actor["id"], "type": actor["type"]})
    return {"type": rule_type, "parameters": {"allowed_actors": projected}}


def _policy_view(data, full):
    """Project one policy.  List answers document the summary shape and
    may omit conditions and rules;  a full read must carry both.  A field
    that is present must verify either way."""
    if not isinstance(data, dict):
        _bad("actions policy")
    if not _is_int(data.get("id"), 1, 9007199254740991):
        _bad("actions policy")
    if data.get("target") != "actions":
        _bad("actions policy")
    if data.get("source_type") not in _SOURCE_TYPES:
        _bad("actions policy")
    if data.get("enforcement") not in _ENFORCEMENTS:
        _bad("actions policy")
    node_id = data.get("node_id")
    if node_id is not None and not (isinstance(node_id, str) and _NODE_ID.fullmatch(node_id)):
        _bad("actions policy")
    if full and ("conditions" not in data or "rules" not in data):
        _bad("actions policy")
    rules = data.get("rules")
    if rules is not None:
        if not isinstance(rules, list) or len(rules) > 100:
            _bad("actions policy")
        rules = [_rule_view(row) for row in rules]
    return {
        "id": data["id"],
        "name": _text(data.get("name"), 255, "actions policy"),
        "target": data["target"],
        "source_type": data["source_type"],
        "source": _text(data.get("source"), 255, "actions policy"),
        "enforcement": data["enforcement"],
        "node_id": node_id,
        "conditions": _conditions(data.get("conditions")),
        "rules": rules,
        "created_at": _opt_text(data.get("created_at"), 64, "actions policy"),
        "updated_at": _opt_text(data.get("updated_at"), 64, "actions policy"),
    }


class ActionsPoliciesVerbsMixin:
    """Mixed into WorkflowVerbs: self._get, self.client and self.bearer come from it."""

    # -- shared plumbing ---------------------------------------------------

    def _policy_read(self, path):
        from . import workflow_verbs as wv

        try:
            return self._get(path)
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise wv.PreReadUnavailable("actions policy pre-read unavailable") from None
            raise

    def _policy_verify_read(self, path):
        """The read after a write:  any failure leaves the outcome unknown
        (502), never a pre-read refusal - the write may already have landed."""
        try:
            return self._get(path)
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise RelayGitHubError(502, "actions policy unverifiable") from None
            raise

    # -- list ----------------------------------------------------------------

    def wf_actions_policies(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo", "has_parents"))
        has_parents = args.get("has_parents", True)
        if type(has_parents) is not bool:
            raise wv.Refused("has_parents must be a boolean")
        policies = []
        total = None
        for page in range(1, _MAX_PAGES + 1):
            path = f"/repos/{repo}/actions/policies?per_page=100&page={page}"
            if not has_parents:
                path += "&has_parents=false"
            data = self._policy_read(path)
            if not isinstance(data, dict) or not _is_int(data.get("total_count"), 0, _MAX_POLICIES):
                _bad("actions policies")
            rows = data.get("policies")
            if not isinstance(rows, list) or len(rows) > 100:
                _bad("actions policies")
            if total is None:
                total = data["total_count"]
            elif data["total_count"] != total:
                _bad("actions policies")
            policies.extend(_policy_view(row, full=False) for row in rows)
            if len(policies) >= total or not rows:
                break
        else:
            _bad("actions policies")
        if len(policies) != total:
            _bad("actions policies")
        # An empty list is a definite answer, reported as one:  this
        # repository has no Actions policies of its own (and, with
        # has_parents, none inherited either).
        return {"total_count": total, "policies": policies}

    # -- read one --------------------------------------------------------------

    def wf_actions_policy_get(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo", "policy_id"))
        policy_id = wv._int(args, "policy_id")
        try:
            data = self._policy_read(f"/repos/{repo}/actions/policies/{policy_id}")
        except RelayGitHubError as exc:
            if exc.status == 404:
                # No such policy:  a definite answer, like an unprotected
                # branch on wf_branch_protection_get.
                return {"policy": None}
            raise
        return {"policy": _policy_view(data, full=True)}

    # -- create ------------------------------------------------------------------

    def wf_actions_policy_create(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo", "name", "enforcement", "workflow_path", "allowed_events"))
        name = args.get("name")
        if not isinstance(name, str) or "\x00" in name or not 1 <= len(name.encode("utf-8")) <= 255:
            raise wv.Refused("invalid name")
        enforcement = wv._enum(args, "enforcement", _ENFORCEMENTS)
        workflow_path = args.get("workflow_path")
        if not isinstance(workflow_path, str) or not _WORKFLOW_PATH.fullmatch(workflow_path):
            # The fence:  exactly one workflow file, named in full.  A glob,
            # a bare directory, ~ALL or any other pattern is refused before
            # any read or write, so this verb can never create a policy
            # wider than one workflow.
            raise wv.Refused("workflow_path must name exactly one workflow file")
        events = args.get("allowed_events")
        if not isinstance(events, list) or any(
            not isinstance(event, str) or event not in _EVENTS for event in events
        ):
            raise wv.Refused("invalid allowed_events")
        # Duplicates drop before the maximum applies, so a caller repeating
        # valid events is judged on the unique set it actually asked for.
        allowed_events = list(dict.fromkeys(events))
        if not 1 <= len(allowed_events) <= _MAX_EVENTS:
            raise wv.Refused("invalid allowed_events")
        body = {
            "name": name,
            "enforcement": enforcement,
            "conditions": {"workflow_path": {"include": [workflow_path], "exclude": []}},
            "rules": [
                {
                    "type": "restrict_action_events",
                    "parameters": {"allowed_events": allowed_events},
                }
            ],
        }
        data = self.client._call("POST", f"/repos/{repo}/actions/policies", body, bearer=self.bearer)
        created = data.get("id") if isinstance(data, dict) else None
        if not _is_int(created, 1, 9007199254740991):
            raise RelayGitHubError(502, "actions policy create unverifiable")
        try:
            view = _policy_view(
                self._policy_verify_read(f"/repos/{repo}/actions/policies/{created}"), full=True
            )
        except RelayGitHubError:
            raise RelayGitHubError(502, "actions policy create unverifiable") from None
        conditions = view["conditions"] or {}
        workflow_condition = conditions.get("workflow_path") or {}
        rules = view["rules"] or []
        event_rules = [row for row in rules if row["type"] == "restrict_action_events"]
        if (
            view["id"] != created
            or view["source_type"] != "Repository"
            or view["name"] != name
            or view["enforcement"] != enforcement
            or set(conditions) - {"workflow_path"}
            or workflow_condition.get("include") != [workflow_path]
            or workflow_condition.get("exclude") != []
            or len(rules) != 1
            or len(event_rules) != 1
            or sorted(event_rules[0]["parameters"]["allowed_events"]) != sorted(allowed_events)
        ):
            raise RelayGitHubError(502, "actions policy create unverifiable")
        return {"policy": view}

    # -- delete --------------------------------------------------------------------

    def wf_actions_policy_delete(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo", "policy_id", "expected_name", "expected_enforcement"))
        policy_id = wv._int(args, "policy_id")
        expected_name = args.get("expected_name")
        if (
            not isinstance(expected_name, str)
            or "\x00" in expected_name
            or not 1 <= len(expected_name.encode("utf-8")) <= 255
        ):
            raise wv.Refused("invalid expected_name")
        expected_enforcement = wv._enum(args, "expected_enforcement", _ENFORCEMENTS)
        path = f"/repos/{repo}/actions/policies/{policy_id}"
        try:
            current = _policy_view(self._policy_read(path), full=True)
        except RelayGitHubError as exc:
            if exc.status == 404:
                # The desired end state already holds:  report it, delete
                # nothing.
                return {"policy": None, "deleted": False}
            raise
        if current["name"] != expected_name or current["enforcement"] != expected_enforcement:
            raise wv.Refused("policy changed")
        self.client._call("DELETE", path, None, bearer=self.bearer, expected_status=204)
        try:
            self._policy_verify_read(path)
        except RelayGitHubError as exc:
            if exc.status == 404:
                return {"policy": current, "deleted": True}
            raise RelayGitHubError(502, "actions policy delete unverifiable") from None
        raise RelayGitHubError(502, "actions policy delete unverifiable")
