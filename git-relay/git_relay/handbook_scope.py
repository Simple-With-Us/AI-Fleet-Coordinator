"""Fixed, fail-closed scope for the dedicated handbook publisher.

No seat or credentials are created here. General seats are unchanged. The
provider pins merge head SHA, not PR base or ref deletes atomically; existing
per-verb receipts and protection rules remain in place.
"""

import re

IDENTITY = "HANDBOOK-SYNC"
SEAT = "swu-handbook-sync"
CEILING = {
    "checks": "read",
    "contents": "write",
    "issues": "read",
    "metadata": "read",
    "pull_requests": "write",
    "statuses": "read",
}
SOURCE = "Simple-With-Us/Fleet-OPS"
TARGET = "Simple-With-Us/AI-Fleet-Coordinator"
BASE = "main"
MIRROR = "handbook-sync/mirror"
CONTENT = "handbook-sync/content"
PATH = "FLEET-PROTOCOL.md"
DENIAL = "handbook publisher scope refused"

_READ = frozenset(
    {
        "wf_branch_get",
        "wf_checks",
        "wf_commit_get",
        "wf_commit_statuses",
        "wf_compare",
        "wf_file_get",
        "wf_git_commit_get",
        "wf_git_tree_get",
        "wf_issue_timeline",
        "wf_pr_comments_page",
        "wf_pr_commits_page",
        "wf_pr_get",
        "wf_pr_list",
        "wf_review_threads",
    }
)
CLOSE = "wf_pr_close"
_PR = frozenset({"comment_pr", "edit_pr", CLOSE, "wf_merge_guarded"})
_WRITES = _PR | {
    "open_pr",
    "wf_branch_create",
    "wf_branch_update",
    "wf_branch_delete",
    "wf_files_put",
    "wf_git_tree_create",
    "wf_git_commit_create",
}
_SHA = re.compile(r"[0-9a-f]{40}", re.ASCII)
_KODY = re.compile(
    r"@kody start-review\n\[HANDBOOK-SYNC\]\nReview the handbook mirror head "
    r"([0-9a-f]{40})(?: \(Fleet-OPS [0-9a-f]{12}\))?\.\u00a0 "
    r"The sync job asks once per mirror pull request\."
)


def allows(action, repo):
    return (repo in (SOURCE, TARGET) and action in _READ) or (repo == TARGET and action in _WRITES)


