"""The recall child gets what hosted recall needs and nothing the agent was never given.

An agent's route is hosted recall with its seat bearer.  The stdio tools run `scripts/recall` as a child with a
filtered environment;  when the filter dropped the bearer and the seat declaration the child took the local
route and told the agent that TEI and Qdrant keys were missing.
"""

from __future__ import annotations

import subprocess
import sys
import unittest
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


if __name__ == "__main__":
    unittest.main()
