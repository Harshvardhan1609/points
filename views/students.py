"""Students directory, add/edit/archive forms, and CSV/XLSX import-export view."""

from __future__ import annotations

import base64
from datetime import date

import pandas as pd
import streamlit as st

from components import render_metric_row, render_styled_dataframe
from db import get_session
from services.student_service import (
    StudentServiceError,
    archive_student,
    commit_student_import,
    create_student,
    export_students_csv,
    export_students_xlsx,
    get_student_avatar_bytes,
    get_student_counts_by_mode,
    list_students,
    preview_student_import,
    restore_student,
    update_student,
)


def _avatar_data_uri(student) -> str:
    raw = get_student_avatar_bytes(student)
    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _render_directory_tab(acting_admin_id: int) -> None:
    col_search, col_mode, col_status = st.columns([2.2, 1, 1])
    with col_search:
        search = st.text_input(
            "Search students",
            placeholder="Search by full name or STU-code...",
            key="students_search",
        )
    with col_mode:
        mode_filter = st.selectbox(
            "Learning Mode",
            ["All", "Online", "Offline"],
            key="students_mode_filter",
        )
    with col_status:
        status_filter = st.selectbox(
            "Status",
            ["Active", "Inactive", "Archived", "All"],
            key="students_status_filter",
        )

    with get_session() as session:
        students = list_students(
            session,
            search=search,
            learning_mode=mode_filter,
            status=status_filter,
        )

    if not students:
        st.info("No students match the current filters.")
        return

    df = pd.DataFrame(
        [
            {
                "Avatar": _avatar_data_uri(s),
                "Code": s.student_code,
                "Full Name": s.full_name,
                "Mode": s.learning_mode,
                "XP": s.current_points,
                "Status": s.status,
                "Email": s.email or "—",
                "Phone": s.phone or "—",
                "Enrolled": s.enrollment_date.isoformat(),
            }
            for s in students
        ]
    )

    render_styled_dataframe(
        df,
        empty_message="No students match the current filters.",
        column_config={
            "Avatar": st.column_config.ImageColumn("Avatar", width="small"),
            "XP": st.column_config.NumberColumn("XP", format="%d"),
        },
    )

    with st.spinner("Preparing student exports..."):
        csv_data = export_students_csv(students)
        xlsx_data = export_students_xlsx(students)

    col_csv, col_xlsx, _ = st.columns([1, 1, 3])
    with col_csv:
        st.download_button(
            "⬇️ Export CSV",
            data=csv_data,
            file_name="classxp_students.csv",
            mime="text/csv",
            use_container_width=True,
        )
    with col_xlsx:
        st.download_button(
            "⬇️ Export Excel",
            data=xlsx_data,
            file_name="classxp_students.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
        )

    st.divider()
    st.subheader("Student Profile & Quick Archive / Restore")
    options = {f"{s.student_code} · {s.full_name} ({s.status})": s for s in students}
    selected_label = st.selectbox(
        "Select student",
        list(options.keys()),
        key="quick_archive_select",
    )
    selected = options[selected_label]

    col_info, col_action = st.columns([1, 2])
    with col_info:
        st.image(get_student_avatar_bytes(selected), width=72, caption=selected.student_code)
    with col_action:
        if st.button(
            "👤 Open Student Profile",
            type="primary",
            key=f"open_profile_btn_{selected.id}",
        ):
            st.session_state["students_profile_id"] = selected.id
            st.rerun()

        if selected.status != "Archived":
            confirm_archive = st.checkbox(
                f"Confirm archiving {selected.full_name} ({selected.student_code})",
                key=f"confirm_archive_{selected.id}",
            )
            if st.button(
                "🗄️ Archive Student",
                disabled=not confirm_archive,
                key=f"archive_btn_{selected.id}",
            ):
                try:
                    with get_session() as session:
                        archive_student(
                            session,
                            acting_admin_id=acting_admin_id,
                            student_id=selected.id,
                        )
                    st.success(f"Archived {selected.full_name}.")
                    st.rerun()
                except StudentServiceError as exc:
                    st.error(str(exc))
        else:
            if st.button("♻️ Restore to Active", key=f"restore_btn_{selected.id}"):
                try:
                    with get_session() as session:
                        restore_student(
                            session,
                            acting_admin_id=acting_admin_id,
                            student_id=selected.id,
                            target_status="Active",
                        )
                    st.success(f"Restored {selected.full_name} to Active.")
                    st.rerun()
                except StudentServiceError as exc:
                    st.error(str(exc))


