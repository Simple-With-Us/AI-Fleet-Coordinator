# Proposed exact-file review: interactive Fleet Tools scope fixture

This is a source-owner proposal for independent review, not approval, deployment, or a host override.

- Repository: `Simple-With-Us/AI-Fleet-Coordinator`
- Destination: `scripts/git-tools/test_git_remote.py`
- Whole-file SHA-256: `b55735a5bdbad49ba73675f07e8f236eac7b1e29317159b56019b19429f98d2e`
- UTF-8 byte count: 129,873
- Source: PR #3025 head `c5ff22710d8ff845010091d5a99208cd533d2d08`, with only the original two synthetic fixture strings restored. Preserve the autofix formatting.
- Pinned scanner result: `assigned secret`, offsets `(5023, 5049, 5030, 5049)` in decoded characters, at line 114.

The newly flagged value is a literal produced by the test's mocked token store and passed only to a mocked named-secret read. The assertion checks the caller's fixed project, folder, name and finite read-only policy; neither mock performs authentication. The companion restored inherited-bearer sentinel checks refusal and non-disclosure before even the mock token lookup. These are fixture text, not stored or captured credentials. The dedicated provider, loaded-value and Zulip guards remain unchanged.

Independently review the complete pending destination file, original fixture provenance, and the exact match census. Require byte parity of both scanner copies and the normal PR, CI and review gates. Deploy the reviewed scanner from merged main before submitting the identical restored fixture through the normal relay path. Changing a byte, repository, destination, match or scope invalidates the proposed admission. Do not install a host-side waiver or route around the scanner. Keep #3025 in draft until fixture restoration and fresh final-head review and required checks pass.
