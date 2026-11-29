"""Shared wrappers for the external tools the factory validates with."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from . import WORKSPACE


class ToolError(Exception):
    """A required tool is missing or failed. The message is shown to the user."""


def terraform(args: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    exe = shutil.which("terraform")
    if not exe:
        raise ToolError("terraform is not installed or not on PATH; generated Terraform can't be validated.")
    cache = WORKSPACE / ".terraform-plugins"
    cache.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "TF_PLUGIN_CACHE_DIR": str(cache), "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    result = subprocess.run([exe, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    if check and result.returncode != 0:
        raise ToolError(f"terraform {args[0]} failed: {last_lines(result.stderr or result.stdout)}")
    return result


def last_lines(text: str, n: int = 6) -> str:
    return " | ".join(line for line in text.strip().splitlines()[-n:] if line.strip())
