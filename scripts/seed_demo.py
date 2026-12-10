"""Optional idempotent demo data seeder for ClassXP.

Usage:
    python -m scripts.seed_demo
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import Engine

from config import BASE_DIR, DEFAULT_ADMIN_USERNAME
from db import ActivityCategory, Admin, Student, get_session, get_session_factory, init_db
from services.points_service import award, bulk_award, deduct, reconcile, reverse
from services.student_service import commit_student_import, preview_student_import
from utils.timezone import utc_now


def seed_demo_data(engine: Engine | None = None) -> dict[str, int]:
    """Idempotently populate demo students and sample XP transactions."""
    target_engine = init_db(engine=engine)
    factory = get_session_factory(engine=target_engine)

    with get_session(session_factory=factory) as session:
        admin = session.scalar(
            select(Admin).where(Admin.username == DEFAULT_ADMIN_USERNAME)
        )
        if admin is None:
            admin = session.scalar(select(Admin).order_by(Admin.id.asc()).limit(1))
        if admin is None:
            raise RuntimeError("No admin user found to seed demo data.")
        admin_id = admin.id

        sample_path = Path(BASE_DIR) / "sample_students.csv"
        preview = preview_student_import(session, sample_path.read_bytes(), sample_path.name)
        import_res = commit_student_import(
            session,
            acting_admin_id=admin_id,
            preview=preview,
            duplicate_strategy="skip",
        )

        students = list(
            session.scalars(
                select(Student)
                .where(Student.status == "Active")
                .order_by(Student.student_code.asc())
            ).all()
        )
        cats = {
            c.name: c.id
            for c in session.scalars(select(ActivityCategory)).all()
        }

        now = utc_now()
        tx_created = 0

        if students:
            # 1. Bulk welcome award (idempotent via fixed key)
            bulk_res = bulk_award(
                session,
                student_ids=[s.id for s in students],
                points=10,
                reason="Welcome to ClassXP",
                category_id=cats.get("Participation"),
                admin_id=admin_id,
                idempotency_key="demo-bulk-welcome",
                now=now - timedelta(days=5),
            )
            if not bulk_res.idempotent_replay:
                tx_created += len(bulk_res.transactions)

            # 2. Varied individual awards & a deduction + reversal
            demo_actions = [
                (0, 45, "Hackathon winner", "Special Challenges", 3, "demo-award-0"),
                (1, 30, "Peer mentoring", "Teamwork", 3, "demo-award-1"),
                (2, 25, "Creative project demo", "Creativity", 2, "demo-award-2"),
                (5, 55, "Led study group & quiz", "Leadership", 2, "demo-award-5"),
                (6, 20, "On-time assignment", "Assignments", 1, "demo-award-6"),
            ]
            for idx, pts, reason, cat_name, days_ago, key in demo_actions:
                if idx < len(students):
                    res = award(
                        session,
                        student_id=students[idx].id,
                        points=pts,
                        reason=reason,
                        category_id=cats.get(cat_name),
                        admin_id=admin_id,
                        idempotency_key=key,
                        now=now - timedelta(days=days_ago),
                    )
                    if not res.idempotent_replay:
                        tx_created += 1

            if len(students) > 6:
                d_res = deduct(
                    session,
                    student_id=students[6].id,
                    points=5,
                    reason="Late arrival",
                    category_id=cats.get("Discipline"),
                    admin_id=admin_id,
                    idempotency_key="demo-deduct-6",
                    now=now - timedelta(days=1),
                )
                if not d_res.idempotent_replay:
                    tx_created += 1

            # Sample mistake + reversal on student index 3
            if len(students) > 3:
                mistake = award(
                    session,
                    student_id=students[3].id,
                    points=15,
                    reason="Misattributed bonus",
                    category_id=cats.get("Participation"),
                    admin_id=admin_id,
                    idempotency_key="demo-mistake-3",
                    now=now - timedelta(hours=6),
                )
                if not mistake.idempotent_replay and mistake.transaction is not None:
                    tx_created += 1
                    rev = reverse(
                        session,
                        transaction_id=mistake.transaction.id,
                        admin_id=admin_id,
                        reason="Reversed misattributed bonus",
                        idempotency_key="demo-reversal-3",
                        now=now - timedelta(hours=5),
                    )
                    if not rev.idempotent_replay:
                        tx_created += 1

        mismatches = reconcile(session)
        if mismatches:
            raise RuntimeError(f"Demo seeding reconciliation failed: {mismatches}")

    return {
        "students_created": import_res.created_count,
        "transactions_created": tx_created,
    }


if __name__ == "__main__":
    summary = seed_demo_data()
    print(
        f"Demo seed complete: {summary['students_created']} student(s) added, "
        f"{summary['transactions_created']} transaction(s) recorded."
    )
