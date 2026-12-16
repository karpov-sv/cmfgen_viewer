#!/usr/bin/env python3
"""Desktop spectrum viewer; needs Tk and matplotlib (requirements-desktop.txt)."""
import sys

try:
    from cmfgen_viewer.desktop.app import main
except ImportError as exc:  # tkinter or matplotlib missing
    sys.exit(f"The desktop viewer needs Tk and matplotlib ({exc}). "
             "Install with: pip install -r requirements-desktop.txt")

if __name__ == "__main__":
    raise SystemExit(main())
