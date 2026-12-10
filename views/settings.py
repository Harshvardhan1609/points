"""Application settings, account password management, and database backup/restore view."""

from __future__ import annotations

import streamlit as st

from db import get_session
from services.backup_service import (
    BackupServiceError,
    create_backup,
    list_backups,
    read_backup_bytes,
    restore_backup,
)
from services.settings_service import (
    COMMON_TIMEZONES,
    TIE_BREAK_OPTIONS,
    SettingsValidationError,
    get_settings,
    update_settings,
)
from utils.timezone import to_local
from views.auth import render_change_password_form


def _format_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.2f} MB"


@st.dialog("⚠️ Confirm Database Restore")
def _confirm_restore_dialog(acting_admin_id: int) -> None:
    pending = st.session_state.get("pending_restore_payload")
    if not pending:
        return

    st.warning(
        f"You are about to restore the database from **{pending['label']}**. "
        "An automatic pre-restore backup of the current live database will be created first."
    )
    c1, c2 = st.columns(2)
    with c1:
        if st.button("✅ Confirm Restore", type="primary", use_container_width=True):
            try:
                with get_session() as session:
                    result = restore_backup(
                        session,
                        acting_admin_id=acting_admin_id,
                        backup_filename=pending.get("filename"),
                        uploaded_bytes=pending.get("uploaded_bytes"),
                        uploaded_name=pending.get("uploaded_name"),
                    )
                st.session_state.pop("pending_restore_payload", None)
                st.session_state["settings_flash_success"] = (
                    f"Database restored from '{result.restored_from}'. "
                    f"Pre-restore backup saved as '{result.pre_restore_backup.filename}'."
                )
                st.rerun()
            except BackupServiceError as exc:
                st.error(str(exc))
    with c2:
        if st.button("Cancel", use_container_width=True):
            st.session_state.pop("pending_restore_payload", None)
            st.rerun()


def _render_general_settings_tab(acting_admin_id: int) -> None:
    with get_session() as session:
        current = get_settings(session)

    st.subheader("🏫 Classroom & XP Rules")
    with st.form("app_settings_form"):
        col1, col2 = st.columns(2)
        with col1:
            app_name = st.text_input(
                "App / Classroom Name *",
                value=current.app_name,
                help="Displayed in the sidebar and page title.",
            )

            tz_options = list(COMMON_TIMEZONES)
            if current.timezone not in tz_options:
                tz_options.insert(0, current.timezone)
            timezone = st.selectbox(
                "Display Timezone",
                options=tz_options,
                index=tz_options.index(current.timezone),
            )

            duplicate_window_seconds = int(
                st.number_input(
                    "Duplicate Guard Window (seconds)",
                    min_value=0,
                    max_value=3600,
                    value=int(current.duplicate_window_seconds),
                    step=10,
                    help="Set to 0 to disable duplicate-entry warnings.",
                )
            )

            auto_backup_days = int(
                st.number_input(
                    "Auto-Backup Interval on Startup (days)",
                    min_value=0,
                    max_value=365,
                    value=int(current.auto_backup_days),
                    step=1,
                    help="Set to 0 to disable automatic startup backups.",
                )
            )

        with col2:
            tie_keys = list(TIE_BREAK_OPTIONS.keys())
            leaderboard_tie_break = st.selectbox(
                "Leaderboard Tie-Break Display",
                options=tie_keys,
                index=tie_keys.index(current.leaderboard_tie_break),
                format_func=lambda k: TIE_BREAK_OPTIONS[k],
            )
            allow_negative_balance = st.toggle(
                "Allow Negative XP Balances",
                value=current.allow_negative_balance,
                help="When enabled, deductions and reversals can drop student XP below 0.",
            )
            bonus_on_achievement = st.toggle(
                "Award Bonus XP on Achievement Unlock",
                value=current.bonus_on_achievement,
                help="Automatically grant achievement bonus points when a badge threshold is crossed.",
            )

        saved = st.form_submit_button("💾 Save Settings", type="primary")

    if saved:
        try:
            with get_session() as session:
                updated = update_settings(
                    session,
                    acting_admin_id=acting_admin_id,
                    allow_negative_balance=allow_negative_balance,
                    bonus_on_achievement=bonus_on_achievement,
                    duplicate_window_seconds=duplicate_window_seconds,
                    timezone=timezone,
                    leaderboard_tie_break=leaderboard_tie_break,
                    app_name=app_name,
                    auto_backup_days=auto_backup_days,
                )
            st.toast("Settings saved.", icon="⚙️")
            st.success(f"Settings saved for **{updated.app_name}**.")
            st.rerun()
        except SettingsValidationError as exc:
            st.error(str(exc))

    st.divider()
    st.subheader("🔐 Change Password")
    col_pw, _ = st.columns([1.2, 1])
    with col_pw:
        render_change_password_form(forced=False, form_key="settings_change_password_form")


