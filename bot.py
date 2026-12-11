"""Botnext-friendly root entry point.

The application package uses a src/ layout. Botnext's ZIP scanner expects a
Python start file at the archive root, so this shim adds src/ to sys.path and
delegates to the canonical package entry point.
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
SOURCE_DIR = PROJECT_ROOT / "src"

if str(SOURCE_DIR) not in sys.path:
    sys.path.insert(0, str(SOURCE_DIR))

from missav.__main__ import main  # noqa: E402


if __name__ == "__main__":
    main()
