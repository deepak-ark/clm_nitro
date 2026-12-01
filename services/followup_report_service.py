# services/followup_report_service.py
"""
Follow-up call Excel report generator.

Produces a .xlsx file with 4 sheets (7 Days / 45 day / 90 Day / 180 Day),
each matching the Book1.xlsx template format exactly:

  Row 1  : Bold column headers  (Q1, Q2 … + fixed cols merged with row 2)
  Row 2  : Full question text   (under each Q column)
  Row 3+ : One data row per completed follow-up call
"""

from __future__ import annotations

import io
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from services.db_mysql import fetch_followup_report_rows

# -----------------------------------------------------------------------
# Stage definitions — must stay in sync with followup_calling.py
# -----------------------------------------------------------------------

STAGE_DEFS: Dict[int, Dict[str, Any]] = {
    7: {
        "sheet_name": "7 Days",
        "questions": [
            (
                "license_certificate_received",
                "Have you received your CorelDRAW license certificate on email?",
            ),
            (
                "invoice_received",
                "Have you received the purchase invoice from your reseller?",
            ),
            (
                "installed_and_activated",
                "Were you able to install and activate the software successfully?",
            ),
            (
                "reseller_assistance",
                "Did your reseller assist you properly during the purchase?",
            ),
            (
                "installation_or_usage_difficulty",
                "Are you facing any difficulty during installation or usage?",
            ),
            (
                "setup_assistance_needed",
                "Would you like technical assistance for setup?",
            ),
        ],
    },
    45: {
        "sheet_name": "45 day",
        "questions": [
            (
                "usage_challenges",
                "Have you faced any challenges while using the software?",
            ),
            ("actively_using_for_design", "Are you actively using it for design work?"),
            ("attended_whats_new_webinar", "Have you attended the What's New webinar?"),
            ("aware_of_new_features", "Are you aware of new features?"),
            ("training_needed", "Would you like training on latest features?"),
            (
                "master_class_invitation_needed",
                "Would you like invitation for Master Class sessions?",
            ),
            ("support_needed", "Do you need any support from our team?"),
        ],
    },
    90: {
        "sheet_name": "90 Day",
        "questions": [
            ("overall_experience", "How has your overall experience been so far?"),
            ("current_challenges", "Are you facing any challenges?"),
            ("meeting_requirements", "Is the software meeting your requirements?"),
            ("received_webinar_invites", "Have you received webinar invitations?"),
            (
                "received_master_class_invites",
                "Have you received Master Class invites?",
            ),
            ("received_weekly_tips", "Are you getting weekly tips emails?"),
            ("technical_support_needed", "Do you need any technical support?"),
            ("feature_to_learn", "Any feature you want to learn?"),
        ],
    },
    180: {
        "sheet_name": "180 Day",
        "questions": [
            (
                "still_decision_maker",
                "Are you still the decision maker for CorelDRAW licenses?",
            ),
            ("team_size", "How many designers are currently in your team?"),
            (
                "receiving_emails",
                "Are you receiving emails with tips, updates, and invites?",
            ),
            ("challenges_present", "Are you facing any challenges?"),
            (
                "additional_license_needed",
                "Do you need additional licenses for your team?",
            ),
        ],
    },
}

# -----------------------------------------------------------------------
# Styling helpers
# -----------------------------------------------------------------------

_THIN = Side(style="thin", color="BFBFBF")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)

_HEADER_FONT = Font(bold=True, size=11, color="1F2937")
_NORMAL_FONT = Font(bold=False, size=11, color="111827")

# Header row fill — light blue (matches Excel default table header feel)
_HEADER_FILL = PatternFill("solid", fgColor="D9E1F2")
# Question text row fill — light green
_Q_FILL = PatternFill("solid", fgColor="E2EFDA")
# Alternating data row fills
_ROW_FILL_ODD = PatternFill("solid", fgColor="FFFFFF")
_ROW_FILL_EVEN = PatternFill("solid", fgColor="F5F7FB")

