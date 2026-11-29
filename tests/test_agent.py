"""Agent steps, tested offline with a scripted model: validators, correction rounds, cache, fallbacks.

Nothing here calls the Claude API. tests/test_agent_live.py does, and only when asked to (-m live).
"""
import shutil

import pytest
from pydantic import BaseModel

from opfactory import ROOT
from opfactory.agent import LLM, AgentError, Usage
from opfactory.agent.helm_edit import FileChange, HelmEdit, add_env_to_chart
from opfactory.agent.intake_draft import DraftJourney, IntakeDraft, draft_intake, to_intake_yaml
from opfactory.agent.runbook_notes import Cause, Item, RunbookNotes
from opfactory.deploy import ADAPTERS, EnvSetting
from opfactory.deploy.helm_render import helm_available
from opfactory.discovery import DeployTarget, Repo, discover
from opfactory.models import ServiceIntake
from opfactory.pipeline import run_pipeline

needs_helm = pytest.mark.skipif(not helm_available(), reason="helm not installed")
ENV = [EnvSetting("OTEL_SERVICE_NAME", "shop"), EnvSetting("OTEL_EXPORTER_OTLP_HEADERS", secret="otlp-headers")]


class ScriptedLLM(LLM):
    """Returns pre-written answers in order and records what it was sent."""

    def __init__(self, answers, tmp_path):
        super().__init__(model="scripted", client=object(), cache_dir=tmp_path / "cache")
        self.answers = list(answers)
        self.sent: list[list[dict]] = []

    def call(self, system, messages, schema, effort):
        self.sent.append([dict(m) for m in messages])
        if not self.answers:
            raise AssertionError("the model was called more times than scripted")
        answer = self.answers.pop(0)
        return answer, [{"type": "text", "text": answer.model_dump_json()}], Usage(calls=1, input_tokens=10, output_tokens=5)


class Answer(BaseModel):
    value: int


def even(a: Answer) -> list[str]:
    return [] if a.value % 2 == 0 else [f"{a.value} is odd"]


# --- the validate / correct / cache loop ----------------------------------------------------------

def test_invalid_answer_is_sent_back_with_its_problems(tmp_path):
    llm = ScriptedLLM([Answer(value=3), Answer(value=4)], tmp_path)
    answer, usage, attempts = llm.run("t", "sys", "pick an even number", Answer, even)
    assert answer.value == 4 and usage.calls == 2 and attempts[0].problems == ["3 is odd"]
    second = llm.sent[1]
    assert second[1]["role"] == "assistant" and "3 is odd" in second[2]["content"]


def test_gives_up_after_max_attempts_with_the_last_problems(tmp_path):
    llm = ScriptedLLM([Answer(value=1), Answer(value=3), Answer(value=5)], tmp_path)
    with pytest.raises(AgentError, match="5 is odd"):
        llm.run("t", "sys", "pick", Answer, even, max_attempts=3)


def test_valid_answers_are_cached_so_reruns_are_free_and_identical(tmp_path):
    llm = ScriptedLLM([Answer(value=2)], tmp_path)
    first, _, _ = llm.run("t", "sys", "pick", Answer, even)
    again, usage, _ = llm.run("t", "sys", "pick", Answer, even)  # no scripted answer left: must hit cache
    assert first == again and usage.cached == 1 and usage.calls == 0


def test_prompts_are_redacted_before_sending(tmp_path, monkeypatch):
    token = "glc_" + "k9" * 20
    llm = ScriptedLLM([Answer(value=2)], tmp_path)
    llm.run("t", "sys", f"the repo contains {token}", Answer, even)
    assert token not in llm.sent[0][0]["content"]


# --- Helm edits, checked by rendering ----------------------------------------------------------

HELPER_OK = '''{{- define "shop.env" -}}
- name: LOG_LEVEL
  value: info
- name: OTEL_SERVICE_NAME
  value: shop
- name: OTEL_EXPORTER_OTLP_HEADERS
  valueFrom:
    secretKeyRef:
      name: otlp-headers
      key: OTEL_EXPORTER_OTLP_HEADERS
      optional: true
{{- end }}
'''


