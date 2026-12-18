"""Paged lists are bounded at8MiB, exact immutable recursive trees at2MiB, other reads at1MiB.

GitHub's raw pull request objects run 20 to 25 KB each, so a page of 50 is 1.0 to 1.3 MB while the
relay returns about 400 bytes per row.  The 1 MiB bound refused such pages (BotFleet page 11 at
per_page 50, 1,257,416 bytes raw) as "unreadable", which broke lane retire and prune on the server.
"""

import json
import unittest

from git_relay.github_client import (
    MAX_BLOB_BODY,
    MAX_BODY,
    MAX_PAGE_BODY,
    MAX_RECURSIVE_TREE_BODY,
    GitHubClient,
    RelayGitHubError,
    response_limit,
)
from git_relay.workflow_verbs import MAX_FILE_RAW, WorkflowVerbs

from .test_workflow_verbs import REPO, SHA, Policy


class Reply:
    status = 200

    def __init__(self, data):
        self._data = data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, amount=None):
        return self._data if amount is None else self._data[:amount]


def client_for(data, seen=None):
    def opener(request, timeout=None):
        if seen is not None:
            seen.append((request.get_method(), request.full_url))
        return Reply(data)

    return GitHubClient("token", opener=opener)


def big_list(rows, each):
    return json.dumps([{"id": i, "body": "x" * each} for i in range(rows)]).encode()


class ResponseLimit(unittest.TestCase):
    def test_only_a_get_with_per_page_in_its_query_gets_the_page_bound(self):
        paged = [
            "/repos/o/r/pulls?state=all&per_page=50&page=11",
            "/repos/o/r/issues/5/comments?per_page=30",
            "/repos/o/r/pulls?page=2&per_page=",
        ]
        for path in paged:
            self.assertEqual(response_limit("GET", path), MAX_PAGE_BODY, path)
        plain = [
            "/repos/o/r/pulls/5",
            "/repos/o/r/contents/dir%2Fper_page=1?ref=main",
            "/repos/o/r/contents/per_page=1",
            "/repos/o/r/pulls?xper_page=1",
            "/repos/o/r/pulls?per_page_x=1",
            "/repos/o/r/pulls",
        ]
        small_compares = [
            "/repos/o/r/compare/main...feature?per_page=50&page=2",
            "/repos/o/r/compare/main...feature?per_page=1&page=1&x=1",
            "/repos/o/r/compare/main...feature?per_page=&page=1",
            "/repos/o/r/compare/main...feature?per_page=51&page=1",
            "/repos/o/r/compare/main...feature?per_page=1&page=1&page=1",
            "/repos/o/r/compare/main..feature?per_page=1&page=1",
            "/repos/o/r/compare/main...feature/extra?per_page=1&page=1",
            "/repos/Simple-With-Us/AI-Fleet-Coordinator/compare/a%2Fb...c?per_page=1&page=2",
        ]
        for path in plain + small_compares:
            self.assertEqual(response_limit("GET", path), MAX_BODY, path)
        for path in small_compares:
            self.assertEqual(response_limit("GET", path, compare_read=True), MAX_BODY, path)
        for method in ("POST", "PATCH", "PUT", "DELETE"):
            self.assertEqual(response_limit(method, "/repos/o/r/pulls?per_page=50"), MAX_BODY)


class RecursiveTreeBound(unittest.TestCase):
    def test_only_exact_immutable_recursive_tree_get_gets_two_mib(self):
        route = "/repos/o/r/git/trees/" + "a" * 40
        self.assertEqual(response_limit("GET", route + "?recursive=1"), MAX_RECURSIVE_TREE_BODY)
        for path in [
            route,
            route + "?recursive=0",
            route + "?recursive=1&x=1",
            route + "?recursive=1#x",
            route + "?recursive=1&recursive=1",
            route + "/x?recursive=1",
            route.replace("a" * 40, "main") + "?recursive=1",
            route.replace("a" * 40, "a" * 39) + "?recursive=1",
            "/repos/o/r/compare/main...feature?recursive=1",
        ]:
            self.assertEqual(response_limit("GET", path), MAX_BODY, path)
        for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD"):
            self.assertEqual(response_limit(method, route + "?recursive=1"), MAX_BODY)
        self.assertEqual(MAX_BODY, 1024 * 1024)
        self.assertEqual(MAX_RECURSIVE_TREE_BODY, 2 * 1024 * 1024)

    def test_real_client_accepts_bounded_tree_and_refuses_overflow(self):
        route = "/repos/o/r/git/trees/" + "a" * 40 + "?recursive=1"
        body = json.dumps({"padding": "x" * (MAX_BODY + 1000)}).encode()
        self.assertEqual(len(client_for(body)._call("GET", route)["padding"]), MAX_BODY + 1000)
        for path, size in [
            (route, MAX_RECURSIVE_TREE_BODY + 1),
            (route.split("?")[0], MAX_BODY + 1),
            ("/repos/o/r/compare/a...b", MAX_PAGE_BODY + 1),
        ]:
            with self.subTest(path=path), self.assertRaises(RelayGitHubError) as caught:
                client_for(b" " * size)._call("GET", path)
            self.assertEqual(caught.exception.code, "response_too_large")