_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
_LEFT_WRAP = Alignment(horizontal="left", vertical="center", wrap_text=True)


def _style_header(cell, fill=None):
    cell.font = _HEADER_FONT
    cell.alignment = _CENTER
    cell.border = _BORDER
    if fill:
        cell.fill = fill


def _style_q_text(cell):
    cell.font = Font(bold=False, size=10, color="374151")
    cell.alignment = _CENTER
    cell.border = _BORDER
    cell.fill = _Q_FILL


def _style_data(cell, align=None, fill=None):
    cell.font = _NORMAL_FONT
    cell.alignment = align or _CENTER
    cell.border = _BORDER
    if fill:
        cell.fill = fill


# -----------------------------------------------------------------------
# Sheet builder
# -----------------------------------------------------------------------


_STATUS_LABELS = {
    "completed": "Completed",
    "answered": "Answered",
    "no-answer": "No Answer",
    "busy": "Busy",
    "failed": "Failed",
    "canceled": "Canceled",
    "callback": "Callback / Reschedule",
    "initiated": "Initiated",
}


def _format_call_status(raw: str) -> str:
    raw = (raw or "").strip().lower()
    if not raw:
        return "No Answer"
    return _STATUS_LABELS.get(raw, raw.replace("-", " ").replace("_", " ").title())


_STAGE_LABELS = {7: "7 Days", 45: "45 Days", 90: "90 Days", 180: "180 Days"}


def _build_all_calls_summary_sheet(ws, rows: List[Dict]) -> None:
    """
    "All Calls" sheet — a consolidated view unioning every row already
    fetched for the 7/45/90/180 Day sheets into one tab (same source data,
    same user_call_logs rows, just combined). This never queries the
    `calls` table — a call not tracked in user_call_logs isn't part of any
    follow-up cycle and has no place in this report.

    Column layout:
      A = Stage
      B = Customer mobile number
      C = Customer Name
      D = Company Name
      E = Call SID
      F = Audio Rec
      G = Call answered
      H = Call duration
      I = Call Status
      J = Completed Status
      K = Call to action
      L = Assigned user
      M = Full Conversation
      N = Summary
    """
    headers = [
        "Stage",
        "Customer mobile number",
        "Customer Name",
        "Company Name",
        "Call SID",
        "Audio Rec",
        "Call answered",
        "Call duration",
        "Call Status",
        "Completed Status",
        "Call to action",
        "Assigned user",
        "Full Conversation",
        "Summary",
    ]
    for col, label in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col, value=label)
        _style_header(cell, fill=_HEADER_FILL)

    widths = [12, 18, 22, 24, 36, 50, 14, 14, 16, 16, 14, 18, 60, 50]
    for col, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col)].width = w

    ws.row_dimensions[1].height = 22

    for row_offset, record in enumerate(rows):
        row_num = 2 + row_offset
        fill = _ROW_FILL_ODD if row_offset % 2 == 0 else _ROW_FILL_EVEN

        stage_label = _STAGE_LABELS.get(int(record.get("call_number_type") or 0), "")
        ws.cell(row=row_num, column=1, value=stage_label)
        _style_data(ws.cell(row=row_num, column=1), fill=fill)

        ws.cell(row=row_num, column=2, value=record.get("phone") or "")
        _style_data(ws.cell(row=row_num, column=2), fill=fill)

        ws.cell(row=row_num, column=3, value=record.get("customer_name") or "")
        _style_data(ws.cell(row=row_num, column=3), fill=fill)

        ws.cell(row=row_num, column=4, value=record.get("company_name") or "")
        _style_data(ws.cell(row=row_num, column=4), fill=fill)

        sid_cell = ws.cell(row=row_num, column=5, value=record.get("call_sid") or "")
        sid_cell.font = Font(bold=False, size=9, color="374151", name="Courier New")
        sid_cell.alignment = _CENTER
        sid_cell.border = _BORDER
        if fill:
            sid_cell.fill = fill

        # Blank out the recording link entirely when the call wasn't
        # answered — there's no meaningful conversation to listen back to.
        call_answered_value = record.get("call_answered") or ""
        rec_url = (
            (record.get("recording_url") or "").strip()
            if call_answered_value == "Yes"
            else ""
        )
        rec_cell = ws.cell(row=row_num, column=6)
        if rec_url:
            rec_cell.value = rec_url
            rec_cell.hyperlink = rec_url
            rec_cell.font = Font(bold=False, size=10, color="1D4ED8", underline="single")
        else:
            rec_cell.value = ""
            rec_cell.font = Font(bold=False, size=10, color="9CA3AF")
        rec_cell.alignment = _LEFT_WRAP
        rec_cell.border = _BORDER
        if fill:
            rec_cell.fill = fill

        ws.cell(row=row_num, column=7, value=call_answered_value)
        _style_data(ws.cell(row=row_num, column=7), fill=fill)

        duration = record.get("call_duration")
        if duration is not None:
            mins = int(duration) // 60
            secs = int(duration) % 60
            duration_str = f"{mins}m {secs}s"
        else:
            duration_str = ""
        ws.cell(row=row_num, column=8, value=duration_str)
        _style_data(ws.cell(row=row_num, column=8), fill=fill)

        status_label = _format_call_status(record.get("call_status"))
        ws.cell(row=row_num, column=9, value=status_label)
        _style_data(ws.cell(row=row_num, column=9), fill=fill)

        raw_status_value = (record.get("call_status") or "").strip()
        ws.cell(row=row_num, column=10, value=raw_status_value)
        _style_data(ws.cell(row=row_num, column=10), fill=fill)

        cta_value = "Yes" if record.get("has_action_request") else "No"
        ws.cell(row=row_num, column=11, value=cta_value)
        _style_data(ws.cell(row=row_num, column=11), fill=fill)

        ws.cell(row=row_num, column=12, value=record.get("assigned_user") or "")
        _style_data(ws.cell(row=row_num, column=12), fill=fill)

        ws.cell(
            row=row_num, column=13, value=record.get("full_conversation") or ""
        )
        _style_data(ws.cell(row=row_num, column=13), align=_LEFT_WRAP, fill=fill)

        ws.cell(row=row_num, column=14, value=record.get("summary") or "")
        _style_data(ws.cell(row=row_num, column=14), align=_LEFT_WRAP, fill=fill)

        ws.row_dimensions[row_num].height = 20

    ws.freeze_panes = "A2"


