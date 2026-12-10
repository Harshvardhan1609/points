"""Individual student profile view with Plotly progression chart, badges, and shortcuts."""

from __future__ import annotations

import base64
import html
from datetime import timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from components import render_metric_row, render_styled_dataframe
from db import get_session
from services.points_service import PointsServiceError, award, deduct, list_active_categories
from services.profile_service import StudentProfileData, get_student_profile
from services.student_service import get_student_avatar_bytes
from utils.timezone import to_local, utc_now


def _build_progression_chart(profile: StudentProfileData) -> go.Figure:
    times = [p.timestamp_local for p in profile.progression]
    balances = [p.balance_after for p in profile.progression]
    hover_texts = [
        f"{p.timestamp_local.strftime('%d %b %Y %H:%M')}<br>"
        f"Balance: <b>{p.balance_after} XP</b> ({p.delta:+d})<br>"
        f"Reason: {html.escape(p.reason)}"
        for p in profile.progression
    ]

    fig = go.Figure(
        data=[
            go.Scatter(
                x=times,
                y=balances,
                mode="lines+markers",
                line={"color": "#818CF8", "width": 3},
                marker={"color": "#38BDF8", "size": 8, "line": {"color": "#0B1120", "width": 1.5}},
                fill="tozeroy",
                fillcolor="rgba(99, 102, 241, 0.14)",
                text=hover_texts,
                hoverinfo="text",
            )
        ]
    )
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(19,28,49,0.75)",
        margin={"l": 20, "r": 20, "t": 20, "b": 20},
        height=320,
        xaxis_title="Date & Time",
        yaxis_title="Cumulative XP Balance",
        xaxis={"gridcolor": "#26334D"},
        yaxis={"gridcolor": "#26334D", "zerolinecolor": "#475569"},
    )
    return fig


@st.dialog("⚡ Quick Award / Deduct")
def _quick_points_dialog(student_id: int, student_name: str, acting_admin_id: int) -> None:
    st.markdown(f"Target student: **{student_name}**")
    with get_session() as session:
        cats = list_active_categories(session)

    mode = st.radio("Mode", ["Award (+)", "Deduct (-)"], horizontal=True, key="prof_quick_mode")
    is_award = mode.startswith("Award")
    cat_options = {f"{c.name} ({c.default_points} XP)": c for c in cats}
    cat_keys = ["Custom"] + list(cat_options.keys())
    picked_cat = st.selectbox("Category", cat_keys, key="prof_quick_cat")

    default_pts = cat_options[picked_cat].default_points if picked_cat != "Custom" else 10
    default_reason = cat_options[picked_cat].name if picked_cat != "Custom" else ""
    cat_id = cat_options[picked_cat].id if picked_cat != "Custom" else None

    pts = int(st.number_input("Points", min_value=1, value=int(default_pts), step=1, key="prof_quick_pts"))
    reason = st.text_input("Reason *", value=default_reason, key="prof_quick_reason")
    comments = st.text_input("Comments (optional)", key="prof_quick_comments")

    if st.button("⚡ Submit", type="primary", use_container_width=True, key="prof_quick_submit"):
        try:
            with get_session() as session:
                fn = award if is_award else deduct
                res = fn(
                    session,
                    student_id=student_id,
                    points=pts,
                    reason=reason,
                    comments=comments or None,
                    category_id=cat_id,
                    admin_id=acting_admin_id,
                )
            if res.transaction is not None:
                st.toast(
                    f"Updated {student_name}: {res.transaction.balance_after} XP",
                    icon="⚡",
                )
            st.rerun()
        except PointsServiceError as exc:
            st.error(str(exc))


