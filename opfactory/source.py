"""Get a working copy of the target repo. The original is never modified."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from . import ROOT, WORKSPACE
from .discovery import SKIP_DIRS, is_sensitive
from .models.intake import RepoSource


class SourceError(Exception):
    pass


def _ignore(directory: str, names: list[str]) -> set[str]:
    # Skip build output, VCS data and secret files: secrets never enter the factory's workspace.
    return {n for n in names if n in SKIP_DIRS or is_sensitive(Path(directory, n))}


def checkout(source: RepoSource, dest: Path) -> tuple[Path, str]:
    """Copy the repo into `dest`. Returns (path, description of the exact source)."""
    if dest.exists():
        shutil.rmtree(dest)
    if source.path:
        src = Path(source.path)
        src = src if src.is_absolute() else (ROOT / src)
        if not src.is_dir():
            raise SourceError(f"repo.path {source.path!r} is not a directory")
        shutil.copytree(src, dest, ignore=_ignore)
        return dest, f"local copy of {source.path}"

    cache = WORKSPACE / "cache" / re.sub(r"[^A-Za-z0-9]+", "-", source.url).strip("-")
    try:
        if not (cache / ".git").exists():
            cache.parent.mkdir(parents=True, exist_ok=True)
            _git("clone", "--quiet", source.url, str(cache))
        else:
            # Offline is fine if the cache already has the ref.
            _git_ok("fetch", "--quiet", "--tags", "origin", cwd=cache)
        target = "origin/HEAD"
        if source.ref:  # branch, tag or commit
            target = next((c for c in (f"origin/{source.ref}", source.ref)
                           if _git_ok("rev-parse", "--verify", "--quiet", f"{c}^{{commit}}", cwd=cache)), None)
            if target is None:
                raise SourceError(f"ref {source.ref!r} not found in {source.url}")
        _git("checkout", "--quiet", "--detach", target, cwd=cache)
        sha = _git("rev-parse", "--short=12", "HEAD", cwd=cache).strip()
    except subprocess.CalledProcessError as exc:
        raise SourceError(f"git failed for {source.url}: {(exc.stderr or '').strip()[-300:]}") from exc
    shutil.copytree(cache, dest, ignore=_ignore)
    return dest, f"{source.url} @ {sha}"


def default_branch(source: RepoSource) -> str:
    """The remote's default branch (from the clone cache), or 'main' for local copies."""
    if source.url:
        cache = WORKSPACE / "cache" / re.sub(r"[^A-Za-z0-9]+", "-", source.url).strip("-")
        try:
            ref = _git("symbolic-ref", "--short", "refs/remotes/origin/HEAD", cwd=cache).strip()
            return ref.removeprefix("origin/")
        except (subprocess.CalledProcessError, FileNotFoundError, NotADirectoryError):
            pass
    return "main"


def _git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, timeout=300).stdout


def _git_ok(*args: str, cwd: Path) -> bool:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True).returncode == 0

