"""Every Python reader of Infisical names its own client (AFC-1082).

On December 23, 2026 Infisical's edge began answering 403 (error 1010) to Python's default
client name.  The Zulip listener could not start, and Fleet Recall ran on its last good copy.

    cd scripts && python3 -m unittest fleet_rag.tests.test_infisical_client_name -v
"""
from __future__ import annotations

import ast
import pathlib
import re
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from fleet_rag import core, infisical_settings

SCRIPTS = pathlib.Path(__file__).resolve().parents[2]

# A file is a reader when it names Infisical's host, one of its API paths, or a setting that
# moves the host.  So a reader whose address comes from configuration is checked too.
READER = re.compile(
    r"app\.infisical\.com|INFISICAL_API|INFISICAL_DOMAIN|FLEET_SECRETS_API"
    r"|/v\d/service-token|/v\d/secrets"
)

# Requests in a reader's file that do not name a client where they are built, and why each is
# right.  An entry that no longer matches a request fails the test, so this list cannot go stale.
OTHER_SERVICE = {
    "fleet_rag/core.py:embedder_healthy",
    "fleet_rag/core.py:rerank_healthy",
    "fleet_rag/core.py:healthz",
    "linear-board/board:_bearer_transport",
    "linear-board/board:_remote_post",
    "linear_project_linkifiers.py:fetch_projects_with_stats",
    "mac-resource-watch.py:fire_webhook",
    "simple_tools/operator_github_client.py:execute",
    "simple_tools/peer_actions.py:_google_access_token",
    "simple_tools/peer_actions.py:append",
}
# A helper that sends the headers it is given, and the function that names the client for Infisical.
NAMED_BY_CALLER = {
    "linear_project_linkifiers.py:_default_http": "_infisical_get",
    "simple_tools/operator_linear.py:_default_http": "_infisical_get",
}


class _Answer:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, limit=None):
        return b"{}"


def _is_test(path: pathlib.Path) -> bool:
    return path.name.startswith(("test_", "test-")) or any(p.endswith("tests") for p in path.parts)


def _python_files(root: pathlib.Path):
    """Every non-test Python source:  .py files, and scripts with no suffix and a python first line."""
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if _is_test(relative) or "node_modules" in relative.parts or not path.is_file():
            continue
        if path.suffix == ".py":
            yield relative.as_posix(), path.read_text(encoding="utf-8", errors="replace")
        elif not path.suffix:
            with path.open("rb") as handle:
                first = handle.readline(200)
            if first.startswith(b"#!") and b"python" in first:
                yield relative.as_posix(), path.read_text(encoding="utf-8", errors="replace")


def _names_client(node: ast.AST) -> bool:
    return any(
        isinstance(part, ast.Constant)
        and isinstance(part.value, str)
        and part.value.lower() == "user-agent"
        for part in ast.walk(node)
    )


def _is_request(call: ast.Call) -> bool:
    """A urllib Request, or a urlopen handed an address instead of a Request built elsewhere."""
    name = ast.unparse(call.func).split(".")[-1]
    if name == "Request":
        return True
    return name == "urlopen" and bool(call.args) and not isinstance(call.args[0], ast.Name | ast.Call)


def unnamed_requests(source: str) -> list[str]:
    """The function of each request that no enclosing function gives a client name."""
    tree = ast.parse(source)
    found = []

    def visit(node: ast.AST, owners: tuple[ast.AST, ...]) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            owners = (*owners, node)
        if isinstance(node, ast.Call) and _is_request(node):
            if not any(_names_client(owner) for owner in owners or (node,)):
                found.append(owners[-1].name if owners else "<module>")
        for child in ast.iter_child_nodes(node):
            visit(child, owners)

    visit(tree, ())
    return found


