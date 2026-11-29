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
with st.container(border=True):
    st.button("Trigger fault", icon=":material/bolt:", disabled=True)
    st.caption("Flips the service's fault-injection flag (added latency and errors) so you can watch the burn-rate "
               "alert fire live. Built in milestone 6.")