@pytest.fixture
def chart_repo(tmp_path):
    shutil.copytree(ROOT / "tests" / "fixtures" / "helm-chart", tmp_path / "repo" / "chart")
    return tmp_path / "repo"


@needs_helm
def test_helm_edit_that_changes_anything_else_is_rejected_then_corrected(chart_repo, tmp_path):
    values = (chart_repo / "chart" / "values.yaml").read_text()
    sloppy = HelmEdit(files=[FileChange(path="templates/_helpers.tpl", content=HELPER_OK),
                             FileChange(path="values.yaml", content=values.replace("replicas: 2", "replicas: 3"))],
                      summary="added env and bumped replicas")
    good = HelmEdit(files=[FileChange(path="templates/_helpers.tpl", content=HELPER_OK)], summary="added env to helper")
    llm = ScriptedLLM([sloppy, good], tmp_path)
    edits, note, usage = add_env_to_chart(llm, chart_repo, "chart", "test", {"api"}, ENV)
    assert [e.path for e in edits] == ["chart/templates/_helpers.tpl"] and usage.calls == 2
    assert "Deployment api changed beyond the added environment variables" in llm.sent[1][2]["content"]
    assert "1 correction" in note


@needs_helm
def test_helm_edit_must_cover_every_container_running_the_image(chart_repo, tmp_path):
    only_deployment = (chart_repo / "chart" / "templates" / "deployment.yaml").read_text().replace(
        'env: {{- include "shop.env" . | nindent 12 }}',
        'env: {{- include "shop.env" . | nindent 12 }}\n            - name: OTEL_SERVICE_NAME\n              value: shop')
    bad = HelmEdit(files=[FileChange(path="templates/deployment.yaml", content=only_deployment)], summary="x")
    llm = ScriptedLLM([bad, bad, bad], tmp_path)
    with pytest.raises(AgentError, match="CronJob cleanup, container cleanup: missing"):
        add_env_to_chart(llm, chart_repo, "chart", "test", {"api"}, ENV)


@needs_helm
def test_helm_edit_cannot_add_files_outside_the_chart(chart_repo, tmp_path):
    escape = HelmEdit(files=[FileChange(path="../secrets.yaml", content="x")], summary="x")
    llm = ScriptedLLM([escape, escape, escape], tmp_path)
    with pytest.raises(AgentError, match="only existing files inside the chart"):
        add_env_to_chart(llm, chart_repo, "chart", "test", {"api"}, ENV)


@needs_helm
def test_chart_that_already_has_the_env_needs_no_agent(chart_repo, tmp_path):
    (chart_repo / "chart" / "templates" / "_helpers.tpl").write_text(HELPER_OK)
    llm = ScriptedLLM([], tmp_path)
    edits, note, usage = add_env_to_chart(llm, chart_repo, "chart", "test", {"api"}, ENV)
    assert edits == [] and usage.calls == 0


@needs_helm
def test_helm_adapter_falls_back_to_a_manual_step_when_the_agent_fails(chart_repo, tmp_path):
    llm = ScriptedLLM([HelmEdit(files=[], summary="nothing")] * 3, tmp_path)
    result = ADAPTERS["helm"].inject(Repo(chart_repo), DeployTarget("helm", "chart"), "api", ".", ENV,
                                     environment="test", agent=llm)
    assert not result.complete and "falling back to a manual step" in result.notes[0]
    assert "OTEL_SERVICE_NAME" in result.manual_steps[0]


# --- runbook notes: every item must cite a real file ------------------------------------------

@pytest.fixture
def bookshelf_intake_copy(tmp_path):
    src = tmp_path / "bookshelf"
    shutil.copytree(ROOT / "examples" / "bookshelf", src)
    intake = ServiceIntake.load(ROOT / "services" / "bookshelf" / "intake.yaml")
    return intake.model_copy(update={"repo": intake.repo.model_copy(update={"path": str(src)})})


