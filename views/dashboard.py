"""Complete Teacher Dashboard with ledger KPIs, Plotly analytics, and activity tables."""

from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from components import render_metric_row, render_styled_dataframe
from db import get_session
from services.dashboard_service import DashboardSummary, get_dashboard_summary
from utils.timezone import to_local


def _build_trend_figure(summary: DashboardSummary) -> go.Figure:
    fig = go.Figure()
    if summary.daily_trend:
        days = [d.day.isoformat() for d in summary.daily_trend]
        fig.add_trace(
            go.Scatter(
                x=days,
                y=[d.awarded for d in summary.daily_trend],
                name="Awarded (+)",
                mode="lines+markers",
                line={"color": "#10B981", "width": 2.5},
            )
        )
        fig.add_trace(
            go.Scatter(
                x=days,
                y=[d.deducted for d in summary.daily_trend],
                name="Deducted (-)",
                mode="lines+markers",
                line={"color": "#F43F5E", "width": 2.5},
            )
        )
        fig.add_trace(
            go.Scatter(
                x=days,
                y=[d.net for d in summary.daily_trend],
                name="Net XP",
                mode="lines+markers",
                line={"color": "#818CF8", "width": 3, "dash": "dot"},
            )
        )
    else:
        fig.add_annotation(
            text="No transactions recorded yet",
            showarrow=False,
            font={"size": 14, "color": "#94A3B8"},
        )

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(19,28,49,0.75)",
        margin={"l": 20, "r": 20, "t": 30, "b": 20},
        height=310,
        xaxis_title="Date",
        yaxis_title="XP Points",
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "x": 0},
        xaxis={"gridcolor": "#26334D"},
        yaxis={"gridcolor": "#26334D", "zerolinecolor": "#475569"},
    )
    return fig


def _build_distribution_figure(summary: DashboardSummary) -> go.Figure:
    fig = go.Figure()
    if summary.active_student_balances:
        fig.add_trace(
            go.Histogram(
                x=summary.active_student_balances,
                nbinsx=min(15, max(5, len(set(summary.active_student_balances)))),
                marker={"color": "#6366F1", "line": {"color": "#818CF8", "width": 1}},
                name="Students",
            )
        )
    else:
        fig.add_annotation(
            text="No active students yet",
            showarrow=False,
            font={"size": 14, "color": "#94A3B8"},
        )

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(19,28,49,0.75)",
        margin={"l": 20, "r": 20, "t": 30, "b": 20},
        height=310,
        xaxis_title="Current XP Balance",
        yaxis_title="Student Count",
        xaxis={"gridcolor": "#26334D"},
        yaxis={"gridcolor": "#26334D"},
    )
    return fig


def _build_mode_participation_figure(summary: DashboardSummary) -> go.Figure:
    fig = make_subplots(
        rows=1,
        cols=2,
        subplot_titles=("Transactions & Total Points by Mode", "Avg Points per Active Student"),
        horizontal_spacing=0.14,
    )

    modes = [m.mode for m in summary.mode_participation]
    txns = [m.txn_count for m in summary.mode_participation]
    total_pts = [m.total_points for m in summary.mode_participation]
    avgs = [m.avg_points_per_student for m in summary.mode_participation]

    fig.add_trace(
        go.Bar(name="Transactions", x=modes, y=txns, marker_color="#38BDF8"),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Bar(name="Total Points", x=modes, y=total_pts, marker_color="#818CF8"),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Bar(
            name="Avg XP / Student",
            x=modes,
            y=avgs,
            marker_color=["#0EA5E9", "#10B981"],
            text=[f"{val:.1f}" for val in avgs],
            textposition="auto",
        ),
        row=1,
        col=2,
    )

    fig.update_layout(
        barmode="group",
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(19,28,49,0.75)",
        margin={"l": 20, "r": 20, "t": 45, "b": 20},
        height=320,
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.08, "x": 0},
    )
    fig.update_xaxes(gridcolor="#26334D")
    fig.update_yaxes(gridcolor="#26334D")
    return fig


