"""Unified XP Leaderboard view with top-3 podium, period filters, and mode preservation."""

from __future__ import annotations

import base64
import html
from pathlib import Path

import streamlit as st

from config import BASE_DIR
from db import get_session
from services.leaderboard_service import LeaderboardEntry, get_leaderboard
from services.settings_service import get_settings
from services.student_service import generate_initials_avatar_bytes
from utils.timezone import to_local

_MEDALS = {
    1: ("🥇", "#FACC15", "rgba(250, 204, 21, 0.16)"),
    2: ("🥈", "#CBD5E1", "rgba(203, 213, 225, 0.16)"),
    3: ("🥉", "#F97316", "rgba(249, 115, 22, 0.16)"),
}


def _entry_avatar_uri(entry: LeaderboardEntry) -> str:
    raw: bytes | None = None
    if entry.photo_path:
        candidate = Path(entry.photo_path)
        if not candidate.is_absolute():
            candidate = BASE_DIR / candidate
        if candidate.exists() and candidate.is_file():
            raw = candidate.read_bytes()
    if raw is None:
        raw = generate_initials_avatar_bytes(entry.full_name, entry.student_code)
    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _mode_chip_html(mode: str) -> str:
    is_online = mode == "Online"
    bg = "rgba(14, 165, 233, 0.18)" if is_online else "rgba(16, 185, 129, 0.18)"
    fg = "#38BDF8" if is_online else "#34D399"
    icon = "💻" if is_online else "🏫"
    return (
        f'<span style="display:inline-block;padding:0.15rem 0.55rem;border-radius:999px;'
        f'background:{bg};color:{fg};font-size:0.75rem;font-weight:600;">'
        f'{icon} {html.escape(mode)}</span>'
    )


def _format_recent_activity(entry: LeaderboardEntry, tz_name: str) -> str:
    if entry.last_activity_at is None:
        return "No activity in period"
    sign = "+" if (entry.last_activity_delta or 0) > 0 else ""
    local_time = to_local(entry.last_activity_at, tz_name=tz_name).strftime("%d %b, %H:%M")
    reason = html.escape(entry.last_activity_reason or "")
    return f"{sign}{entry.last_activity_delta} XP · {reason} ({local_time})"


def _render_podium(entries: list[LeaderboardEntry], tz_name: str) -> None:
    podium_entries = entries[:3]
    if not podium_entries:
        return

    st.subheader("🏅 Top Performers Podium")
    cols = st.columns(len(podium_entries))
    for col, entry in zip(cols, podium_entries):
        medal, border_color, bg_glow = _MEDALS.get(
            entry.rank, ("🏅", "#6366F1", "rgba(99, 102, 241, 0.16)")
        )
        avatar_uri = _entry_avatar_uri(entry)
        safe_name = html.escape(entry.full_name)
        safe_code = html.escape(entry.student_code)
        recent_str = _format_recent_activity(entry, tz_name)

        with col:
            st.markdown(
                f"""
                <div style="
                    background: linear-gradient(180deg, #1A2540 0%, #131C31 100%);
                    border: 1px solid {border_color};
                    box-shadow: 0 10px 26px {bg_glow};
                    border-radius: 16px;
                    padding: 1.1rem;
                    text-align: center;
                    margin-bottom: 0.75rem;
                ">
                    <div style="font-size:1.7rem;margin-bottom:0.35rem;">{medal} #{entry.rank}</div>
                    <img src="{avatar_uri}" alt="{safe_name}" style="
                        width:68px;height:68px;border-radius:50%;
                        border:2px solid {border_color};margin-bottom:0.5rem;
                    " />
                    <div style="font-size:1.05rem;font-weight:700;color:#F1F5F9;">{safe_name}</div>
                    <div style="font-size:0.78rem;color:#94A3B8;margin-bottom:0.45rem;">{safe_code}</div>
                    <div style="margin-bottom:0.5rem;">{_mode_chip_html(entry.learning_mode)}</div>
                    <div style="font-size:1.5rem;font-weight:800;color:{border_color};margin-bottom:0.35rem;">
                        {entry.points:,} XP
                    </div>
                    <div style="font-size:0.78rem;color:#94A3B8;">{recent_str}</div>
                </div>
                """,
                unsafe_allow_html=True,
            )
            if st.button(
                "👤 Profile",
                key=f"lb_podium_prof_{entry.student_id}",
                use_container_width=True,
            ):
                st.session_state["lb_profile_id"] = entry.student_id
                st.rerun()


