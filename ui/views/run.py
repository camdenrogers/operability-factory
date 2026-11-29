"""Run: the pipeline, live. Each stage shows its status, duration and what it decided and why."""
import streamlit as st

import shared
from opfactory import api
from opfactory.stages import STAGES

shared.header("Run", "Intake → manifest → instrument → SLOs → alerts → dashboard → runbooks → compile → CI → "
                     "readiness → validate. Nothing is applied anywhere; the result is a set of changes to review.")
profile = shared.profile()
service = shared.require_service()

agent = api.check_agent(profile)
left, right = st.columns([3, 2])
use_agent = left.toggle("Use the Claude agent (Helm edits, runbook notes)", value=agent.ok, disabled=not agent.ok,
                        help=None if agent.ok else agent.message)
start = right.button(f"Run pipeline for {service}", type="primary", use_container_width=True)

# One expandable box per stage, updated as the engine reports progress.
boxes = {key: st.empty() for key, _, _ in STAGES}


def draw(result, expanded: bool = False) -> None:
    with boxes[result["key"] if isinstance(result, dict) else result.key].container():
        with st.expander(shared.stage_label(result), expanded=expanded):
            shared.render_log(result)


if start:
    for key, title, _ in STAGES:
        draw({"key": key, "title": title, "status": "pending", "seconds": 0, "log": [], "warnings": [], "error": None})
    api.run(service, profile, use_agent=use_agent,
            on_update=lambda r: draw(r, expanded=r.status == "failed"))
    st.session_state.just_ran = service
    run = api.last_run(service)
else:
    run = api.last_run(service)
    if run and run["outdated"]:
        st.warning("The last run was made by an older version of the factory. Run the pipeline again.")
        run = None
    elif run:
        for r in run["stages"]:
            draw(r, expanded=r["status"] == "failed")
    else:
        st.info("No run yet for this service. Press **Run pipeline**.")

if run:
    st.divider()
    ok = run["ok"]
    a, b, c, d = st.columns(4)
    a.metric("Result", "Ready to review" if ok else "Stopped")
    b.metric("Files changed", len(run["changes"]))
    if run.get("readiness"):
        before, after = run["readiness"]["before"]["score"], run["readiness"]["after"]["score"]
        c.metric("Readiness (projected)", after, delta=after - before)
    d.metric("Agent", "off" if run.get("agent", "off") == "off" else "on", help=run.get("agent"))
    if ok and st.button("Review the changes", type="primary", icon=":material/rate_review:"):
        st.switch_page("views/review.py")
