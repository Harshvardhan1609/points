"""Shared placeholder renderer for initial ClassXP shell views."""

import streamlit as st

from config import APP_NAME


def render_placeholder(title: str, icon: str, description: str) -> None:
    """Render a temporary placeholder shell for a ClassXP navigation view."""
    st.title(f"{icon} {title}")
    st.info(
        f"**{APP_NAME} — {title}** is currently a placeholder view. "
        f"{description}"
    )
