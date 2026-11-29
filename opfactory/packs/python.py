"""Python language pack: zero-code OpenTelemetry via `opentelemetry-instrument`.

detect      framework, server, entry point, routes, dependencies (from requirements, Dockerfile, code)
instrument  add pinned OTel packages to requirements.txt; wrap the container start command
verify      both edits are present
"""
from __future__ import annotations

import ast
import json
import re
import shlex
import tomllib

from ..discovery import Component, Repo
from ..models.manifest import Dependency
from .base import Detection, FileEdit, InstrumentPlan, LanguagePack, PackError

# Pinned together: the contrib packages are released against one SDK version.
# Checked against PyPI on 2026-11-28. Bump both together.
SDK_VERSION = "1.45.2"
CONTRIB_VERSION = "0.66b2"
WRAPPER = "opentelemetry-instrument"
FAULTS_MODULE = "opfactory_faults"
FAULTS_ENTRY = f"{FAULTS_MODULE}:app"
HEADER = "# OpenTelemetry (added by opfactory; zero-code instrumentation)"

# Library in requirements -> instrumentation package suffix.
INSTRUMENTATIONS = {
    "fastapi": "fastapi", "flask": "flask", "django": "django", "starlette": "starlette",
    "sqlalchemy": "sqlalchemy", "psycopg": "psycopg", "psycopg2": "psycopg2", "psycopg2-binary": "psycopg2",
    "asyncpg": "asyncpg", "pymysql": "pymysql", "pymongo": "pymongo", "redis": "redis",
    "httpx": "httpx", "requests": "requests", "aiohttp": "aiohttp-client", "celery": "celery",
    "grpcio": "grpc", "boto3": "botocore", "pika": "pika", "kafka-python": "kafka-python",
}
ALWAYS = ["logging", "system-metrics"]

FRAMEWORKS = ["fastapi", "flask", "django", "starlette"]  # first match wins
SERVERS = {"uvicorn", "gunicorn", "hypercorn", "daphne", "waitress-serve", "granian"}

DATABASES = {"psycopg": "postgres", "psycopg2": "postgres", "psycopg2-binary": "postgres", "asyncpg": "postgres",
             "pymysql": "mysql", "mysqlclient": "mysql", "pymongo": "mongodb"}
CACHES = {"redis": "redis"}
QUEUES = {"celery": "celery broker", "pika": "rabbitmq", "kafka-python": "kafka"}
HTTP_CLIENTS = {"httpx", "requests", "aiohttp"}
IGNORED_HOSTS = re.compile(r"^(localhost|127\.0\.0\.1|0\.0\.0\.0|.*example\.(com|org)|.*\.local|github\.com|"
                           r"opentelemetry\.io|.*readthedocs\.io|pypi\.org|docs\..*)$")

HEALTH = re.compile(r"/(health|healthz|livez|readyz|ping)$")
ROUTE_DECORATOR = re.compile(
    r"@(\w+)\.(get|post|put|patch|delete|head|options|route|api_route)\(\s*[rf]?[\"']([^\"']+)[\"']([^\n]*)")
ROUTER_PREFIX = re.compile(r"(\w+)\s*=\s*(?:APIRouter|Blueprint)\(([^)]*)\)")


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


