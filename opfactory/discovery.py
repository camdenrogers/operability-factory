"""Read a repo and describe it: components, languages, deploy targets, CI, owners.

Everything here is detected from file contents. Nothing assumes a particular service.
"""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".terraform",
             ".pytest_cache", ".mypy_cache", "vendor", "target"}

# Never read: these may hold credentials. The LLM (milestone 3) never sees them either.
SENSITIVE_PATTERNS = [".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "*.tfvars",
                      "*.tfstate", "*.tfstate.*", "credentials*.json", "*secret*.json", ".npmrc", ".pypirc"]
SENSITIVE_ALLOW = {".env.example", ".env.sample", ".env.template"}

MAX_FILE_BYTES = 512_000

# Dependency manifest -> language. A directory holding one of these is a component.
LANGUAGE_MARKERS = {
    "requirements.txt": "python", "pyproject.toml": "python", "setup.py": "python", "Pipfile": "python",
    "package.json": "javascript", "go.mod": "go", "pom.xml": "java", "build.gradle": "java",
    "build.gradle.kts": "java", "Gemfile": "ruby", "Cargo.toml": "rust", "composer.json": "php",
}


def is_sensitive(path: Path) -> bool:
    name = path.name
    if name in SENSITIVE_ALLOW:
        return False
    return any(fnmatch.fnmatch(name, pat) for pat in SENSITIVE_PATTERNS)


@dataclass
class Component:
    path: str  # relative to the repo root, "." for the root
    language: str
    markers: list[str]
    has_dockerfile: bool


@dataclass
class DeployTarget:
    kind: str  # helm | kubernetes | compose
    path: str  # chart dir, manifest file, or compose file
    detail: str = ""


@dataclass
class RepoFacts:
    root: Path
    files: list[str]
    components: list[Component] = field(default_factory=list)
    deploy_targets: list[DeployTarget] = field(default_factory=list)
    gitops: list[str] = field(default_factory=list)  # e.g. ArgoCD Applications
    ci: str | None = None
    codeowners: list[str] = field(default_factory=list)
    readme_summary: str | None = None


class Repo:
    """Read-only view of a checked-out repo that skips build output and secret files."""

    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    def files(self) -> list[str]:
        out = []
        for p in sorted(self.root.rglob("*")):
            rel = p.relative_to(self.root)
            if any(part in SKIP_DIRS for part in rel.parts) or not p.is_file() or is_sensitive(p):
                continue
            out.append(rel.as_posix())
        return out

    def read(self, rel: str) -> str | None:
        p = self.root / rel
        if is_sensitive(p) or not p.is_file() or p.stat().st_size > MAX_FILE_BYTES:
            return None
        return p.read_text(errors="ignore")

    def exists(self, rel: str) -> bool:
        return (self.root / rel).is_file()


def discover(repo: Repo) -> RepoFacts:
    files = repo.files()
    facts = RepoFacts(root=repo.root, files=files)
    facts.components = _components(files)
    facts.deploy_targets, facts.gitops = _deploy_targets(repo, files)
    facts.ci = _ci(files)
    facts.codeowners = _codeowners(repo, files)
    facts.readme_summary = _readme_summary(repo, files)
    return facts


def _components(files: list[str]) -> list[Component]:
    by_dir: dict[str, list[str]] = {}
    for f in files:
        name = Path(f).name
        if name in LANGUAGE_MARKERS:
            by_dir.setdefault(str(Path(f).parent.as_posix()), []).append(name)
    components = []
    for d, markers in sorted(by_dir.items()):
        if any(part in {"tests", "test", "examples", "docs", "fixtures"} for part in Path(d).parts):
            continue
        languages = {LANGUAGE_MARKERS[m] for m in markers}
        dockerfile = f"{d}/Dockerfile" if d != "." else "Dockerfile"
        for lang in sorted(languages):
            components.append(Component(path=d, language=lang,
                                        markers=sorted(m for m in markers if LANGUAGE_MARKERS[m] == lang),
                                        has_dockerfile=dockerfile in files))
    return components


def _yaml_docs(text: str) -> list[dict]:
    try:
        return [d for d in yaml.safe_load_all(text) if isinstance(d, dict)]
    except yaml.YAMLError:
        return []


def _deploy_targets(repo: Repo, files: list[str]) -> tuple[list[DeployTarget], list[str]]:
    targets: list[DeployTarget] = []
    gitops: list[str] = []
    chart_dirs = [str(Path(f).parent.as_posix()) for f in files if Path(f).name == "Chart.yaml"]
    for d in chart_dirs:
        targets.append(DeployTarget("helm", d, "Helm chart"))
    for f in files:
        name = Path(f).name
        if name in {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}:
            targets.append(DeployTarget("compose", f, "Docker Compose"))
            continue
        if not f.endswith((".yaml", ".yml")) or any(f.startswith(c + "/") for c in chart_dirs):
            continue
        text = repo.read(f) or ""
        if "kind:" not in text:
            continue
        for doc in _yaml_docs(text):
            kind = doc.get("kind")
            if kind == "Application" and "argoproj.io" in str(doc.get("apiVersion", "")):
                gitops.append(f)
            elif kind in {"Deployment", "StatefulSet", "DaemonSet"}:
                targets.append(DeployTarget("kubernetes", f, f"{kind} {doc.get('metadata', {}).get('name', '')}".strip()))
    return targets, sorted(set(gitops))


def _ci(files: list[str]) -> str | None:
    if any(f.startswith(".github/workflows/") for f in files):
        return "github-actions"
    if ".gitlab-ci.yml" in files:
        return "gitlab-ci"
    if "Jenkinsfile" in files:
        return "jenkins"
    return None


def _codeowners(repo: Repo, files: list[str]) -> list[str]:
    for f in ("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS"):
        if f in files:
            owners = re.findall(r"@[\w./-]+", repo.read(f) or "")
            return sorted(set(o.lstrip("@") for o in owners))
    return []


def _readme_summary(repo: Repo, files: list[str]) -> str | None:
    readme = next((f for f in files if f.lower() in {"readme.md", "readme.rst", "readme.txt", "readme"}), None)
    if not readme:
        return None
    for para in (repo.read(readme) or "").split("\n\n"):
        text = " ".join(line.strip() for line in para.splitlines()).strip()
        if text and not text.startswith(("#", "!", "[", "<", "|", "```")):
            return re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)[:300]
    return None
