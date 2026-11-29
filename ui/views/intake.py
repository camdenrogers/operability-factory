"""Intake: the service, its connections, the factory profile and the central platform."""
import pandas as pd
import streamlit as st

import shared
from opfactory import api

shared.header("Intake", "Tell the factory about a service. Everything here is saved as YAML (config-as-code).")
profile = shared.profile()
service_tab, connections_tab, profile_tab, platform_tab = st.tabs(
    [":material/deployed_code: Service", ":material/cable: Connections", ":material/tune: Factory profile",
     ":material/hub: Platform"])

# --- Service --------------------------------------------------------------------------------------
with service_tab:
    service = shared.service()
    if service:
        draft = st.session_state.get("last_draft")
        if draft and draft.service_name == service:
            st.success(f"Drafted **{service}** ({draft.criticality}). Review it below before running.")
            for j in draft.journeys:
                st.markdown(f"- **{j.name}**: `{'`, `'.join(j.routes)}`  \n  <span class='muted'>{j.why}</span>",
                            unsafe_allow_html=True)
            if draft.open_questions:
                with st.expander(f"Open questions for you ({len(draft.open_questions)})", expanded=True):
                    for q in draft.open_questions:
                        st.markdown(f"- {q}")

        st.markdown(f"#### `{service}` intake")
        text = st.text_area("services/<name>/intake.yaml", api.intake_text(service), height=380,
                            label_visibility="collapsed")
        save, scan, _ = st.columns([1, 1, 4])
        if save.button("Save intake", type="primary"):
            try:
                api.save_intake_text(service, text)
                st.toast("Intake saved", icon=":material/check:")
            except Exception as exc:
                st.error(f"Not saved: {exc}")
        if scan.button("Scan the repo", help="What the factory sees: components, deploy config, routes"):
            with st.spinner("Scanning…"):
                try:
                    source = api.load_intake(service).repo
                    st.session_state.scan = api.scan_repo(source.url or source.path, source.ref)
                except Exception as exc:
                    st.error(str(exc))
        scan_result = st.session_state.get("scan")
        if scan_result:
            with st.container(border=True):
                st.caption(f"{scan_result['source']} · {scan_result['files']} files · CI: {scan_result['ci'] or 'none'}"
                           f" · CODEOWNERS: {', '.join(scan_result['codeowners']) or 'none'}")
                st.dataframe(pd.DataFrame([{
                    "component": c["path"], "language": c["language"], "framework": c["framework"],
                    "language pack": "yes" if c["supported"] else "not yet", "routes": len(c["routes"]),
                } for c in scan_result["components"]]), hide_index=True, use_container_width=True)
                st.markdown("**Deploy config:** " + (", ".join(f"`{d}`" for d in scan_result["deploy"]) or "none found"))

    st.divider()
    with st.expander("Add a service", icon=":material/add_circle:", expanded=not shared.service()):
        new_col, draft_col = st.columns(2)
        with new_col, st.container(border=True):
            st.markdown("##### :material/edit_note: Draft with the agent")
            st.caption("The agent reads the repo and proposes journeys, owner and tier, with its reasons and open "
                       "questions. Journeys may only use routes found in the code.")
            repo = st.text_input("Git URL or local path", placeholder="https://github.com/org/service")
            name = st.text_input("Service name (optional)", placeholder="let the agent propose one")
            agent_ok = api.check_agent(profile)
            if st.button("Draft intake", type="primary", disabled=not (repo and agent_ok.ok),
                         help=None if agent_ok.ok else agent_ok.message):
                with st.spinner("Reading the repository and drafting…"):
                    try:
                        drafted, draft, usage = api.draft_intake(repo, name or None, profile)
                        st.session_state.service = drafted
                        st.session_state.last_draft = draft
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))
        with draft_col, st.container(border=True):
            st.markdown("##### :material/add: Start from a template")
            st.caption("Write the intake yourself; replace the placeholder journey with real ones.")
            repo2 = st.text_input("Git URL or local path ", key="tmpl_repo")
            name2 = st.text_input("Service name", key="tmpl_name", placeholder="lowercase-with-hyphens")
            owner = st.text_input("Owner", key="tmpl_owner")
            tier = st.selectbox("Criticality", list(profile.tiers), index=min(1, len(profile.tiers) - 1))
            if st.button("Create", disabled=not (repo2 and name2 and owner)):
                try:
                    api.save_intake_text(name2, api.new_intake_text(name2, repo2, owner, tier))
                    st.session_state.service = name2
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

