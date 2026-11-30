"""Relay blocked_values stay in lockstep with scripts/simple_tools/secretscan.py."""

from __future__ import annotations

import ast
import re
import sys
import unittest
from pathlib import Path

from relay_common import SCRIPTS, block, config_text

sys.path.insert(0, str(SCRIPTS))
from simple_tools.secretscan import _PRIVATE_KEY_BODY, scan


def _canon(pattern: str) -> str:
    """Python raw-string vs YAML quote escaping (`\\"` vs `"`) is the same regex."""
    normalized = pattern.replace('\\"', '"').replace("\\'", "'")
    # The scanner's trailing value capture is metadata for source-expression
    # classification. Collector masking deliberately keeps the stricter raw
    # pattern, without that scanner-only classification or capture metadata.
    return re.sub(r"\(\?P<value>(\[[^\]]+\]\{[0-9]+,\})\)$", r"\1", normalized)


# Patterns that cannot be transcribed 1:1 into the collector's RE2
# blocked_values.  Each has a documented stand-in or a deliberate skip.
_DIVERGENCES = {
    _PRIVATE_KEY_BODY.pattern: "PEM body grammar uses RE2-incompatible lookahead; collector deliberately keeps stricter marker-only masking",
    r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b": "split into two RE2 alternatives",
    r"(?<![A-Za-z0-9])\d{1,5}\|[A-Za-z0-9]{36,}(?![A-Za-z0-9])": "lookarounds rewritten as (^|[^A-Za-z0-9])...([^A-Za-z0-9]|$)",
    r"(?i)\bauthorization:\s*bearer\s+(?!(?-i:[A-Z_][A-Z0-9_]*_[A-Z0-9_]*)\.?(?![A-Za-z0-9+/=._-]))[A-Za-z0-9+/=._-]{16,}": "identifier carve-out lookahead is not RE2-expressible; blocked_values keeps the stricter un-narrowed bearer row",
}


def _secretscan_raw_patterns() -> list[str]:
    src = (SCRIPTS / "simple_tools" / "secretscan.py").read_text(encoding="utf-8")
    chunk = src[src.index("_PATTERNS") : src.index("_ZULIP_SHAPED")]
    # File text, not eval: r"\b..." in the source is backslash + b, which is the pattern.
    found = re.findall(r're\.compile\(r("(?:\\.|[^"\\])*")\)', chunk)
    raw = [item[1:-1].replace('\\"', '"') for item in found]
    # Resolve the named compiled PEM grammar without executing scanner source.
    tree = ast.parse(src)

    def joined(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return joined(node.left) + joined(node.right)
        raise ValueError("nonliteral scanner pattern")

    assignments = [
        n
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "_PRIVATE_KEY_BODY" for t in n.targets)
    ]
    if len(assignments) != 1:
        raise ValueError("missing named PEM pattern")
    call = assignments[0].value
    if (
        not isinstance(call, ast.Call)
        or not isinstance(call.func, ast.Attribute)
        or not isinstance(call.func.value, ast.Name)
        or call.func.value.id != "re"
        or call.func.attr != "compile"
        or len(call.args) != 1
        or call.keywords
    ):
        raise ValueError("unexpected PEM pattern declaration")
    raw.append(joined(call.args[0]))
    return raw


def _yaml_single(quoted: str) -> str:
    """Decode a YAML single-quoted scalar (backslashes stay literal)."""
    if not (quoted.startswith("'") and quoted.endswith("'")):
        raise ValueError("expected a YAML single-quoted scalar")
    return quoted[1:-1].replace("''", "'")


def _blocked_values(cfg: str) -> list[str]:
    body = block(cfg, "redaction")
    values = []
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("- "):
            values.append(_yaml_single(stripped[2:]))
    return values


class RedactionParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = config_text()
        cls.blocked = _blocked_values(cls.cfg)

    def test_every_secretscan_regex_is_transcribed_or_documented(self) -> None:
        raw = _secretscan_raw_patterns()
        self.assertGreaterEqual(len(raw), 15)
        blocked_set = {_canon(p) for p in self.blocked}
        for pattern in raw:
            if _canon(pattern) in blocked_set:
                continue
            self.assertIn(
                pattern,
                _DIVERGENCES,
                "secretscan pattern has no blocked_values row and no documented divergence: %s"
                % pattern,
            )

    def test_named_pem_pattern_is_counted_and_divergence_is_explicit(self) -> None:
        self.assertIn(_PRIVATE_KEY_BODY.pattern, _secretscan_raw_patterns())
        self.assertIn(_PRIVATE_KEY_BODY.pattern, _DIVERGENCES)
        self.assertIn("marker-only", _DIVERGENCES[_PRIVATE_KEY_BODY.pattern])

    def test_capture_normalization_preserves_literal_matching_boundaries(self) -> None:
        raw = r"token=[A-Za-z0-9]{16,}"
        captured = r"token=(?P<value>[A-Za-z0-9]{16,})"
        self.assertEqual(_canon(captured), raw)
        self.assertNotEqual(_canon(captured.replace("16", "8")), raw)
        self.assertNotEqual(_canon(captured.replace("value", "other")), raw)
        self.assertNotEqual(_canon(captured + "suffix"), raw)
        for text in ("token=" + "a" * 16, "token=" + "a" * 15, "ordinary"):
            self.assertEqual(bool(re.search(raw, text)), bool(re.search(captured, text)))

    def test_github_and_coolify_standins_are_present(self) -> None:
        self.assertIn(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b", self.blocked)
        self.assertIn(r"\bgithub_pat_[A-Za-z0-9_]{40,}\b", self.blocked)
        self.assertIn(
            r"(^|[^A-Za-z0-9])[0-9]{1,5}\|[A-Za-z0-9]{36,}([^A-Za-z0-9]|$)",
            self.blocked,
        )

    def test_zulip_heuristic_is_not_claimed_as_a_regex(self) -> None:
        # The Zulip-shaped 32-char mixed-case token needs code, not a regex.
        # The config comment must say so, and no 32-char class is in blocked_values.
        self.assertIn("Zulip-shaped", self.cfg)
        for value in self.blocked:
            self.assertNotIn("{32}", value)

    def test_prompt_text_without_a_secret_is_not_flagged(self) -> None:
        prompt = "Summarize the quarterly report in three bullets."
        self.assertIsNone(scan(prompt))
        for value in self.blocked:
            self.assertIsNone(re.search(value, prompt), value)

    def test_a_secret_inside_a_prompt_is_flagged_by_secretscan(self) -> None:
        # Values are built at runtime so this file never holds a key-shaped literal.
        filler = "abcdefghij0123456789klmnop"
        token = "sk-" + "ant-" + filler
        text = "here is a key %s in a prompt" % token
        self.assertEqual(scan(text), "Anthropic or OpenAI key")
        matching = [v for v in self.blocked if re.search(v, text)]
        self.assertTrue(matching, "blocked_values must catch an Anthropic-shaped key")

    def test_redaction_keeps_unknown_keys_so_prompts_survive(self) -> None:
        body = block(self.cfg, "redaction")
        self.assertIn("allow_all_keys: true", body)


class SecretscanSourceTests(unittest.TestCase):
    def test_relay_imports_the_repo_copy(self) -> None:
        path = Path(scan.__code__.co_filename).resolve()
        self.assertEqual(path, (SCRIPTS / "simple_tools" / "secretscan.py").resolve())


if __name__ == "__main__":
    unittest.main()