def _render_ranked_list(entries: list[LeaderboardEntry], tz_name: str) -> None:
    st.subheader("📋 Full Unified Rankings")
    for entry in entries:
        medal_prefix = _MEDALS[entry.rank][0] + " " if entry.rank in _MEDALS else ""
        avatar_uri = _entry_avatar_uri(entry)
        safe_name = html.escape(entry.full_name)
        safe_code = html.escape(entry.student_code)
        recent_str = _format_recent_activity(entry, tz_name)

        col_row, col_btn = st.columns([5.2, 1])
        with col_row:
            st.markdown(
                f"""
                <div style="
                    display:flex;align-items:center;justify-content:space-between;gap:1rem;
                    flex-wrap:wrap;
                    background:#131C31;border:1px solid #26334D;border-radius:12px;
                    padding:0.75rem 1rem;margin-bottom:0.5rem;
                ">
                    <div style="display:flex;align-items:center;gap:0.85rem;min-width:220px;">
                        <div style="font-size:1.1rem;font-weight:700;min-width:3.2rem;color:#F1F5F9;">
                            {medal_prefix}#{entry.rank}
                        </div>
                        <img src="{avatar_uri}" alt="{safe_name}" style="width:42px;height:42px;border-radius:50%;" />
                        <div>
                            <div style="font-weight:600;color:#F1F5F9;">{safe_name}</div>
                            <div style="font-size:0.78rem;color:#94A3B8;">{safe_code}</div>
                        </div>
                        <div>{_mode_chip_html(entry.learning_mode)}</div>
                    </div>
                    <div style="flex:1;min-width:180px;font-size:0.84rem;color:#94A3B8;">
                        {recent_str}
                    </div>
                    <div style="font-size:1.15rem;font-weight:700;color:#818CF8;min-width:85px;text-align:right;">
                        {entry.points:,} XP
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with col_btn:
            if st.button(
                "👤 Profile",
                key=f"lb_row_prof_{entry.student_id}",
                use_container_width=True,
            ):
                st.session_state["lb_profile_id"] = entry.student_id
                st.rerun()


def render() -> None:
    """Render the unified ClassXP Leaderboard view or an opened Student Profile."""
    profile_student_id = st.session_state.get("lb_profile_id")
    if profile_student_id is not None:
        from views.student_profile import render_student_profile

        render_student_profile(
            int(profile_student_id),
            back_label="← Back to Leaderboard",
            state_key="lb_profile_id",
        )
        return

    st.title("🏆 Leaderboard")

    col_period, col_mode, col_search = st.columns([1.2, 1, 1.8])
    with col_period:
        period_label = st.selectbox(
            "Period",
            ["All-time", "Weekly", "Monthly"],
            key="lb_period",
        )
    with col_mode:
        mode_filter = st.selectbox(
            "Mode Filter",
            ["All", "Online", "Offline"],
            key="lb_mode",
        )
    with col_search:
        search = st.text_input(
            "Search Student",
            placeholder="Filter by name or STU-code...",
            key="lb_search",
        )

    period_key = period_label.lower().replace("-", "_")

    with get_session() as session:
        settings = get_settings(session)
        entries = get_leaderboard(
            session,
            period=period_key,
            learning_mode=mode_filter,
            search=search,
        )

    rank_style = "Shared ranks on ties" if settings.leaderboard_tie_break == "shared_rank" else "Strict ordering"
    st.caption(
        f"Unified ranking across all Active students ({rank_style}; "
        f"tie-break: points DESC → earliest credit time ASC → name ASC; timezone: {settings.timezone}). "
        "Filtering by Online/Offline preserves each student's original rank."
    )

    if not entries:
        st.info("No active students match the selected leaderboard filters.")
        return

    _render_podium(entries, settings.timezone)
    _render_ranked_list(entries, settings.timezone)
