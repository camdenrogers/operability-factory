"""Keep secrets out of commits, generated files, logs and PRs.

Two kinds of check:
  1. Known values: every secret in .env (keys containing TOKEN, KEY, SECRET or PASSWORD),
     plus its base64 form and the base64 "user:secret" form used by HTTP Basic auth
     (Grafana Cloud's OTLP header, for example).
  2. Known shapes: token patterns for Grafana, Anthropic, GitHub and private keys,
     so a secret is caught even on a machine (or CI runner) without this .env.

Findings report the file, line and *which* secret or pattern matched, never the value.
The pipeline also uses `redact()` on everything it logs.

CLI (scripts/check_secrets.py):
  --staged        files staged for commit (pre-commit hook)
  --repo          every tracked or untracked, non-ignored file
  PATH [PATH...]  specific files or directories (e.g. generated output)
"""
from __future__ import annotations

import argparse
import base64
import os
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
SECRET_KEY_HINTS = ("TOKEN", "KEY", "SECRET", "PASSWORD")
MIN_SECRET_LEN = 8  # shorter values would match by accident
ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*[=:]\s*(.*)$")

PATTERNS = {
    "Grafana Cloud access policy token": re.compile(r"glc_[A-Za-z0-9+/=_-]{20,}"),
    "Grafana service account token": re.compile(r"glsa_[A-Za-z0-9]{20,}_[A-Fa-f0-9]{8}"),
    "Anthropic API key": re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    "GitHub token": re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"),
    "Private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "HTTP Basic credentials": re.compile(r"Authorization[\"']?\s*[:=]\s*[\"']?Basic(%20|\s)+[A-Za-z0-9+/]{16,}={0,2}"),
}

# Files that hold secrets on purpose and are gitignored.
SKIP_NAMES = {".env"}


def is_secret_name(key: str) -> bool:
    return any(h in key.upper() for h in SECRET_KEY_HINTS)


def load_env(path: Path = ENV_FILE) -> dict[str, str]:
    """Parse a .env file. Values are returned to the caller and never printed here."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        # Accept KEY=value, KEY: value and `export KEY=value`. Keys can't contain ':' or '=',
        # so the first separator after the key is the real one (URLs in values are safe).
        m = ENV_LINE.match(line)
        if m:
            values[m.group(1)] = m.group(2).strip().strip("'\"")
    return values


def get_setting(name: str) -> str | None:
    """A setting from the process environment, falling back to .env."""
    return os.environ.get(name) or load_env().get(name)


def needles_from_env(env: dict[str, str]) -> dict[str, str]:
    """Map each searchable string to a label naming the secret it came from."""
    secrets = {k: v for k, v in env.items() if is_secret_name(k) and len(v) >= MIN_SECRET_LEN}
    needles: dict[str, str] = {}
    for key, value in secrets.items():
        needles[value] = key
        needles[base64.b64encode(value.encode()).decode()] = f"{key} (base64)"
        for other in env.values():  # e.g. base64("<instance id>:<token>")
            if other and other != value:
                pair = base64.b64encode(f"{other}:{value}".encode()).decode()
                needles[pair] = f"{key} (base64 user:token)"
    return needles


@lru_cache(maxsize=1)
def _default_needles() -> dict[str, str]:
    env = load_env()
    env.update({k: v for k, v in os.environ.items() if is_secret_name(k)})
    return needles_from_env(env)


def redact(text: str, needles: dict[str, str] | None = None) -> str:
    """Replace any known secret value or token-shaped string with a placeholder."""
    for needle, label in (needles if needles is not None else _default_needles()).items():
        text = text.replace(needle, f"[REDACTED {label.split(' ')[0]}]")
    for label, pattern in PATTERNS.items():
        text = pattern.sub(f"[REDACTED {label}]", text)
    return text


def scan_text(text: str, needles: dict[str, str]) -> list[tuple[int, str]]:
    findings = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for needle, label in needles.items():
            if needle in line:
                findings.append((lineno, f"value of {label}"))
        for label, pattern in PATTERNS.items():
            if pattern.search(line):
                findings.append((lineno, label))
    return findings


def check(files: dict[str, str], needles: dict[str, str] | None = None) -> list[str]:
    """Return one problem per finding. `files` maps a display name to its text."""
    needles = _default_needles() if needles is None else needles
    problems = []
    for name, text in files.items():
        if Path(name).name in SKIP_NAMES:
            problems.append(f"{name}: a .env file must never be committed or published")
            continue
        for lineno, what in scan_text(text, needles):
            problems.append(f"{name}:{lineno}: looks like a secret ({what})")
    return problems


def check_dir(root: Path, needles: dict[str, str] | None = None) -> list[str]:
    files = {str(p.relative_to(root)): p.read_text(errors="ignore")
             for p in sorted(root.rglob("*")) if p.is_file() and ".git" not in p.parts}
    return check(files, needles)


# --- CLI ----------------------------------------------------------------------------------

def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def _staged_files() -> dict[str, str]:
    names = _git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split("\0")
    out = {}
    for name in filter(None, names):
        # Scan what is staged, not the working copy, which may differ.
        out[name] = subprocess.run(["git", "show", f":{name}"], cwd=ROOT, capture_output=True).stdout.decode(errors="ignore")
    return out


def _repo_files() -> dict[str, str]:
    names = _git("ls-files", "--cached", "--others", "--exclude-standard", "-z").split("\0")
    return {n: (ROOT / n).read_text(errors="ignore") for n in filter(None, names) if (ROOT / n).is_file()}


def _path_files(paths: list[str]) -> dict[str, str]:
    out = {}
    for p in map(Path, paths):
        if not p.exists():
            raise SystemExit(f"check_secrets: no such path: {p}")
        files = [f for f in p.rglob("*") if f.is_file()] if p.is_dir() else [p]
        for f in files:
            out[str(f)] = f.read_text(errors="ignore")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true")
    mode.add_argument("--repo", action="store_true")
    mode.add_argument("paths", nargs="*", default=[])
    parser.add_argument("--env-file", default=str(ENV_FILE))
    args = parser.parse_args(argv)

    needles = needles_from_env(load_env(Path(args.env_file)))
    files = _staged_files() if args.staged else _repo_files() if args.repo else _path_files(args.paths)
    problems = check(files, needles)
    for p in problems:
        print(p, file=sys.stderr)
    if problems:
        print(f"\nRefusing: {len(problems)} possible secret(s). Values are not shown.", file=sys.stderr)
        return 1
    return 0