def _render_backup_tab(acting_admin_id: int) -> None:
    with get_session() as session:
        tz_name = get_settings(session).timezone

    st.subheader("📦 Create Consistent Backup")
    st.caption(
        "Creates a verified ZIP archive containing a hot SQLite snapshot (sqlite3 backup API) "
        "plus all student avatars."
    )
    if st.button("📦 Create Manual Backup Now", type="primary", key="create_backup_btn"):
        try:
            with st.spinner("Creating consistent database & avatar backup..."):
                with get_session() as session:
                    bk = create_backup(session, acting_admin_id=acting_admin_id)
            st.toast(f"Backup created: {bk.filename}", icon="💾")
            st.success(f"Created backup `{bk.filename}` ({_format_size(bk.size_bytes)}).")
            st.rerun()
        except BackupServiceError as exc:
            st.error(str(exc))

    st.divider()
    st.subheader("🗂️ Available Backups")
    backups = list_backups()
    if not backups:
        st.info("No backups found in `backups/` yet.")
    else:
        for bk in backups:
            local_ts = to_local(bk.created_at, tz_name=tz_name).strftime("%Y-%m-%d %H:%M:%S")
            col_name, col_meta, col_dl, col_res = st.columns([2.5, 1.8, 1, 1])
            with col_name:
                st.markdown(f"**`{bk.filename}`**")
            with col_meta:
                st.caption(f"{local_ts} · {_format_size(bk.size_bytes)} · {bk.kind}")
            with col_dl:
                st.download_button(
                    "⬇️ Download",
                    data=read_backup_bytes(bk.filename),
                    file_name=bk.filename,
                    mime="application/zip",
                    key=f"dl_bk_{bk.filename}",
                    use_container_width=True,
                )
            with col_res:
                if st.button("♻️ Restore", key=f"res_bk_{bk.filename}", use_container_width=True):
                    st.session_state["pending_restore_payload"] = {
                        "label": bk.filename,
                        "filename": bk.filename,
                    }
                    st.rerun()

    st.divider()
    st.subheader("📤 Restore from Uploaded Backup File")
    uploaded = st.file_uploader(
        "Upload a ClassXP backup (.zip or .db)",
        type=["zip", "db"],
        key="restore_upload_file",
    )
    if uploaded is not None:
        if st.button("♻️ Validate & Restore Uploaded Backup", key="restore_upload_btn"):
            st.session_state["pending_restore_payload"] = {
                "label": uploaded.name,
                "uploaded_bytes": uploaded.getvalue(),
                "uploaded_name": uploaded.name,
            }
            st.rerun()

    if st.session_state.get("pending_restore_payload"):
        _confirm_restore_dialog(acting_admin_id)


def render() -> None:
    """Render the Settings & Admin configuration and Backup/Restore page."""
    st.title("⚙️ Settings & Admin")
    st.caption("Manage classroom behavior, security, and SQLite database backups.")

    flash = st.session_state.pop("settings_flash_success", None)
    if flash:
        st.success(flash)

    acting_admin_id = st.session_state.get("admin_id")
    tab_general, tab_backup = st.tabs(["⚙️ Classroom & Security", "💾 Backup & Restore"])
    with tab_general:
        _render_general_settings_tab(acting_admin_id)
    with tab_backup:
        _render_backup_tab(acting_admin_id)
