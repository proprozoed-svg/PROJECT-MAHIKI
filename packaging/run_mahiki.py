"""Entry script for the packaged app. PyInstaller starts from this file.

It imports the package the same way `python -m mahiki` does, so the
packaged app and the source run share one code path.
"""
import sys

from mahiki.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