class PythonPack(LanguagePack):
    language = "python"
    # Default bucket boundaries the HTTP instrumentations use for http.server.request.duration (seconds).
    latency_buckets_seconds = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 7.5, 10.0)

    # --- detect ---------------------------------------------------------------------------

    def detect(self, repo: Repo, component: Component) -> Detection:
        d = Detection(language="python")
        reqs = self._requirements(repo, component)
        d.notes.append(f"Dependencies read from {', '.join(component.markers)}: {len(reqs)} packages")

        d.framework = next((f for f in FRAMEWORKS if f in reqs), None)
        d.notes.append(f"Framework: {d.framework or 'none found'} (from dependencies)")

        cmd, d.language_version = self._dockerfile_facts(repo, component)
        if cmd:
            server = next((t for t in cmd if t in SERVERS), None)
            d.server = server or (cmd[0] if cmd[0] != WRAPPER else (cmd[1] if len(cmd) > 1 else None))
            # module:attribute, e.g. app.main:app (not a bind address like 0.0.0.0:8080)
            d.entry_point = next((t for t in cmd if re.fullmatch(r"[A-Za-z_][\w.]*:[A-Za-z_][\w.()]*", t)), None) or \
                next((t for t in cmd if t.endswith(".py")), None)
            if d.entry_point == FAULTS_ENTRY:  # onboarded before: the real app is named in the Dockerfile
                m = re.search(r"OPFACTORY_APP=(\S+)", repo.read(self._dockerfile(component)) or "")
                d.entry_point = m.group(1) if m else d.entry_point
            d.notes.append(f"Start command from Dockerfile: {' '.join(cmd)}")
            d.warnings += self._server_warnings(cmd)
        elif d.framework:
            d.server = next((s for s in SERVERS if s in reqs), None)

        d.routes = self._routes(repo, component)
        d.health_endpoint = next((r.split(" ", 1)[1] for r in d.routes if HEALTH.search(r.split(" ", 1)[1])), None)
        d.notes.append(f"Found {len(d.routes)} routes in code" + (f"; health endpoint {d.health_endpoint}" if d.health_endpoint else ""))

        d.dependencies = self._dependencies(repo, component, reqs)
        if d.framework == "django":
            d.warnings.append("Django needs DJANGO_SETTINGS_MODULE set for zero-code instrumentation.")
        return d

    def _requirements(self, repo: Repo, component: Component) -> set[str]:
        names: set[str] = set()
        base = "" if component.path == "." else component.path + "/"
        seen: set[str] = set()

        def read_req(rel: str) -> None:
            if rel in seen:
                return
            seen.add(rel)
            for line in (repo.read(rel) or "").splitlines():
                line = line.split("#", 1)[0].strip()
                if line.startswith(("-r", "--requirement")):
                    read_req(base + line.split(maxsplit=1)[1].strip())
                elif line and not line.startswith("-"):
                    m = re.match(r"[A-Za-z0-9_.-]+", line)
                    if m:
                        names.add(_norm(m.group()))

        for f in ("requirements.txt", "requirements-dev.txt"):
            if repo.exists(base + f):
                read_req(base + f)
        if repo.exists(base + "pyproject.toml"):
            data = tomllib.loads(repo.read(base + "pyproject.toml") or "")
            for dep in data.get("project", {}).get("dependencies", []):
                names.add(_norm(re.match(r"[A-Za-z0-9_.-]+", dep).group()))
            names |= {_norm(k) for k in data.get("tool", {}).get("poetry", {}).get("dependencies", {}) if k != "python"}
        return names

    def _dockerfile(self, component: Component) -> str:
        return "Dockerfile" if component.path == "." else f"{component.path}/Dockerfile"

    def _dockerfile_facts(self, repo: Repo, component: Component) -> tuple[list[str] | None, str | None]:
        text = repo.read(self._dockerfile(component))
        if not text:
            return None, None
        version = None
        for m in re.finditer(r"^FROM\s+\S*python:(\d+\.\d+)", text, re.M | re.I):
            version = m.group(1)
        found = _start_instruction(text)
        if not found:
            return None, version
        _, tokens, _ = found
        return tokens, version

    def _server_warnings(self, cmd: list[str]) -> list[str]:
        warnings = []
        joined = " ".join(cmd)
        m = re.search(r"(?:-w|--workers)[ =](\d+)", joined)
        if m and int(m.group(1)) > 1:
            warnings.append(f"{m.group(1)} worker processes: each reports metrics separately; "
                            "check per-instance series before trusting rates.")
        if "--reload" in cmd:
            warnings.append("--reload is not compatible with zero-code instrumentation; don't use it in deployed images.")
        return warnings

    def _python_files(self, repo: Repo, component: Component) -> list[str]:
        prefix = "" if component.path == "." else component.path + "/"
        return [f for f in repo.files() if f.startswith(prefix) and f.endswith(".py")
                and not re.search(r"(^|/)(tests?|migrations)/|(^|/)test_[^/]*\.py$|_test\.py$", f)]

    def _routes(self, repo: Repo, component: Component) -> list[str]:
        routes = set()
        for f in self._python_files(repo, component):
            text = repo.read(f) or ""
            prefixes = {}
            for var, args in ROUTER_PREFIX.findall(text):
                m = re.search(r"(?:url_)?prefix\s*=\s*[\"']([^\"']+)[\"']", args)
                prefixes[var] = m.group(1) if m else ""
            for var, verb, path, rest in ROUTE_DECORATOR.findall(text):
                full = prefixes.get(var, "") + path
                if verb in ("route", "api_route"):
                    methods = re.findall(r"[\"'](GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)[\"']", rest, re.I) or ["GET"]
                else:
                    methods = [verb]
                routes |= {f"{m.upper()} {full}" for m in methods}
        return sorted(routes)

    def _dependencies(self, repo: Repo, component: Component, reqs: set[str]) -> list[Dependency]:
        deps: list[Dependency] = []
        found_db = {DATABASES[r] for r in reqs if r in DATABASES}
        for name in sorted(found_db):
            src = ", ".join(sorted(r for r in reqs if DATABASES.get(r) == name))
            deps.append(Dependency(name=name, kind="database", detected_from=f"dependencies: {src}"))
        if "sqlalchemy" in reqs and not found_db:
            deps.append(Dependency(name="sql database", kind="database", detected_from="dependencies: sqlalchemy"))
        for lib, name in sorted(CACHES.items()):
            if lib in reqs:
                deps.append(Dependency(name=name, kind="cache", detected_from=f"dependencies: {lib}"))
        for lib, name in sorted(QUEUES.items()):
            if lib in reqs:
                deps.append(Dependency(name=name, kind="queue", detected_from=f"dependencies: {lib}"))
        clients = sorted(HTTP_CLIENTS & reqs)
        if clients:
            hosts = self._hosts_in_code(repo, component)
            for host, where in sorted(hosts.items()):
                deps.append(Dependency(name=host, kind="http-api", detected_from=f"{where} ({', '.join(clients)})"))
            if not hosts:
                deps.append(Dependency(name="outbound HTTP (host not found in code)", kind="http-api",
                                       detected_from=f"dependencies: {', '.join(clients)}"))
        return deps

    def _hosts_in_code(self, repo: Repo, component: Component) -> dict[str, str]:
        """Hostnames in string literals, skipping docstrings, so documentation links don't count."""
        hosts: dict[str, str] = {}
        for f in self._python_files(repo, component):
            try:
                tree = ast.parse(repo.read(f) or "")
            except SyntaxError:
                continue
            docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                          if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                          and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                    for host in re.findall(r"https?://([A-Za-z0-9.-]+\.[A-Za-z]{2,})", node.value):
                        if not IGNORED_HOSTS.match(host.lower()):
                            hosts.setdefault(host.lower(), f)
        # A parent domain next to one of its subdomains (a docs link next to the API host) is the same dependency.
        return {h: f for h, f in hosts.items() if not any(o.endswith("." + h) for o in hosts)}

    # --- instrument -----------------------------------------------------------------------

    def instrument(self, repo: Repo, component: Component, detection: Detection, faults=None) -> InstrumentPlan:
        base = "" if component.path == "." else component.path + "/"
        req_path = base + "requirements.txt"
        if not repo.exists(req_path):
            raise PackError(f"No requirements.txt in {component.path!r}. This pack edits requirements.txt only; "
                            "pyproject/Poetry projects are not supported yet.")
        dockerfile = self._dockerfile(component)
        docker_text = repo.read(dockerfile)
        if not docker_text or not _start_instruction(docker_text):
            raise PackError(f"No Dockerfile with a CMD or ENTRYPOINT in {component.path!r}. Zero-code "
                            "instrumentation wraps the container's start command, so it needs one.")

        edits, notes = [], []
        packages = self.packages_for(self._requirements(repo, component))
        new_reqs = _add_requirements(repo.read(req_path) or "", packages)
        if new_reqs is not None:
            edits.append(FileEdit(req_path, new_reqs, "add pinned OpenTelemetry packages"))
            notes.append(f"{req_path}: add {len(packages)} OpenTelemetry packages pinned to SDK {SDK_VERSION}")
        else:
            notes.append(f"{req_path}: OpenTelemetry packages already present")

        new_docker = _wrap_start(docker_text)
        if new_docker is not None:
            notes.append(f"{dockerfile}: wrap the start command with {WRAPPER}")
        else:
            notes.append(f"{dockerfile}: start command already wrapped")
        docker_out = new_docker or docker_text
        warnings = list(detection.warnings)

        if faults is not None and faults.enabled:
            from .. import TEMPLATES
            module_text = (TEMPLATES / "packs" / "python" / f"{FAULTS_MODULE}.py").read_text()
            entry = detection.entry_point if detection.entry_point and ":" in (detection.entry_point or "") else None
            with_faults = _add_fault_hook(docker_out, entry, faults) if entry or FAULTS_ENTRY in docker_out else None
            if entry is None and FAULTS_ENTRY not in docker_out:
                warnings.append("Fault injection not added: the start command doesn't name the app as module:attribute.")
            else:
                edits.append(FileEdit(base + f"{FAULTS_MODULE}.py", module_text, "fault injection hook for demos"))
                if with_faults is not None:
                    docker_out = with_faults
                notes.append(f"Fault injection hook: active only in {', '.join(faults.environments)}; switched by "
                             f"{faults.path} with the platform ingest key")
        if docker_out != docker_text:
            edits.append(FileEdit(dockerfile, docker_out, "start the app under OpenTelemetry"
                                  + (" (through the fault hook)" if FAULTS_ENTRY in docker_out else "")))

        env = {
            "OTEL_SEMCONV_STABILITY_OPT_IN": "http",  # stable metric names: http.server.request.duration in seconds
            "OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED": "true",
        }
        if detection.health_endpoint:
            env["OTEL_PYTHON_EXCLUDED_URLS"] = detection.health_endpoint.lstrip("/")
            notes.append(f"Exclude {detection.health_endpoint} from telemetry so probes don't count as traffic")
        return InstrumentPlan(edits=edits, env=env, notes=notes, warnings=warnings)

    def packages_for(self, reqs: set[str]) -> dict[str, str]:
        libs = sorted({INSTRUMENTATIONS[r] for r in reqs if r in INSTRUMENTATIONS} | set(ALWAYS))
        if "fastapi" in libs:
            libs = [lib for lib in libs if lib != "starlette"]
        packages = {"opentelemetry-distro": CONTRIB_VERSION, "opentelemetry-exporter-otlp-proto-http": SDK_VERSION}
        packages |= {f"opentelemetry-instrumentation-{lib}": CONTRIB_VERSION for lib in libs}
        return dict(sorted(packages.items()))

    # --- verify ---------------------------------------------------------------------------

    def verify(self, repo: Repo, component: Component) -> list[str]:
        problems = []
        reqs = self._requirements(repo, component)
        for pkg in ("opentelemetry-distro", "opentelemetry-exporter-otlp-proto-http"):
            if pkg not in reqs:
                problems.append(f"requirements: {pkg} missing")
        framework = next((f for f in FRAMEWORKS if f in reqs), None)
        if framework and f"opentelemetry-instrumentation-{framework}" not in reqs:
            problems.append(f"requirements: no instrumentation for {framework}")
        found = _start_instruction(repo.read(self._dockerfile(component)) or "")
        if not found or found[1][:1] != [WRAPPER]:
            problems.append(f"Dockerfile: start command is not wrapped with {WRAPPER}")
        return problems


