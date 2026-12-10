"""Activities and Categories management view (CRUD + soft deactivation)."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from components import render_metric_row, render_styled_dataframe
from db import get_session
from services.category_service import (
    CategoryServiceError,
    category_transaction_count,
    create_category,
    delete_category,
    list_categories,
    update_category,
)


def _render_directory_and_add(acting_admin_id: int) -> None:
    with get_session() as session:
        all_cats = list_categories(session, include_inactive=True)
        txn_counts = {c.id: category_transaction_count(session, c.id) for c in all_cats}

    active_count = sum(1 for c in all_cats if c.is_active)
    pos_count = sum(1 for c in all_cats if c.classification == "Positive")
    neg_count = sum(1 for c in all_cats if c.classification == "Negative")

    render_metric_row(
        [
            {"label": "Total Categories", "value": len(all_cats), "icon": "🏷️", "tone": "indigo"},
            {"label": "Active", "value": active_count, "icon": "✅", "tone": "emerald"},
            {"label": "Positive", "value": pos_count, "icon": "➕", "tone": "sky"},
            {"label": "Negative", "value": neg_count, "icon": "➖", "tone": "rose"},
        ]
    )

    df = pd.DataFrame(
        [
            {
                "Name": c.name,
                "Type": c.classification,
                "Default XP": f"+{c.default_points}" if c.classification == "Positive" else f"-{c.default_points}",
                "Active": "Active" if c.is_active else "Inactive",
                "Transactions": txn_counts.get(c.id, 0),
                "Description": c.description or "—",
            }
            for c in all_cats
        ]
    )
    render_styled_dataframe(df, empty_message="No activity categories defined yet.")

    st.subheader("➕ Add New Activity Category")
    with st.form("add_category_form", clear_on_submit=True):
        c1, c2, c3 = st.columns([2, 1, 1])
        with c1:
            name = st.text_input("Category Name *", placeholder="e.g. Answering a question")
        with c2:
            classification = st.selectbox("Classification *", ["Positive", "Negative"])
        with c3:
            default_points = int(
                st.number_input("Default Points *", min_value=1, value=10, step=1)
            )
        description = st.text_input("Description", placeholder="Optional description...")
        is_active = st.checkbox("Active (show as quick-reason button)", value=True)
        submitted = st.form_submit_button("➕ Create Category", type="primary")

    if submitted:
        try:
            with get_session() as session:
                created = create_category(
                    session,
                    acting_admin_id=acting_admin_id,
                    name=name,
                    description=description,
                    default_points=default_points,
                    classification=classification,
                    is_active=is_active,
                )
            st.success(f"Created category '{created.name}'.")
            st.rerun()
        except CategoryServiceError as exc:
            st.error(str(exc))


def _render_edit_and_delete(acting_admin_id: int) -> None:
    with get_session() as session:
        all_cats = list_categories(session, include_inactive=True)
        txn_counts = {c.id: category_transaction_count(session, c.id) for c in all_cats}

    if not all_cats:
        st.info("No categories available to edit.")
        return

    options = {
        f"{c.name} ({c.classification}, {c.default_points} XP · {'Active' if c.is_active else 'Inactive'})": c
        for c in all_cats
    }
    selected_label = st.selectbox("Select category to edit", list(options.keys()), key="cat_edit_select")
    cat = options[selected_label]
    used_count = txn_counts.get(cat.id, 0)

    with st.form(f"edit_category_form_{cat.id}"):
        c1, c2, c3 = st.columns([2, 1, 1])
        with c1:
            name = st.text_input("Category Name *", value=cat.name)
        with c2:
            classification = st.selectbox(
                "Classification *",
                ["Positive", "Negative"],
                index=0 if cat.classification == "Positive" else 1,
            )
        with c3:
            default_points = int(
                st.number_input(
                    "Default Points *",
                    min_value=1,
                    value=int(cat.default_points),
                    step=1,
                )
            )
        description = st.text_input("Description", value=cat.description or "")
        is_active = st.checkbox("Active", value=bool(cat.is_active))
        saved = st.form_submit_button("💾 Save Category", type="primary")

    if saved:
        try:
            with get_session() as session:
                updated = update_category(
                    session,
                    acting_admin_id=acting_admin_id,
                    category_id=cat.id,
                    name=name,
                    description=description,
                    default_points=default_points,
                    classification=classification,
                    is_active=is_active,
                )
            st.success(f"Updated '{updated.name}' (quick-reason buttons updated).")
            st.rerun()
        except CategoryServiceError as exc:
            st.error(str(exc))

    st.divider()
    st.subheader("🗑️ Delete / Deactivate Category")
    if used_count > 0:
        st.warning(
            f"'{cat.name}' is referenced by {used_count} transaction(s). "
            "Deleting it will soft-deactivate it to preserve ledger history."
        )
        btn_label = "🚫 Soft-Deactivate Category"
    else:
        st.caption(f"'{cat.name}' has no transactions and can be permanently deleted.")
        btn_label = "🗑️ Delete Category"

    confirm_del = st.checkbox(f"Confirm action for '{cat.name}'", key=f"cat_del_confirm_{cat.id}")
    if st.button(btn_label, disabled=not confirm_del, key=f"cat_del_btn_{cat.id}"):
        try:
            with get_session() as session:
                outcome = delete_category(
                    session,
                    acting_admin_id=acting_admin_id,
                    category_id=cat.id,
                )
            if outcome == "deactivated":
                st.success(f"Soft-deactivated '{cat.name}'.")
            else:
                st.success(f"Deleted '{cat.name}'.")
            st.rerun()
        except CategoryServiceError as exc:
            st.error(str(exc))


def render() -> None:
    """Render the Activities & Categories management view."""
    st.title("🏷️ Activities & Categories")
    st.caption("Configure quick-reason activity presets used on the Award / Deduct Points page.")
    acting_admin_id = st.session_state.get("admin_id")

    tab_list, tab_edit = st.tabs(["📋 Categories & Add", "✏️ Edit / Delete"])
    with tab_list:
        _render_directory_and_add(acting_admin_id)
    with tab_edit:
        _render_edit_and_delete(acting_admin_id)
