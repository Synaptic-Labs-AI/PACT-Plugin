"""Make the project root importable when this suite runs from a fixture copy. Appended, never
inserted first: the workspace must not shadow an installed module such as pytest."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))
