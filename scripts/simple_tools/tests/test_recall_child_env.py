"""The recall child gets what hosted recall needs and nothing the agent was never given.

An agent's route is hosted recall with its seat bearer.  The stdio tools run `scripts/recall` as a child with a
filtered environment;  when the filter dropped the bearer and the seat declaration the child took the local
route and told the agent that TEI and Qdrant keys were missing.
"""

from __future__ import annotations

import subprocess
import sys
import unittest
import unittest.mock
from pathlib import Path

from simple_tools.mcp import recall_tools as RT

BEARER = "b" * 40


class RecallChildEnvTests(unittest.TestCase):
    def test_the_bearer_the_seat_and_the_hosted_write_switches_reach_the_child(self):
        env = {
            "PATH": "/usr/bin",
            "HOME": "/home/x",
            "SIMPLE_TOOLS_BEARER": BEARER,
            "AGENT_SEAT": "WISE",
            "AGENT_LAUNCH_SEAT": "WISE",
            "AGENT_TAG": "WISE",
            "SIMPLE_RECALL_REMOTE": "1",
            "SIMPLE_RECALL_REMOTE_WRITES": "1",
        }
        out = RT.child_env(env)
        for key in RT.PASS_NAMES:
            self.assertEqual(out.get(key), env[key], key)

    def test_unrelated_variables_still_stay_out(self):
        env = {
            "PATH": "/usr/bin",
            "ZULIP_API_KEY": "z",
            "GITHUB_TOKEN": "g",
            "SIMPLE_CHAT_TOKEN": "c",
            "SIMPLE_TOOLS_RECALL": "/x",
        }
        out = RT.child_env(env)
        self.assertEqual(set(out), {"PATH"})

    def test_empty_values_are_not_passed(self):
        self.assertEqual(RT.child_env({"SIMPLE_TOOLS_BEARER": "", "AGENT_SEAT": ""}), {})

    def test_the_search_child_runs_with_the_bearer_in_its_environment(self):
        seen = {}

        def runner(argv, **kwargs):
            seen["env"] = kwargs["env"]
            seen["argv"] = argv
            return subprocess.CompletedProcess(argv, 0, b'{"hits": []}', b"")

        script = Path(RT.RECALL_PATH)
        self.assertTrue(script.is_file())
        try:
            RT.run(
                ["search", "--limit=1", "--json"],
                stdin=b"",
                env={"SIMPLE_TOOLS_BEARER": BEARER, "PATH": "/usr/bin"},
                runner=runner,
            )
        except RT.RecallUnavailable:
            pass
        self.assertEqual(seen["env"].get("SIMPLE_TOOLS_BEARER"), BEARER)
        self.assertEqual(seen["argv"][0], sys.executable)


class HostedPayloadTests(unittest.TestCase):
    def _runner(self, payload, calls):
        import json

        def runner(argv, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload).encode(), b"")

        return runner

    def _env(self, **extra):
        return {"SIMPLE_TOOLS_BEARER": BEARER, **extra}

    def test_search_reads_the_hosted_payload(self):
        calls = []
        payload = {"structured": {"count": 1, "mode": "hybrid", "doc_ids": ["d1"]}, "content": [{"text": "hit one"}]}
        with unittest.mock.patch.object(RT, "find_recall", return_value=Path("/x/recall")):
            text, info = RT.search({"query": "q"}, env=self._env(), runner=self._runner(payload, calls), scan=lambda f, v: None)
        self.assertEqual(info, {"count": 1, "mode": "hybrid", "doc_ids": ["d1"]})
        self.assertIn("hit one", text)

    def test_stats_reads_the_hosted_payload(self):
        calls = []
        payload = {"structured": {"collection": "c", "status": "green", "points": 7, "by_source": {"a": 3}}, "content": []}
        with unittest.mock.patch.object(RT, "find_recall", return_value=Path("/x/recall")):
            _, info = RT.stats(env=self._env(), runner=self._runner(payload, calls))
        self.assertEqual(info["points"], 7)
        self.assertEqual(info["by_source"], {"a": 3})

    def test_remote_writes_omit_seat(self):
        calls = []
        payload = {"id": "i", "doc_id": "d", "status": "ok"}
        args = {"text": "lesson body text that is comfortably longer than forty characters", "category": "lesson"}
        with unittest.mock.patch.object(RT, "find_recall", return_value=Path("/x/recall")):
            RT.contribute(args, "WISE", env=self._env(SIMPLE_RECALL_REMOTE="1"), runner=self._runner(payload, calls), scan=lambda f, v: None)
            RT.contribute(args, "WISE", env=self._env(), runner=self._runner(payload, calls), scan=lambda f, v: None)
        self.assertFalse(any(a.startswith("--seat") for a in calls[0]))
        self.assertIn("--seat=WISE", calls[1])


if __name__ == "__main__":
    unittest.main()
