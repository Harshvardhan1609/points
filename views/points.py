"""Fast, few-click Award / Deduct XP view with bulk actions, duplicate guard, and reversals."""

from __future__ import annotations

import uuid
from typing import Any

import streamlit as st

from db import get_session
from services.points_service import (
    PointsServiceError,
    award,
    bulk_award,
    bulk_deduct,
    deduct,
    get_reversed_transaction_ids,
    is_negative_balance_allowed,
    list_active_categories,
    list_transactions,
    reverse,
)
from services.student_service import list_students
from utils.timezone import to_local


def _ensure_points_state() -> None:
    if "points_idempotency_key" not in st.session_state:
        st.session_state["points_idempotency_key"] = uuid.uuid4().hex
    st.session_state.setdefault("points_amount", 10)
    st.session_state.setdefault("points_reason", "")
    st.session_state.setdefault("points_category_id", None)
    st.session_state.setdefault("points_comments", "")
    st.session_state.setdefault("points_selected_ids", [])


def _rotate_idempotency_key() -> None:
    st.session_state["points_idempotency_key"] = uuid.uuid4().hex


def _show_flash_messages() -> None:
    toast_msg = st.session_state.pop("points_flash_toast", None)
    if toast_msg:
        st.toast(toast_msg, icon="⚡")
    success_msg = st.session_state.pop("points_flash_success", None)
    if success_msg:
        st.success(success_msg)
    info_msg = st.session_state.pop("points_flash_info", None)
    if info_msg:
        st.info(info_msg)


def _format_balance_summary(txs: list[Any], is_award: bool) -> str:
    sign = "+" if is_award else "-"
    if len(txs) == 1:
        tx = txs[0]
        return (
            f"{sign}{tx.points} XP for {tx.student_name_snapshot} "
            f"({tx.balance_before} → {tx.balance_after} XP)."
        )
    preview = ", ".join(f"{t.student_name_snapshot}: {t.balance_after} XP" for t in txs[:5])
    extra = f" (+{len(txs) - 5} more)" if len(txs) > 5 else ""
    return f"{sign}{txs[0].points} XP applied to {len(txs)} students. New balances: {preview}{extra}."


def _execute_submission(
    *,
    acting_admin_id: int,
    is_award: bool,
    student_ids: list[int],
    points: int,
    reason: str,
    comments: str,
    category_id: int | None,
    idempotency_key: str,
    confirm_duplicate: bool,
) -> bool:
    """Execute single or bulk award/deduct; return True if handled (committed/ignored/dialog)."""
    try:
        with get_session() as session:
            if len(student_ids) == 1:
                fn = award if is_award else deduct
                result = fn(
                    session,
                    student_id=student_ids[0],
                    points=points,
                    reason=reason,
                    comments=comments or None,
                    category_id=category_id,
                    admin_id=acting_admin_id,
                    idempotency_key=idempotency_key,
                    confirm_duplicate=confirm_duplicate,
                )
                txs = [result.transaction] if result.transaction is not None else []
            else:
                fn = bulk_award if is_award else bulk_deduct
                result = fn(
                    session,
                    student_ids=student_ids,
                    points=points,
                    reason=reason,
                    comments=comments or None,
                    category_id=category_id,
                    admin_id=acting_admin_id,
                    idempotency_key=idempotency_key,
                    confirm_duplicate=confirm_duplicate,
                )
                txs = result.transactions
    except PointsServiceError as exc:
        st.error(str(exc))
        return False

    if result.status == "possible_duplicate":
        st.session_state["points_dup_pending"] = {
            "is_award": is_award,
            "student_ids": student_ids,
            "points": points,
            "reason": reason,
            "comments": comments,
            "category_id": category_id,
            "idempotency_key": idempotency_key,
            "message": result.message,
        }
        return True

    if result.status == "duplicate_ignored":
        st.session_state["points_flash_info"] = result.message
        st.session_state.pop("points_dup_pending", None)
        _rotate_idempotency_key()
        st.rerun()
        return True

    summary = _format_balance_summary(txs, is_award=is_award)
    if result.unlocked_achievements:
        if len(student_ids) == 1:
            badge_names = ", ".join(result.unlocked_achievements)
        else:
            badge_names = ", ".join(sorted({name for _, name in result.unlocked_achievements}))
        summary = f"{summary} 🎖️ Unlocked: {badge_names}!"
    st.session_state["points_flash_toast"] = summary
    st.session_state["points_flash_success"] = summary
    st.session_state.pop("points_dup_pending", None)
    _rotate_idempotency_key()
    st.rerun()
    return True