NOTES = RunbookNotes(
    slo_checks=[Item(text="Check the pricing API with `curl $PRICING_URL/quote`", evidence="app.py")],
    outage_checks=[Item(text="`kubectl get pods -l app=bookshelf`", evidence="k8s/deployment.yaml")],
    causes=[Cause(cause="Pricing API | down", signal="POST /orders 5xx", evidence="app.py")],
    recovery=[Item(text="`kubectl rollout undo deploy/bookshelf`", evidence="k8s/deployment.yaml")],
)


def test_runbook_notes_with_invented_sources_are_corrected(profile, bookshelf_intake_copy, tmp_path):
    invented = NOTES.model_copy(update={"recovery": [Item(text="Run the restore script", evidence="scripts/restore.sh")]})
    llm = ScriptedLLM([invented, NOTES], tmp_path)
    ctx = run_pipeline(profile, bookshelf_intake_copy, out_dir=tmp_path / "out", llm=llm,
                       stages=_stages_until("runbooks"))
    assert all(r.status == "done" for r in ctx.results), [r.error for r in ctx.results if r.error]
    assert "'scripts/restore.sh' is not a file in the repo" in llm.sent[1][2]["content"]
    runbook = (ctx.repo_dir / "operability/runbooks/place-an-order-availability-fast-burn.md").read_text()
    assert "*(source: `app.py`)*" in runbook and "Pricing API \\| down" in runbook  # table pipe escaped
    assert "## Recovery" in runbook
    assert "operability/runbook-notes.yaml" in ctx.changes


def test_reviewed_runbook_notes_are_reused_without_the_agent(profile, bookshelf_intake_copy, tmp_path):
    first = run_pipeline(profile, bookshelf_intake_copy, out_dir=tmp_path / "a",
                         llm=ScriptedLLM([NOTES], tmp_path), stages=_stages_until("runbooks"))
    src = bookshelf_intake_copy.repo.path
    shutil.rmtree(src)
    shutil.copytree(first.repo_dir, src)  # "merge" the PR
    second = run_pipeline(profile, bookshelf_intake_copy, out_dir=tmp_path / "b",
                          llm=ScriptedLLM([], tmp_path / "x"), stages=_stages_until("runbooks"))
    assert all(r.status == "done" for r in second.results) and second.changes == {}


def _stages_until(last):
    from opfactory.stages import STAGES
    keys = [k for k, _, _ in STAGES]
    return STAGES[:keys.index(last) + 1]


# --- intake drafting: journeys must use routes found in the code ----------------------------------

def _draft(routes, journeys=None, **kw):
    journeys = journeys or [
        DraftJourney(name="Look up a book", routes=routes, slis=["availability", "latency"], why="core", probe=[]),
        DraftJourney(name="Place an order", routes=["POST /orders"], slis=["availability"], why="revenue", probe=[]),
    ]
    data = dict(component=".", service_name="bookshelf", description="Books API", owner=None,
                owner_evidence="no CODEOWNERS", criticality="tier-2", criticality_why="customer-facing",
                journeys=journeys, open_questions=["Who owns it?"])
    data.update(kw)
    return IntakeDraft(**data)


def test_draft_with_invented_routes_is_corrected(profile, tmp_path):
    repo = Repo(ROOT / "examples" / "bookshelf")
    invented, good = _draft(["GET /api/v2/books"]), _draft(["GET /books", "GET /books/<int:book_id>"])
    llm = ScriptedLLM([invented, good], tmp_path)
    draft, routes, usage = draft_intake(llm, repo, discover(repo), profile)
    assert draft == good and usage.calls == 2
    assert "'GET /api/v2/books' is not one of the routes found in the code" in llm.sent[1][2]["content"]


def test_drafted_intake_file_is_a_valid_intake(profile, tmp_path):
    import yaml
    text = to_intake_yaml(_draft(["GET /books"]), {"path": "examples/bookshelf"}, single_component=True)
    assert text.startswith("# DRAFT") and "# why: revenue" in text
    intake = ServiceIntake.model_validate(yaml.safe_load(text))
    assert intake.owner == "TODO-set-owner" and [j.name for j in intake.journeys] == ["Look up a book", "Place an order"]