class PagedRead(unittest.TestCase):
    def test_a_paged_get_over_1_mib_is_read(self):
        data = big_list(50, 24000)
        self.assertGreater(len(data), MAX_BODY)
        value = client_for(data)._call("GET", "/repos/o/r/pulls?state=all&per_page=50&page=11")
        self.assertEqual(len(value), 50)

    def test_the_same_bytes_without_paging_are_still_refused(self):
        data = big_list(50, 24000)
        with self.assertRaises(RelayGitHubError) as caught:
            client_for(data)._call("GET", "/repos/o/r/pulls/5")
        self.assertEqual(caught.exception.code, "response_too_large")
        self.assertIn("1 MiB", caught.exception.message)

    def test_compare_first_page_uses_page_bound_but_later_pages_keep_small_bound(self):
        first_page = "/repos/o/r/compare/main...feature?per_page=50&page=1"
        unpaged = "/repos/o/r/compare/main...feature"
        self.assertEqual(response_limit("GET", first_page, compare_read=True), MAX_PAGE_BODY)
        self.assertEqual(response_limit("GET", unpaged, compare_read=True), MAX_PAGE_BODY)
        self.assertEqual(response_limit("GET", unpaged), MAX_BODY)
        data = big_list(50, 24000)
        self.assertGreater(len(data), MAX_BODY)
        self.assertEqual(len(client_for(data)._call("GET", first_page, compare_read=True)), 50)
        with self.assertRaises(RelayGitHubError) as caught:
            client_for(data)._call(
                "GET", "/repos/o/r/compare/main...feature?per_page=50&page=2", compare_read=True
            )
        self.assertEqual(caught.exception.code, "response_too_large")
        self.assertIn("1 MiB", caught.exception.message)

    def test_a_write_with_per_page_in_its_path_keeps_the_small_bound(self):
        with self.assertRaises(RelayGitHubError) as caught:
            client_for(big_list(50, 24000))._call("POST", "/repos/o/r/issues?per_page=1", {})
        self.assertEqual(caught.exception.code, "response_too_large")

    def test_a_paged_get_over_the_page_bound_is_refused_and_says_so(self):
        data = big_list(9, 1024 * 1024)
        self.assertGreater(len(data), MAX_PAGE_BODY)
        with self.assertRaises(RelayGitHubError) as caught:
            client_for(data)._call("GET", "/repos/o/r/pulls?per_page=50")
        self.assertEqual(caught.exception.code, "response_too_large")
        self.assertEqual(caught.exception.status, 0)
        self.assertIn("8 MiB", caught.exception.message)


