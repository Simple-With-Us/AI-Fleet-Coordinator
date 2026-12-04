"""Repository Actions settings verbs for the relay (ACTIONS-SETTINGS.md).

Seven get/set pairs on the repository Actions permissions routes:  the
enabled/allowed-actions/SHA-pinning object, the outside-workflow access
level, artifact and log retention days, the fork-PR contributor approval
policy, the private-fork PR workflow settings, the selected-actions allow
list, and the default workflow token permissions.

Every response is projected to a verified shape before it is reported:  a
field whose type deviates from the documented upstream shape fails the call
closed (502), and fields the projection does not document are dropped, never
passed through.  Writes pre-read the current object in the same run, send the
caller's fields (required upstream fields filled from the pre-read when
omitted), then post-read:  sent fields must equal the request and every
omitted field must be unchanged, so a silent upstream reset is UNKNOWN (502),
never missed.  The selected-actions write refuses with 409 and no mutation
unless the repository allowed-actions policy is "selected" - it never flips
the policy implicitly.  A workflow-permissions 409 from organization policy
is surfaced as-is, never retried or worked around.

Declaring capability grants no invocation authority:  these settings change
CI behavior and security posture, so each write needs its own seat-level
authority before use.
"""

import re

from .github_client import RelayGitHubError

ADMIN = "administration"

ACTIONS_SETTINGS_SPECS = {
    "wf_actions_permissions_get": ({ADMIN: "read"}, False),
    "wf_actions_permissions_set": ({ADMIN: "write"}, True),
    "wf_actions_access_get": ({ADMIN: "read"}, False),
    "wf_actions_access_set": ({ADMIN: "write"}, True),
    "wf_actions_retention_get": ({ADMIN: "read"}, False),
    "wf_actions_retention_set": ({ADMIN: "write"}, True),
    "wf_actions_fork_approval_get": ({ADMIN: "read"}, False),
    "wf_actions_fork_approval_set": ({ADMIN: "write"}, True),
    "wf_actions_fork_workflows_get": ({ADMIN: "read"}, False),
    "wf_actions_fork_workflows_set": ({ADMIN: "write"}, True),
    "wf_actions_selected_actions_get": ({ADMIN: "read"}, False),
    "wf_actions_selected_actions_set": ({ADMIN: "write"}, True),
    "wf_actions_workflow_permissions_get": ({ADMIN: "read"}, False),
    "wf_actions_workflow_permissions_set": ({ADMIN: "write"}, True),
}

_ALLOWED_ACTIONS = ("all", "local_only", "selected")
_ACCESS_LEVELS = ("none", "user", "organization")
_APPROVAL_POLICIES = (
    "first_time_contributors_new_to_github",
    "first_time_contributors",
    "all_external_contributors",
)
_WORKFLOW_PERMISSIONS = ("read", "write")
_PATTERN = re.compile(r"[!-~]{1,200}")
_MAX_DAYS = 400
_MAX_PATTERNS = 1000


def _bad(what):
    raise RelayGitHubError(502, f"{what} unverifiable")


def _bool(value, what):
    if type(value) is not bool:
        _bad(what)
    return value


def _enum(value, allowed, what):
    if not isinstance(value, str) or value not in allowed:
        _bad(what)
    return value


def _days(value, what):
    if type(value) is not int or not 0 <= value <= _MAX_DAYS:
        _bad(what)
    return value


def _patterns(value, what):
    if not isinstance(value, list) or len(value) > _MAX_PATTERNS:
        _bad(what)
    for entry in value:
        if not isinstance(entry, str) or not _PATTERN.fullmatch(entry):
            _bad(what)
    return list(value)


# -- projections ------------------------------------------------------------


def _permissions_view(data):
    if not isinstance(data, dict):
        _bad("actions permissions")
    return {
        "enabled": _bool(data.get("enabled"), "actions permissions"),
        "allowed_actions": (
            None
            if data.get("allowed_actions") is None
            else _enum(data.get("allowed_actions"), _ALLOWED_ACTIONS, "actions permissions")
        ),
        "sha_pinning_required": _bool(data.get("sha_pinning_required"), "actions permissions"),
    }


