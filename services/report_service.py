"""Reporting service generating 8 timezone-aware, filterable ClassXP reports."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from services.points_service import get_reversal_links, list_transactions
from services.settings_service import get_settings
from utils.timezone import local_day_bounds, to_local, utc_now

REPORT_TYPES: dict[str, str] = {
    "daily": "Daily Report",
    "weekly": "Weekly Report",
    "monthly": "Monthly Report",
    "student_wise": "Student-wise Report",
    "category_wise": "Category-wise Report",
    "credit_debit": "Credit / Debit Summary",
    "mode_comparison": "Online vs Offline Comparison",
    "complete_history": "Complete Transaction History",
}


class ReportValidationError(ValueError):
    """Raised when an unknown report type or invalid filter is passed."""


@dataclass(frozen=True, slots=True)
class ReportResult:
    """Structured report dataset ready for UI preview and CSV/XLSX/PDF export."""

    report_type: str
    title: str
    date_range_label: str
    filters_label: str
    timezone: str
    generated_at_local: datetime
    columns: list[str]
    rows: list[dict[str, Any]] = field(default_factory=list)
    totals: dict[str, Any] = field(default_factory=dict)
    total_credits: int = 0
    total_debits: int = 0
    net_points: int = 0
    transaction_count: int = 0
    reversal_count: int = 0


def _accumulate_bucket(bucket: dict[str, int], tx: Any) -> None:
    bucket["txns"] += 1
    if tx.reversal_of_id is not None:
        bucket["reversals"] += 1
    if tx.delta > 0:
        bucket["credits"] += int(tx.delta)
    else:
        bucket["debits"] += int(-tx.delta)
    bucket["net"] += int(tx.delta)


def _new_bucket() -> dict[str, int]:
    return {"txns": 0, "credits": 0, "debits": 0, "reversals": 0, "net": 0}


def generate_report(
    session: Session,
    report_type: str,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    student_id: int | None = None,
    learning_mode: str | None = None,
    category_id: int | None = None,
    now: datetime | None = None,
) -> ReportResult:
    """Generate one of the 8 ClassXP reports using local calendar day bounds."""
    key = (report_type or "").strip().lower()
    if key not in REPORT_TYPES:
        raise ReportValidationError(
            f"Invalid report_type '{report_type}'. Choose one of {list(REPORT_TYPES.keys())}."
        )

    settings = get_settings(session)
    tz_name = settings.timezone
    generated_at_local = to_local(now or utc_now(), tz_name=tz_name)

    if start_date is not None and end_date is not None and start_date > end_date:
        start_date, end_date = end_date, start_date

    start_utc = local_day_bounds(start_date, tz_name=tz_name)[0] if start_date else None
    end_utc = local_day_bounds(end_date, tz_name=tz_name)[1] if end_date else None

    if start_date and end_date:
        date_label = f"{start_date.isoformat()} to {end_date.isoformat()}"
    elif start_date:
        date_label = f"From {start_date.isoformat()}"
    elif end_date:
        date_label = f"Up to {end_date.isoformat()}"
    else:
        date_label = "All Dates"

    filter_parts: list[str] = []
    if learning_mode and learning_mode.strip().lower() != "all":
        filter_parts.append(f"Mode: {learning_mode}")
    if student_id is not None:
        filter_parts.append(f"Student ID: {student_id}")
    if category_id is not None:
        filter_parts.append(f"Category ID: {category_id}")
    filters_label = ", ".join(filter_parts) if filter_parts else "None"

    txns = list_transactions(
        session,
        student_id=student_id,
        learning_mode=learning_mode,
        category_id=category_id,
        start_utc=start_utc,
        end_utc=end_utc,
    )
    reversal_links = get_reversal_links(session, [t.id for t in txns])

    total_credits = sum(int(t.delta) for t in txns if t.delta > 0)
    total_debits = sum(int(-t.delta) for t in txns if t.delta < 0)
    net_points = total_credits - total_debits
    transaction_count = len(txns)
    reversal_count = sum(1 for t in txns if t.reversal_of_id is not None)

    columns: list[str]
    rows: list[dict[str, Any]] = []
    totals: dict[str, Any]

    if key == "daily":
        columns = ["Date", "Transactions", "Credits (+)", "Debits (-)", "Reversals", "Net Points"]
        buckets: dict[date, dict[str, int]] = defaultdict(_new_bucket)
        for tx in txns:
            local_day = to_local(tx.created_at, tz_name=tz_name).date()
            _accumulate_bucket(buckets[local_day], tx)
        for d in sorted(buckets.keys()):
            b = buckets[d]
            rows.append(
                {
                    "Date": d.isoformat(),
                    "Transactions": b["txns"],
                    "Credits (+)": b["credits"],
                    "Debits (-)": b["debits"],
                    "Reversals": b["reversals"],
                    "Net Points": b["net"],
                }
            )
        totals = {
            "Date": "TOTAL",
            "Transactions": transaction_count,
            "Credits (+)": total_credits,
            "Debits (-)": total_debits,
            "Reversals": reversal_count,
            "Net Points": net_points,
        }

    elif key == "weekly":
        columns = ["Week Start", "Week End", "Transactions", "Credits (+)", "Debits (-)", "Reversals", "Net Points"]
        buckets_w: dict[date, dict[str, int]] = defaultdict(_new_bucket)
        for tx in txns:
            local_day = to_local(tx.created_at, tz_name=tz_name).date()
            monday = local_day - timedelta(days=local_day.weekday())
            _accumulate_bucket(buckets_w[monday], tx)
        for monday in sorted(buckets_w.keys()):
            b = buckets_w[monday]
            sunday = monday + timedelta(days=6)
            rows.append(
                {
                    "Week Start": monday.isoformat(),
                    "Week End": sunday.isoformat(),
                    "Transactions": b["txns"],
                    "Credits (+)": b["credits"],
                    "Debits (-)": b["debits"],
                    "Reversals": b["reversals"],
                    "Net Points": b["net"],
                }
            )
        totals = {
            "Week Start": "TOTAL",
            "Week End": "",
            "Transactions": transaction_count,
            "Credits (+)": total_credits,
            "Debits (-)": total_debits,
            "Reversals": reversal_count,
            "Net Points": net_points,
        }

    elif key == "monthly":
        columns = ["Month", "Transactions", "Credits (+)", "Debits (-)", "Reversals", "Net Points"]
        buckets_m: dict[str, dict[str, int]] = defaultdict(_new_bucket)
        for tx in txns:
            local_day = to_local(tx.created_at, tz_name=tz_name).date()
            month_key = f"{local_day.year:04d}-{local_day.month:02d}"
            _accumulate_bucket(buckets_m[month_key], tx)
        for m_key in sorted(buckets_m.keys()):
            b = buckets_m[m_key]
            rows.append(
                {
                    "Month": m_key,
                    "Transactions": b["txns"],
                    "Credits (+)": b["credits"],
                    "Debits (-)": b["debits"],
                    "Reversals": b["reversals"],
                    "Net Points": b["net"],
                }
            )
        totals = {
            "Month": "TOTAL",
            "Transactions": transaction_count,
            "Credits (+)": total_credits,
            "Debits (-)": total_debits,
            "Reversals": reversal_count,
            "Net Points": net_points,
        }

    elif key == "student_wise":
        columns = [
            "Code",
            "Student",
            "Mode",
            "Transactions",
            "Credits (+)",
            "Debits (-)",
            "Reversals",
            "Net Points",
            "Current Balance",
        ]
        stu_buckets: dict[int, dict[str, Any]] = {}
        for tx in txns:
            entry = stu_buckets.get(tx.student_id)
            if entry is None:
                entry = {
                    "code": tx.student.student_code if tx.student else "",
                    "name": tx.student_name_snapshot,
                    "mode": tx.student.learning_mode if tx.student else "",
                    "current": int(tx.student.current_points) if tx.student else 0,
                    **_new_bucket(),
                }
                stu_buckets[tx.student_id] = entry
            _accumulate_bucket(entry, tx)

        for entry in sorted(stu_buckets.values(), key=lambda r: (-r["net"], r["name"].lower())):
            rows.append(
                {
                    "Code": entry["code"],
                    "Student": entry["name"],
                    "Mode": entry["mode"],
                    "Transactions": entry["txns"],
                    "Credits (+)": entry["credits"],
                    "Debits (-)": entry["debits"],
                    "Reversals": entry["reversals"],
                    "Net Points": entry["net"],
                    "Current Balance": entry["current"],
                }
            )
        totals = {
            "Code": "TOTAL",
            "Student": f"{len(rows)} student(s)",
            "Mode": "",
            "Transactions": transaction_count,
            "Credits (+)": total_credits,
            "Debits (-)": total_debits,
            "Reversals": reversal_count,
            "Net Points": net_points,
            "Current Balance": sum(r["Current Balance"] for r in rows),
        }

    elif key == "category_wise":
        columns = [
            "Category",
            "Classification",
            "Transactions",
            "Credits (+)",
            "Debits (-)",
            "Reversals",
            "Net Points",
        ]
        cat_buckets: dict[str, dict[str, Any]] = {}
        for tx in txns:
            cat_name = tx.category.name if tx.category else "General"
            cat_class = tx.category.classification if tx.category else "Mixed"
            entry = cat_buckets.get(cat_name)
            if entry is None:
                entry = {"classification": cat_class, **_new_bucket()}
                cat_buckets[cat_name] = entry
            _accumulate_bucket(entry, tx)

        for cat_name in sorted(cat_buckets.keys()):
            b = cat_buckets[cat_name]
            rows.append(
                {
                    "Category": cat_name,
                    "Classification": b["classification"],
                    "Transactions": b["txns"],
                    "Credits (+)": b["credits"],
                    "Debits (-)": b["debits"],
                    "Reversals": b["reversals"],
                    "Net Points": b["net"],
                }
            )
        totals = {
            "Category": "TOTAL",
            "Classification": "",
            "Transactions": transaction_count,
            "Credits (+)": total_credits,
            "Debits (-)": total_debits,
            "Reversals": reversal_count,
            "Net Points": net_points,
        }

    elif key == "credit_debit":
        columns = ["Type", "Transactions", "Reversals Included", "Total Magnitude", "Net Delta"]
        cd_buckets = {"Credit": _new_bucket(), "Debit": _new_bucket()}
        for tx in txns:
            _accumulate_bucket(cd_buckets[tx.txn_type], tx)
        for t_type in ("Credit", "Debit"):
            b = cd_buckets[t_type]
            mag = b["credits"] if t_type == "Credit" else b["debits"]
            rows.append(
                {
                    "Type": t_type,
                    "Transactions": b["txns"],
                    "Reversals Included": b["reversals"],
                    "Total Magnitude": mag,
                    "Net Delta": b["net"],
                }
            )
        totals = {
            "Type": "TOTAL",
            "Transactions": transaction_count,
            "Reversals Included": reversal_count,
            "Total Magnitude": total_credits + total_debits,
            "Net Delta": net_points,
        }

    elif key == "mode_comparison":
        columns = [
            "Mode",
            "Students",
            "Transactions",
            "Credits (+)",
            "Debits (-)",
            "Reversals",
            "Net Points",
            "Avg Net / Student",
        ]
        mode_buckets: dict[str, dict[str, Any]] = {
            "Online": {"students": set(), **_new_bucket()},
            "Offline": {"students": set(), **_new_bucket()},
        }
        for tx in txns:
            m = tx.student.learning_mode if tx.student else "Offline"
            if m in mode_buckets:
                mode_buckets[m]["students"].add(tx.student_id)
                _accumulate_bucket(mode_buckets[m], tx)

        all_unique_students: set[int] = set()
        for m in ("Online", "Offline"):
            b = mode_buckets[m]
            stu_count = len(b["students"])
            all_unique_students.update(b["students"])
            avg_net = round(b["net"] / stu_count, 2) if stu_count > 0 else 0.0
            rows.append(
                {
                    "Mode": m,
                    "Students": stu_count,
                    "Transactions": b["txns"],
                    "Credits (+)": b["credits"],
                    "Debits (-)": b["debits"],
                    "Reversals": b["reversals"],
                    "Net Points": b["net"],
                    "Avg Net / Student": avg_net,
                }
            )
        total_stu = len(all_unique_students)
        totals = {
            "Mode": "TOTAL",
            "Students": total_stu,
            "Transactions": transaction_count,
            "Credits (+)": total_credits,
            "Debits (-)": total_debits,
            "Reversals": reversal_count,
            "Net Points": net_points,
            "Avg Net / Student": round(net_points / total_stu, 2) if total_stu > 0 else 0.0,
        }

    else:  # complete_history
        columns = [
            "ID",
            "Time",
            "Code",
            "Student",
            "Mode",
            "Type",
            "Points",
            "Delta",
            "Balance",
            "Category",
            "Reason",
            "Status / Reversal",
            "Admin",
        ]
        for tx in txns:
            if tx.reversal_of_id is not None:
                rev_label = f"Reversal of #{tx.reversal_of_id}"
            elif tx.id in reversal_links:
                rev_label = f"Reversed by #{reversal_links[tx.id]}"
            else:
                rev_label = "Original"
            rows.append(
                {
                    "ID": tx.id,
                    "Time": to_local(tx.created_at, tz_name=tz_name).strftime("%Y-%m-%d %H:%M"),
                    "Code": tx.student.student_code if tx.student else "",
                    "Student": tx.student_name_snapshot,
                    "Mode": tx.student.learning_mode if tx.student else "",
                    "Type": tx.txn_type,
                    "Points": tx.points,
                    "Delta": tx.delta,
                    "Balance": f"{tx.balance_before} -> {tx.balance_after}",
                    "Category": tx.category.name if tx.category else "General",
                    "Reason": tx.reason,
                    "Status / Reversal": rev_label,
                    "Admin": tx.admin.display_name if tx.admin else "",
                }
            )
        totals = {
            "ID": "TOTAL",
            "Time": f"{transaction_count} txns",
            "Code": "",
            "Student": "",
            "Mode": "",
            "Type": f"+{total_credits} / -{total_debits}",
            "Points": total_credits + total_debits,
            "Delta": net_points,
            "Balance": "",
            "Category": "",
            "Reason": f"Reversals: {reversal_count}",
            "Status / Reversal": "",
            "Admin": "",
        }

    return ReportResult(
        report_type=key,
        title=f"{settings.app_name} — {REPORT_TYPES[key]}",
        date_range_label=date_label,
        filters_label=filters_label,
        timezone=tz_name,
        generated_at_local=generated_at_local,
        columns=columns,
        rows=rows,
        totals=totals,
        total_credits=total_credits,
        total_debits=total_debits,
        net_points=net_points,
        transaction_count=transaction_count,
        reversal_count=reversal_count,
    )