def render() -> None:
    """Render the full Teacher Dashboard."""
    st.title("📊 Dashboard")
    st.caption("Live classroom analytics across Online and Offline students, backed by the XP ledger.")

    with get_session() as session:
        summary = get_dashboard_summary(session, recent_limit=10)

    # KPI Cards Row 1 (Students)
    render_metric_row(
        [
            {
                "label": "Total Students",
                "value": summary.total_students,
                "subtitle": f"{summary.active_students} active · {summary.inactive_students} inactive · {summary.archived_students} archived",
                "icon": "🎓",
                "tone": "indigo",
            },
            {
                "label": "Online Students",
                "value": summary.online_students,
                "subtitle": "Remote mode",
                "icon": "💻",
                "tone": "sky",
            },
            {
                "label": "Offline Students",
                "value": summary.offline_students,
                "subtitle": "In-person mode",
                "icon": "🏫",
                "tone": "emerald",
            },
        ]
    )

    # KPI Cards Row 2 (Ledger XP)
    render_metric_row(
        [
            {
                "label": "Total Awarded",
                "value": f"+{summary.total_awarded:,}",
                "subtitle": f"Net today: {summary.points_awarded_today:+,} XP",
                "icon": "📈",
                "tone": "emerald",
            },
            {
                "label": "Total Deducted",
                "value": f"-{summary.total_deducted:,}",
                "subtitle": f"{summary.transactions_this_week} txns this week",
                "icon": "📉",
                "tone": "rose",
            },
            {
                "label": "Avg Points / Student",
                "value": f"{summary.average_points_per_student:.1f}",
                "subtitle": f"Net class balance: {summary.total_points_balance:,} XP",
                "icon": "⚖️",
                "tone": "amber",
            },
        ]
    )

    # Charts Row 1: Performance Trend & Points Distribution
    col_trend, col_dist = st.columns(2)
    with col_trend:
        st.subheader("📈 Performance Trend (Points per Day)")
        st.plotly_chart(_build_trend_figure(summary), use_container_width=True)
    with col_dist:
        st.subheader("📊 Points Distribution")
        st.plotly_chart(_build_distribution_figure(summary), use_container_width=True)

    # Chart Row 2: Online vs Offline Participation
    st.subheader("💻 vs 🏫 Online vs Offline Participation")
    st.plotly_chart(_build_mode_participation_figure(summary), use_container_width=True)

    # Top 5 & Most Active Students
    col_top, col_active = st.columns(2)
    with col_top:
        st.subheader("🏆 Top 5 Students")
        top_df = pd.DataFrame(
            [
                {
                    "Rank": f"#{e.rank}",
                    "Code": e.student_code,
                    "Name": e.full_name,
                    "Mode": e.learning_mode,
                    "XP": e.points,
                }
                for e in summary.top_5_students
            ]
        )
        render_styled_dataframe(top_df, empty_message="No active students yet.")

    with col_active:
        st.subheader("🔥 Most Active Students")
        active_df = pd.DataFrame(
            [
                {
                    "Code": a.student_code,
                    "Name": a.full_name,
                    "Mode": a.learning_mode,
                    "Transactions": a.txn_count,
                    "XP": a.current_points,
                }
                for a in summary.most_active_students
            ]
        )
        render_styled_dataframe(active_df, empty_message="No point transactions recorded yet.")

    # Recent Transactions
    st.subheader("🕒 Recent Transactions")
    recent_tx_df = pd.DataFrame(
        [
            {
                "Time": to_local(tx.created_at, tz_name=summary.timezone).strftime("%Y-%m-%d %H:%M"),
                "Student": tx.student_name_snapshot,
                "Type": tx.txn_type,
                "Delta": f"{tx.delta:+d}",
                "Balance": f"{tx.balance_before} → {tx.balance_after}",
                "Category": tx.category.name if tx.category else "General",
                "Reason": tx.reason,
            }
            for tx in summary.recent_transactions
        ]
    )
    render_styled_dataframe(
        recent_tx_df,
        empty_message="No transactions recorded yet. Award or deduct points to populate the ledger.",
    )
