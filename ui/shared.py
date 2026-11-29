"""Layout helpers shared by the pages: styling, sidebar, status display. No business logic."""
from __future__ import annotations

from dataclasses import asdict

import streamlit as st

from opfactory import api

STATUS = {  # pipeline stage status -> (icon, colour)
    "pending": (":material/radio_button_unchecked:", "gray"),
    "running": (":material/progress_activity:", "blue"),
    "done": (":material/check_circle:", "green"),
    "failed": (":material/error:", "red"),
    "skipped": (":material/remove_circle_outline:", "gray"),
}
CHECK = {"pass": ":green[:material/check_circle:]", "projected": ":orange[:material/schedule:]",
         "fail": ":red[:material/cancel:]"}


def style() -> None:
    st.markdown("""<style>
      .block-container {padding-top: 2rem; max-width: 1200px;}
      [data-testid="stMetricValue"] {font-size: 1.8rem;}
      .muted {color: #6b7385; font-size: 0.9rem;}
    </style>""", unsafe_allow_html=True)


def header(title: str, subtitle: str) -> None:
    st.title(title)
    st.markdown(f'<p class="muted">{subtitle}</p>', unsafe_allow_html=True)


def profile():
    """The active factory profile (reloaded each run so edits on the Intake page show up everywhere)."""
    try:
        return api.load_profile(st.session_state.get("profile", "default"))
    except Exception as exc:  # a broken profile file must not take the whole UI down
        st.error(f"Profile can't be loaded: {exc}")
        st.stop()


def sidebar() -> None:
    with st.sidebar:
        st.markdown("### :material/factory: Operability Factory")
        st.caption("Make any service operable, as one reviewed pull request.")
        names = api.services()
        if names:
            current = st.session_state.get("service")
            st.selectbox("Service", names, index=names.index(current) if current in names else 0, key="service")
        else:
            st.info("No services yet. Create one on the Intake page.")
        profiles = api.profiles()
        st.selectbox("Factory profile", profiles, index=profiles.index("default") if "default" in profiles else 0,
                     key="profile")


def service() -> str | None:
    return st.session_state.get("service")


def require_service() -> str:
    name = service()
    if not name:
        st.info("Choose or create a service on the Intake page first.")
        st.stop()
    return name


def _plain(r) -> dict:
    """Stage results arrive as objects during a live run and as dicts from run.json; use dicts."""
    return r if isinstance(r, dict) else asdict(r)


def stage_label(r) -> str:
    r = _plain(r)
    icon, colour = STATUS[r["status"]]
    timing = f" · {r['seconds']:.1f}s" if r["status"] in ("done", "failed") else ""
    return f":{colour}[{icon}] **{r['title']}**{timing}"


def render_log(r) -> None:
    """A stage's decision log, warnings and error."""
    r = _plain(r)
    for entry in r["log"]:
        why = f"  \n  <span class='muted'>why: {entry['why']}</span>" if entry["why"] else ""
        st.markdown(f"- {entry['decision']}{why}", unsafe_allow_html=True)
    for w in r["warnings"]:
        st.warning(w, icon=":material/warning:")
    if r["error"]:
        st.error(r["error"], icon=":material/error:")


def md_table(rows: list[dict]) -> str:
    """A Markdown table (so cells can hold icons and formatting)."""
    if not rows:
        return ""
    cols = list(rows[0])
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join(str(r[c]).replace("|", "\\|") for c in cols) + " |" for r in rows]
    return "\n".join(lines)
