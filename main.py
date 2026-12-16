#!/usr/bin/env python3
"""Run the tool from a source checkout without installing it:

    python main.py my_references.txt --email you@example.org

After `pip install .` the same options work with the `ris-downloader` command.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from ris_downloader.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
