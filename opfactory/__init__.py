"""Operability Factory engine. Runs headless (CLI) and is driven by the UI; the UI holds no logic."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "templates"
WORKSPACE = ROOT / "workspace"  # gitignored: clones and generated output
