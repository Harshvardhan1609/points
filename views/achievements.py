"""Achievements catalog, per-student milestone progress, unlock history, and CRUD view."""

from __future__ import annotations

import html

import pandas as pd
import streamlit as st

from components import render_metric_row, render_styled_dataframe
from db import get_session
from services.achievement_service import (
    AchievementServiceError,
    achievement_unlock_counts,
    create_achievement,
    delete_achievement,
    list_achievements,
    list_student_achievement_progress,
    list_unlock_history,
    update_achievement,
)
from services.settings_service import get_settings
from utils.timezone import to_local


def _render_overview_tab() -> None:
    with get_session() as session:
        achievements = list_achievements(session, include_inactive=True)
        unlock_counts = achievement_unlock_counts(session)
        progress_rows = list_student_achievement_progress(session, only_active_students=True)
        settings = get_settings(session)

    total_unlocks = sum(unlock_counts.values())
    active_badges = sum(1 for a in achievements if a.is_active)

    render_metric_row(
        [
            {"label": "Total Badges", "value": len(achievements), "icon": "🎖️", "tone": "indigo"},
            {"label": "Active Badges", "value": active_badges, "icon": "✅", "tone": "emerald"},
            {"label": "Total Unlocks", "value": total_unlocks, "icon": "🏆", "tone": "amber"},
            {
                "label": "Bonus on Unlock",
                "value": "Enabled" if settings.bonus_on_achievement else "Off",
                "subtitle": "Configurable in Settings",
                "icon": "⚡",
                "tone": "sky",
            },
        ]
    )

    st.subheader("🏅 Achievement Catalog")
    if not achievements:
        st.info("No achievements defined yet.")
    else:
        cols_per_row = min(5, len(achievements))
        for idx in range(0, len(achievements), cols_per_row):
            chunk = achievements[idx : idx + cols_per_row]
            cols = st.columns(len(chunk))
            for col, ach in zip(cols, chunk):
                unlocked_by = unlock_counts.get(ach.id, 0)
                border = "#6366F1" if ach.is_active else "#334155"
                status_tag = "Active" if ach.is_active else "Inactive"
                bonus_line = (
                    f"+{ach.bonus_points} bonus XP"
                    if ach.bonus_points > 0
                    else "No bonus XP"
                )
                with col:
                    st.markdown(
                        f"""
                        <div style="
                            background:#131C31;border:1px solid {border};border-radius:12px;
                            padding:0.9rem;text-align:center;margin-bottom:0.65rem;
                        ">
                            <div style="font-size:1.75rem;">{html.escape(ach.icon)}</div>
                            <div style="font-weight:700;color:#F1F5F9;">{html.escape(ach.name)}</div>
                            <div style="font-size:0.85rem;color:#818CF8;font-weight:600;">
                                {ach.threshold_points:,} XP
                            </div>
                            <div style="font-size:0.75rem;color:#94A3B8;margin-top:0.2rem;">
                                {html.escape(bonus_line)} · {status_tag}
                            </div>
                            <div style="font-size:0.78rem;color:#34D399;margin-top:0.35rem;">
                                Unlocked by {unlocked_by} student(s)
                            </div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

    st.subheader("📊 Per-Student Milestone Progress")
    if not progress_rows:
        st.info("No active students yet.")
    else:
        df_prog = pd.DataFrame(
            [
                {
                    "Code": p.student_code,
                    "Student": p.full_name,
                    "Mode": p.learning_mode,
                    "Current XP": p.current_points,
                    "Unlocked": f"{p.unlocked_count} / {p.total_active_count}",
                    "Next Badge": (
                        f"{p.next_badge_name} ({p.next_badge_threshold} XP)"
                        if p.next_badge_name
                        else "All badges unlocked!"
                    ),
                    "XP Needed": p.points_remaining if p.points_remaining is not None else 0,
                }
                for p in progress_rows
            ]
        )
        render_styled_dataframe(df_prog)


def _render_history_tab() -> None:
    st.info(
        "Reversal policy: Once an achievement is unlocked, it remains permanently unlocked "
        "in the student's history even if a later points transaction is reversed."
    )
    with get_session() as session:
        settings = get_settings(session)
        history = list_unlock_history(session, limit=100)

    rows = [
        {
            "Unlocked At": to_local(h.unlocked_at, tz_name=settings.timezone).strftime("%Y-%m-%d %H:%M"),
            "Badge": f"{h.icon} {h.achievement_name}",
            "Threshold": f"{h.threshold_points} XP",
            "Code": h.student_code,
            "Student": h.student_name,
            "Mode": h.learning_mode,
        }
        for h in history
    ]
    render_styled_dataframe(
        pd.DataFrame(rows),
        empty_message="No achievements have been unlocked yet.",
    )


def _render_manage_tab(acting_admin_id: int) -> None:
    st.subheader("➕ Create Achievement")
    with st.form("add_achievement_form", clear_on_submit=True):
        c1, c2, c3, c4 = st.columns([2, 0.8, 1, 1])
        with c1:
            name = st.text_input("Badge Name *", placeholder="e.g. Consistency Star")
        with c2:
            icon = st.text_input("Icon", value="🏅")
        with c3:
            threshold_points = int(
                st.number_input("Threshold XP *", min_value=1, value=150, step=10)
            )
        with c4:
            bonus_points = int(
                st.number_input("Bonus XP", min_value=0, value=0, step=5)
            )
        description = st.text_input("Description", placeholder="Optional badge description...")
        is_active = st.checkbox("Active", value=True)
        created_btn = st.form_submit_button("➕ Create Badge", type="primary")

    if created_btn:
        try:
            with get_session() as session:
                created = create_achievement(
                    session,
                    acting_admin_id=acting_admin_id,
                    name=name,
                    description=description,
                    threshold_points=threshold_points,
                    icon=icon,
                    bonus_points=bonus_points,
                    is_active=is_active,
                )
            st.success(f"Created achievement '{created.name}' ({created.threshold_points} XP).")
            st.rerun()
        except AchievementServiceError as exc:
            st.error(str(exc))

    st.divider()
    st.subheader("✏️ Edit / Delete Achievement")
    with get_session() as session:
        all_achs = list_achievements(session, include_inactive=True)
        counts = achievement_unlock_counts(session)

    if not all_achs:
        st.info("No achievements available to edit.")
        return

    options = {
        f"{a.icon} {a.name} ({a.threshold_points} XP · {'Active' if a.is_active else 'Inactive'})": a
        for a in all_achs
    }
    selected_label = st.selectbox("Select achievement", list(options.keys()), key="ach_edit_select")
    ach = options[selected_label]

    with st.form(f"edit_achievement_form_{ach.id}"):
        c1, c2, c3, c4 = st.columns([2, 0.8, 1, 1])
        with c1:
            name = st.text_input("Badge Name *", value=ach.name)
        with c2:
            icon = st.text_input("Icon", value=ach.icon)
        with c3:
            threshold_points = int(
                st.number_input(
                    "Threshold XP *",
                    min_value=1,
                    value=int(ach.threshold_points),
                    step=10,
                )
            )
        with c4:
            bonus_points = int(
                st.number_input(
                    "Bonus XP",
                    min_value=0,
                    value=int(ach.bonus_points),
                    step=5,
                )
            )
        description = st.text_input("Description", value=ach.description or "")
        is_active = st.checkbox("Active", value=bool(ach.is_active))
        save_btn = st.form_submit_button("💾 Save Changes", type="primary")

    if save_btn:
        try:
            with get_session() as session:
                updated = update_achievement(
                    session,
                    acting_admin_id=acting_admin_id,
                    achievement_id=ach.id,
                    name=name,
                    description=description,
                    threshold_points=threshold_points,
                    icon=icon,
                    bonus_points=bonus_points,
                    is_active=is_active,
                )
            st.success(f"Updated achievement '{updated.name}'.")
            st.rerun()
        except AchievementServiceError as exc:
            st.error(str(exc))

    unlock_count = counts.get(ach.id, 0)
    if unlock_count > 0:
        st.warning(
            f"'{ach.name}' has been unlocked by {unlock_count} student(s). "
            "Deleting it will soft-deactivate it to preserve unlock history."
        )
        del_label = "🚫 Soft-Deactivate Badge"
    else:
        del_label = "🗑️ Delete Badge"

    confirm_del = st.checkbox(f"Confirm action for '{ach.name}'", key=f"ach_del_confirm_{ach.id}")
    if st.button(del_label, disabled=not confirm_del, key=f"ach_del_btn_{ach.id}"):
        try:
            with get_session() as session:
                outcome = delete_achievement(
                    session,
                    acting_admin_id=acting_admin_id,
                    achievement_id=ach.id,
                )
            st.success(
                f"Soft-deactivated '{ach.name}'."
                if outcome == "deactivated"
                else f"Deleted '{ach.name}'."
            )
            st.rerun()
        except AchievementServiceError as exc:
            st.error(str(exc))


def render() -> None:
    """Render the Achievements view."""
    st.title("🎖️ Achievements")
    st.caption("Milestone badges unlocked automatically as students earn XP.")
    acting_admin_id = st.session_state.get("admin_id")

    tab_overview, tab_history, tab_manage = st.tabs(
        ["🏅 Badges & Progress", "📜 Unlock History", "⚙️ Manage Badges"]
    )
    with tab_overview:
        _render_overview_tab()
    with tab_history:
        _render_history_tab()
    with tab_manage:
        _render_manage_tab(acting_admin_id)
