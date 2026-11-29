"""Result: the PR, the dashboard, live SLO status and the platform collector."""
import streamlit as st

import shared
from opfactory import api

shared.header("Result", "Where the onboarding stands: the pull request, the dashboard and live SLO status.")
profile = shared.profile()
service = shared.require_service()

pr = api.pr_status(service, profile)
dashboard = api.dashboard_url(service, profile)
a, b = st.columns(2)
with a, st.container(border=True):
    st.markdown("##### :material/merge: Pull request")
    if pr:
        state = {"OPEN": ":blue-badge[Open]", "MERGED": ":green-badge[Merged]", "CLOSED": ":gray-badge[Closed]"}
        st.markdown(f"{state.get(pr['state'], pr['state'])} [{pr['title']}]({pr['url']})")
        st.caption("After merge, the service's CI plans and applies through the platform's central workflow.")
    else:
        st.caption("No PR yet. Approve the changes on the Review page.")
with b, st.container(border=True):
    st.markdown("##### :material/dashboard: Dashboard")
    if dashboard:
        st.link_button("Open in Grafana", dashboard, icon=":material/open_in_new:")
        st.caption("Exists once the PR is merged and applied.")

st.subheader("SLO status")
key = f"slos-{service}"
if st.button("Refresh from Grafana", icon=":material/refresh:") or key not in st.session_state:
    with st.spinner("Querying…"):
        st.session_state[key] = api.slo_status(service, profile)
statuses = st.session_state[key]
if not statuses:
    st.caption("Run the pipeline to define SLOs.")
for s in statuses or []:
    with st.container(border=True):
        left, mid, right = st.columns([3, 1, 1])
        left.markdown(f"**{s.name}**  \n<span class='muted'>{s.journey}</span>", unsafe_allow_html=True)
        mid.metric("Target", f"{s.target:.2%}")
        if s.sli is None:
            right.metric("SLI", "—", help=s.note)
            st.caption(s.note)
        else:
            right.metric("SLI", f"{s.sli:.3%}")
            st.progress(min(max(s.budget_remaining, 0.0), 1.0),
                        text=f"Error budget remaining: {s.budget_remaining:.0%}")

st.subheader("Platform")
with st.container(border=True):
    if st.button("Check the central collector", icon=":material/hub:"):
        for line in api.platform_status(profile):
            st.markdown(f"- {line}")

st.subheader("Prove it")
st.caption("Send steady traffic, inject a fault, and watch a burn-rate alert fire. The fault switch only works in "
           "the test environment, and only with the platform ingest key.")
intake = api.load_intake(service)
if not intake.url:
    st.info("Add the environment's `url` to the intake to send traffic and switch faults.")
    st.stop()

traffic_col, fault_col = st.columns(2)
with traffic_col, st.container(border=True):
    st.markdown("##### :material/trending_up: Traffic")
    st.caption(f"Replays the journeys' probe requests against {intake.url}.")
    minutes = st.number_input("Minutes", 5, 240, 60, step=5)
    rps = st.number_input("Requests per second", 0.2, 5.0, 1.0, step=0.2)
    start, stop = st.columns(2)
    if start.button("Start traffic", type="primary", icon=":material/play_arrow:"):
        api.start_traffic(service, minutes, rps)
    if stop.button("Stop traffic", icon=":material/stop:"):
        api.stop_traffic(service)

    @st.fragment(run_every=10)
    def traffic_status():
        s = api.traffic_status(service)
        badge = ":green-badge[Running]" if s["running"] else ":gray-badge[Stopped]"
        st.markdown(f"{badge} {s.get('last') or ''}")
    traffic_status()

with fault_col, st.container(border=True):
    st.markdown("##### :material/bolt: Fault")
    st.caption("Makes a share of requests fail (503) and/or adds latency, inside the instrumented app.")
    error_rate = st.slider("Error rate", 0.0, 1.0, 0.5, 0.05)
    latency = st.number_input("Added latency (ms)", 0, 5000, 0, step=100)
    fault_minutes = st.number_input("Fault lasts (minutes)", 1, 60, 15)
    trigger, stop_fault = st.columns(2)
    try:
        if trigger.button("Trigger fault", type="primary", icon=":material/bolt:"):
            api.fault(service, profile, "start", error_rate=error_rate, latency_ms=latency, minutes=fault_minutes)
        if stop_fault.button("Stop fault", icon=":material/healing:"):
            api.fault(service, profile, "stop")
    except Exception as exc:
        st.error(str(exc))

    @st.fragment(run_every=10)
    def fault_status():
        try:
            f = api.fault(service, profile, "status")
            if f["active"]:
                st.markdown(f":red-badge[Active] {f['error_rate']:.0%} errors, +{f['latency_ms']} ms, "
                            f"{f['seconds_left'] // 60} min left")
            else:
                st.markdown(f":gray-badge[Off] environment `{f['environment']}`")
        except Exception as exc:
            st.caption(f"Fault switch unavailable: {exc}")
    fault_status()

st.subheader("Alerts")


@st.fragment(run_every=15)
def alert_board():
    try:
        rules = api.alerts(service, profile)
    except Exception as exc:
        st.caption(f"Can't read alerts: {exc}")
        return
    badge = {"firing": ":red-badge[Firing]", "pending": ":orange-badge[Pending]", "inactive": ":green-badge[OK]"}
    st.markdown(shared.md_table([{"alert": r["name"], "state": badge.get(r["state"], r["state"]),
                                  "severity": r["severity"] or "", "since": (r["since"] or "")[:19]} for r in rules]))
    st.caption("Refreshes every 15 s. A fast-burn alert needs a few minutes of errors, then holds for 2 minutes "
               "before firing.")


alert_board()

st.subheader("Verified readiness")
ready = api.readiness(service, profile)
if st.button("Verify now", icon=":material/verified:", help="Checks metrics, traces, logs and alert history"):
    with st.spinner("Checking the backend…"):
        try:
            api.verify(service, profile)
            ready = api.readiness(service, profile)
        except Exception as exc:
            st.error(str(exc))
if ready:
    a, b, c = st.columns(3)
    a.metric("Before", ready["before"]["score"])
    b.metric("Now (verified)", ready["after"]["verified_score"], delta=ready["after"]["verified_score"] - ready["before"]["score"])
    c.metric("Projected", ready["after"]["score"])
    with st.expander("Checklist"):
        st.markdown(shared.md_table([{"check": c_["name"], "state": shared.CHECK[c_["state"]], "evidence": c_["evidence"]}
                                     for c_ in ready["after"]["checks"]]))
