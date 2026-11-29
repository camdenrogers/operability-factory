#!/usr/bin/env python3
"""Secret scanner CLI. Logic lives in opfactory/secrets.py; this wrapper needs no install (pre-commit uses it)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from opfactory.secrets import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
