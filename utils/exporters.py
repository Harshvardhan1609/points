"""Report exporters for CSV, formatted Excel (openpyxl), and PDF (ReportLab)."""

from __future__ import annotations

import html
from io import BytesIO
from typing import TYPE_CHECKING

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

if TYPE_CHECKING:
    from services.report_service import ReportResult


def export_report_csv(report: ReportResult) -> bytes:
    """Export a ReportResult to UTF-8 CSV bytes."""
    df = pd.DataFrame(report.rows, columns=report.columns)
    return df.to_csv(index=False).encode("utf-8")


def export_report_xlsx(report: ReportResult) -> bytes:
    """Export a ReportResult to formatted Excel (.xlsx) with headers, auto-width, and totals row."""
    wb = Workbook()
    ws = wb.active
    ws.title = report.report_type[:31] or "Report"

    thin_side = Side(border_style="thin", color="CBD5E1")
    thick_top = Side(border_style="medium", color="1E293B")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    totals_border = Border(left=thin_side, right=thin_side, top=thick_top, bottom=thick_top)

    title_font = Font(name="Calibri", size=14, bold=True, color="0F172A")
    meta_font = Font(name="Calibri", size=10, italic=True, color="475569")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    totals_font = Font(name="Calibri", size=11, bold=True, color="0F172A")
    totals_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")

    generated_str = report.generated_at_local.strftime("%Y-%m-%d %H:%M:%S")
    ws["A1"] = report.title
    ws["A1"].font = title_font
    ws["A2"] = (
        f"Date Range: {report.date_range_label} | Filters: {report.filters_label} | "
        f"Generated: {generated_str} ({report.timezone})"
    )
    ws["A2"].font = meta_font

    header_row_idx = 4
    for col_idx, col_name in enumerate(report.columns, start=1):
        cell = ws.cell(row=header_row_idx, column=col_idx, value=col_name)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = cell_border
    ws.row_dimensions[header_row_idx].height = 24

    current_row = header_row_idx + 1
    if report.rows:
        for idx, row_dict in enumerate(report.rows):
            for col_idx, col_name in enumerate(report.columns, start=1):
                val = row_dict.get(col_name, "")
                cell = ws.cell(row=current_row, column=col_idx, value=val)
                cell.border = cell_border
                if idx % 2 == 1:
                    cell.fill = zebra_fill
                if isinstance(val, (int, float)):
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                else:
                    cell.alignment = Alignment(horizontal="left", vertical="center")
            current_row += 1
    else:
        ws.cell(row=current_row, column=1, value="No matching records for the selected filters.")
        current_row += 1

    # Totals row
    if report.totals:
        for col_idx, col_name in enumerate(report.columns, start=1):
            val = report.totals.get(col_name, "")
            cell = ws.cell(row=current_row, column=col_idx, value=val)
            cell.font = totals_font
            cell.fill = totals_fill
            cell.border = totals_border
            if isinstance(val, (int, float)):
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center")
        ws.row_dimensions[current_row].height = 22

    # Auto-fit column widths (ignoring metadata rows 1-2)
    for col_idx, col_name in enumerate(report.columns, start=1):
        max_len = len(str(col_name))
        for r_idx in range(header_row_idx + 1, current_row + 1):
            val = ws.cell(row=r_idx, column=col_idx).value
            if val is not None:
                max_len = max(max_len, len(str(val)))
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 4, 12), 45)

    ws.freeze_panes = f"A{header_row_idx + 1}"

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_report_pdf(report: ReportResult) -> bytes:
    """Export a ReportResult to a formatted landscape PDF using ReportLab."""
    buf = BytesIO()
    page_size = landscape(A4)
    doc = SimpleDocTemplate(
        buf,
        pagesize=page_size,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=report.title,
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "CxpTitle",
        parent=styles["Heading1"],
        fontSize=15,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=4,
    )
    meta_style = ParagraphStyle(
        "CxpMeta",
        parent=styles["Normal"],
        fontSize=8.5,
        textColor=colors.HexColor("#475569"),
        spaceAfter=10,
    )
    cell_style = ParagraphStyle(
        "CxpCell",
        parent=styles["Normal"],
        fontSize=7.5,
        leading=9.5,
        textColor=colors.HexColor("#0F172A"),
    )
    header_cell_style = ParagraphStyle(
        "CxpHeaderCell",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
        textColor=colors.white,
        fontName="Helvetica-Bold",
    )
    totals_cell_style = ParagraphStyle(
        "CxpTotalsCell",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#0F172A"),
        fontName="Helvetica-Bold",
    )

    generated_str = report.generated_at_local.strftime("%Y-%m-%d %H:%M:%S")
    elements = [
        Paragraph(html.escape(report.title), title_style),
        Paragraph(
            html.escape(
                f"Date Range: {report.date_range_label} | Filters: {report.filters_label} | "
                f"Generated at: {generated_str} ({report.timezone})"
            ),
            meta_style,
        ),
    ]

    table_data: list[list[Paragraph]] = [
        [Paragraph(html.escape(str(col)), header_cell_style) for col in report.columns]
    ]

    if report.rows:
        for row_dict in report.rows:
            table_data.append(
                [
                    Paragraph(html.escape(str(row_dict.get(col, ""))), cell_style)
                    for col in report.columns
                ]
            )
    else:
        empty_row = [Paragraph("No matching transactions for this period.", cell_style)] + [
            Paragraph("", cell_style) for _ in report.columns[1:]
        ]
        table_data.append(empty_row)

    if report.totals:
        table_data.append(
            [
                Paragraph(html.escape(str(report.totals.get(col, ""))), totals_cell_style)
                for col in report.columns
            ]
        )

    avail_width = page_size[0] - doc.leftMargin - doc.rightMargin
    col_count = max(1, len(report.columns))
    col_widths = [avail_width / col_count] * col_count

    tbl = Table(table_data, colWidths=col_widths, repeatRows=1)
    tbl_styles = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E293B")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]
    if len(table_data) > 2:
        tbl_styles.append(
            ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#F8FAFC")])
        )
    if report.totals:
        tbl_styles.append(("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#E2E8F0")))
        tbl_styles.append(("LINEABOVE", (0, -1), (-1, -1), 1.0, colors.HexColor("#1E293B")))

    tbl.setStyle(TableStyle(tbl_styles))
    elements.append(tbl)
    elements.append(Spacer(1, 8))
    elements.append(
        Paragraph(
            html.escape(
                f"Summary Totals — Transactions: {report.transaction_count} | "
                f"Credits: +{report.total_credits} | Debits: -{report.total_debits} | "
                f"Net Points: {report.net_points:+d} | Reversals Included: {report.reversal_count}"
            ),
            meta_style,
        )
    )

    doc.build(elements)
    return buf.getvalue()
