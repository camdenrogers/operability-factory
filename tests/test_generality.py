"""The engine, templates and UI must not know about any particular service."""
import re

from opfactory import ROOT

GENERIC_DIRS = ["opfactory", "templates", "ui"]
# Names of the first test service and its domain. Everything service-specific belongs in services/.
FORBIDDEN = re.compile(r"pcfb|collegefootball|cfbd", re.IGNORECASE)


def test_no_service_specific_names_in_engine_templates_or_ui():
    hits = []
    for d in GENERIC_DIRS:
        for path in (ROOT / d).rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                for n, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
                    if FORBIDDEN.search(line):
                        hits.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()[:80]}")
    assert not hits, "Service-specific names found:\n" + "\n".join(hits)
