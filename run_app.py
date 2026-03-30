#!/usr/bin/env python3
"""Deprecated: use start_app.py instead."""
import sys
from pathlib import Path

_root = Path(__file__).resolve().parent
sys.path.insert(0, str(_root))
# Load start_app as module and run main
import importlib.util

spec = importlib.util.spec_from_file_location("start_app", _root / "start_app.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
if __name__ == "__main__":
    print("Note: prefer  python start_app.py\n")
    mod.main()
