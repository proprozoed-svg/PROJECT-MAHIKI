"""Entry script for the packaged desktop app. PyInstaller starts from this file."""
import sys

from mahiki_desktop.app import main

if __name__ == "__main__":
    sys.exit(main(sys.argv))
