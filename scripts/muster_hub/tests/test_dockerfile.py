"""Container hardening contract tests for `scripts/muster_hub/Dockerfile`."""

from __future__ import annotations

import pathlib
import subprocess
import sys
import unittest


class HubDockerfileTests(unittest.TestCase):
    def test_dockerfile_is_hardened_non_root_and_secret_free(self) -> None:
        dockerfile = pathlib.Path(__file__).resolve().parents[1] / "Dockerfile"
        text = dockerfile.read_text(encoding="utf-8")
        self.assertIn("USER 65532:65532", text)
        self.assertIn("PYTHONUNBUFFERED=1", text)
        self.assertIn("PYTHONDONTWRITEBYTECODE=1", text)
        self.assertIn("HEALTHCHECK", text)
        self.assertIn("/healthz", text)
        self.assertIn(
            'ENTRYPOINT ["python3", "-I", "-u", "-B", "/app/scripts/muster_hub/__main__.py"]', text
        )
        self.assertNotIn("MUSTER_HUB_READ_TOKEN=", text)

    def test_isolated_entrypoint_does_not_depend_on_the_working_directory(self) -> None:
        entrypoint = pathlib.Path(__file__).resolve().parents[1] / "__main__.py"
        result = subprocess.run(
            [sys.executable, "-I", "-u", "-B", str(entrypoint), "--help"],
            cwd="/",
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("Create and migrate the hub database", result.stdout)


if __name__ == "__main__":
    unittest.main()
