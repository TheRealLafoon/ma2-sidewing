"""Convenience launcher: `python run.py [--config config.json]` from anywhere."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

from seq.__main__ import main  # noqa: E402

if __name__ == "__main__":
    main()