def _build_sheet(
    ws, stage: int, data_rows: List[Dict], show_call_status: bool = False
) -> None:
    """
    Write one sheet for the given stage.

    Column layout (show_call_status=False, the original completed-only report):
      A  = Customer mobile number   (merged row1:row2)
      B  = Customer Name            (merged row1:row2)
      C  = Company Name             (merged row1:row2)
      D  = Call SID                 (merged row1:row2)
      E  = Audio Rec                (merged row1:row2)
      F  = Call answered            (merged row1:row2)
      G  = Call duration            (merged row1:row2)
      H … H+n-1 = Q1 … Qn          (row1 = label, row2 = question text)
      H+n       = Call to action    (merged row1:row2)
      H+n+1     = Assigned user     (merged row1:row2)
      H+n+2     = Full Conversation (merged row1:row2)
      H+n+3     = Summary           (merged row1:row2)

    When show_call_status=True, two extra columns are inserted right after
    "Call duration" (so every column from Q1 onward shifts right by two) —
    used for the all-statuses export so no-answer/busy/failed/callback calls
    are distinguishable from completed ones:
      - "Call Status"       : friendly label (e.g. "No Answer")
      - "Completed Status"  : the raw status text exactly as stored in the
                               database (calls.last_call_status), unformatted
    """
    stage_def = STAGE_DEFS[stage]
    questions: List[tuple] = stage_def["questions"]
    num_q = len(questions)

    status_col = 8 if show_call_status else None
    raw_status_col = 9 if show_call_status else None
    q_start = 10 if show_call_status else 8
    cta_col = q_start + num_q  # Call to action
    asgn_col = q_start + num_q + 1  # Assigned user
    conv_col = q_start + num_q + 2  # Full Conversation
    summ_col = q_start + num_q + 3  # Summary

    # ----------------------------------------------------------------
    # Row 1 — column header labels
    # ----------------------------------------------------------------
    fixed_row1 = [
        (1, "Customer mobile number"),
        (2, "Customer Name"),
        (3, "Company Name"),
        (4, "Call SID"),
        (5, "Audio Rec"),
        (6, "Call answered"),
        (7, "Call duration"),
    ]
    if show_call_status:
        fixed_row1.append((status_col, "Call Status"))
        fixed_row1.append((raw_status_col, "Completed Status"))
    for col, label in fixed_row1:
        ws.cell(row=1, column=col, value=label)
        _style_header(ws.cell(row=1, column=col), fill=_HEADER_FILL)

    for i, (key, _) in enumerate(questions):
        col = q_start + i
        ws.cell(row=1, column=col, value=f"Q{i + 1}")
        _style_header(ws.cell(row=1, column=col), fill=_HEADER_FILL)

    ws.cell(row=1, column=cta_col, value="Call to action")
    _style_header(ws.cell(row=1, column=cta_col), fill=_HEADER_FILL)

    ws.cell(row=1, column=asgn_col, value="Assigned user")
    _style_header(ws.cell(row=1, column=asgn_col), fill=_HEADER_FILL)

    ws.cell(row=1, column=conv_col, value="Full Conversation")
    _style_header(ws.cell(row=1, column=conv_col), fill=_HEADER_FILL)

    ws.cell(row=1, column=summ_col, value="Summary")
    _style_header(ws.cell(row=1, column=summ_col), fill=_HEADER_FILL)

    # ----------------------------------------------------------------
    # Merge fixed columns across row 1 and row 2
    # ----------------------------------------------------------------
    merge_cols = [1, 2, 3, 4, 5, 6, 7, cta_col, asgn_col, conv_col, summ_col]
    if show_call_status:
        merge_cols.append(status_col)
        merge_cols.append(raw_status_col)
    for col in merge_cols:
        ws.merge_cells(
            start_row=1,
            start_column=col,
            end_row=2,
            end_column=col,
        )
        _style_header(ws.cell(row=1, column=col), fill=_HEADER_FILL)

    # ----------------------------------------------------------------
    # Row 2 — full question text under each Q column
    # ----------------------------------------------------------------
    for i, (key, question_text) in enumerate(questions):
        col = q_start + i
        ws.cell(row=2, column=col, value=question_text)
        _style_q_text(ws.cell(row=2, column=col))

    # ----------------------------------------------------------------
    # Row heights
    # ----------------------------------------------------------------
    ws.row_dimensions[1].height = 32
    ws.row_dimensions[2].height = 72

    # ----------------------------------------------------------------
    # Column widths
    # ----------------------------------------------------------------
    ws.column_dimensions[get_column_letter(1)].width = 22  # phone
    ws.column_dimensions[get_column_letter(2)].width = 22  # Customer Name
    ws.column_dimensions[get_column_letter(3)].width = 24  # Company Name
    ws.column_dimensions[get_column_letter(4)].width = 36  # SID
    ws.column_dimensions[get_column_letter(5)].width = 50  # Audio Rec URL
    ws.column_dimensions[get_column_letter(6)].width = 14  # call answered
    ws.column_dimensions[get_column_letter(7)].width = 14  # call duration
    if show_call_status:
        ws.column_dimensions[get_column_letter(status_col)].width = 18  # call status
        ws.column_dimensions[get_column_letter(raw_status_col)].width = 18  # completed status (raw db text)
    for i in range(num_q):
        ws.column_dimensions[get_column_letter(q_start + i)].width = 30
    ws.column_dimensions[get_column_letter(cta_col)].width = 14
    ws.column_dimensions[get_column_letter(asgn_col)].width = 18
    ws.column_dimensions[get_column_letter(conv_col)].width = 60
    ws.column_dimensions[get_column_letter(summ_col)].width = 50

    # ----------------------------------------------------------------
    # Data rows (start at row 3)
    # ----------------------------------------------------------------
    for row_offset, record in enumerate(data_rows):
        row_num = 3 + row_offset
        answers: Dict[str, str] = record.get("answers") or {}
        fill = _ROW_FILL_ODD if row_offset % 2 == 0 else _ROW_FILL_EVEN

        # A — phone
        ws.cell(row=row_num, column=1, value=record.get("phone") or "")
        _style_data(ws.cell(row=row_num, column=1), fill=fill)

        # B — Customer Name
        ws.cell(row=row_num, column=2, value=record.get("customer_name") or "")
        _style_data(ws.cell(row=row_num, column=2), fill=fill)

        # C — Company Name
        ws.cell(row=row_num, column=3, value=record.get("company_name") or "")
        _style_data(ws.cell(row=row_num, column=3), fill=fill)

        # D — call SID
        sid_val = record.get("call_sid") or ""
        sid_cell = ws.cell(row=row_num, column=4, value=sid_val)
        sid_cell.font = Font(bold=False, size=9, color="374151", name="Courier New")
        sid_cell.alignment = _CENTER
        sid_cell.border = _BORDER
        if fill:
            sid_cell.fill = fill

        # E — Audio Rec (clickable hyperlink if URL exists). Blank out
        # entirely when the call wasn't answered — no meaningful
        # conversation to listen back to.
        call_answered_value = record.get("call_answered") or ""
        rec_url = (
            (record.get("recording_url") or "").strip()
            if call_answered_value == "Yes"
            else ""
        )
        rec_cell = ws.cell(row=row_num, column=5)
        if rec_url:
            rec_cell.value = rec_url
            rec_cell.hyperlink = rec_url
            rec_cell.font = Font(
                bold=False, size=10, color="1D4ED8", underline="single"
            )
        else:
            rec_cell.value = ""
            rec_cell.font = Font(bold=False, size=10, color="9CA3AF")
        rec_cell.alignment = _LEFT_WRAP
        rec_cell.border = _BORDER
        if fill:
            rec_cell.fill = fill

        # F — call answered
        ws.cell(row=row_num, column=6, value=call_answered_value)
        _style_data(ws.cell(row=row_num, column=6), fill=fill)

        # G — call duration formatted as "Xm Ys"
        duration = record.get("call_duration")
        if duration is not None:
            mins = int(duration) // 60
            secs = int(duration) % 60
            duration_str = f"{mins}m {secs}s"
        else:
            duration_str = ""
        ws.cell(row=row_num, column=7, value=duration_str)
        _style_data(ws.cell(row=row_num, column=7), fill=fill)

        # Call Status / Completed Status (only present when show_call_status=True)
        if show_call_status:
            status_label = _format_call_status(record.get("call_status"))
            ws.cell(row=row_num, column=status_col, value=status_label)
            _style_data(ws.cell(row=row_num, column=status_col), fill=fill)

            # Raw status text exactly as stored in the DB (last_call_status),
            # unformatted — e.g. "no-answer" rather than "No Answer".
            raw_status_value = (record.get("call_status") or "").strip()
            ws.cell(row=row_num, column=raw_status_col, value=raw_status_value)
            _style_data(ws.cell(row=row_num, column=raw_status_col), fill=fill)

        # Q columns — answer text for each question key
        for i, (key, _) in enumerate(questions):
            col = q_start + i
            answer = answers.get(key) or ""
            ws.cell(row=row_num, column=col, value=answer)
            _style_data(ws.cell(row=row_num, column=col), align=_LEFT_WRAP, fill=fill)

        # Call to action — Yes / No
        cta_value = "Yes" if record.get("has_action_request") else "No"
        ws.cell(row=row_num, column=cta_col, value=cta_value)
        _style_data(ws.cell(row=row_num, column=cta_col), fill=fill)

        # Assigned user
        ws.cell(row=row_num, column=asgn_col, value=record.get("assigned_user") or "")
        _style_data(ws.cell(row=row_num, column=asgn_col), fill=fill)

        # Full Conversation
        ws.cell(
            row=row_num, column=conv_col, value=record.get("full_conversation") or ""
        )
        _style_data(ws.cell(row=row_num, column=conv_col), align=_LEFT_WRAP, fill=fill)

        # Summary
        ws.cell(row=row_num, column=summ_col, value=record.get("summary") or "")
        _style_data(ws.cell(row=row_num, column=summ_col), align=_LEFT_WRAP, fill=fill)

        ws.row_dimensions[row_num].height = 20

    # Freeze panes so header rows stay visible while scrolling
    ws.freeze_panes = "A3"