# --- helpers (pure functions, unit tested) ----------------------------------------------------

def _logical_lines(text: str) -> list[tuple[int, int, str]]:
    """Dockerfile lines with continuations joined: (first line index, last line index, text)."""
    lines, out, i = text.splitlines(), [], 0
    while i < len(lines):
        start, buf = i, lines[i]
        while buf.rstrip().endswith("\\") and i + 1 < len(lines):
            i += 1
            buf = buf.rstrip()[:-1] + " " + lines[i].strip()
        out.append((start, i, buf))
        i += 1
    return out


def _start_instruction(text: str) -> tuple[str, list[str], tuple[int, int]] | None:
    """The instruction that starts the app: ENTRYPOINT if present, else CMD (last one wins)."""
    found: dict[str, tuple[list[str], tuple[int, int]]] = {}
    for start, end, line in _logical_lines(text):
        m = re.match(r"\s*(CMD|ENTRYPOINT)\s+(.*)$", line, re.I)
        if m:
            arg = m.group(2).strip()
            try:
                tokens = json.loads(arg) if arg.startswith("[") else shlex.split(arg)
            except (ValueError, json.JSONDecodeError):
                continue
            found[m.group(1).upper()] = (tokens, (start, end))
    for kind in ("ENTRYPOINT", "CMD"):
        if kind in found and found[kind][0]:
            return kind, *found[kind]
    return None


