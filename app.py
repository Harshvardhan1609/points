"""ClassXP Streamlit application entrypoint."""

from __future__ import annotations

import re
from collections.abc import Callable

import streamlit as st

from components import inject_global_styles, run_sidebar_navigation
from config import APP_NAME
from db import get_session, init_db
from services.backup_service import run_auto_backup_if_due
from services.settings_service import get_settings
from utils.logging_config import get_logger, setup_logging
from views import (
    achievements,
    activities,
    dashboard,
    leaderboard,
    points,
    reports,
    settings,
    students,
    transactions,
)
from views.auth import logout, require_login


def safe_page_runner(render_fn: Callable[[], None], page_label: str) -> Callable[[], None]:
    """Wrap a view callable so unexpected exceptions are logged and never show raw tracebacks."""

    def _wrapped() -> None:
        try:
            render_fn()
        except Exception as exc:
            logger = get_logger(f"views.{page_label}")
            logger.exception("Unhandled error in view '%s': %s", page_label, exc)
            st.error(
                "An unexpected error occurred while rendering this page. "
                "Please check logs/classxp.log or contact your administrator."
            )

    _wrapped.__name__ = f"safe_{page_label}"
    return _wrapped


@st.cache_resource
def _bootstrap() -> bool:
    """Initialize logging, DB schema/seed, and optional due auto-backup once per server start."""
    setup_logging()
    logger = get_logger("app")
    init_db()
    with get_session() as session:
        auto_bk = run_auto_backup_if_due(session)
        if auto_bk is not None:
            logger.info("Startup auto-backup created: %s", auto_bk.filename)
    logger.info("%s initialized and ready.", APP_NAME)
    return True


def _load_app_name() -> str:
    try:
        with get_session() as session:
            return get_settings(session).app_name
    except Exception:
        return APP_NAME


def _sanitize_error_text(exc: Exception) -> str:
    return re.sub(r"://([^:@\s]+):([^@\s]+)@", r"://\1:***@", str(exc))


def main() -> None:
    """Configure page layout, load theme CSS, enforce auth, and run navigation."""
    try:
        _bootstrap()
    except Exception as exc:
        from sqlalchemy.engine.url import make_url
        import config
        from db.database import reset_db_engine

        st.set_page_config(page_title=APP_NAME, page_icon="🎓", layout="wide")
        diag = ""
        try:
            u = make_url(config.get_database_url())
            diag = (
                f"Host: `{u.host}` · User: `{u.username}` · DB: `{u.database}` · "
                f"Password length: `{len(u.password or '')}`"
            )
        except Exception:
            pass
        st.error(
            "Unable to connect to the Neon PostgreSQL database. "
            "Check your Streamlit Cloud Secrets (`DATABASE_URL` / `DATABASE_URL_UNPOOLED`).\n\n"
            f"**Details:** `{type(exc).__name__}: {_sanitize_error_text(exc)}`"
            + (f"\n\n**Parsed config:** {diag}" if diag else "")
        )
        if st.button("🔄 Retry Connection"):
            reset_db_engine()
            st.cache_resource.clear()
            st.rerun()
        st.stop()

    display_app_name = _load_app_name()

    st.set_page_config(
        page_title=display_app_name,
        page_icon="🎓",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    inject_global_styles()
    require_login()

    page_dashboard = st.Page(
        safe_page_runner(dashboard.render, "dashboard"),
        title="Dashboard",
        icon="📊",
        url_path="dashboard",
        default=True,
    )
    page_students = st.Page(
        safe_page_runner(students.render, "students"),
        title="Students",
        icon="🎓",
        url_path="students",
    )
    page_points = st.Page(
        safe_page_runner(points.render, "points"),
        title="Award / Deduct Points",
        icon="⚡",
        url_path="points",
    )
    page_transactions = st.Page(
        safe_page_runner(transactions.render, "transactions"),
        title="Transactions",
        icon="📜",
        url_path="transactions",
    )
    page_leaderboard = st.Page(
        safe_page_runner(leaderboard.render, "leaderboard"),
        title="Leaderboard",
        icon="🏆",
        url_path="leaderboard",
    )
    page_activities = st.Page(
        safe_page_runner(activities.render, "activities"),
        title="Activities & Categories",
        icon="🏷️",
        url_path="activities",
    )
    page_achievements = st.Page(
        safe_page_runner(achievements.render, "achievements"),
        title="Achievements",
        icon="🎖️",
        url_path="achievements",
    )
    page_reports = st.Page(
        safe_page_runner(reports.render, "reports"),
        title="Reports & Backups",
        icon="📈",
        url_path="reports",
    )
    page_settings = st.Page(
        safe_page_runner(settings.render, "settings"),
        title="Settings & Admin",
        icon="⚙️",
        url_path="settings",
    )

    st.session_state["nav_pages"] = {
        "dashboard": page_dashboard,
        "students": page_students,
        "points": page_points,
        "transactions": page_transactions,
        "leaderboard": page_leaderboard,
        "activities": page_activities,
        "achievements": page_achievements,
        "reports": page_reports,
        "settings": page_settings,
    }

    pages = [
        page_dashboard,
        page_students,
        page_points,
        page_transactions,
        page_leaderboard,
        page_activities,
        page_achievements,
        page_reports,
        page_settings,
    ]

    run_sidebar_navigation(pages, on_logout=logout, app_name=display_app_name)


if __name__ == "__main__":
    main()