# -----------------------------------------------------------------------
# Public entry point
# -----------------------------------------------------------------------


def generate_followup_report_xlsx(
    stages: Optional[List[int]] = None,
    start_date_str: Optional[str] = None,
    end_date_str: Optional[str] = None,
    phone_filter: Optional[str] = None,
    include_all_statuses: bool = False,
    call_type: Optional[str] = None,
) -> Tuple[Optional[bytes], int]:
    """
    Generate the follow-up report Excel workbook.

    Args:
        stages        : list of stage numbers to include, e.g. [7, 45].
                        Pass None or [] to include all four stages.
        start_date_str: filter date >= this date  (YYYY-MM-DD)
        end_date_str  : filter date <  next day   (YYYY-MM-DD)
        phone_filter  : partial phone match (LIKE %value%)
        include_all_statuses: when True, include every dialed call in the
                        date range regardless of outcome (no-answer, busy,
                        failed, callback, etc.), not just the ones that
                        completed the follow-up survey. Adds a "Call Status"
                        column to the per-stage sheets. Every row still comes
                        from user_call_logs only — this report never pulls
                        data from the `calls` table, since a call that isn't
                        tracked in user_call_logs isn't part of any follow-up
                        cycle and has no place in this report.
        call_type     : None (default) = both. "fresh" = first-ever attempt
                        for that follow-up row. "rescheduled" = a retry after
                        a prior failed/no-answer/busy attempt.

    A leading "All Calls" sheet is added when there's at least one row —
    it's a straight union of the same rows already fetched for the
    7/45/90/180 Day sheets (same user_call_logs source, just combined with
    a "Stage" column added), not a separate query against another table.

    Returns:
        (xlsx_bytes, sheet_count) — xlsx_bytes is None and sheet_count is 0
        when no rows matched the filters.
    """
    if not stages:
        stages = [7, 45, 90, 180]

    wb = openpyxl.Workbook()
    # Remove the default empty sheet openpyxl always creates
    if wb.active:
        wb.remove(wb.active)

    sheet_count = 0
    all_rows_combined: List[Dict] = []

    for stage in stages:
        if stage not in STAGE_DEFS:
            continue

        data_rows = fetch_followup_report_rows(
            stage=stage,
            start_date_str=start_date_str,
            end_date_str=end_date_str,
            phone_filter=phone_filter,
            include_all_statuses=include_all_statuses,
            call_type=call_type,
        )
        if not data_rows:
            continue

        all_rows_combined.extend(data_rows)

        sheet_name = STAGE_DEFS[stage]["sheet_name"]
        ws = wb.create_sheet(title=sheet_name)
        _build_sheet(ws, stage, data_rows, show_call_status=include_all_statuses)
        sheet_count += 1

    if all_rows_combined:
        ws_all = wb.create_sheet(title="All Calls", index=0)
        _build_all_calls_summary_sheet(ws_all, all_rows_combined)
        sheet_count += 1

    if sheet_count == 0:
        return None, 0

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    # return buffer.read()
    return buffer.read(), sheet_count