def _wrap_start(text: str) -> str | None:
    """Prefix the start command with the wrapper. None if it's already wrapped."""
    found = _start_instruction(text)
    if not found:
        return None
    kind, tokens, (start, end) = found
    if tokens[0] == WRAPPER:
        return None
    lines = text.splitlines()
    lines[start:end + 1] = [f"{kind} {json.dumps([WRAPPER, *tokens])}"]
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def _add_fault_hook(text: str, entry: str | None, faults) -> str | None:
    """Start the app through the fault module and copy it into the image. None if already done."""
    found = _start_instruction(text)
    if not found or FAULTS_ENTRY in found[1]:
        return None
    kind, tokens, (start, end) = found
    tokens = [FAULTS_ENTRY if t == entry else t for t in tokens]
    lines = text.splitlines()
    lines[start:end + 1] = [
        f"# Fault injection for demos (Operability Factory): inactive outside {', '.join(faults.environments)}.",
        f"COPY {FAULTS_MODULE}.py ./",
        f"ENV OPFACTORY_APP={entry} OPFACTORY_FAULTS_PATH={faults.path} "
        f"OPFACTORY_FAULTS_ENVIRONMENTS={','.join(faults.environments)}",
        f"{kind} {json.dumps(tokens)}",
    ]
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def _add_requirements(text: str, packages: dict[str, str]) -> str | None:
    """Append missing packages under one header. None if nothing is missing."""
    present = {_norm(m.group()) for line in text.splitlines()
               if (m := re.match(r"[A-Za-z0-9_.-]+", line.split("#", 1)[0].strip()))}
    missing = {k: v for k, v in packages.items() if _norm(k) not in present}
    if not missing:
        return None
    out = text if text.endswith("\n") or not text else text + "\n"
    if HEADER not in out:
        out += ("\n" if out else "") + HEADER + "\n"
    out += "".join(f"{k}=={v}\n" for k, v in missing.items())
    return out
