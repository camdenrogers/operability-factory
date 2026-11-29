"""Operability Factory UI. Run with:  .venv/bin/streamlit run ui/app.py

The UI holds no business logic: every page calls opfactory.api and lays out what it returns.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import streamlit as st  # noqa: E402

st.set_page_config(page_title="Operability Factory", page_icon=":material/factory:", layout="wide")

import shared  # noqa: E402

shared.style()
pages = st.navigation({
    "Onboard a service": [
        st.Page("views/intake.py", title="Intake", icon=":material/input:", default=True),
        st.Page("views/run.py", title="Run", icon=":material/play_circle:"),
        st.Page("views/review.py", title="Review", icon=":material/rate_review:"),
        st.Page("views/result.py", title="Result", icon=":material/monitoring:"),
    ],
})
shared.sidebar()
pages.run()