def _access_view(data):
    if not isinstance(data, dict):
        _bad("actions access")
    return {"access_level": _enum(data.get("access_level"), _ACCESS_LEVELS, "actions access")}


def _retention_view(data):
    if not isinstance(data, dict):
        _bad("actions retention")
    return {
        "days": _days(data.get("days"), "actions retention"),
        "maximum_allowed_days": _days(data.get("maximum_allowed_days"), "actions retention"),
    }


def _approval_view(data):
    if not isinstance(data, dict):
        _bad("fork approval policy")
    return {
        "approval_policy": _enum(
            data.get("approval_policy"), _APPROVAL_POLICIES, "fork approval policy"
        )
    }


_FORK_WORKFLOW_KEYS = (
    "run_workflows_from_fork_pull_requests",
    "send_write_tokens_to_workflows",
    "send_secrets_and_variables",
    "require_approval_for_fork_pr_workflows",
)


def _fork_workflows_view(data):
    if not isinstance(data, dict):
        _bad("fork workflow settings")
    return {key: _bool(data.get(key), "fork workflow settings") for key in _FORK_WORKFLOW_KEYS}


def _selected_actions_view(data):
    if not isinstance(data, dict):
        _bad("selected actions")
    return {
        "github_owned_allowed": _bool(data.get("github_owned_allowed"), "selected actions"),
        "verified_allowed": _bool(data.get("verified_allowed"), "selected actions"),
        "patterns_allowed": _patterns(data.get("patterns_allowed"), "selected actions"),
    }


def _workflow_permissions_view(data):
    if not isinstance(data, dict):
        _bad("workflow permissions")
    return {
        "default_workflow_permissions": _enum(
            data.get("default_workflow_permissions"),
            _WORKFLOW_PERMISSIONS,
            "workflow permissions",
        ),
        "can_approve_pull_request_reviews": _bool(
            data.get("can_approve_pull_request_reviews"), "workflow permissions"
        ),
    }


# -- argument helpers --------------------------------------------------------


def _opt_bool(args, key):
    from . import workflow_verbs as wv

    if key not in args:
        return None
    if type(args[key]) is not bool:
        raise wv.Refused(f"{key} must be a boolean")
    return args[key]


def _opt_enum(args, key, allowed):
    from . import workflow_verbs as wv

    if key not in args:
        return None
    if not isinstance(args[key], str) or args[key] not in allowed:
        raise wv.Refused(f"invalid {key}")
    return args[key]


def _opt_days(args, key):
    from . import workflow_verbs as wv

    if key not in args:
        return None
    if type(args[key]) is not int or not 0 <= args[key] <= _MAX_DAYS:
        raise wv.Refused(f"invalid {key}")
    return args[key]


def _opt_patterns(args, key):
    from . import workflow_verbs as wv

    if key not in args:
        return None
    value = args[key]
    if (
        not isinstance(value, list)
        or len(value) > _MAX_PATTERNS
        or any(not isinstance(e, str) or not _PATTERN.fullmatch(e) for e in value)
    ):
        raise wv.Refused(f"invalid {key}")
    return list(value)


