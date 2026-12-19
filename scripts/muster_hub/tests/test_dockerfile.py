"""Container hardening contract tests for `scripts/muster_hub/Dockerfile`."""

from __future__ import annotations

import pathlib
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
        self.assertIn('ENTRYPOINT ["python3", "-I", "-m", "scripts.muster_hub"]', text)
        self.assertNotIn("MUSTER_HUB_READ_TOKEN=", text)


if __name__ == "__main__":
    unittest.main()
