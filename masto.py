#!/usr/bin/env python3
# Tool name : Masto
# Author    : C3n7ral051nt4g3ncy (@OSINT_Tactical)
"""Run Masto from a clone, without installing it:  python3 masto.py -u Gargron"""

try:
    from masto.cli import main  # the masto/ folder next to this file
except ModuleNotFoundError as error:
    raise SystemExit(
        f"Missing Python package: {error.name}\n"
        "Install what Masto needs with:  python3 -m pip install -r requirements.txt"
    ) from None

if __name__ == "__main__":
    main()
