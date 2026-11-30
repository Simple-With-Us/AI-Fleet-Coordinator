"""Read-only own-seat proof for the commit-read image.

No provider write probe or synthetic surrogate is sent: only authenticated
own-App reads (wf_repo_get, wf_issue_list, wf_git_commit_get) against the
loopback relay.  The proof bearer is staged by the qualified operator at
execution time and is never part of source, manifest, logs or command
arguments.

The commit read is the read this transaction repairs (AFC-933), so the proof
exercises it on a commit both images read:  the baseline image answers it
directly, and the candidate image answers it the same way, because the
candidate's git-database fallback only runs when the provider refuses the
diff.  The proof therefore proves the commit read path end to end on both
passes, without a write and without a commit whose diff the provider refuses.

The oversized merge commit is the operator's post-deploy probe, not this
proof's subject.  The baseline image cannot read it -- that is the defect this
transaction repairs -- so a proof that would require it would fail before the
transaction began.

The seat policy is read from the systemd credential the running relay actually
uses, never from a physical seats.json path:  the live unit selects
GIT_RELAY_SEATS_CREDENTIAL with CREDENTIALS_DIRECTORY, and the relay's own
policy_input module refuses any other binding.  The proof asserts the same
binding and the same credential digest the operator measured at build time.
"""

import hashlib
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class RuntimeProof:
    BASELINE = "BASELINE_SHA256_PLACEHOLDER"
    CANDIDATE = "CANDIDATE_SHA256_PLACEHOLDER"
    POLICY = "POLICY_SHA256_PLACEHOLDER"
    URL = "http://127.0.0.1:8471/v1/"
    REPO = "Simple-With-Us/AI-Fleet-Coordinator"
    COMMIT = "b4bb72b0a224d4848c67b956086042463a2ebe51"
    # The live unit's credential binding, mirrored from the relay's own
    # policy_input module (SEAT_CREDENTIAL_NAME, SEAT_CREDENTIAL_DIRECTORY).
    CREDENTIAL_NAME = "seat-policy"
    CREDENTIAL_DIRECTORY = "/run/credentials/git-relay.service"
    # The seat policy input selectors the relay accepts, one at a time.
    POLICY_SELECTORS = (
        "GIT_RELAY_SEATS_JSON",
        "GIT_RELAY_SEATS_FILE",
        "GIT_RELAY_SEATS_CREDENTIAL",
    )

    def __init__(self, bearer, opener=None):
        self.bearer = bearer
        self.opener = opener or build_opener(ProxyHandler({}), NoRedirect())

    def call(self, action, args):
        raw = json.dumps(args, separators=(",", ":")).encode()
        request = Request(
            self.URL + action,
            data=raw,
            headers={
"Authorization": "Bearer " + self.bearer,
            },
        )
        try:
            try:
                response = self.opener.open(request, timeout=15)
            except HTTPError as response:
                status = response.code
                with response:
                    raw = response.read(65537)
            else:
                with response:
                    status, raw = response.status, response.read(65537)
        except OSError:
            return None, None
        if len(raw) > 65536:
            return None, None
        try:
            return status, json.loads(raw)
        except (ValueError, UnicodeError):
            return None, None

    def selector(self, identity):
        """Whether the running relay reads the seat policy this proof measured.

        The relay reads exactly one seat policy input.  The live unit names the
        systemd credential, so the proof requires that binding and the measured
        digest of the credential itself.  A physical seats.json path is not the
        relay's input, so its digest is never this proof's subject.
        """
        try:
            pid = identity["pid"]
            if isinstance(pid, bool):
                return False
            if isinstance(pid, int):
                if pid <= 0:
                    return False
                pid = str(pid)
            if not isinstance(pid, str) or not pid.isdigit() or not pid.strip("0"):
                return False
            env = (Path("/proc") / pid / "environ").read_bytes()
            entries = {}
            for value in env.split(b"\0"):
                key, _, raw = value.partition(b"=")
                if key:
                    entries[key] = raw
            present = [key for key in self.POLICY_SELECTORS if key.encode() in entries]
            if present != ["GIT_RELAY_SEATS_CREDENTIAL"]:
                return False
            if entries[b"GIT_RELAY_SEATS_CREDENTIAL"] != self.CREDENTIAL_NAME.encode():
                return False
            if entries.get(b"CREDENTIALS_DIRECTORY") != self.CREDENTIAL_DIRECTORY.encode():
                return False
            credential = Path(self.CREDENTIAL_DIRECTORY) / self.CREDENTIAL_NAME
            return hashlib.sha256(credential.read_bytes()).hexdigest() == self.POLICY
        except (OSError, KeyError, TypeError, ValueError):
            return False

    def __call__(self, identity, hashes):
        # Narrow unchanged-seat dispatch/read gate. The engine pins the
        # unchanged provenance sentinel into both hash views
        # (deploy_runner._pin_image_generation), so discriminate on the one
        # row this transaction changes; the engine independently verifies
        # every hash against disk. Exact disk state, service process
        # identity and startup selector are separate host gates.
        if not isinstance(hashes, dict):
            return False
        image = hashes.get("code/workflow_verbs.py")
        if image not in (self.BASELINE, self.CANDIDATE):
            return False
        if not self.selector(identity):
            return False
        status, repo = self.call("wf_repo_get", {"repo": self.REPO})
        if not (
            status == 200
            and isinstance(repo, dict)
            and isinstance(repo.get("repository"), dict)
            and repo["repository"].get("full_name") == self.REPO
            and repo["repository"].get("default_branch") == "main"
        ):
            return False
        args = {"repo": self.REPO, "per_page": 1}
        status, data = self.call("wf_issue_list", args)
        if not (
            status == 200
            and isinstance(data, dict)
            and isinstance(data.get("issues"), list)
            and data.get("complete") is False
        ):
            return False
        # The commit read this transaction repairs:  the answer carries the
        # sha, the tree, the parents and the message on both images.
        status, commit = self.call(
            "wf_git_commit_get", {"repo": self.REPO, "sha": self.COMMIT}
        )
        if not (
            status == 200
            and isinstance(commit, dict)
            and isinstance(commit.get("commit"), dict)
        ):
            return False
        row = commit["commit"]
        return (
            row.get("sha") == self.COMMIT
            and isinstance(row.get("tree_sha"), str)
            and len(row.get("tree_sha") or "") == 40
            and isinstance(row.get("parents"), list)
            and isinstance(row.get("message"), str)
        )
