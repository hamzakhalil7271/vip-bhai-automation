from __future__ import annotations

import sys
from pathlib import Path

# Make the sibling package importable when this file is run directly.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from mfm_authoring.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
