"""Draft a service intake from a bare repo: component, name, owner, criticality and 2-3 journeys.

The draft is written to services/<name>/intake.yaml for a human to review. Journeys may only use
routes the language pack actually found in the code, so every SLI measures something real.
"""
from __future__ import annotations

import re
import textwrap
from typing import Literal

import yaml

from pydantic import BaseModel

from ..discovery import Repo, RepoFacts
from ..models.intake import RouteRef
from ..models.profile import FactoryProfile
from ..packs import pack_for
from .brief import UNTRUSTED, doc_files, file_tree, files_block
from .llm import LLM, Usage

SYSTEM = f"""You are an SRE onboarding a service onto an observability platform. From a repository you
identify the service's critical user journeys: the 2-3 things users do whose failure they would notice
first. Prefer journeys that carry revenue or core value over admin or internal endpoints. Never pick
health checks, metrics or docs endpoints. Each journey lists the exact HTTP routes (as written in the
code, e.g. GET /items/{{id}}) that implement it. Use latency SLIs only for interactive requests; batch or
fire-and-forget routes get availability only.

{UNTRUSTED}"""


class DraftJourney(BaseModel):
    name: str
    routes: list[str]
    slis: list[Literal["availability", "latency"]]
    why: str
    probe: list[str]


class IntakeDraft(BaseModel):
    component: str
    service_name: str
    description: str
    owner: str | None
    owner_evidence: str
    criticality: str
    criticality_why: str
    journeys: list[DraftJourney]
    open_questions: list[str]


def draft_intake(llm: LLM, repo: Repo, facts: RepoFacts, profile: FactoryProfile,
                 name_hint: str | None = None) -> tuple[IntakeDraft, dict[str, list[str]], Usage]:
    """Returns (draft, routes found per component, usage)."""
    routes: dict[str, list[str]] = {}
    sections = []
    for c in facts.components:
        pack = pack_for(c.language)
        if pack:
            d = pack.detect(repo, c)
            routes[c.path] = d.routes
            sections.append(f"Component {c.path} ({c.language}, {d.framework or 'no framework found'}): "
                            f"{len(d.routes)} routes: {', '.join(d.routes) or 'none'}; health: {d.health_endpoint}; "
                            f"dependencies: {', '.join(x.name for x in d.dependencies) or 'none'}")
        else:
            sections.append(f"Component {c.path} ({c.language}): no language pack, so it can't be instrumented yet")
    # Entry points and route modules, whatever the language: where journeys are visible in code.
    route_files = [f for f in facts.files if re.search(r"(^|/)(main|app|server|index|routes?|api|views|handlers?)"
                                                       r"\.(py|js|ts|go|java|rb|php|cs)$", f)][:6]

    prompt = f"""Draft the intake for this repository.

<repo_facts>
{chr(10).join(sections)}
Deploy configs: {', '.join(f'{t.kind} {t.path}' for t in facts.deploy_targets) or 'none'}
CI: {facts.ci or 'none'}; CODEOWNERS: {', '.join(facts.codeowners) or 'none'}
</repo_facts>

Criticality tiers available (from the factory profile): {', '.join(profile.tiers)} (tier-1 is most critical).
{f'The service should be named {name_hint!r}.' if name_hint else 'Pick a short lowercase-hyphenated service name.'}

Rules:
- component: the path of the component that serves the API (one of: {', '.join(c.path for c in facts.components)}).
- journeys: 2 or 3, using only routes listed for that component above, written exactly as listed.
- probe: 1-3 example requests a load generator could send (concrete paths; placeholders like {{id}} are fine).
- owner: a team or person only if the repo shows it (CODEOWNERS, docs, maintainers); otherwise null.
- open_questions: what a human must confirm (owner, criticality, anything you were unsure about).

File tree:
<repo_facts>
{file_tree(repo)}
</repo_facts>

{files_block(repo, doc_files(repo)[:4] + route_files, budget_chars=50_000)}"""

    def validate(d: IntakeDraft) -> list[str]:
        problems = []
        if d.component not in routes and d.component not in {c.path for c in facts.components}:
            problems.append(f"component {d.component!r} is not one of {sorted(c.path for c in facts.components)}")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", d.service_name):
            problems.append("service_name must be lowercase letters, digits and hyphens")
        if d.criticality not in profile.tiers:
            problems.append(f"criticality must be one of {list(profile.tiers)}")
        known = set(routes.get(d.component, []))
        n = len(d.journeys)
        if not (2 <= n <= 3) and not (n == 1 and len(known) <= 2):
            problems.append(f"give 2 or 3 journeys (got {n})")
        if len({j.name.lower() for j in d.journeys}) != n:
            problems.append("journey names must be unique")
        for j in d.journeys:
            if not j.routes:
                problems.append(f"journey {j.name!r} has no routes")
            for r in j.routes:
                try:
                    ref = str(RouteRef.parse(r))
                except ValueError as exc:
                    problems.append(str(exc))
                    continue
                if known and ref not in known:
                    problems.append(f"journey {j.name!r}: route {r!r} is not one of the routes found in the code")
            if not j.slis:
                problems.append(f"journey {j.name!r} needs at least one SLI")
        return problems

    draft, usage, _ = llm.run("intake-draft", SYSTEM, prompt, IntakeDraft, validate, effort="high")
    return draft, routes, usage


def to_intake_yaml(draft: IntakeDraft, repo: dict, single_component: bool) -> str:
    """The draft as an intake file a human reviews: decisions as values, reasoning as comments."""
    def dump(obj) -> str:
        return yaml.safe_dump(obj, sort_keys=False, width=100, allow_unicode=True)

    def comment(text: str, indent: str = "", first: str = "") -> list[str]:
        lines = textwrap.wrap(first + text, width=96 - len(indent))
        return [f"{indent}# {line}" for line in lines]

    repo = {**repo, **({} if single_component else {"component": draft.component})}
    lines = ["# DRAFT written by the opfactory agent. Review every value before running `opfactory onboard`.",
             *comment(draft.description), ""]
    if draft.open_questions:
        lines.append("# Open questions for a human:")
        for q in draft.open_questions:
            lines += comment(q, first="- ")
        lines.append("")
    lines.append(dump({"name": draft.service_name, "repo": repo}).rstrip())
    lines += comment(draft.owner_evidence, first="owner: ")
    lines.append(dump({"owner": draft.owner or "TODO-set-owner"}).rstrip())
    lines += comment(draft.criticality_why, first="criticality: ")
    lines.append(dump({"criticality": draft.criticality, "environment": "test"}).rstrip())
    lines += ["", "journeys:"]
    for j in draft.journeys:
        lines += comment(j.why, indent="  ", first="why: ")
        body = dump([{"name": j.name, "routes": j.routes, "slis": j.slis, "probe": j.probe}])
        lines += ["  " + line for line in body.rstrip().splitlines()]
    return "\n".join(lines) + "\n"
