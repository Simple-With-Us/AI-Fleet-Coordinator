"""Test package for the Muster Hub.

Puts the package parent (scripts/) on sys.path so `import muster_hub`
works no matter which directory the runner starts from.
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_SCRIPTS_DIR = os.path.dirname(os.path.dirname(_HERE))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
