"""Module entrypoint for `python -m scoreclick`."""

from __future__ import annotations

import sys

from scoreclick.cli.main import main

if __name__ == "__main__":
    sys.exit(main())
