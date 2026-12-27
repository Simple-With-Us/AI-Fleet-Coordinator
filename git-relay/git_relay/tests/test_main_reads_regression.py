"""Regression pins for the two Fleet Tools main-read defects (AFC-1145).

Defect 1 — ``wf_file_get`` at ref ``main`` returned another file's bytes
for the AFC catalog path (Dec 18, 2026, claim-registry lane).  The verb
must return, for any ref naming the same commit, exactly the bytes the
immutable SHA read returns, and the returned content must hash to the
returned sha.  Pinned here at the verb layer with a stubbed client.

Defect 2 — ``wf_tree`` failed as unreadable on large repositories.  The
verb must resolve the caller's ref to the tree SHA it names and read the
recursive tree through that immutable SHA route (the route the client
budgets for recursive trees).  A regression to reading the recursive
tree by the caller's branch ref fails here.  The answer itself is the
whole tree (AFC-1144):  the earlier 2,000-entry trim made the answer
incomplete by construction, and the front's generic 1,000-key answer
bound refused any tree past 1,000 entries as unreadable, so the trim
could not be served either;  the front now bounds a tree answer by its
node and byte budgets instead, and ``truncated`` is GitHub's own flag.
"""

import base64
import hashlib
import unittest

from git_relay.workflow_verbs import WorkflowVerbs

REPO = "example-org/example-repo"
ROOT_SHA = "b" * 40
CEILING = {
    "contents": "read",
    "metadata": "read",
}


class Policy:
    def app_identity(self, seat):
        return "swu-rob", dict(CEILING)

    def authorize(self, seat, action, repo):
        return None if repo == REPO else "denied"

    def repo_allowed(self, seat, repo):
        return repo == REPO

    def repo_patterns(self, seat):
        return (REPO,)


class Client:
    """Queued-reply stub in the suite's style: one reply per GitHub call."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def _call(
        self,
        method,
        path,
        payload=None,
        bearer=None,
        expected_status=None,
        allow_empty_object=False,
    ):
        self.calls.append((method, path, payload, bearer))
        return self.replies.pop(0) if self.replies else {}

    @staticmethod
    def _check_repo(repo):
        if repo.count("/") != 1 or ".." in repo:
            raise ValueError("bad repo")


class RoutingClient:
    """Stub that answers from the requested path, so a verb that builds
    the wrong route cannot pass by receiving a queued reply anyway."""

    def __init__(self, handler):
        self.handler, self.calls = handler, []

    def _call(
        self,
        method,
        path,
        payload=None,
        bearer=None,
        expected_status=None,
        allow_empty_object=False,
    ):
        self.calls.append((method, path, payload, bearer))
        return self.handler(path)

    @staticmethod
    def _check_repo(repo):
        if repo.count("/") != 1 or ".." in repo:
            raise ValueError("bad repo")


class Minter:
    def token_for(self, slug, repo, perms):
        return "opaque-installation-bearer", 0


def handle(client, action):
    return WorkflowVerbs.for_action(client, Policy(), Minter(), "swu-rob", action, REPO)


class FileGetMainReads(unittest.TestCase):
    def test_main_read_matches_immutable_read_byte_for_byte(self):
        payload_bytes = b'{\n  "count": 10,\n  "generated_by": "test"\n}\n'
        blob_sha = hashlib.sha1(b"blob %d\0" % len(payload_bytes) + payload_bytes).hexdigest()
        reply = {
            "type": "file",
            "path": "scripts/linear-board/catalog/core-tools.json",
            "sha": blob_sha,
            "size": len(payload_bytes),
            "encoding": "base64",
            "content": base64.b64encode(payload_bytes).decode(),
        }
        args = {
            "repo": REPO,
            "path": "scripts/linear-board/catalog/core-tools.json",
        }
        route = f"/repos/{REPO}/contents/{args['path']}?ref="

        def handler(path):
            # Answer only the exact contents route for one of the two
            # refs under test;  any other route is a test failure.
            self.assertTrue(path.startswith(route), path)
            self.assertIn(path[len(route) :], ("main", "c" * 40))
            return dict(reply)

        main_client, sha_client = RoutingClient(handler), RoutingClient(handler)
        at_main = handle(main_client, "wf_file_get").run("wf_file_get", dict(args, ref="main"))
        at_sha = handle(sha_client, "wf_file_get").run("wf_file_get", dict(args, ref="c" * 40))
        # Each read went out on its own ref's route, exactly once.
        self.assertEqual([c[1] for c in main_client.calls], [route + "main"])
        self.assertEqual([c[1] for c in sha_client.calls], [route + "c" * 40])
        # The read at main returns exactly what the immutable read returns.
        self.assertEqual(at_main, at_sha)
        # And the returned content is the payload itself, hashing to the
        # returned sha — never another file's bytes.
        raw = base64.b64decode(at_main["content"])
        self.assertEqual(raw, payload_bytes)
        self.assertEqual(
            hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest(),
            at_main["sha"],
        )


class TreeLargeRepoReads(unittest.TestCase):
    def test_large_tree_reads_via_resolved_sha_and_returns_the_whole_tree(self):
        big_tree = [
            {
                "path": f"dir{i % 40}/file{i}.py",
                "type": "blob",
                "sha": f"{i:040x}",
            }
            for i in range(2500)
        ]
        client = Client(
            {"sha": ROOT_SHA, "tree": []},
            {"sha": ROOT_SHA, "truncated": False, "tree": big_tree},
        )
        result = handle(client, "wf_tree").run("wf_tree", {"repo": REPO, "ref": "main"})
        # The resolving read names the caller's ref; the recursive read
        # names the resolved tree SHA — never the branch ref.
        self.assertIn("/git/trees/main", client.calls[0][1])
        self.assertIn(f"/git/trees/{ROOT_SHA}?recursive=1", client.calls[1][1])
        # The whole tree, complete (AFC-1144):  every entry GitHub
        # served, with the upstream truncated flag passed through.
        self.assertEqual(result["sha"], ROOT_SHA)
        self.assertEqual(len(result["entries"]), 2500)
        self.assertFalse(result["truncated"])
        self.assertEqual(
            result["entries"][0],
            {"path": "dir0/file0.py", "type": "blob", "sha": f"{0:040x}"},
        )
        self.assertEqual(
            result["entries"][2499],
            {"path": "dir19/file2499.py", "type": "blob", "sha": f"{2499:040x}"},
        )


if __name__ == "__main__":
    unittest.main()
