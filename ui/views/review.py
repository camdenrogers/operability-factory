"""Review: what the factory proposes, before anything leaves this machine. Approving opens the PR."""
import streamlit as st

import shared
from opfactory import api

shared.header("Review", "Check the proposed changes, edit the service manifest if needed, then approve. "
                        "Approving opens (or updates) one pull request; nothing is applied until it's merged.")
profile = shared.profile()
service = shared.require_service()
run = api.last_run(service)
if not run:
    st.info("Run the pipeline first.")
    st.stop()
if run["outdated"]:
    st.warning("The last run was made by an older version of the factory. Run the pipeline again to review it.")
    st.stop()
if not run["ok"]:
    failed = next(s for s in run["stages"] if s["status"] == "failed")
    st.error(f"The last run stopped at **{failed['title']}**: {failed['error']}")
    st.stop()

# --- Readiness -------------------------------------------------------------------------------------
readiness = run["readiness"]
before, after = readiness["before"], readiness["after"]
a, b, c = st.columns(3)
a.metric("Readiness before", before["score"])
b.metric("After (projected)", after["score"], delta=after["score"] - before["score"])
c.metric("After (verified now)", after["verified_score"],
         help="Telemetry checks become verified once data arrives after deploy")
with st.expander("Readiness checklist", expanded=False):
    rows = [{"check": a_["name"], "weight": a_["weight"], "before": shared.CHECK[b_["state"]],
             "after": shared.CHECK[a_["state"]], "evidence": a_["evidence"]}
            for b_, a_ in zip(before["checks"], after["checks"])]
    st.markdown(shared.md_table(rows))
    st.caption(":green[:material/check_circle:] pass · :orange[:material/schedule:] projected (proven after deploy) · "
               ":red[:material/cancel:] missing")

# --- Manifest --------------------------------------------------------------------------------------
st.subheader("Service manifest")
st.caption("Owner, tier, description, dependencies and journeys are yours to edit; the rest is detected. "
           "Saved edits apply on the next run.")
edited = api.has_manifest_edits(service)
text = st.text_area("service.yaml", api.manifest_text(service), height=320, label_visibility="collapsed")
s1, s2, _ = st.columns([1, 1, 4])
if s1.button("Save edits", type="primary"):
    try:
        api.save_manifest_text(service, text)
        st.toast("Saved. Re-run the pipeline to apply.", icon=":material/check:")
    except Exception as exc:
        st.error(f"Not saved: {exc}")
if edited and s2.button("Discard edits"):
    api.discard_manifest_edits(service)
    st.rerun()

# --- Changes ---------------------------------------------------------------------------------------
files = api.review(service)
st.subheader(f"Changes ({len(files)} files)")
code = [f for f in files if not f.path.startswith(("operability/", ".github/"))]
generated = [f for f in files if f.path.startswith(("operability/", ".github/"))]
for title, group in [("Code and deploy config", code), ("Operability config and CI", generated)]:
    if not group:
        continue
    st.markdown(f"**{title}**")
    for f in group:
        label = f"`{f.path}` :green[+{f.added}] :red[−{f.removed}]" + (" :blue-badge[new]" if f.new else "")
        with st.expander(f"{label} · {f.reason}"):
            st.code(f.diff, language="diff")

if run["manual_steps"]:
    st.subheader("Before merging")
    for step in dict.fromkeys(run["manual_steps"]):
        st.markdown(f"- [ ] {step}")

# --- Approve ---------------------------------------------------------------------------------------
st.divider()
st.subheader("Approve")
pr = api.pr_status(service, profile)
if pr and pr["state"] == "OPEN":
    st.info(f"An open PR already exists: [{pr['title']}]({pr['url']}). Approving again updates it.")
reviewed = st.checkbox("I've reviewed these changes")
local = api.load_intake(service).repo.url is None
if local:
    st.caption("This service is a local directory, so there's no repository to open a PR in. "
               "The changes are in the run's `changes/` folder.")
if st.button("Approve & open PR", type="primary", icon=":material/send:", disabled=not reviewed or local):
    with st.spinner("Pushing the branch and opening the PR…"):
        try:
            result = api.approve(service, profile)
            st.success(f"{'Opened' if result.created else 'Updated'} [{result.url}]({result.url})")
            st.session_state.pr_url = result.url
        except Exception as exc:
            st.error(str(exc))