@st.dialog("⚠️ Possible Duplicate Entry")
def _render_duplicate_confirm_dialog(acting_admin_id: int) -> None:
    pending = st.session_state.get("points_dup_pending")
    if not pending:
        return
    st.warning(pending["message"])
    st.caption("Confirm if you intended to record this transaction again.")
    c1, c2 = st.columns(2)
    with c1:
        if st.button("✅ Confirm & Submit", type="primary", use_container_width=True):
            _execute_submission(
                acting_admin_id=acting_admin_id,
                is_award=pending["is_award"],
                student_ids=pending["student_ids"],
                points=pending["points"],
                reason=pending["reason"],
                comments=pending["comments"],
                category_id=pending["category_id"],
                idempotency_key=pending["idempotency_key"],
                confirm_duplicate=True,
            )
    with c2:
        if st.button("Cancel", use_container_width=True):
            st.session_state.pop("points_dup_pending", None)
            st.rerun()


@st.dialog("↩️ Confirm Transaction Reversal")
def _render_reverse_dialog(acting_admin_id: int, tx_id: int) -> None:
    with get_session() as session:
        txns = list_transactions(session, limit=50)
        tx = next((item for item in txns if item.id == tx_id), None)
        neg_allowed = is_negative_balance_allowed(session)

    if tx is None:
        st.error("Transaction not found.")
        return

    sign = "+" if tx.delta > 0 else ""
    st.markdown(
        f"**Student:** {tx.student_name_snapshot}  \n"
        f"**Original:** `{tx.txn_type}` ({sign}{tx.delta} XP) — *{tx.reason}*  \n"
        f"**Current Student Balance:** {tx.student.current_points if tx.student else 'N/A'} XP"
    )

    projected = (tx.student.current_points if tx.student else 0) - tx.delta
    override_neg = True
    if projected < 0:
        if neg_allowed:
            st.warning(f"Reversing this transaction will make balance negative ({projected} XP).")
            override_neg = st.checkbox(
                "Allow negative balance override for this reversal",
                value=False,
                key=f"rev_neg_override_{tx.id}",
            )
        else:
            st.error(
                f"Reversing this transaction would leave {projected} XP, and negative balances are disabled."
            )

    reason = st.text_input(
        "Reversal Reason *",
        placeholder="e.g. Entered for wrong student",
        key=f"rev_reason_{tx.id}",
    )

    c1, c2 = st.columns(2)
    with c1:
        if st.button("↩️ Confirm Reverse", type="primary", use_container_width=True):
            try:
                with get_session() as session:
                    res = reverse(
                        session,
                        transaction_id=tx.id,
                        admin_id=acting_admin_id,
                        reason=reason,
                        allow_negative_override=override_neg,
                    )
                if res.transaction is not None:
                    msg = (
                        f"Reversed #{tx.id} for {res.transaction.student_name_snapshot} "
                        f"(new balance: {res.transaction.balance_after} XP)."
                    )
                    st.session_state["points_flash_toast"] = msg
                    st.session_state["points_flash_success"] = msg
                st.session_state.pop("points_reverse_tx_id", None)
                st.rerun()
            except PointsServiceError as exc:
                st.error(str(exc))
    with c2:
        if st.button("Cancel", use_container_width=True, key=f"rev_cancel_{tx.id}"):
            st.session_state.pop("points_reverse_tx_id", None)
            st.rerun()