def _render_add_tab(acting_admin_id: int) -> None:
    with st.form("add_student_form", clear_on_submit=True):
        col1, col2 = st.columns(2)
        with col1:
            full_name = st.text_input("Full Name *", placeholder="e.g. Aarav Sharma")
            learning_mode = st.selectbox("Learning Mode *", ["Offline", "Online"])
            email = st.text_input("Email", placeholder="student@example.com")
        with col2:
            phone = st.text_input("Phone", placeholder="+91 9876543210")
            enrollment_date = st.date_input("Enrollment Date", value=date.today())
            status = st.selectbox("Status", ["Active", "Inactive"])

        notes = st.text_area("Notes", placeholder="Optional classroom notes...")
        photo = st.file_uploader(
            "Student Photo (optional, PNG/JPG, max 2 MB)",
            type=["png", "jpg", "jpeg"],
        )
        submitted = st.form_submit_button("➕ Add Student", type="primary")

    if submitted:
        try:
            with get_session() as session:
                created = create_student(
                    session,
                    acting_admin_id=acting_admin_id,
                    full_name=full_name,
                    learning_mode=learning_mode,
                    email=email,
                    phone=phone,
                    enrollment_date=enrollment_date,
                    status=status,
                    notes=notes,
                    photo_bytes=photo.getvalue() if photo is not None else None,
                    photo_filename=photo.name if photo is not None else None,
                )
            st.success(f"Added {created.full_name} ({created.student_code}).")
            st.rerun()
        except StudentServiceError as exc:
            st.error(str(exc))


def _render_edit_tab(acting_admin_id: int) -> None:
    with get_session() as session:
        all_students = list_students(session, learning_mode="All", status="All")

    if not all_students:
        st.info("No students found yet. Add a student first.")
        return

    options = {f"{s.student_code} · {s.full_name} [{s.status}]": s for s in all_students}
    option_labels = list(options.keys())
    default_idx = 0
    edit_target_id = st.session_state.pop("students_edit_target_id", None)
    if edit_target_id is not None:
        for i, label in enumerate(option_labels):
            if options[label].id == edit_target_id:
                default_idx = i
                break

    selected_label = st.selectbox(
        "Choose student to edit",
        option_labels,
        index=default_idx,
        key="edit_select",
    )
    student = options[selected_label]

    st.image(get_student_avatar_bytes(student), width=84, caption=student.student_code)

    with st.form(f"edit_student_form_{student.id}"):
        col1, col2 = st.columns(2)
        with col1:
            full_name = st.text_input("Full Name *", value=student.full_name)
            learning_mode = st.selectbox(
                "Learning Mode *",
                ["Offline", "Online"],
                index=0 if student.learning_mode == "Offline" else 1,
            )
            email = st.text_input("Email", value=student.email or "")
        with col2:
            phone = st.text_input("Phone", value=student.phone or "")
            enrollment_date = st.date_input("Enrollment Date", value=student.enrollment_date)
            status_choices = ["Active", "Inactive", "Archived"]
            status = st.selectbox(
                "Status",
                status_choices,
                index=status_choices.index(student.status),
            )

        notes = st.text_area("Notes", value=student.notes or "")
        photo = st.file_uploader(
            "Replace Photo (optional, PNG/JPG, max 2 MB)",
            type=["png", "jpg", "jpeg"],
            key=f"edit_photo_{student.id}",
        )
        remove_photo = st.checkbox("Remove existing photo", value=False, key=f"rm_photo_{student.id}")
        saved = st.form_submit_button("💾 Save Changes", type="primary")

    if saved:
        try:
            with get_session() as session:
                updated = update_student(
                    session,
                    acting_admin_id=acting_admin_id,
                    student_id=student.id,
                    full_name=full_name,
                    learning_mode=learning_mode,
                    email=email,
                    phone=phone,
                    enrollment_date=enrollment_date,
                    status=status,
                    notes=notes,
                    photo_bytes=photo.getvalue() if photo is not None else None,
                    photo_filename=photo.name if photo is not None else None,
                    remove_photo=remove_photo,
                )
            st.success(f"Updated {updated.full_name} ({updated.student_code}).")
            st.rerun()
        except StudentServiceError as exc:
            st.error(str(exc))


