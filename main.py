#!/usr/bin/env python3
"""Launcher, so the tool runs without installation:

    python main.py --input input/references.txt --output output
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from ris_downloader.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