def _render_recent_transactions_panel() -> None:
    st.subheader("🕒 Recent 10 Transactions")
    with get_session() as session:
        recent = list_transactions(session, limit=10)
        reversed_ids = get_reversed_transaction_ids(session, [t.id for t in recent])

    if not recent:
        st.info("No transactions recorded yet.")
        return

    for tx in recent:
        is_reversal = tx.reversal_of_id is not None
        already_reversed = tx.id in reversed_ids
        local_ts = to_local(tx.created_at).strftime("%d %b %H:%M")
        delta_str = f"+{tx.delta}" if tx.delta > 0 else str(tx.delta)
        cat_label = tx.category.name if tx.category else "General"

        col_main, col_bal, col_act = st.columns([3.5, 1.8, 1.2])
        with col_main:
            badge = " 🔁 Reversal" if is_reversal else (" ⚠️ Reversed" if already_reversed else "")
            st.markdown(
                f"**{tx.student_name_snapshot}** · `{delta_str} XP` · *{cat_label}*{badge}  \n"
                f"<span style='color:#94A3B8;font-size:0.85rem;'>"
                f"#{tx.id} · {local_ts} · {tx.reason}"
                f"</span>",
                unsafe_allow_html=True,
            )
        with col_bal:
            st.markdown(
                f"**{tx.balance_before} → {tx.balance_after} XP**"
            )
        with col_act:
            if not is_reversal and not already_reversed:
                if st.button("↩️ Reverse", key=f"open_rev_{tx.id}", use_container_width=True):
                    st.session_state["points_reverse_tx_id"] = tx.id
                    st.rerun()
            else:
                st.caption("Locked")


