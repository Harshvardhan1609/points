"""Reusable UI components and global CSS loader for ClassXP."""

from __future__ import annotations

import streamlit as st

from config import ASSETS_DIR
from components.cards import metric_card, render_metric_row
from components.sidebar import render_sidebar_brand, render_sidebar_user, run_sidebar_navigation
from components.tables import render_styled_dataframe


def inject_global_styles() -> None:
    """Load assets/styles.css into the Streamlit page."""
    css_path = ASSETS_DIR / "styles.css"
    if css_path.exists():
        css = css_path.read_text(encoding="utf-8")
        st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)


__all__ = [
    "inject_global_styles",
    "metric_card",
    "render_metric_row",
    "render_sidebar_brand",
    "render_sidebar_user",
    "run_sidebar_navigation",
    "render_styled_dataframe",
]
