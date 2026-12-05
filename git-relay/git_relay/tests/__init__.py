# File content is no longer scanned in production (secret_scan.FILE_CONTENT_SCAN_ENABLED is False).
# The scanner code is kept behind that flag, and the tests in this package that exercise it run with
# it on.  test_file_content_scan_removed.py pins the production default (off) and the behavior.
from git_relay import secret_scan as _secret_scan

_secret_scan.FILE_CONTENT_SCAN_ENABLED = True
