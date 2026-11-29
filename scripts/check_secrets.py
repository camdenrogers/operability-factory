#!/usr/bin/env python3
"""Fail if any secret could be committed, published or sent in a PR.

Two kinds of check:
  1. Known values: every secret in .env (keys containing TOKEN, KEY, SECRET or PASSWORD),
     plus its base64 form and the base64 "user:secret" form used by HTTP Basic auth
     (Grafana Cloud's OTLP header, for example).
  2. Known shapes: token patterns for Grafana, Anthropic, GitHub and private keys,
     so a secret is caught even on a machine (or CI runner) without this .env.

Findings report the file, line and *which* secret or pattern matched, never the value.

Usage:
  check_secrets.py --staged        # files staged for commit (used by the pre-commit hook)
  check_secrets.py --repo          # every tracked or untracked, non-ignored file
  check_secrets.py PATH [PATH...]  # specific files or directories (e.g. generated output)
"""
from __future__ import annotations

import argparse
import base64
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECRET_KEY_HINTS = ("TOKEN", "KEY", "SECRET", "PASSWORD")
MIN_SECRET_LEN = 8  # shorter values would match by accident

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


def load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        values[key.strip()] = value.strip().strip("'\"")
    return values


def needles_from_env(env: dict[str, str]) -> dict[str, str]:
    """Map each searchable string to a label naming the secret it came from."""
    secrets = {k: v for k, v in env.items()
               if any(h in k.upper() for h in SECRET_KEY_HINTS) and len(v) >= MIN_SECRET_LEN}
    needles: dict[str, str] = {}
    for key, value in secrets.items():
        needles[value] = key
        needles[base64.b64encode(value.encode()).decode()] = f"{key} (base64)"
        for other in env.values():  # e.g. base64("<instance id>:<token>")
            if other and other != value:
                pair = base64.b64encode(f"{other}:{value}".encode()).decode()
                needles[pair] = f"{key} (base64 user:token)"
    return needles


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


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def staged_files() -> dict[str, str]:
    names = _git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split("\0")
    out = {}
    for name in filter(None, names):
        # Scan what is staged, not the working copy, which may differ.
        out[name] = subprocess.run(["git", "show", f":{name}"], cwd=ROOT, capture_output=True).stdout.decode(errors="ignore")
    return out


def repo_files() -> dict[str, str]:
    names = _git("ls-files", "--cached", "--others", "--exclude-standard", "-z").split("\0")
    return {n: (ROOT / n).read_text(errors="ignore") for n in filter(None, names) if (ROOT / n).is_file()}


def path_files(paths: list[str]) -> dict[str, str]:
    out = {}
    for p in map(Path, paths):
        if not p.exists():
            raise SystemExit(f"check_secrets: no such path: {p}")
        files = [f for f in p.rglob("*") if f.is_file()] if p.is_dir() else [p]
        for f in files:
            out[str(f)] = f.read_text(errors="ignore")
    return out


def check(files: dict[str, str], needles: dict[str, str]) -> list[str]:
    problems = []
    for name, text in files.items():
        if Path(name).name in SKIP_NAMES:
            problems.append(f"{name}: a .env file must never be committed or published")
            continue
        for lineno, what in scan_text(text, needles):
            problems.append(f"{name}:{lineno}: looks like a secret ({what})")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true")
    mode.add_argument("--repo", action="store_true")
    mode.add_argument("paths", nargs="*", default=[])
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    args = parser.parse_args(argv)

    needles = needles_from_env(load_env(Path(args.env_file)))
    files = staged_files() if args.staged else repo_files() if args.repo else path_files(args.paths)
    problems = check(files, needles)
    for p in problems:
        print(p, file=sys.stderr)
    if problems:
        print(f"\nRefusing: {len(problems)} possible secret(s). Values are not shown.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
