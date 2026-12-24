"""Every Python reader of Infisical names its own client (AFC-1082).

On December 23, 2026 Infisical's edge began answering 403 (error 1010) to Python's default
client name.  The Zulip listener could not start, and Fleet Recall ran on its last good copy.

    cd scripts && python3 -m unittest fleet_rag.tests.test_infisical_client_name -v
"""
from __future__ import annotations

import pathlib
import unittest
from types import SimpleNamespace
from unittest import mock

from fleet_rag import core, infisical_settings

SCRIPTS = pathlib.Path(__file__).resolve().parents[2]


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


def unnamed_readers(root: pathlib.Path) -> list[str]:
    """Files that hold Infisical's address, build a urllib request and never set a client name."""
    out = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if _is_test(relative) or "node_modules" in relative.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if "https://app.infisical.com" in text and "urllib.request.Request(" in text:
            if '"User-Agent"' not in text:
                out.append(str(relative))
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
        self.assertEqual(unnamed_readers(SCRIPTS), [])


if __name__ == "__main__":
    unittest.main()
