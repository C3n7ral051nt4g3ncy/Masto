"""Kept so that anything still calling the v2 entry point (masto.masto:main) works."""

from .cli import main

if __name__ == "__main__":
    main()