def _render_import_tab(acting_admin_id: int) -> None:
    st.markdown(
        "Upload a `.csv` or `.xlsx` file with columns such as "
        "`full_name`, `learning_mode`, `email`, `phone`, `enrollment_date`, `status`, `notes`."
    )
    uploaded = st.file_uploader(
        "Choose CSV or Excel file",
        type=["csv", "xlsx", "xls"],
        key="student_import_uploader",
    )
    if uploaded is None:
        return

    try:
        with get_session() as session:
            preview = preview_student_import(session, uploaded.getvalue(), uploaded.name)
    except StudentServiceError as exc:
        st.error(str(exc))
        return

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total Rows", preview.total_count)
    c2.metric("New", preview.new_count)
    c3.metric("Duplicate", preview.duplicate_count)
    c4.metric("Invalid", preview.invalid_count)

    preview_rows = [
        {
            "Row": r.row_number,
            "Classification": r.status,
            "Full Name": r.data.get("full_name", ""),
            "Mode": r.data.get("learning_mode", ""),
            "Email": r.data.get("email") or "",
            "Phone": r.data.get("phone") or "",
            "Match / Error": (
                r.error
                or (
                    f"Matches {r.matched_student_code}"
                    if r.matched_student_code
                    else ("Duplicate inside file" if r.match_source == "file" else "")
                )
            ),
        }
        for r in preview.rows
    ]
    st.dataframe(pd.DataFrame(preview_rows), use_container_width=True, hide_index=True)

    duplicate_choice = st.radio(
        "How should duplicate rows be handled?",
        ["Skip duplicates", "Update existing students"],
        horizontal=True,
        key="import_dup_strategy",
    )
    strategy = "skip" if duplicate_choice.startswith("Skip") else "update"

    if st.button("✅ Commit Import", type="primary", disabled=preview.total_count == 0):
        try:
            with get_session() as session:
                result = commit_student_import(
                    session,
                    acting_admin_id=acting_admin_id,
                    preview=preview,
                    duplicate_strategy=strategy,
                )
            st.success(
                f"Import complete: {result.created_count} created, "
                f"{result.updated_count} updated, "
                f"{result.skipped_count} skipped, "
                f"{result.invalid_count} invalid."
            )
            st.rerun()
        except StudentServiceError as exc:
            st.error(str(exc))


def render() -> None:
    """Render the unified Students management view or an opened Student Profile."""
    profile_student_id = st.session_state.get("students_profile_id")
    if profile_student_id is not None:
        from views.student_profile import render_student_profile

        render_student_profile(
            int(profile_student_id),
            back_label="← Back to Students",
            state_key="students_profile_id",
        )
        return

    st.title("🎓 Students")

    acting_admin_id = st.session_state.get("admin_id")
    with get_session() as session:
        counts = get_student_counts_by_mode(session, status="Active")
        all_counts = get_student_counts_by_mode(session)

    render_metric_row(
        [
            {"label": "Active Students", "value": counts["total"], "icon": "🎓", "tone": "indigo"},
            {"label": "Active Online", "value": counts["Online"], "icon": "💻", "tone": "sky"},
            {"label": "Active Offline", "value": counts["Offline"], "icon": "🏫", "tone": "emerald"},
            {"label": "All Statuses Total", "value": all_counts["total"], "icon": "📋", "tone": "amber"},
        ]
    )

    tab_dir, tab_add, tab_edit, tab_import = st.tabs(
        ["📋 Directory & Export", "➕ Add Student", "✏️ Edit Student", "📥 Import CSV / Excel"]
    )
    with tab_dir:
        _render_directory_tab(acting_admin_id)
    with tab_add:
        _render_add_tab(acting_admin_id)
    with tab_edit:
        _render_edit_tab(acting_admin_id)
    with tab_import:
        _render_import_tab(acting_admin_id)