# --- Connections ----------------------------------------------------------------------------------
with connections_tab:
    st.caption("Sources the factory reads and backends it configures. Greyed-out connectors are planned.")
    cols = st.columns(3)
    for i, c in enumerate(api.connectors()):
        with cols[i % 3], st.container(border=True):
            badge = "" if c.available else " :gray-badge[Coming soon]"
            st.markdown(f"**{c.name}**{badge}")
            st.caption(c.description)
            if not c.available:
                st.button("Connect", key=f"conn_{i}", disabled=True)
                continue
            if st.button("Test connection", key=f"conn_{i}"):
                if c.kind == "source":
                    service = shared.service()
                    if not service:
                        st.warning("Choose a service first")
                        continue
                    intake = api.load_intake(service)
                    result = api.check_repo(intake.repo.url or intake.repo.path)
                else:
                    result = api.check_grafana(profile)
                (st.success if result.ok else st.error)(result.message)
    with st.container(border=True):
        agent = api.check_agent(profile)
        st.markdown("**Claude agent** " + (":green-badge[Ready]" if agent.ok else ":orange-badge[Off]"))
        st.caption(f"Drafts intakes, edits Helm charts, writes runbook notes; every answer is validated in code. "
                   f"{agent.message}.")

# --- Factory profile ------------------------------------------------------------------------------
with profile_tab:
    st.caption(f"Defaults for every service onboarded with profile **{st.session_state.get('profile', 'default')}**. "
               "Saved to `profiles/<name>.yaml`; comments are kept.")
    tiers = pd.DataFrame([{"tier": name, "availability": t.availability,
                           "latency threshold (s)": t.latency.threshold_seconds, "latency target": t.latency.target}
                          for name, t in profile.tiers.items()])
    st.markdown("##### SLO targets by criticality tier")
    edited_tiers = st.data_editor(tiers, hide_index=True, disabled=["tier"], use_container_width=True)
    st.markdown("##### Burn-rate alerts")
    burns = pd.DataFrame([b.model_dump() for b in profile.burn_rates])
    edited_burns = st.data_editor(burns, hide_index=True, disabled=["name"], use_container_width=True)
    left, right = st.columns(2)
    window = left.text_input("SLO window", profile.slo_window)
    absent = right.text_input("Heartbeat: alert when no telemetry for", profile.heartbeat.absent_for)
    if st.button("Save profile", type="primary"):
        updates = {"slo_window": window, "heartbeat.absent_for": absent}
        for _, row in edited_tiers.iterrows():
            updates[f"tiers.{row['tier']}.availability"] = float(row["availability"])
            updates[f"tiers.{row['tier']}.latency.threshold_seconds"] = float(row["latency threshold (s)"])
            updates[f"tiers.{row['tier']}.latency.target"] = float(row["latency target"])
        for i, row in edited_burns.iterrows():
            for col in ("factor", "long_window", "short_window", "for_duration", "severity"):
                value = row[col]
                updates[f"burn_rates.{i}.{col}"] = float(value) if col == "factor" else str(value)
        try:
            api.update_profile(st.session_state.get("profile", "default"), updates)
            st.toast("Profile saved", icon=":material/check:")
        except ValueError as exc:
            st.error(str(exc))

# --- Platform -------------------------------------------------------------------------------------
with platform_tab:
    c = profile.platform.collector
    st.caption("The central OpenTelemetry collector every service sends to. Only it holds the backend credential.")
    a, b = st.columns(2)
    a.metric("Collector mode", c.mode)
    b.metric("Ingest key required", "yes" if c.ingest_key_required else "no")
    st.markdown(f"**Endpoint:** `{c.endpoint or 'not deployed yet'}`")
    if st.button("Check status"):
        with st.spinner("Checking…"):
            for line in api.platform_status(profile):
                st.markdown(f"- {line}")
    with st.expander("Admin actions"):
        st.caption("Deploying opens a PR (merge it to deploy). Linking points services at an existing collector.")
        if st.button("Open or update the collector deploy PR", disabled=c.mode != "deploy"):
            with st.spinner("Validating and opening the PR…"):
                try:
                    _, result = api.deploy_collector(profile)
                    st.success(f"{'Opened' if result.created else 'Updated'} {result.url}")
                except Exception as exc:
                    st.error(str(exc))
        endpoint = st.text_input("Existing collector endpoint (OTLP/HTTP)")
        if st.button("Link existing collector", disabled=not endpoint):
            try:
                api.link_collector(st.session_state.get("profile", "default"), endpoint)
                st.success("Linked. New onboarding runs send to this collector.")
            except ValueError as exc:
                st.error(str(exc))