class PrListPageEndToEnd(unittest.TestCase):
    def rows(self, count, body_size):
        return [
            {
                "number": 600 + i,
                "state": "closed",
                "draft": False,
                "merged_at": "2026-10-01T00:00:00Z" if i % 2 else None,
                "head": {"ref": f"claude/topic-{i}", "sha": SHA},
                "base": {"ref": "main", "sha": "b" * 40},
                "title": "not returned",
                "body": "x" * body_size,
            }
            for i in range(count)
        ]

    def test_a_page_of_50_pull_requests_over_1_mib_raw_comes_back_as_slim_rows(self):
        data = json.dumps(self.rows(50, 24000)).encode()
        self.assertGreater(len(data), MAX_BODY)
        seen = []
        handle = WorkflowVerbs(
            client_for(data, seen), Policy(), "swu-wise", "own", "swu-wise", "wf_pr_list_page", REPO
        )
        out = handle.run(
            "wf_pr_list_page", {"repo": REPO, "state": "all", "page": 11, "per_page": 50}
        )
        self.assertEqual(len(out["pulls"]), 50)
        self.assertTrue(out["has_more"])
        self.assertEqual(out["page"], 11)
        self.assertEqual(
            sorted(out["pulls"][1]),
            [
                "base_ref",
                "base_sha",
                "draft",
                "head_ref",
                "head_sha",
                "merged_at",
                "number",
                "state",
            ],
        )
        self.assertEqual(out["pulls"][1]["merged_at"], "2026-10-01T00:00:00Z")
        self.assertIsNone(out["pulls"][0]["merged_at"])
        self.assertLess(len(json.dumps(out)), MAX_BODY // 20)
        self.assertEqual(len(seen), 1)
        self.assertIn("per_page=50&page=11", seen[0][1])


class ComparePageProviderBound(unittest.TestCase):
    def test_large_provider_first_page_keeps_exact_commit_page_and_drops_files(self):
        base, head = "a" * 40, "b" * 40
        body = json.dumps(
            {
                "status": "diverged",
                "base_commit": {"sha": base},
                "merge_base_commit": {"sha": "c" * 40},
                "ahead_by": 6,
                "behind_by": 3,
                "total_commits": 6,
                "commits": [
                    {
                        "sha": f"{i:040x}",
                        "parents": [{"sha": base}],
                        "commit": {"message": "x" * 100},
                    }
                    for i in range(4)
                ],
                "files": [
                    {"filename": f"src/{i}.py", "status": "modified", "patch": "x" * 5000}
                    for i in range(300)
                ],
            }
        ).encode()
        self.assertGreater(len(body), MAX_BODY)
        self.assertLess(len(body), MAX_PAGE_BODY)
        seen = []
        client = client_for(body, seen)
        result = WorkflowVerbs(
            client, Policy(), "swu-wise", "own", "swu-wise", "wf_compare_commits_page", REPO
        ).run(
            "wf_compare_commits_page",
            {
                "repo": REPO,
                "base_sha": base,
                "head_sha": head,
                "page": 1,
                "per_page": 4,
            },
        )
        self.assertEqual(result["base_sha"], base)
        self.assertEqual(result["head_sha"], head)
        self.assertEqual(result["status"], "diverged")
        self.assertEqual([row["sha"] for row in result["commits"]], [f"{i:040x}" for i in range(4)])
        self.assertTrue(result["has_more"])
        self.assertNotIn("files", result)
        self.assertNotIn("patch", json.dumps(result))
        self.assertEqual(len(seen), 1)
        self.assertIn("per_page=4&page=1", seen[0][1])

    def test_first_page_over_existing_page_bound_is_precisely_refused(self):
        body = b"{" + b" " * MAX_PAGE_BODY + b"}"
        route = "/repos/o/r/compare/" + "a" * 40 + "..." + "b" * 40 + "?per_page=4&page=1"
        with self.assertRaises(RelayGitHubError) as caught:
            client_for(body)._call("GET", route, compare_read=True)
        self.assertEqual(caught.exception.code, "response_too_large")
        self.assertIn("8 MiB", caught.exception.message)


if __name__ == "__main__":
    unittest.main()


class BlobBodyBound(unittest.TestCase):
    def test_pinned_git_blob_gets_the_blob_bound(self):
        sha = "a" * 40
        self.assertEqual(response_limit("GET", f"/repos/o/r/git/blobs/{sha}"), MAX_BLOB_BODY)
        # Only an exact queryless 40-hex blob route:  lookalikes keep the plain bound.
        self.assertEqual(response_limit("GET", f"/repos/o/r/git/blobs/{sha}?x=1"), MAX_BODY)
        self.assertEqual(response_limit("GET", "/repos/o/r/git/blobs/not-a-sha"), MAX_BODY)
        self.assertEqual(response_limit("POST", f"/repos/o/r/git/blobs/{sha}"), MAX_BODY)

    def test_blob_bound_covers_max_file_raw_base64(self):
        # MAX_BLOB_BODY exists so a MAX_FILE_RAW base survives base64 plus envelope.
        self.assertGreaterEqual(MAX_BLOB_BODY, 4 * ((MAX_FILE_RAW + 2) // 3) + 4096)