def render() -> None:
    """Render the fast Award / Deduct Points interface and recent transactions panel."""
    _ensure_points_state()
    st.title("⚡ Award / Deduct Points")
    _show_flash_messages()

    acting_admin_id = st.session_state.get("admin_id")

    # 1. Mode toggle
    mode_choice = st.radio(
        "Action Mode",
        ["Award (+)", "Deduct (-)"],
        horizontal=True,
        key="points_mode_toggle",
    )
    is_award = mode_choice.startswith("Award")

    # 2. Student picker (Active only, unified across Online & Offline)
    col_search, col_mode = st.columns([2.2, 1])
    with col_search:
        search_text = st.text_input(
            "Search active students",
            placeholder="Filter by name or STU-code...",
            key="points_student_search",
        )
    with col_mode:
        mode_filter = st.selectbox(
            "Learning Mode Filter",
            ["All", "Online", "Offline"],
            key="points_student_mode_filter",
        )

    with get_session() as session:
        active_students = list_students(
            session,
            search=search_text,
            learning_mode=mode_filter,
            status="Active",
        )
        all_active = list_students(session, learning_mode="All", status="Active")
        categories = list_active_categories(session)

    student_by_id = {s.id: s for s in all_active}
    filtered_ids = [s.id for s in active_students]

    # Clean stale IDs if a student became inactive
    st.session_state["points_selected_ids"] = [
        sid for sid in st.session_state["points_selected_ids"] if sid in student_by_id
    ]

    col_sel_all, col_clear, _ = st.columns([1.2, 1, 2.8])
    with col_sel_all:
        if st.button(
            f"✅ Select All ({len(filtered_ids)})",
            use_container_width=True,
            disabled=not filtered_ids,
        ):
            st.session_state["points_selected_ids"] = list(filtered_ids)
            st.rerun()
    with col_clear:
        if st.button("✖ Clear Selection", use_container_width=True):
            st.session_state["points_selected_ids"] = []
            st.rerun()

    selected_ids: list[int] = st.multiselect(
        "Select Active Student(s)",
        options=filtered_ids if filtered_ids else list(student_by_id.keys()),
        format_func=lambda sid: (
            f"{student_by_id[sid].full_name} "
            f"({student_by_id[sid].student_code} · {student_by_id[sid].learning_mode} · "
            f"{student_by_id[sid].current_points} XP)"
        ),
        key="points_selected_ids",
        placeholder="Pick one or more students...",
    )

    # 3. Quick-reason buttons from active categories
    st.markdown("**Quick Reasons (1-click fills points & reason)**")
    if categories:
        ordered_cats = sorted(
            categories,
            key=lambda c: (
                0 if (is_award and c.classification == "Positive") or (not is_award and c.classification == "Negative") else 1,
                c.name,
            ),
        )
        cols_per_row = 4
        for idx in range(0, len(ordered_cats), cols_per_row):
            row_cats = ordered_cats[idx : idx + cols_per_row]
            row_cols = st.columns(len(row_cats))
            for col, cat in zip(row_cols, row_cats):
                sign = "+" if cat.classification == "Positive" else "-"
                with col:
                    if st.button(
                        f"{cat.name} ({sign}{cat.default_points})",
                        key=f"quick_cat_{cat.id}",
                        use_container_width=True,
                    ):
                        st.session_state["points_reason"] = cat.name
                        st.session_state["points_amount"] = int(cat.default_points)
                        st.session_state["points_category_id"] = cat.id
                        st.rerun()

    # 4. Points, reason, comments & submit
    col_pts, col_rsn = st.columns([1, 2.2])
    with col_pts:
        points_val = int(
            st.number_input(
                "Points",
                min_value=1,
                step=1,
                key="points_amount",
            )
        )
    with col_rsn:
        reason_val = st.text_input(
            "Reason *",
            key="points_reason",
            placeholder="Click a quick reason above or enter a custom reason...",
        )

    comments_val = st.text_input(
        "Comment (optional)",
        key="points_comments",
        placeholder="Optional note about this award or deduction...",
    )

    # 5. Summary & Bulk confirmation
    action_word = "Award" if is_award else "Deduct"
    signed_points = f"+{points_val}" if is_award else f"-{points_val}"
    can_submit = bool(selected_ids) and bool(reason_val.strip())

    if len(selected_ids) == 1:
        target = student_by_id[selected_ids[0]]
        projected = target.current_points + (points_val if is_award else -points_val)
        st.info(
            f"**Preview:** {action_word} **{signed_points} XP** for **{target.full_name}** "
            f"({target.current_points} → {projected} XP)"
        )
        bulk_confirmed = True
    elif len(selected_ids) > 1:
        summary_text = f"{action_word} {signed_points} to {len(selected_ids)} students"
        st.warning(f"**Bulk Confirmation Summary:** {summary_text}")
        bulk_confirmed = st.checkbox(
            f"Confirm bulk action: {summary_text}",
            value=False,
            key="points_bulk_confirm_checkbox",
        )
    else:
        st.caption("Select at least one active student and enter a reason to submit.")
        bulk_confirmed = False

    submit_label = (
        f"⚡ {action_word} {signed_points} XP"
        if len(selected_ids) <= 1
        else f"⚡ {action_word} {signed_points} to {len(selected_ids)} students"
    )
    if st.button(
        submit_label,
        type="primary",
        disabled=not (can_submit and bulk_confirmed),
        use_container_width=True,
        key="points_submit_btn",
    ):
        _execute_submission(
            acting_admin_id=acting_admin_id,
            is_award=is_award,
            student_ids=list(selected_ids),
            points=points_val,
            reason=reason_val,
            comments=comments_val,
            category_id=st.session_state.get("points_category_id"),
            idempotency_key=st.session_state["points_idempotency_key"],
            confirm_duplicate=False,
        )

    if st.session_state.get("points_dup_pending"):
        _render_duplicate_confirm_dialog(acting_admin_id)

    st.divider()
    _render_recent_transactions_panel()

    rev_tx_id = st.session_state.get("points_reverse_tx_id")
    if rev_tx_id is not None:
        _render_reverse_dialog(acting_admin_id, int(rev_tx_id))
