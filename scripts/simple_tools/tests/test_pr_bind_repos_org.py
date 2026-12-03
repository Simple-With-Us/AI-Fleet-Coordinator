import unittest

from simple_tools import operator_registry as R


class PrBindReposCoverOrg(unittest.TestCase):
    def test_every_org_repo_is_bindable(self):
        for name in ("FleetLink", "DealDex", "Fleet-OPS", "Personal-Site", "ContactLogo",
                     "Simple-With-Us", "homebrew-tap", "congress-trading-shared", "Autorotate"):
            self.assertIn("Simple-With-Us/" + name, R.PR_BIND_REPOS)

    def test_foreign_repo_is_still_refused(self):
        self.assertNotIn("Other-Org/AI-Fleet-Coordinator", R.PR_BIND_REPOS)
        self.assertEqual(len(R.PR_BIND_REPOS), 18)
        # One spelling per repo (GitHub canonical), so one PR cannot bind twice.
        self.assertNotIn("Simple-With-Us/fleet-ops", R.PR_BIND_REPOS)


if __name__ == "__main__":
    unittest.main()
