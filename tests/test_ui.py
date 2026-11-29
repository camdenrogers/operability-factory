"""The UI renders every page and drives the engine, headlessly (Streamlit AppTest, in-process).

Network-touching API calls (GitHub, Grafana) and the agent are stubbed; outputs go to a temp workspace.
"""
import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from opfactory import ROOT, api  # noqa: E402

from .conftest import FAKE_STACK, needs_terraform  # noqa: E402

APP = str(ROOT / "ui" / "app.py")


@pytest.fixture
def ui(monkeypatch, tmp_path):
    for k, v in FAKE_STACK.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr("opfactory.pipeline.WORKSPACE", tmp_path)
    monkeypatch.setattr(api, "check_agent", lambda profile: api.Check(False, "agent off in tests"))
    monkeypatch.setattr(api, "pr_status", lambda name, profile: None)
    monkeypatch.setattr(api, "slo_status", lambda name, profile: [])
    monkeypatch.setattr(api, "platform_status", lambda profile: ["Mode: deploy (stubbed)"])

    def start(page: str | None = None, service: str = "bookshelf") -> AppTest:
        at = AppTest.from_file(APP, default_timeout=120)
        at.session_state["service"] = service
        at.run()
        if page:
            at.switch_page(page)
            at.run()
        assert not at.exception, at.exception
        return at
    return start


@pytest.mark.parametrize("page", [None, "views/run.py", "views/review.py", "views/result.py"])
def test_every_page_renders(ui, page):
    at = ui(page)
    assert at.title, "each page has a title"


def test_intake_shows_coming_soon_connectors(ui):
    at = ui()
    text = " ".join(m.value for m in at.markdown)
    for name in ("ServiceNow", "PagerDuty", "CMDB", "Dynatrace", "GCP Cloud Monitoring"):
        assert name in text
    assert any(b.label == "Connect" and b.disabled for b in at.button)


@needs_terraform
def test_run_then_review_then_guarded_approval(ui):
    at = ui("views/run.py")
    next(b for b in at.button if b.label.startswith("Run pipeline")).click().run()
    assert not at.exception, at.exception
    assert any(m.value == "Ready to review" for m in at.metric)

    at.switch_page("views/review.py")
    at.run()
    assert not at.exception, at.exception
    assert any(e.label.startswith("`k8s/deployment.yaml`") for e in at.expander)
    approve = next(b for b in at.button if b.label == "Approve & open PR")
    assert approve.disabled  # not reviewed yet, and this sample is a local directory


def test_no_legacy_pages_folder():
    # Streamlit auto-discovers ui/pages/ as an old-style multipage app, so a direct link to a page on a
    # fresh server would skip ui/app.py (no sidebar, no service). Views live in ui/views/ instead.
    assert not (ROOT / "ui" / "pages").exists()
