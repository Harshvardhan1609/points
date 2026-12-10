"""Sidebar branding, navigation, logged-in user card, and logout controls."""

from __future__ import annotations

import html
from typing import Callable, Sequence

import streamlit as st

from config import APP_NAME, APP_VERSION


def render_sidebar_brand(app_name: str | None = None) -> None:
    """Render the ClassXP brand header in the sidebar."""
    safe_name = html.escape(app_name or APP_NAME)
    safe_ver = html.escape(APP_VERSION)
    st.sidebar.markdown(
        f"""
        <div class="cxp-brand">
            <span class="cxp-brand-icon">🎓</span>
            <div>
                <p class="cxp-brand-title">{safe_name}</p>
                <p class="cxp-brand-sub">Classroom XP · v{safe_ver}</p>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_sidebar_user(on_logout: Callable[[], None]) -> None:
    """Render the active user profile card and logout button in the sidebar."""
    display_name = html.escape(
        str(st.session_state.get("display_name") or st.session_state.get("username") or "User")
    )
    username = html.escape(str(st.session_state.get("username") or ""))
    role = html.escape(str(st.session_state.get("role") or "teacher"))

    st.sidebar.markdown(
        f"""
        <div class="cxp-user-card">
            <div class="cxp-user-name">👤 {display_name}</div>
            <div class="cxp-user-meta">
                <span>@{username}</span>
                <span class="cxp-role-pill">{role}</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    if st.sidebar.button("🚪 Logout", use_container_width=True, key="sidebar_logout_btn"):
        on_logout()


def run_sidebar_navigation(
    pages: Sequence[st.Page],
    on_logout: Callable[[], None],
    *,
    app_name: str | None = None,
) -> None:
    """Render brand, Streamlit navigation menu, and logged-in user/logout panel."""
    render_sidebar_brand(app_name=app_name)
    nav = st.navigation(list(pages))
    st.sidebar.divider()
    render_sidebar_user(on_logout)
    nav.run()
