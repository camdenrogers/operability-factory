"""Live agent checks against the Claude API. They cost money, so they only run when asked:

    pytest -m live

They use a throwaway cache so they always reach the model.
"""
import shutil

import pytest

from opfactory import ROOT
from opfactory.agent import LLM
from opfactory.agent.helm_edit import add_env_to_chart
from opfactory.agent.intake_draft import draft_intake
from opfactory.deploy import EnvSetting
from opfactory.deploy.helm_render import helm_available
from opfactory.discovery import Repo, discover
from opfactory.secrets import get_setting

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not get_setting("ANTHROPIC_API_KEY"), reason="ANTHROPIC_API_KEY not set"),
]


@pytest.fixture
def llm(tmp_path):
    return LLM(cache_dir=tmp_path / "cache")


def test_live_draft_uses_only_real_routes(llm, profile):
    repo = Repo(ROOT / "examples" / "bookshelf")
    draft, routes, usage = draft_intake(llm, repo, discover(repo), profile)
    assert 2 <= len(draft.journeys) <= 3 and usage.calls >= 1
    assert all(r in routes["."] for j in draft.journeys for r in j.routes)


@pytest.mark.skipif(not helm_available(), reason="helm not installed")
def test_live_helm_edit_renders_and_covers_the_cronjob(llm, tmp_path):
    shutil.copytree(ROOT / "tests" / "fixtures" / "helm-chart", tmp_path / "repo" / "chart")
    env = [EnvSetting("OTEL_SERVICE_NAME", "shop"), EnvSetting("OTEL_EXPORTER_OTLP_HEADERS", secret="otlp-headers")]
    edits, note, usage = add_env_to_chart(llm, tmp_path / "repo", "chart", "test", {"api"}, env)
    assert edits and usage.calls >= 1  # accepted only if helm rendered it with exactly the new env
