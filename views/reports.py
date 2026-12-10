"""Reports and multi-format export (CSV, Excel, PDF) view."""

from __future__ import annotations

from datetime import timedelta

import pandas as pd
import streamlit as st

from components import render_metric_row, render_styled_dataframe
from db import get_session
from services.category_service import list_categories
from services.report_service import REPORT_TYPES, generate_report
from services.settings_service import get_settings
from services.student_service import list_students
from utils.exporters import export_report_csv, export_report_pdf, export_report_xlsx
from utils.timezone import to_local, utc_now


def render() -> None:
    """Render the Reports & Exports view."""
    st.title("📈 Reports & Backups")
    st.caption("Generate timezone-accurate XP reports and export to CSV, Excel, or PDF.")

    with get_session() as session:
        settings = get_settings(session)
        tz_name = settings.timezone
        students = list_students(session, learning_mode="All", status="All")
        categories = list_categories(session, include_inactive=True)

    today_local = to_local(utc_now(), tz_name=tz_name).date()

    # Report selector and date range
    r_keys = list(REPORT_TYPES.keys())
    c_type, c_scope, c_start, c_end = st.columns([1.6, 1.1, 1, 1])
    with c_type:
        report_type = st.selectbox(
            "Report Type",
            options=r_keys,
            format_func=lambda k: REPORT_TYPES[k],
            key="rep_type",
        )
    with c_scope:
        date_scope = st.selectbox(
            "Date Range",
            ["All Time", "Custom Range"],
            key="rep_date_scope",
        )

    start_date = None
    end_date = None
    if date_scope == "Custom Range":
        with c_start:
            start_date = st.date_input(
                "From",
                value=today_local - timedelta(days=30),
                key="rep_start",
            )
        with c_end:
            end_date = st.date_input(
                "To",
                value=today_local,
                key="rep_end",
            )

    # Filters row
    f1, f2, f3 = st.columns(3)
    with f1:
        stu_options: dict[str, int | None] = {"All Students": None}
        for s in students:
            stu_options[f"{s.student_code} · {s.full_name}"] = s.id
        student_id = stu_options[
            st.selectbox("Student Filter", list(stu_options.keys()), key="rep_student")
        ]
    with f2:
        learning_mode = st.selectbox(
            "Learning Mode Filter",
            ["All", "Online", "Offline"],
            key="rep_mode",
        )
    with f3:
        cat_options: dict[str, int | None] = {"All Categories": None, "General (No Category)": -1}
        for c in categories:
            cat_options[c.name] = c.id
        category_id = cat_options[
            st.selectbox("Category Filter", list(cat_options.keys()), key="rep_cat")
        ]

    with get_session() as session:
        report = generate_report(
            session,
            report_type,
            start_date=start_date,
            end_date=end_date,
            student_id=student_id,
            learning_mode=learning_mode,
            category_id=category_id,
        )

    render_metric_row(
        [
            {"label": "Transactions", "value": report.transaction_count, "icon": "📜", "tone": "indigo"},
            {"label": "Total Credits", "value": f"+{report.total_credits:,}", "icon": "📈", "tone": "emerald"},
            {"label": "Total Debits", "value": f"-{report.total_debits:,}", "icon": "📉", "tone": "rose"},
            {"label": "Net Points", "value": f"{report.net_points:+,}", "icon": "⚖️", "tone": "sky"},
            {"label": "Reversals Included", "value": report.reversal_count, "icon": "↩️", "tone": "amber"},
        ]
    )

    st.caption(
        f"**{report.title}** · Range: `{report.date_range_label}` · "
        f"Filters: `{report.filters_label}` · Generated: `{report.generated_at_local.strftime('%Y-%m-%d %H:%M:%S')} ({report.timezone})`"
    )

    df_preview = pd.DataFrame(report.rows, columns=report.columns)
    render_styled_dataframe(
        df_preview,
        empty_message="No matching transactions for the selected report filters.",
    )

    if report.totals:
        st.caption(
            f"Totals — Transactions: **{report.transaction_count}** | "
            f"Credits: **+{report.total_credits:,}** | "
            f"Debits: **-{report.total_debits:,}** | "
            f"Net: **{report.net_points:+,}** | "
            f"Reversals: **{report.reversal_count}**"
        )

    base_filename = f"classxp_{report.report_type}"
    with st.spinner("Preparing CSV, Excel, and PDF exports..."):
        csv_bytes = export_report_csv(report)
        xlsx_bytes = export_report_xlsx(report)
        pdf_bytes = export_report_pdf(report)

    d1, d2, d3, _ = st.columns([1, 1, 1, 2])
    with d1:
        st.download_button(
            "⬇️ Export CSV",
            data=csv_bytes,
            file_name=f"{base_filename}.csv",
            mime="text/csv",
            use_container_width=True,
        )
    with d2:
        st.download_button(
            "⬇️ Export Excel",
            data=xlsx_bytes,
            file_name=f"{base_filename}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
        )
    with d3:
        st.download_button(
            "⬇️ Export PDF",
            data=pdf_bytes,
            file_name=f"{base_filename}.pdf",
            mime="application/pdf",
            use_container_width=True,
        )
