#!/usr/bin/env python3
"""Run the Finance Tracer CLI from the project root without installing the package."""
import sys
from pathlib import Path

# Add src to path so "finance_tracer" is importable
_root = Path(__file__).resolve().parent
_src = _root / "src"
if _src.exists() and str(_src) not in sys.path:
    sys.path.insert(0, str(_src))

from finance_tracer.cli import main

if __name__ == "__main__":
    main()