def render_student_profile(
    student_id: int,
    *,
    back_label: str = "← Back",
    state_key: str = "profile_student_id",
) -> None:
    """Render the full individual student profile view."""
    top_left, top_right = st.columns([1.2, 3.8])
    with top_left:
        if st.button(back_label, key=f"profile_back_{state_key}", use_container_width=True):
            st.session_state.pop(state_key, None)
            st.rerun()

    # Date-range filter controls
    today_local = to_local(utc_now()).date()
    col_scope, col_start, col_end = st.columns([1.4, 1, 1])
    with col_scope:
        scope = st.radio(
            "Stats Date Filter",
            ["All Time", "Custom Range"],
            horizontal=True,
            key=f"prof_scope_{student_id}",
        )
    start_date = None
    end_date = None
    if scope == "Custom Range":
        with col_start:
            start_date = st.date_input(
                "From",
                value=today_local - timedelta(days=30),
                key=f"prof_start_{student_id}",
            )
        with col_end:
            end_date = st.date_input(
                "To",
                value=today_local,
                key=f"prof_end_{student_id}",
            )

    with get_session() as session:
        profile = get_student_profile(
            session,
            student_id,
            start_date=start_date,
            end_date=end_date,
        )

    stu = profile.student
    avatar_b64 = base64.b64encode(get_student_avatar_bytes(stu)).decode("ascii")
    rank_label = f"#{profile.unified_rank}" if profile.unified_rank is not None else "Unranked"
    mode_icon = "💻" if stu.learning_mode == "Online" else "🏫"

    # Header card
    col_avatar, col_bio, col_actions = st.columns([0.8, 2.7, 1.5])
    with col_avatar:
        st.markdown(
            f'<img src="data:image/png;base64,{avatar_b64}" '
            f'style="width:96px;height:96px;border-radius:50%;border:2px solid #6366F1;" />',
            unsafe_allow_html=True,
        )
    with col_bio:
        st.title(stu.full_name)
        st.markdown(
            f"`{stu.student_code}` · {mode_icon} **{stu.learning_mode}** · "
            f"Status: **{stu.status}** · Enrolled: `{stu.enrollment_date.isoformat()}`"
        )
        contact_parts = []
        if stu.email:
            contact_parts.append(f"✉️ {stu.email}")
        if stu.phone:
            contact_parts.append(f"📞 {stu.phone}")
        if contact_parts:
            st.caption(" · ".join(contact_parts))
    with col_actions:
        nav_pages = st.session_state.get("nav_pages") or {}
        if st.button("✏️ Edit Student", key=f"prof_edit_{stu.id}", use_container_width=True):
            st.session_state["students_edit_target_id"] = stu.id
            st.session_state.pop(state_key, None)
            if "students" in nav_pages:
                st.switch_page(nav_pages["students"])
            st.rerun()

        if stu.status == "Active":
            if st.button(
                "⚡ Award / Deduct",
                type="primary",
                key=f"prof_quick_{stu.id}",
                use_container_width=True,
            ):
                if "points" in nav_pages:
                    st.session_state["points_selected_ids"] = [stu.id]
                    st.session_state.pop(state_key, None)
                    st.switch_page(nav_pages["points"])
                else:
                    st.session_state[f"prof_open_quick_{stu.id}"] = True

    if st.session_state.pop(f"prof_open_quick_{stu.id}", False):
        _quick_points_dialog(stu.id, stu.full_name, st.session_state.get("admin_id"))

    # KPI summary cards
    render_metric_row(
        [
            {
                "label": "Current Points",
                "value": f"{profile.current_points:,} XP",
                "subtitle": f"Net in range: {profile.net_change:+,} XP",
                "icon": "⚡",
                "tone": "indigo",
            },
            {
                "label": "Unified Rank",
                "value": rank_label,
                "subtitle": "All-time active ranking",
                "icon": "🏆",
                "tone": "amber",
            },
            {
                "label": "Total Earned",
                "value": f"+{profile.total_earned:,}",
                "subtitle": f"{profile.positive_count} positive activity(s)",
                "icon": "📈",
                "tone": "emerald",
            },
            {
                "label": "Total Deducted",
                "value": f"-{profile.total_deducted:,}",
                "subtitle": f"{profile.negative_count} negative activity(s)",
                "icon": "📉",
                "tone": "rose",
            },
        ]
    )

    # Points-progression line chart
    st.subheader("📈 Points Progression")
    if not profile.progression:
        st.info("No transactions found in the selected period to plot progression.")
    else:
        fig = _build_progression_chart(profile)
        st.plotly_chart(fig, use_container_width=True)

    # Achievement badges
    st.subheader("🎖️ Achievement Badges")
    if profile.badges:
        cols_per_row = min(5, len(profile.badges))
        for idx in range(0, len(profile.badges), cols_per_row):
            chunk = profile.badges[idx : idx + cols_per_row]
            cols = st.columns(len(chunk))
            for col, badge in zip(cols, chunk):
                border = "#10B981" if badge.unlocked else "#26334D"
                opacity = "1.0" if badge.unlocked else "0.55"
                status_text = (
                    f"Unlocked {to_local(badge.unlocked_at, tz_name=profile.timezone).strftime('%d %b %Y')}"
                    if badge.unlocked and badge.unlocked_at
                    else f"Locked · {max(0, badge.threshold_points - profile.current_points)} XP to go"
                )
                with col:
                    st.markdown(
                        f"""
                        <div style="
                            background:#131C31;border:1px solid {border};border-radius:12px;
                            padding:0.85rem;text-align:center;opacity:{opacity};margin-bottom:0.5rem;
                        ">
                            <div style="font-size:1.65rem;">{html.escape(badge.icon)}</div>
                            <div style="font-weight:700;color:#F1F5F9;font-size:0.95rem;">{html.escape(badge.name)}</div>
                            <div style="font-size:0.78rem;color:#818CF8;">{badge.threshold_points} XP</div>
                            <div style="font-size:0.74rem;color:#94A3B8;margin-top:0.25rem;">{html.escape(status_text)}</div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

    # Recent transactions
    st.subheader("📜 Recent Transactions")
    rows = [
        {
            "Time": to_local(tx.created_at, tz_name=profile.timezone).strftime("%Y-%m-%d %H:%M"),
            "Type": tx.txn_type,
            "Delta": f"{tx.delta:+d}",
            "Balance": f"{tx.balance_before} → {tx.balance_after}",
            "Category": tx.category.name if tx.category else "General",
            "Reason": tx.reason,
            "Comments": tx.comments or "—",
        }
        for tx in profile.recent_transactions
    ]
    render_styled_dataframe(
        pd.DataFrame(rows),
        empty_message="This student has no transactions in the selected period.",
    )
