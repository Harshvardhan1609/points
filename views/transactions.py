"""Full immutable Transaction History view with multi-filters, pagination, and CSV export."""

from __future__ import annotations

import math
from datetime import timedelta

import pandas as pd
import streamlit as st

from components import render_metric_row, render_styled_dataframe
from db import get_session
from services.category_service import list_categories
from services.points_service import (
    count_transactions,
    export_transactions_csv,
    get_reversal_links,
    list_transaction_admins,
    list_transactions,
)
from services.settings_service import get_settings
from services.student_service import list_students
from utils.timezone import local_day_bounds, to_local, utc_now


def render() -> None:
    """Render the full Transaction History ledger view."""
    st.title("📜 Transaction History")
    st.caption("Immutable audit log of all XP credits, debits, bulk batches, and reversals.")

    with get_session() as session:
        settings = get_settings(session)
        tz_name = settings.timezone
        students = list_students(session, learning_mode="All", status="All")
        categories = list_categories(session, include_inactive=True)
        admins = list_transaction_admins(session)

    today_local = to_local(utc_now(), tz_name=tz_name).date()

    # Filters row 1
    c_date_mode, c_start, c_end, c_search = st.columns([1.2, 1, 1, 1.8])
    with c_date_mode:
        date_scope = st.selectbox(
            "Date Filter",
            ["All Dates", "Custom Range"],
            key="tx_date_scope",
        )
    start_utc = None
    end_utc = None
    if date_scope == "Custom Range":
        with c_start:
            start_d = st.date_input("From Date", value=today_local - timedelta(days=30), key="tx_start")
        with c_end:
            end_d = st.date_input("To Date", value=today_local, key="tx_end")
        if start_d > end_d:
            start_d, end_d = end_d, start_d
        start_utc = local_day_bounds(start_d, tz_name=tz_name)[0]
        end_utc = local_day_bounds(end_d, tz_name=tz_name)[1]
    with c_search:
        search = st.text_input(
            "Search",
            placeholder="Search student, reason, or comments...",
            key="tx_search",
        )

    # Filters row 2
    f1, f2, f3, f4, f5 = st.columns(5)
    with f1:
        student_options = {"All Students": None}
        for s in students:
            student_options[f"{s.student_code} · {s.full_name}"] = s.id
        sel_student = st.selectbox("Student", list(student_options.keys()), key="tx_student")
        student_id = student_options[sel_student]

    with f2:
        learning_mode = st.selectbox("Mode", ["All", "Online", "Offline"], key="tx_mode")

    with f3:
        txn_type = st.selectbox("Type", ["All", "Credit", "Debit"], key="tx_type")

    with f4:
        cat_options: dict[str, int | None] = {"All Categories": None, "General (No Category)": -1}
        for c in categories:
            cat_options[c.name] = c.id
        sel_cat = st.selectbox("Category", list(cat_options.keys()), key="tx_cat")
        category_id = cat_options[sel_cat]

    with f5:
        admin_options: dict[str, int | None] = {"All Admins": None}
        for a in admins:
            admin_options[f"{a.display_name} (@{a.username})"] = a.id
        sel_admin = st.selectbox("Admin", list(admin_options.keys()), key="tx_admin")
        admin_id = admin_options[sel_admin]

    # Reversal flag & pagination controls
    r_col, ps_col, pg_col = st.columns([1.6, 1, 1.4])
    with r_col:
        reversal_choices = {
            "All Transactions": "all",
            "Non-Reversals Only": "non_reversals",
            "Reversals Only": "reversals_only",
            "Already Reversed Originals": "reversed_only",
        }
        sel_rev = st.selectbox("Reversal Flag", list(reversal_choices.keys()), key="tx_rev_flag")
        reversal_filter = reversal_choices[sel_rev]
    with ps_col:
        page_size = int(st.selectbox("Per Page", [25, 50, 100], key="tx_page_size"))

    filter_kwargs = {
        "student_id": student_id,
        "learning_mode": learning_mode,
        "txn_type": txn_type,
        "category_id": category_id,
        "admin_id": admin_id,
        "reversal_filter": reversal_filter,
        "start_utc": start_utc,
        "end_utc": end_utc,
        "search": search,
    }

    with get_session() as session:
        total_count = count_transactions(session, **filter_kwargs)

    total_pages = max(1, math.ceil(total_count / page_size))
    with pg_col:
        page_num = int(
            st.number_input(
                f"Page (of {total_pages})",
                min_value=1,
                max_value=total_pages,
                value=1,
                step=1,
                key="tx_page_num",
            )
        )

    offset = (page_num - 1) * page_size

    with get_session() as session:
        page_txns = list_transactions(
            session,
            **filter_kwargs,
            limit=page_size,
            offset=offset,
        )
        all_filtered_txns = list_transactions(session, **filter_kwargs)
        reversal_links = get_reversal_links(session, [t.id for t in all_filtered_txns])

    showing_start = offset + 1 if total_count > 0 else 0
    showing_end = min(offset + len(page_txns), total_count)

    render_metric_row(
        [
            {"label": "Matching Transactions", "value": total_count, "icon": "📜", "tone": "indigo"},
            {"label": "Showing Range", "value": f"{showing_start}–{showing_end}", "icon": "📄", "tone": "sky"},
            {"label": "Page", "value": f"{page_num} / {total_pages}", "icon": "🔢", "tone": "emerald"},
        ]
    )

    rows = []
    for tx in page_txns:
        if tx.reversal_of_id is not None:
            rev_link_label = f"↩️ Reverses #{tx.reversal_of_id}"
        elif tx.id in reversal_links:
            rev_link_label = f"⚠️ Reversed by #{reversal_links[tx.id]}"
        else:
            rev_link_label = "—"

        rows.append(
            {
                "ID": tx.id,
                "Time": to_local(tx.created_at, tz_name=tz_name).strftime("%Y-%m-%d %H:%M"),
                "Student": f"{tx.student_name_snapshot} ({tx.student.student_code if tx.student else ''})",
                "Mode": tx.student.learning_mode if tx.student else "—",
                "Type": tx.txn_type,
                "Delta": f"{tx.delta:+d}",
                "Balance": f"{tx.balance_before} → {tx.balance_after}",
                "Category": tx.category.name if tx.category else "General",
                "Reason": tx.reason,
                "Comments": tx.comments or "—",
                "Admin": tx.admin.display_name if tx.admin else "—",
                "Reversal Link": rev_link_label,
                "Batch": tx.batch_id[:8] if tx.batch_id else "—",
            }
        )

    render_styled_dataframe(
        pd.DataFrame(rows),
        empty_message="No transactions match the selected filters.",
    )

    with st.spinner("Preparing filtered CSV export..."):
        csv_bytes = export_transactions_csv(
            all_filtered_txns,
            reversal_links=reversal_links,
            tz_name=tz_name,
        )
    st.download_button(
        f"⬇️ Export Filtered CSV ({total_count} rows)",
        data=csv_bytes,
        file_name="classxp_transactions.csv",
        mime="text/csv",
    )