class ActionsSettingsVerbsMixin:
    """Mixed into WorkflowVerbs: self._get, self.client and self.bearer come from it."""

    # -- shared plumbing -----------------------------------------------------

    def _actions_read(self, path, what):
        from . import workflow_verbs as wv

        try:
            return self._get(path)
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise wv.PreReadUnavailable(f"{what} pre-read unavailable") from None
            raise

    def _actions_verify_read(self, path, what):
        """The read after a write:  any failure leaves the outcome unknown
        (502), never a pre-read refusal - the write may already have landed."""
        try:
            return self._get(path)
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise RelayGitHubError(502, f"{what} unverifiable") from None
            raise

    def _actions_set(self, path, what, args, keys, view):
        """Generic partial-write-preserving set for a flat settings object.

        Pre-reads, sends the caller's named fields, fills the rest from the
        pre-read so no reading of the contract can clear a setting the caller
        never named, then post-reads:  every key must equal the request when
        given and the pre-read value when omitted.
        """
        from . import workflow_verbs as wv

        wv._only(args, ("repo",) + keys)
        sent = {key: args[key] for key in keys if key in args}
        if not sent:
            raise wv.Refused("nothing to set")
        current = view(self._actions_read(path, what))
        body = dict(current)
        body.update(sent)
        # GitHub omits some keys (e.g. allowed_actions while actions are
        # disabled); never send those back as null.
        body = {key: value for key, value in body.items() if value is not None}
        self.client._call("PUT", path, body, bearer=self.bearer)
        after = view(self._actions_verify_read(path, what))
        for key in keys:
            if key not in sent and current[key] is None:
                continue  # omitted by GitHub before; may legitimately appear after
            expected = sent[key] if key in sent else current[key]
            if after[key] != expected:
                raise RelayGitHubError(502, f"{what} unverifiable")
        return after

    # -- actions permissions -------------------------------------------------

    def wf_actions_permissions_get(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo",))
        view = _permissions_view(
            self._actions_read(f"/repos/{repo}/actions/permissions", "actions permissions")
        )
        return {"permissions": view}

    def wf_actions_permissions_set(self, repo, args):
        from . import workflow_verbs as wv

        keys = ("enabled", "allowed_actions", "sha_pinning_required")
        wv._only(args, ("repo",) + keys)
        if "enabled" in args:
            _opt_bool(args, "enabled")
        if "sha_pinning_required" in args:
            _opt_bool(args, "sha_pinning_required")
        if "allowed_actions" in args:
            _opt_enum(args, "allowed_actions", _ALLOWED_ACTIONS)
        view = self._actions_set(
            f"/repos/{repo}/actions/permissions",
            "actions permissions",
            args,
            keys,
            _permissions_view,
        )
        return {"permissions": view}

    # -- access level ----------------------------------------------------------

    def wf_actions_access_get(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo",))
        view = _access_view(
            self._actions_read(f"/repos/{repo}/actions/permissions/access", "actions access")
        )
        return {"access": view}

    def wf_actions_access_set(self, repo, args):
        from . import workflow_verbs as wv

        keys = ("access_level",)
        wv._only(args, ("repo",) + keys)
        _opt_enum(args, "access_level", _ACCESS_LEVELS)
        view = self._actions_set(
            f"/repos/{repo}/actions/permissions/access", "actions access", args, keys, _access_view
        )
        return {"access": view}

    # -- retention ---------------------------------------------------------------

    def wf_actions_retention_get(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo",))
        view = _retention_view(
            self._actions_read(
                f"/repos/{repo}/actions/permissions/artifact-and-log-retention",
                "actions retention",
            )
        )
        return {"retention": view}

    def wf_actions_retention_set(self, repo, args):
        from . import workflow_verbs as wv

        keys = ("days",)
        wv._only(args, ("repo",) + keys)
        days = _opt_days(args, "days")
        if days is None:
            raise wv.Refused("nothing to set")
        path = f"/repos/{repo}/actions/permissions/artifact-and-log-retention"
        current = _retention_view(self._actions_read(path, "actions retention"))
        if days > current["maximum_allowed_days"]:
            raise wv.Refused("days above maximum_allowed_days")
        self.client._call("PUT", path, {"days": days}, bearer=self.bearer)
        after = _retention_view(self._actions_verify_read(path, "actions retention"))
        if (
            after["days"] != days
            or after["maximum_allowed_days"] != current["maximum_allowed_days"]
        ):
            raise RelayGitHubError(502, "actions retention unverifiable")
        return {"retention": after}

    # -- fork approval policy ------------------------------------------------------

    def wf_actions_fork_approval_get(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo",))
        view = _approval_view(
            self._actions_read(
                f"/repos/{repo}/actions/permissions/fork-pr-contributor-approval",
                "fork approval policy",
            )
        )
        return {"approval": view}

    def wf_actions_fork_approval_set(self, repo, args):
        from . import workflow_verbs as wv

        keys = ("approval_policy",)
        wv._only(args, ("repo",) + keys)
        _opt_enum(args, "approval_policy", _APPROVAL_POLICIES)
        view = self._actions_set(
            f"/repos/{repo}/actions/permissions/fork-pr-contributor-approval",
            "fork approval policy",
            args,
            keys,
            _approval_view,
        )
        return {"approval": view}

    # -- fork workflow settings ------------------------------------------------------

    def wf_actions_fork_workflows_get(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo",))
        view = _fork_workflows_view(
            self._actions_read(
                f"/repos/{repo}/actions/permissions/fork-pr-workflows-private-repos",
                "fork workflow settings",
            )
        )
        return {"fork_workflows": view}

    def wf_actions_fork_workflows_set(self, repo, args):
        from . import workflow_verbs as wv

        keys = _FORK_WORKFLOW_KEYS
        wv._only(args, ("repo",) + keys)
        for key in keys:
            _opt_bool(args, key)
        view = self._actions_set(
            f"/repos/{repo}/actions/permissions/fork-pr-workflows-private-repos",
            "fork workflow settings",
            args,
            keys,
            _fork_workflows_view,
        )
        return {"fork_workflows": view}

    # -- selected actions --------------------------------------------------------------

    def wf_actions_selected_actions_get(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo",))
        view = _selected_actions_view(
            self._actions_read(
                f"/repos/{repo}/actions/permissions/selected-actions",
                "selected actions",
            )
        )
        return {"selected_actions": view}

    def wf_actions_selected_actions_set(self, repo, args):
        from . import workflow_verbs as wv

        keys = ("github_owned_allowed", "verified_allowed", "patterns_allowed")
        wv._only(args, ("repo",) + keys)
        _opt_bool(args, "github_owned_allowed")
        _opt_bool(args, "verified_allowed")
        _opt_patterns(args, "patterns_allowed")
        # The route is usable only while the allowed-actions policy is
        # "selected":  refuse with 409 and no mutation otherwise;  this verb
        # never flips the policy implicitly.
        policy = _permissions_view(
            self._actions_read(f"/repos/{repo}/actions/permissions", "actions permissions")
        )
        if policy["allowed_actions"] != "selected":
            raise RelayGitHubError(409, "allowed_actions policy is not selected")
        view = self._actions_set(
            f"/repos/{repo}/actions/permissions/selected-actions",
            "selected actions",
            args,
            keys,
            _selected_actions_view,
        )
        return {"selected_actions": view}

    # -- default workflow permissions ----------------------------------------------------

    def wf_actions_workflow_permissions_get(self, repo, args):
        from . import workflow_verbs as wv

        wv._only(args, ("repo",))
        view = _workflow_permissions_view(
            self._actions_read(
                f"/repos/{repo}/actions/permissions/workflow", "workflow permissions"
            )
        )
        return {"workflow_permissions": view}

    def wf_actions_workflow_permissions_set(self, repo, args):
        from . import workflow_verbs as wv

        keys = ("default_workflow_permissions", "can_approve_pull_request_reviews")
        wv._only(args, ("repo",) + keys)
        _opt_enum(args, "default_workflow_permissions", _WORKFLOW_PERMISSIONS)
        _opt_bool(args, "can_approve_pull_request_reviews")
        # A 409 here is organization policy refusing the change:  surfaced
        # as-is, never retried or worked around.
        view = self._actions_set(
            f"/repos/{repo}/actions/permissions/workflow",
            "workflow permissions",
            args,
            keys,
            _workflow_permissions_view,
        )
        return {"workflow_permissions": view}
