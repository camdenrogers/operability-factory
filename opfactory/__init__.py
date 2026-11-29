"""Operability Factory engine. Runs headless (CLI) and is driven by the UI; the UI holds no logic."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "templates"


def _default_workspace() -> Path:
    """Clones, runs and PR checkouts churn constantly, so they live in the machine's cache folder, never in
    the repo: synced folders (iCloud Desktop, OneDrive) create conflicted copies like "versions 2.tf"."""
    if os.environ.get("OPFACTORY_WORKSPACE"):
        return Path(os.environ["OPFACTORY_WORKSPACE"]).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "opfactory"
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "opfactory"


WORKSPACE = _default_workspace()
