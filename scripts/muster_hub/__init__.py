"""Muster Hub: the owner-only relay for the Muster iPhone/iPad companion.

The hub stores and relays sealed, opaque blobs between paired devices,
the Mac publisher and the server executor.  It never parses blob
contents, never verifies the signatures inside them and never holds
plaintext readings; consumers do all interpretation.  See README.md
beside this package and docs/muster-ios/design.md in the repository.
"""

__version__ = "0.1.0"