def sha(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def args_allowed(action, args):
    if action == "open_pr":
        return (
            args.get("head") == MIRROR
            and args.get("base") == BASE
            and not args.get("draft")
            and not any(k.startswith("origin_") for k in args)
        )
    if action in ("wf_branch_update", "wf_branch_delete"):
        return args.get("branch") == MIRROR and sha(args.get("expected_sha"))
    if action == "wf_branch_create":
        return args.get("branch") in (CONTENT, MIRROR)
    if action == "wf_files_put":
        files = args.get("files")
        return (
            args.get("branch") == CONTENT
            and isinstance(files, list)
            and len(files) == 1
            and isinstance(files[0], dict)
            and set(files[0]) == {"path", "content_b64"}
            and files[0]["path"] == PATH
        )
    if action == "wf_git_tree_create":
        files = args.get("files")
        return (
            isinstance(files, list)
            and len(files) == 1
            and isinstance(files[0], dict)
            and set(files[0]) == {"path", "mode", "sha"}
            and files[0]["path"] == PATH
            and files[0]["mode"] == "100644"
            and sha(files[0]["sha"])
        )
    if action == CLOSE:
        return args.get("expected_base_ref") == BASE and sha(args.get("expected_head_sha"))
    if action == "wf_merge_guarded":
        return args.get("method") == "squash" and sha(args.get("expected_head_sha"))
    if action == "comment_pr":
        return _KODY.fullmatch(args.get("body", "")) is not None
    return action in _READ or action in ("wf_git_commit_create", "edit_pr")


class OutOfScope(ValueError):
    pass


def require(condition):
    if not condition:
        raise OutOfScope(DENIAL)


def mapping(value):
    require(isinstance(value, dict))
    return value


class Proof:
    """One request's provider reads. Only bounded, complete objects are used."""

    def __init__(self, read):
        self.read = read

    def get(self, path):
        return mapping(self.read(f"/repos/{TARGET}/{path}"))

    def ref(self, branch):
        ref = f"refs/heads/{branch}"
        row = self.get(f"git/ref/heads/{branch}")
        obj = mapping(row.get("object"))
        require(row.get("ref") == ref and obj.get("type") == "commit" and sha(obj.get("sha")))
        return obj["sha"]

    def commit(self, oid):
        require(sha(oid))
        row = self.get(f"git/commits/{oid}")
        tree = mapping(row.get("tree")).get("sha")
        parents = row.get("parents")
        require(
            row.get("sha") == oid and sha(tree) and isinstance(parents, list) and len(parents) <= 20
        )
        parent_ids = [mapping(parent).get("sha") for parent in parents]
        require(all(sha(p) for p in parent_ids))
        return tree, parent_ids

    def tree(self, oid):
        require(sha(oid))
        row = self.get(f"git/trees/{oid}")
        entries = row.get("tree")
        require(
            row.get("sha") == oid
            and row.get("truncated") is False
            and isinstance(entries, list)
            and len(entries) <= 100
        )
        result = {}
        for entry in entries:
            entry = mapping(entry)
            path = entry.get("path")
            entry_type, mode, blob = entry.get("type"), entry.get("mode"), entry.get("sha")
            require(
                isinstance(path, str)
                and path
                and "/" not in path
                and path not in result
                and sha(blob)
                and (entry_type, mode)
                in (
                    ("blob", "100644"),
                    ("blob", "100755"),
                    ("blob", "120000"),
                    ("tree", "040000"),
                    ("commit", "160000"),
                )
            )
            result[path] = (entry_type, mode, blob)
        return result

    def mirror_tree(self, main, candidate, check_staged=True):
        baseline, proposed = self.tree(self.commit(main)[0]), self.tree(candidate)
        previous = baseline.pop(PATH, None)
        entry = proposed.pop(PATH, None)
        require(previous is None or previous[:2] == ("blob", "100644"))
        require(baseline == proposed and entry and entry[:2] == ("blob", "100644"))
        if check_staged:
            staged = self.tree(self.commit(self.ref(CONTENT))[0]).get(PATH)
            require(staged == entry)

    def parents(self, main, mirror):
        return [mirror, main] if mirror != main else [main]

    def pr(self, number, expected=None):
        require(type(number) is int and number > 0)
        row = self.get(f"pulls/{number}")
        require(
            row.get("number") == number
            and type(row.get("number")) is int
            and row.get("state") == "open"
        )
        head, base = mapping(row.get("head")), mapping(row.get("base"))
        for side, ref in ((head, MIRROR), (base, BASE)):
            require(side.get("ref") == ref and mapping(side.get("repo")).get("full_name") == TARGET)
        live = self.ref(MIRROR)
        require(head.get("sha") == live and (expected is None or live == expected))
        return live

    def check(self, action, args):
        if action in _READ:
            return
        if action == "wf_files_put":
            staged = self.ref(CONTENT)
            require(staged == args["expected_head_sha"])
            entry = self.tree(self.commit(staged)[0]).get(PATH)
            require(entry is None or entry[:2] == ("blob", "100644"))
        elif action == "wf_branch_delete":
            require(self.ref(MIRROR) == args["expected_sha"])
        elif action == "wf_git_tree_create":
            main = self.ref(BASE)
            require(self.commit(main)[0] == args["base_tree"])
            staged = self.tree(self.commit(self.ref(CONTENT))[0]).get(PATH)
            require(staged == ("blob", "100644", args["files"][0]["sha"]))
        elif action == "wf_git_commit_create":
            main = self.ref(BASE)
            parents = args["parents"]
            # If the mirror ref is absent, the one-parent path does not need it.
            # Existing ref moves still prove the exact previous mirror head below.
            require(parents == [main] or parents == self.parents(main, self.ref(MIRROR)))
            self.mirror_tree(main, args["tree_sha"])
        elif action in ("wf_branch_create", "wf_branch_update"):
            main = self.ref(BASE)
            if action == "wf_branch_create" and args["branch"] == CONTENT:
                require(args["sha"] == main)
            else:
                prior = self.ref(MIRROR) if action == "wf_branch_update" else main
                require(action != "wf_branch_update" or args["expected_sha"] == prior)
                tree, parents = self.commit(args["sha"])
                require(parents == self.parents(main, prior))
                self.mirror_tree(main, tree)
        elif action == "open_pr" or action in _PR:
            head = (
                self.ref(MIRROR)
                if action == "open_pr"
                else self.pr(args["number"], args.get("expected_head_sha"))
            )
            if action == "comment_pr":
                require(_KODY.fullmatch(args["body"]).group(1) == head)
            if action in ("open_pr", "wf_merge_guarded"):
                main = self.ref(BASE)
                tree, parents = self.commit(head)
                require(main in parents)
                self.mirror_tree(main, tree, check_staged=False)
        else:
            require(False)
