import unittest

from git_relay.workflow_verbs import Refused, _path


class PathBrackets(unittest.TestCase):
    """Bracketed dynamic-route segments are legitimate GitHub paths.

    Next.js [domain] and [slug] routes (and their SvelteKit kin) carry
    square brackets in real file paths.  The relay path validator refused
    them outright, so no bracketed file could be read or written through
    the relay (the ContactLogo bundle publish block, 2026-12-14).  The
    brackets are accepted now.  Every structural guard stays in force:
    no leading slash, no empty segment, no dot or dot-dot segment, and
    no character outside the accepted class.
    """

    def test_bracketed_paths_accepted(self):
        for path in (
            "web/api/logo/[domain].js",
            "apps/web/api/logo/[domain].js",
            "src/app/[slug]/page.tsx",
            "src/routes/[param]/+page.svelte",
            "a/[...rest]/b.txt",
            "docs/a+b.txt",
        ):
            self.assertEqual(_path({"path": path}), path, path)

    def test_dangerous_paths_still_refused(self):
        for path in (
            "../a",
            "/a",
            "a/../b",
            "a//b",
            "a/./b",
            "a/",
            "",
            "a b",
            "a\\b",
            "a?b",
            "a#b",
            "a:b",
            "a\nb",
            "a\x00b",
        ):
            with self.assertRaises(Refused, msg=repr(path)):
                _path({"path": path})


if __name__ == "__main__":
    unittest.main()
