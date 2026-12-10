"""Authentication UI views, session guard, sidebar logout, and password change."""

from __future__ import annotations

import streamlit as st

from config import APP_NAME, MIN_PASSWORD_LENGTH
from db import get_session
from services.auth_service import (
    AuthError,
    authenticate,
    change_password,
    get_active_admin,
)

_AUTH_SESSION_KEYS = (
    "admin_id",
    "username",
    "display_name",
    "role",
    "must_change_password",
)


def _clear_auth_session() -> None:
    for key in _AUTH_SESSION_KEYS:
        st.session_state.pop(key, None)


def logout() -> None:
    """Clear authentication state and rerun to show the login screen."""
    _clear_auth_session()
    st.rerun()


def _inject_auth_card_styles() -> None:
    st.markdown(
        """
        <style>
        [data-testid="stSidebar"], [data-testid="collapsedControl"] {
            display: none;
        }
        .classxp-auth-header {
            text-align: center;
            margin-bottom: 1rem;
        }
        .classxp-auth-header h1 {
            margin-bottom: 0.25rem;
            font-size: 2rem;
            color: #F9FAFB;
        }
        .classxp-auth-header p {
            color: #9CA3AF;
            font-size: 0.95rem;
            margin: 0;
        }
        div[data-testid="stForm"] {
            background-color: #161B26;
            border: 1px solid #2A3244;
            border-radius: 14px;
            padding: 1.5rem 1.75rem;
            box-shadow: 0 18px 40px rgba(0, 0, 0, 0.45);
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_login_view() -> None:
    """Render a centered dark-theme login card."""
    _inject_auth_card_styles()
    st.markdown("<div style='height: 6vh;'></div>", unsafe_allow_html=True)

    _, center_col, _ = st.columns([1, 1.35, 1])
    with center_col:
        st.markdown(
            f"""
            <div class="classxp-auth-header">
                <h1>🎓 {APP_NAME}</h1>
                <p>Classroom XP Tracker · Sign in to continue</p>
            </div>
            """,
            unsafe_allow_html=True,
        )

        with st.form("login_form", clear_on_submit=False):
            username = st.text_input("Username", placeholder="Enter your username")
            password = st.text_input(
                "Password",
                type="password",
                placeholder="Enter your password",
            )
            submitted = st.form_submit_button(
                "Sign In",
                type="primary",
                use_container_width=True,
            )

        if submitted:
            with get_session() as session:
                result = authenticate(session, username, password)
            if result.success:
                st.session_state["admin_id"] = result.admin_id
                st.session_state["username"] = result.username
                st.session_state["display_name"] = result.display_name
                st.session_state["role"] = result.role
                st.session_state["must_change_password"] = result.must_change_password
                st.rerun()
            else:
                st.error(result.error or "Authentication failed.")

        st.caption(
            "First run? Sign in with the temporary `admin` credentials documented in README.md."
        )


def render_change_password_form(*, forced: bool = False, form_key: str = "change_password_form") -> None:
    """Render the change-password form (current, new, confirm)."""
    with st.form(form_key, clear_on_submit=True):
        current_password = st.text_input("Current Password", type="password")
        new_password = st.text_input(
            "New Password",
            type="password",
            help=f"Minimum {MIN_PASSWORD_LENGTH} characters.",
        )
        confirm_password = st.text_input("Confirm New Password", type="password")
        st.caption(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.")
        submitted = st.form_submit_button(
            "Update Password",
            type="primary",
            use_container_width=True,
        )

    if submitted:
        acting_admin_id = st.session_state.get("admin_id")
        try:
            with get_session() as session:
                change_password(
                    session,
                    acting_admin_id=acting_admin_id,
                    current_password=current_password,
                    new_password=new_password,
                    confirm_password=confirm_password,
                )
        except AuthError as exc:
            st.error(str(exc))
            return

        st.session_state["must_change_password"] = False
        st.success("Password updated successfully.")
        if forced:
            st.rerun()


def _render_forced_password_change_view() -> None:
    _inject_auth_card_styles()
    st.markdown("<div style='height: 4vh;'></div>", unsafe_allow_html=True)

    _, center_col, _ = st.columns([1, 1.5, 1])
    with center_col:
        st.markdown(
            f"""
            <div class="classxp-auth-header">
                <h1>🔐 Password Change Required</h1>
                <p>{APP_NAME} · Signed in as <strong>{st.session_state.get("username", "")}</strong></p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        st.warning("You must change your temporary password before accessing the dashboard.")
        render_change_password_form(forced=True, form_key="forced_change_password_form")
        if st.button("Logout", use_container_width=True):
            logout()


def render_sidebar_account() -> None:
    """Render the signed-in account badge and logout button in the sidebar."""
    display_name = st.session_state.get("display_name") or st.session_state.get("username") or "User"
    role = (st.session_state.get("role") or "").capitalize()
    st.sidebar.markdown(f"**👤 {display_name}**  \n`{st.session_state.get('username', '')}` · {role}")
    if st.sidebar.button("🚪 Logout", use_container_width=True):
        logout()
    st.sidebar.divider()


def require_login() -> int:
    """Enforce authentication (and first-login password change) before rendering any view."""
    admin_id = st.session_state.get("admin_id")
    if not admin_id:
        _clear_auth_session()
        render_login_view()
        st.stop()

    with get_session() as session:
        admin = get_active_admin(session, admin_id)
        if admin is None:
            _clear_auth_session()
            render_login_view()
            st.stop()

        st.session_state["username"] = admin.username
        st.session_state["display_name"] = admin.display_name
        st.session_state["role"] = admin.role
        st.session_state["must_change_password"] = admin.must_change_password
        resolved_id = admin.id
        must_change = admin.must_change_password

    if must_change:
        _render_forced_password_change_view()
        st.stop()

    return resolved_id