def unnamed_readers(root: pathlib.Path) -> list[str]:
    """`file:function` for every unnamed request in a file that reads Infisical.

    A reader that cannot be parsed is reported as a violation (`file:<unparseable>`)
    instead of raising out of the sweep, so one malformed file cannot stop the
    remaining readers from being checked.
    """
    out = []
    for name, source in _python_files(root):
        if not READER.search(source):
            continue
        try:
            functions = unnamed_requests(source)
        except (SyntaxError, ValueError):
            out.append(name + ":<unparseable>")
            continue
        out.extend(name + ":" + function for function in functions)
    return out


class ClientNameTests(unittest.TestCase):
    def _sent(self, call) -> str:
        seen = []

        def answer(request, *args, **kwargs):
            seen.append(request)
            return _Answer()

        with mock.patch("urllib.request.urlopen", answer), mock.patch(
            "fleet_infisical._opener", side_effect=lambda: SimpleNamespace(open=answer)
        ):
            call()
        return seen[0].get_header("User-agent") or ""

    def test_the_settings_loader_names_itself(self):
        settings = infisical_settings.InfisicalSettings(
            project_id="proj-test", environment="prod", managed_keys=("A",)
        )
        sent = self._sent(lambda: settings._request("GET", "/api/v2/service-token"))
        self.assertEqual(sent, infisical_settings.USER_AGENT)

    def test_the_shared_helper_names_itself_and_a_caller_can_name_its_own(self):
        self.assertEqual(self._sent(lambda: core.http_json("https://x.test/a")), core.USER_AGENT)
        own = self._sent(lambda: core.http_json("https://x.test/a", headers={"User-Agent": "mine/1"}))
        self.assertEqual(own, "mine/1")

    def test_no_reader_in_the_repo_sends_the_default_name(self):
        allowed = OTHER_SERVICE | set(NAMED_BY_CALLER)
        found = set(unnamed_readers(SCRIPTS))
        self.assertEqual(found - allowed, set(), "name a client on these requests")
        self.assertEqual(allowed - found, set(), "these entries match no request now;  drop them")

    def test_each_helper_that_forwards_headers_is_given_a_client_name(self):
        for helper, caller in NAMED_BY_CALLER.items():
            tree = ast.parse((SCRIPTS / helper.split(":")[0]).read_text(encoding="utf-8"))
            callers = [
                node
                for node in ast.walk(tree)
                if isinstance(node, ast.FunctionDef) and node.name == caller
            ]
            self.assertEqual([_names_client(node) for node in callers], [True], helper)

    def test_a_name_on_one_request_does_not_cover_another(self):
        source = (
            "BASE = 'https://app.infisical.com'\n"
            "def other():\n"
            "    return urllib.request.Request('https://x.test', headers={'User-Agent': 'a/1'})\n"
            "def read():\n"
            "    return urllib.request.Request(BASE + '/api/v2/service-token')\n"
        )
        self.assertEqual(unnamed_requests(source), ["read"])

    def test_an_unparseable_reader_is_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            (root / "broken.py").write_text(
                "BASE = 'https://app.infisical.com'\ndef broken(:\n",
                encoding="utf-8",
            )
            (root / "good.py").write_text(
                "def read():\n    return Request('https://app.infisical.com/api/v3/secrets/raw')\n",
                encoding="utf-8",
            )
            self.assertEqual(
                unnamed_readers(root), ["broken.py:<unparseable>", "good.py:read"]
            )

    def test_a_reader_with_a_configured_address_is_still_a_reader(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            (root / "configured.py").write_text(
                "def read(base):\n    return urllib.request.urlopen(f'{base}/api/v3/secrets/raw')\n",
                encoding="utf-8",
            )
            (root / "tool").write_text(
                "#!/usr/bin/env python3\n"
                "def read():\n    return Request(os.environ['INFISICAL_API_BASE'])\n",
                encoding="utf-8",
            )
            (root / "unrelated.py").write_text("Request('https://x.test')\n", encoding="utf-8")
            self.assertEqual(unnamed_readers(root), ["configured.py:read", "tool:read"])


if __name__ == "__main__":
    unittest.main()
