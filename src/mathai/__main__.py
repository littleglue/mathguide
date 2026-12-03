"""Python entry point used by both ``python -m mathai`` and PyInstaller."""

from __future__ import annotations

import sys


def run() -> int:
    from .app import main

    return main()


if __name__ == "__main__":
    raise SystemExit(run())
