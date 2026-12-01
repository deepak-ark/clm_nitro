# routes/ui_routes.py
import asyncio
import csv
import math
import os
import re
from datetime import datetime, timedelta
from io import BytesIO, StringIO
from pathlib import Path
from typing import Dict, List, Optional

import openpyxl
from fastapi import APIRouter, Query, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.templating import Jinja2Templates
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from conversation_store import calls_meta, conversations
from services.auth_service import require_login
from services.db_mysql import (
    DB_ENABLED,
    _get_conn,
    fetch_calls,
    fetch_messages_for_call_sid,
    fetch_sfdc_task_owners,
    fetch_sfdc_tickets,
    search_calls_for_history,
)
from services.followup_report_service import generate_followup_report_xlsx
from services.s3_service import S3Uploader

router = APIRouter()
templates = Jinja2Templates(directory="templates")


# ----------------- CSV SAFETY + BULLET FORMATTING HELPERS -----------------

# Excel/Sheets can interpret cells starting with = + - @ as formulas (causes #NAME? etc.)
_EXCEL_FORMULA_PREFIX = re.compile(r"^\s*[=+\-@]")


def _excel_safe(v):
    """
    Prevent Excel/Sheets from interpreting text as a formula (CSV injection),
    which otherwise causes issues like #NAME? for values starting with '-' etc.
    """
    if v is None:
        return ""
    if not isinstance(v, str):
        v = str(v)
    if _EXCEL_FORMULA_PREFIX.match(v):
        return "'" + v  # Excel hides leading apostrophe and treats as text
    return v


# Convert leading "- " bullets on each line to a real bullet "• "
_BULLET_FIX_RE = re.compile(r"(?m)^\s*-\s+")


def _bullets_instead_of_dashes(text: str) -> str:
    if not text:
        return ""
    return _BULLET_FIX_RE.sub("• ", text)


def _csv_bytes_with_bom(csv_text: str) -> bytes:
    # UTF-8 BOM helps Excel display bullets and Unicode correctly
    return csv_text.encode("utf-8-sig")


@router.get("/ui", response_class=HTMLResponse)
async def ui(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse("ui.html", {"request": request})


@router.get("/day-wise-calls", response_class=HTMLResponse)
async def day_wise_calls_page(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse("day_wise_calls.html", {"request": request})


@router.get("/salesforce-tickets", response_class=HTMLResponse)
async def salesforce_tickets_page(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse("salesforce_tickets.html", {"request": request})


@router.get("/console/{call_sid}", response_class=HTMLResponse)
async def console_view(request: Request, call_sid: str):
    return templates.TemplateResponse(
        "console.html",
        {"request": request, "call_sid": call_sid},
    )


@router.get("/conversation/{call_sid}", response_class=JSONResponse)
async def conversation_json(call_sid: str):
    """
    Return conversation transcript for a call.

    Merge MySQL + in-memory so live console does not miss turns that are
    present in memory but not yet visible in DB.
    """
    db_msgs = fetch_messages_for_call_sid(call_sid)
    mem_msgs = conversations.get(call_sid, [])

    if not db_msgs and not mem_msgs:
        return JSONResponse([])

    merged = []
    seen = set()

    for msg in db_msgs + mem_msgs:
        role = msg.get("role")
        text = msg.get("text")
        ts = msg.get("ts")
        key = (role or "", text or "", ts or "")
        if key in seen:
            continue
        seen.add(key)
        merged.append(
            {
                "role": role,
                "text": text,
                "ts": ts,
            }
        )

    merged.sort(key=lambda m: (m.get("ts") or "", 0 if m.get("role") == "human" else 1))
    return JSONResponse(merged)


@router.get("/dashboard_data", response_class=JSONResponse)
async def dashboard_data(page: int = Query(default=1, ge=1)):
    """
    Return list of calls for the dashboard (Active Calls panel)
    with simple pagination (10 per page).

    Only the last 2 days are included (from midnight two days ago through now).
    Older calls stay available on the history page.
    """
    page_size = 10
    start_date = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")

    if DB_ENABLED:
        rows, total = search_calls_for_history(
            phone=None,
            start_date_str=start_date,
            end_date_str=None,
            page=page,
            page_size=page_size,
        )
    else:
        rows, total = _search_calls_in_memory(
            phone=None,
            start_date_str=start_date,
            end_date_str=None,
            page=page,
            page_size=page_size,
        )

    total_pages = 1
    if total > 0:
        total_pages = max(1, math.ceil(total / page_size))

    return JSONResponse(
        {
            "rows": rows,
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
        }
    )


@router.get("/api/dashboard/stats", response_class=JSONResponse)
async def dashboard_stats():
    """
    Today's call statistics for the dashboard stats bar.

    A phone dialed more than once today (retries) is counted once, using its
    latest call attempt, so repeat dials don't inflate the totals.
    """
    if not DB_ENABLED:
        from datetime import date

        today_str = date.today().isoformat()

        # Keep only the latest attempt per phone for today, so retries don't
        # inflate the totals (mirrors the DB-backed path below).
        latest_by_phone: Dict[str, Dict] = {}
        for meta in calls_meta.values():
            started = meta.get("started_at") or ""
            if started[:10] != today_str:
                continue
            phone = meta.get("phone") or ""
            existing = latest_by_phone.get(phone)
            if existing is None or started > (existing.get("started_at") or ""):
                latest_by_phone[phone] = meta

        total = ongoing = completed = failed = 0
        for meta in latest_by_phone.values():
            total += 1
            s = (meta.get("status") or "").lower()
            if s in {
                "initiated",
                "queued",
                "ringing",
                "answered",
                "in-progress",
                "in_progress",
            }:
                ongoing += 1
            elif s in {"completed", "callback"}:
                completed += 1
            elif s in {"failed", "busy", "no-answer", "canceled"}:
                failed += 1
        return JSONResponse(
            {
                "total_today": total,
                "ongoing": ongoing,
                "completed_today": completed,
                "failed_today": failed,
            }
        )

    conn = _get_conn()
    if conn is None:
        return JSONResponse(
            {"total_today": 0, "ongoing": 0, "completed_today": 0, "failed_today": 0}
        )
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    COUNT(*) AS total_today,
                    SUM(CASE WHEN status IN ('initiated','queued','ringing','answered','in-progress','in_progress')
                             THEN 1 ELSE 0 END) AS ongoing,
                    SUM(CASE WHEN status IN ('completed','callback') THEN 1 ELSE 0 END) AS completed_today,
                    SUM(CASE WHEN status IN ('failed','busy','no-answer','canceled') THEN 1 ELSE 0 END) AS failed_today
                FROM (
                    SELECT
                        status,
                        ROW_NUMBER() OVER (
                            PARTITION BY phone
                            ORDER BY started_at DESC, id DESC
                        ) AS rn
                    FROM calls
                    WHERE DATE(started_at) = CURDATE()
                ) t
                WHERE rn = 1
            """)
            row = cur.fetchone()
            return JSONResponse(
                {
                    "total_today": int(row[0] or 0),
                    "ongoing": int(row[1] or 0),
                    "completed_today": int(row[2] or 0),
                    "failed_today": int(row[3] or 0),
                }
            )
    except Exception as e:
        print("[STATS] Error:", e)
        return JSONResponse(
            {"total_today": 0, "ongoing": 0, "completed_today": 0, "failed_today": 0}
        )
    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.get("/api/dashboard/day-wise-stats", response_class=JSONResponse)
async def dashboard_day_wise_stats(days: int = Query(default=10, ge=1, le=90)):
    """
    Same four metrics as /api/dashboard/stats (Today's Calls, Ongoing,
    Completed Today, No Answer / Failed), broken down per calendar day for
    the last `days` days (default 10, newest first). Days with zero calls
    are still included with all counts at 0.

    A phone dialed more than once in a day (retries) is counted once, using
    its latest call attempt for that day, so repeat dials don't inflate the
    per-day totals.
    """
    from datetime import date as _date

    today = _date.today()
    date_list = [today - timedelta(days=i) for i in range(days)]
    by_date: Dict[str, Dict[str, int]] = {
        d.isoformat(): {"total": 0, "ongoing": 0, "completed": 0, "failed": 0}
        for d in date_list
    }

    if not DB_ENABLED:
        for meta in calls_meta.values():
            started = (meta.get("started_at") or "")[:10]
            bucket = by_date.get(started)
            if bucket is None:
                continue
            bucket["total"] += 1
            s = (meta.get("status") or "").lower()
            if s in {
                "initiated",
                "queued",
                "ringing",
                "answered",
                "in-progress",
                "in_progress",
            }:
                bucket["ongoing"] += 1
            elif s in {"completed", "callback"}:
                bucket["completed"] += 1
            elif s in {"failed", "busy", "no-answer", "canceled"}:
                bucket["failed"] += 1
    else:
        conn = _get_conn()
        if conn is not None:
            try:
                oldest = date_list[-1].isoformat()
                newest = date_list[0].isoformat()
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            d,
                            COUNT(*) AS total,
                            SUM(CASE WHEN status IN ('initiated','queued','ringing','answered','in-progress','in_progress')
                                     THEN 1 ELSE 0 END) AS ongoing,
                            SUM(CASE WHEN status IN ('completed','callback') THEN 1 ELSE 0 END) AS completed,
                            SUM(CASE WHEN status IN ('failed','busy','no-answer','canceled') THEN 1 ELSE 0 END) AS failed
                        FROM (
                            SELECT
                                DATE(started_at) AS d,
                                status,
                                ROW_NUMBER() OVER (
                                    PARTITION BY phone, DATE(started_at)
                                    ORDER BY started_at DESC, id DESC
                                ) AS rn
                            FROM calls
                            WHERE DATE(started_at) BETWEEN %s AND %s
                        ) t
                        WHERE rn = 1
                        GROUP BY d
                        """,
                        (oldest, newest),
                    )
                    for row in cur.fetchall():
                        d_val = row[0]
                        d_key = d_val.isoformat() if hasattr(d_val, "isoformat") else str(d_val)
                        if d_key not in by_date:
                            continue
                        by_date[d_key] = {
                            "total": int(row[1] or 0),
                            "ongoing": int(row[2] or 0),
                            "completed": int(row[3] or 0),
                            "failed": int(row[4] or 0),
                        }
            except Exception as e:
                print("[DAY-WISE STATS] Error:", e)
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

    rows = [
        {
            "date": d.isoformat(),
            "label": d.strftime("%d %b %Y"),
            "weekday": d.strftime("%A"),
            "is_today": d == today,
            **by_date[d.isoformat()],
        }
        for d in date_list
    ]

    return JSONResponse({"ok": True, "rows": rows})


@router.get("/api/salesforce-tickets", response_class=JSONResponse)
async def api_salesforce_tickets(
    request: Request,
    phone: Optional[str] = Query(default=None, description="Partial phone filter"),
    call_sid: Optional[str] = Query(default=None, description="Partial Call SID filter"),
    start_date: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    end_date: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    outcome: Optional[str] = Query(
        default=None, description="'created' or 'failed'. Leave blank for both."
    ),
    task_owner: Optional[str] = Query(default=None, description="Exact task owner name"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
):
    if not request.session.get("user"):
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)

    if not DB_ENABLED:
        return JSONResponse({"ok": False, "error": "DB required"}, status_code=400)

    outcome = (outcome or "").strip().lower() or None
    if outcome not in (None, "created", "failed"):
        return JSONResponse(
            {"ok": False, "error": "outcome must be 'created' or 'failed'"},
            status_code=400,
        )

    rows, total = fetch_sfdc_tickets(
        phone_filter=(phone or "").strip() or None,
        call_sid_filter=(call_sid or "").strip() or None,
        start_date_str=(start_date or "").strip() or None,
        end_date_str=(end_date or "").strip() or None,
        outcome_filter=outcome,
        task_owner_filter=(task_owner or "").strip() or None,
        page=page,
        page_size=page_size,
    )

    total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1

    return JSONResponse(
        {
            "ok": True,
            "rows": rows,
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
        }
    )


@router.get("/api/salesforce-tickets/owners", response_class=JSONResponse)
async def api_salesforce_ticket_owners(request: Request):
    if not request.session.get("user"):
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)

    if not DB_ENABLED:
        return JSONResponse({"ok": False, "error": "DB required"}, status_code=400)

    return JSONResponse({"ok": True, "owners": fetch_sfdc_task_owners()})


@router.get("/export/salesforce-tickets")
async def export_salesforce_tickets(
    request: Request,
    phone: Optional[str] = Query(default=None),
    call_sid: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    end_date: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    outcome: Optional[str] = Query(default=None),
    task_owner: Optional[str] = Query(default=None),
):
    """
    Export every Salesforce ticket matching the page's filters as .xlsx
    (all pages, not just the one on screen).
    """
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)

    if not DB_ENABLED:
        return JSONResponse({"ok": False, "error": "DB required"}, status_code=400)

    outcome = (outcome or "").strip().lower() or None
    if outcome not in (None, "created", "failed"):
        return JSONResponse(
            {"ok": False, "error": "outcome must be 'created' or 'failed'"},
            status_code=400,
        )

    rows, _total = fetch_sfdc_tickets(
        phone_filter=(phone or "").strip() or None,
        call_sid_filter=(call_sid or "").strip() or None,
        start_date_str=(start_date or "").strip() or None,
        end_date_str=(end_date or "").strip() or None,
        outcome_filter=outcome,
        task_owner_filter=(task_owner or "").strip() or None,
        page_size=None,
    )

    try:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Salesforce Tickets"

        columns = [
            ("Created (UTC)", 20, lambda r: (r.get("created_at") or "").replace("T", " ").rstrip("Z")[:19]),
            ("Phone", 16, lambda r: r.get("phone")),
            ("Call SID", 36, lambda r: r.get("call_sid")),
            ("Task Type", 16, lambda r: r.get("task_type")),
            ("Target Type", 14, lambda r: r.get("target_type")),
            ("Outcome", 10, lambda r: r.get("outcome")),
            ("Task Owner", 22, lambda r: r.get("task_owner")),
            ("Task ID", 22, lambda r: r.get("task_id")),
            ("Company", 28, lambda r: r.get("company_name")),
            ("Opportunity ID", 22, lambda r: r.get("opportunity_id")),
            ("HTTP Status", 11, lambda r: r.get("response_status_code")),
            ("Response Message", 40, lambda r: r.get("response_message")),
            ("Error Message", 40, lambda r: r.get("error_message")),
            ("Details (Snippet)", 70, lambda r: r.get("snippet")),
        ]

        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill("solid", fgColor="2563EB")
        for col_idx, (title, width, _) in enumerate(columns, start=1):
            cell = ws.cell(row=1, column=col_idx, value=title)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(vertical="center")
            ws.column_dimensions[get_column_letter(col_idx)].width = width

        for row_idx, r in enumerate(rows, start=2):
            for col_idx, (_, _, getter) in enumerate(columns, start=1):
                value = getter(r)
                if isinstance(value, str):
                    value = _excel_safe(value)
                ws.cell(row=row_idx, column=col_idx, value=value)

        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{max(1, len(rows) + 1)}"

        buf = BytesIO()
        wb.save(buf)

        timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        filename = f"salesforce_tickets_{timestamp}.xlsx"

        return Response(
            content=buf.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    except Exception as e:
        print(f"[EXPORT] salesforce tickets export failed: {e}")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@router.get("/calls", response_class=JSONResponse)
async def list_calls():
    """
    Similar to /dashboard_data but JSON structure under 'active_calls'.
    """
    rows = fetch_calls(limit=200)

    if not rows:
        for sid, meta in calls_meta.items():
            rows.append(
                {
                    "sid": sid,
                    "phone": meta.get("phone", ""),
                    "status": meta.get("status", ""),
                    "started_at": meta.get("started_at", ""),
                }
            )
        rows.sort(key=lambda r: r["started_at"], reverse=True)

    return JSONResponse({"active_calls": rows})


# ---------- HISTORY PAGE + API ----------


@router.get("/history", response_class=HTMLResponse)
async def history_page(request: Request):
    return templates.TemplateResponse("history.html", {"request": request})


def _parse_iso(s: str):
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1]
        return datetime.fromisoformat(s)
    except Exception:
        return None


def _search_calls_in_memory(
    phone: Optional[str],
    start_date_str: Optional[str],
    end_date_str: Optional[str],
    page: int,
    page_size: int,
) -> (List[Dict], int):
    start_dt = None
    end_dt = None
    if start_date_str:
        try:
            start_dt = datetime.strptime(start_date_str, "%Y-%m-%d")
        except Exception:
            start_dt = None
    if end_date_str:
        try:
            end_dt = datetime.strptime(end_date_str, "%Y-%m-%d") + timedelta(days=1)
        except Exception:
            end_dt = None

    all_rows: List[Dict] = []
    for sid, meta in calls_meta.items():
        phone_meta = meta.get("phone", "") or ""
        started_at_iso = meta.get("started_at", "") or ""
        started_at_dt = _parse_iso(started_at_iso) or datetime.min

        if phone and phone not in phone_meta:
            continue
        if start_dt and started_at_dt < start_dt:
            continue
        if end_dt and started_at_dt >= end_dt:
            continue

        all_rows.append(
            {
                "sid": sid,
                "phone": phone_meta,
                "status": meta.get("status", ""),
                "started_at": started_at_iso,
                "ended_at": None,
                "has_conversation": False,
            }
        )

    all_rows.sort(key=lambda r: r["started_at"] or "", reverse=True)
    total = len(all_rows)
    if page < 1:
        page = 1
    start_idx = (page - 1) * page_size
    end_idx = start_idx + page_size
    rows = all_rows[start_idx:end_idx]
    return rows, total


@router.get("/api/history", response_class=JSONResponse)
async def api_history(
    phone: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
):
    page_size = 10

    phone = (phone or "").strip() or None
    start_date = (start_date or "").strip() or None
    end_date = (end_date or "").strip() or None

    if DB_ENABLED:
        rows, total = search_calls_for_history(
            phone, start_date, end_date, page, page_size
        )
    else:
        rows, total = _search_calls_in_memory(
            phone, start_date, end_date, page, page_size
        )

    total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
    if page > total_pages:
        page = total_pages

    return JSONResponse(
        {
            "rows": rows,
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
        }
    )


# ---------- EXPORT CONVERSATION AS CSV ----------


@router.get("/export/conversation/{call_sid}")
async def export_conversation(call_sid: str):
    """
    Export a single call's conversation as CSV.
    Columns: role, text, ts
    """
    msgs = fetch_messages_for_call_sid(call_sid)
    if not msgs:
        msgs = conversations.get(call_sid, [])

    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(["role", "text", "ts"])

    for m in msgs:
        writer.writerow(
            [
                _excel_safe(m.get("role", "") or ""),
                _excel_safe(m.get("text", "") or ""),
                _excel_safe(m.get("ts", "") or ""),
            ]
        )

    csv_text = output.getvalue()
    filename = f"conversation_{call_sid}.csv"
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}

    return Response(
        content=_csv_bytes_with_bom(csv_text),
        media_type="text/csv; charset=utf-8",
        headers=headers,
    )


# ---------- LEADS PAGE + API + CSV EXPORT ----------


@router.get("/leads", response_class=HTMLResponse)
async def leads_page(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse("leads.html", {"request": request})


def _iso(dt):
    if not dt:
        return None
    return dt.isoformat() + "Z"


@router.get("/api/leads", response_class=JSONResponse)
async def api_leads(
    phone: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    level: Optional[str] = Query(default=None),
    min_score: Optional[int] = Query(default=None, ge=0, le=100),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
):
    if not DB_ENABLED:
        return JSONResponse({"ok": False, "error": "DB required"}, status_code=400)

    conn = _get_conn()
    if conn is None:
        return JSONResponse(
            {"ok": False, "error": "DB connection failed"}, status_code=500
        )

    page_size = 20
    phone = (phone or "").strip() or None
    q = (q or "").strip() or None
    level = (level or "").strip().lower() or None
    start_date = (start_date or "").strip() or None
    end_date = (end_date or "").strip() or None

    where = ["1=1"]
    params = []

    if phone:
        where.append("dl.phone LIKE %s")
        params.append(f"%{phone}%")

    if level in ("high", "medium", "low"):
        where.append("dl.interest_level = %s")
        params.append(level)

    if min_score is not None:
        where.append("dl.interest_score >= %s")
        params.append(int(min_score))

    if start_date:
        where.append("DATE(dl.created_at) >= %s")
        params.append(start_date)

    if end_date:
        where.append("DATE(dl.created_at) <= %s")
        params.append(end_date)

    if q:
        where.append(
            "("
            "ct.reference LIKE %s OR ct.company_name LIKE %s OR "
            "dl.reason LIKE %s OR dl.next_step LIKE %s OR dl.summary_text LIKE %s"
            ")"
        )
        like = f"%{q}%"
        params.extend([like, like, like, like, like])

    where_sql = " AND ".join(where)
    offset = (page - 1) * page_size

    try:
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                f"""
                SELECT COUNT(*)
                FROM demo_leads dl
                LEFT JOIN (
                    SELECT ca1.call_sid, ca1.contact_id, ca1.outcome
                    FROM call_attempts ca1
                    JOIN (
                        SELECT call_sid, MAX(id) AS max_id
                        FROM call_attempts
                        GROUP BY call_sid
                    ) x ON x.call_sid = ca1.call_sid AND x.max_id = ca1.id
                ) ca ON ca.call_sid = dl.call_sid
                LEFT JOIN contacts ct ON ct.id = ca.contact_id
                WHERE {where_sql}
                """,
                tuple(params),
            )
            total = int(cur.fetchone()[0] or 0)

            total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
            if page > total_pages:
                page = total_pages
                offset = (page - 1) * page_size

            cur.execute(
                f"""
                SELECT
                    dl.id,
                    dl.created_at,
                    dl.phone,
                    dl.call_sid,
                    dl.interest_level,
                    dl.interest_score,
                    dl.reason,
                    dl.next_step,
                    dl.follow_up_note,
                    dl.summary_text,
                    ct.reference,
                    ct.company_name,
                    c.status AS call_status,
                    c.started_at AS call_started_at,
                    c.ended_at AS call_ended_at,
                    ca.outcome AS outcome
                FROM demo_leads dl
                LEFT JOIN calls c ON c.call_sid = dl.call_sid
                LEFT JOIN (
                    SELECT ca1.call_sid, ca1.contact_id, ca1.outcome
                    FROM call_attempts ca1
                    JOIN (
                        SELECT call_sid, MAX(id) AS max_id
                        FROM call_attempts
                        GROUP BY call_sid
                    ) x ON x.call_sid = ca1.call_sid AND x.max_id = ca1.id
                ) ca ON ca.call_sid = dl.call_sid
                LEFT JOIN contacts ct ON ct.id = ca.contact_id
                WHERE {where_sql}
                ORDER BY dl.created_at DESC
                LIMIT %s OFFSET %s
                """,
                tuple(params) + (page_size, offset),
            )
            rows = cur.fetchall()

        out = []
        for r in rows:
            (
                lead_id,
                created_at,
                phone_v,
                call_sid,
                interest_level,
                interest_score,
                reason,
                next_step,
                follow_up_note,
                summary_text,
                reference,
                company_name,
                call_status,
                call_started_at,
                call_ended_at,
                outcome,
            ) = r

            out.append(
                {
                    "id": lead_id,
                    "created_at": _iso(created_at),
                    "phone": phone_v or "",
                    "call_sid": call_sid or "",
                    "interest_level": (interest_level or "medium"),
                    "interest_score": int(interest_score or 0),
                    "reason": reason or "",
                    "next_step": next_step or "",
                    "follow_up_note": follow_up_note or "",
                    "summary_text": summary_text or "",
                    "reference": reference or "",
                    "company_name": company_name or "",
                    "call_status": call_status or "",
                    "call_started_at": _iso(call_started_at),
                    "call_ended_at": _iso(call_ended_at),
                    "outcome": outcome or "",
                }
            )

        return JSONResponse(
            {
                "ok": True,
                "rows": out,
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": total_pages,
            }
        )

    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)

    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.get("/export/leads")
async def export_leads(
    request: Request,
    phone: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    level: Optional[str] = Query(default=None),
    min_score: Optional[int] = Query(default=None, ge=0, le=100),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)

    if not DB_ENABLED:
        return JSONResponse({"ok": False, "error": "DB required"}, status_code=400)

    conn = _get_conn()
    if conn is None:
        return JSONResponse(
            {"ok": False, "error": "DB connection failed"}, status_code=500
        )

    phone = (phone or "").strip() or None
    q = (q or "").strip() or None
    level = (level or "").strip().lower() or None
    start_date = (start_date or "").strip() or None
    end_date = (end_date or "").strip() or None

    where = ["1=1"]
    params = []

    if phone:
        where.append("dl.phone LIKE %s")
        params.append(f"%{phone}%")

    if level in ("high", "medium", "low"):
        where.append("dl.interest_level = %s")
        params.append(level)

    if min_score is not None:
        where.append("dl.interest_score >= %s")
        params.append(int(min_score))

    if start_date:
        where.append("DATE(dl.created_at) >= %s")
        params.append(start_date)

    if end_date:
        where.append("DATE(dl.created_at) <= %s")
        params.append(end_date)

    if q:
        where.append(
            "("
            "ct.reference LIKE %s OR ct.company_name LIKE %s OR "
            "dl.reason LIKE %s OR dl.next_step LIKE %s OR dl.summary_text LIKE %s"
            ")"
        )
        like = f"%{q}%"
        params.extend([like, like, like, like, like])

    where_sql = " AND ".join(where)

    try:
        with conn.cursor(buffered=True) as cur:
            cur.execute(
                f"""
                SELECT
                    dl.created_at,
                    dl.phone,
                    ct.reference,
                    ct.company_name,
                    dl.interest_level,
                    dl.interest_score,
                    ca.outcome,
                    c.status AS call_status,
                    dl.reason,
                    dl.next_step,
                    dl.follow_up_note,
                    dl.call_sid,
                    dl.summary_text
                FROM demo_leads dl
                LEFT JOIN calls c ON c.call_sid = dl.call_sid
                LEFT JOIN (
                    SELECT ca1.call_sid, ca1.contact_id, ca1.outcome
                    FROM call_attempts ca1
                    JOIN (
                        SELECT call_sid, MAX(id) AS max_id
                        FROM call_attempts
                        GROUP BY call_sid
                    ) x ON x.call_sid = ca1.call_sid AND x.max_id = ca1.id
                ) ca ON ca.call_sid = dl.call_sid
                LEFT JOIN contacts ct ON ct.id = ca.contact_id
                WHERE {where_sql}
                ORDER BY dl.created_at DESC
                """,
                tuple(params),
            )
            rows = cur.fetchall()

        output = StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "created_at",
                "phone",
                "reference",
                "company_name",
                "interest_level",
                "interest_score",
                "outcome",
                "call_status",
                "reason",
                "next_step",
                "follow_up_note",
                "call_sid",
                "summary_text",
            ]
        )

        for r in rows:
            (
                created_at,
                phone_v,
                reference,
                company_name,
                lvl,
                score,
                outcome,
                call_status,
                reason,
                next_step,
                follow_up_note,
                call_sid,
                summary_text,
            ) = r

            # ✅ Convert "- " bullets to "• " so it looks right and avoids Excel formula parsing
            summary_text_fixed = _bullets_instead_of_dashes(summary_text or "")

            writer.writerow(
                [
                    created_at.isoformat() if created_at else "",
                    _excel_safe(phone_v or ""),  # phone often starts with "+"
                    _excel_safe(reference or ""),
                    _excel_safe(company_name or ""),
                    _excel_safe(lvl or ""),
                    int(score or 0),
                    _excel_safe(outcome or ""),
                    _excel_safe(call_status or ""),
                    _excel_safe(reason or ""),
                    _excel_safe(next_step or ""),
                    _excel_safe(follow_up_note or ""),
                    _excel_safe(call_sid or ""),
                    _excel_safe(summary_text_fixed),
                ]
            )

        csv_text = output.getvalue()
        filename = f"demo_leads_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.csv"
        headers = {"Content-Disposition": f'attachment; filename="{filename}"'}

        return Response(
            content=_csv_bytes_with_bom(csv_text),
            media_type="text/csv; charset=utf-8",
            headers=headers,
        )

    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)

    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.get("/api/recordings/{call_sid}", response_class=JSONResponse)
async def recordings_for_call(call_sid: str):
    if not call_sid:
        return JSONResponse(
            {
                "urls": [],
                "recording_s3_urls": [],
                "recording_local_urls": [],
                "source": "none",
            }
        )

    uploader = S3Uploader()

    # 1) Always prefer local files first
    local_urls: List[str] = []
    base_dirs = [
        Path(os.getenv("RECORDINGS_DIR", "static/recordings")),
        Path("static/recording"),
        Path("static/recordings"),
    ]

    for base_dir in base_dirs:
        call_dir = base_dir / call_sid
        if not call_dir.exists() or not call_dir.is_dir():
            continue

        files = sorted(
            [
                p
                for p in call_dir.iterdir()
                if p.is_file() and p.suffix.lower() in (".wav", ".mp3")
            ],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )

        for p in files:
            p_posix = p.as_posix().replace("\\", "/")
            if p_posix.startswith("static/"):
                # cache-buster so browser does not reuse old URL
                version = int(p.stat().st_mtime)
                local_urls.append(f"/{p_posix}?v={version}")

        if local_urls:
            break

    # 2) Only try S3 when local file is NOT available
    recording_s3_urls: List[str] = []
    if not local_urls:
        try:
            if uploader.enabled:
                recording_s3_urls = uploader.list_recording_urls_for_call(call_sid)
        except Exception:
            recording_s3_urls = []

    chosen = local_urls or recording_s3_urls
    source = "local" if local_urls else ("s3" if recording_s3_urls else "none")

    return JSONResponse(
        {
            "urls": chosen,
            "recording_s3_urls": recording_s3_urls,
            "recording_local_urls": local_urls,
            "source": source,
        }
    )


# ---------- REMOTE ACCESS PAGE + API + CSV EXPORT ----------


@router.get("/remote-access", response_class=HTMLResponse)
async def remote_access_page(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse("remote_access.html", {"request": request})


@router.get("/api/remote-access", response_class=JSONResponse)
async def api_remote_access(
    phone: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
):
    if not DB_ENABLED:
        return JSONResponse({"ok": False, "error": "DB required"}, status_code=400)

    conn = _get_conn()
    if conn is None:
        return JSONResponse(
            {"ok": False, "error": "DB connection failed"}, status_code=500
        )

    page_size = 20
    phone = (phone or "").strip() or None
    q = (q or "").strip() or None
    start_date = (start_date or "").strip() or None
    end_date = (end_date or "").strip() or None

    where = ["1=1"]
    params = []

    if phone:
        where.append("rar.phone LIKE %s")
        params.append(f"%{phone}%")

    if start_date:
        where.append("DATE(rar.first_detected_at) >= %s")
        params.append(start_date)

    if end_date:
        where.append("DATE(rar.first_detected_at) <= %s")
        params.append(end_date)

    if q:
        where.append(
            "("
            "rar.call_sid LIKE %s OR rar.matched_phrase LIKE %s OR rar.transcript_snippet LIKE %s OR "
            "ct.reference LIKE %s OR ct.company_name LIKE %s"
            ")"
        )
        like = f"%{q}%"
        params.extend([like, like, like, like, like])

    where_sql = " AND ".join(where)
    offset = (page - 1) * page_size

    try:
        with conn.cursor(buffered=True, dictionary=True) as cur:
            cur.execute(
                f"""
                SELECT COUNT(*)
                AS total
                FROM remote_access_requests rar
                LEFT JOIN contacts ct
                  ON ct.phone = rar.phone AND (ct.is_delete=0 OR ct.is_delete IS NULL)
                WHERE {where_sql}
                """,
                params,
            )
            total = int((cur.fetchone() or {}).get("total") or 0)

            cur.execute(
                f"""
                SELECT
                  rar.call_sid,
                  rar.phone,
                  rar.matched_phrase,
                  rar.transcript_snippet,
                  rar.mention_count,
                  rar.first_detected_at,
                  rar.last_detected_at,
                  rar.status,
                  ct.reference,
                  ct.company_name
                FROM remote_access_requests rar
                LEFT JOIN contacts ct
                  ON ct.phone = rar.phone AND (ct.is_delete=0 OR ct.is_delete IS NULL)
                WHERE {where_sql}
                ORDER BY rar.last_detected_at DESC
                LIMIT %s OFFSET %s
                """,
                params + [page_size, offset],
            )
            rows = cur.fetchall() or []

        # Convert datetimes to ISO
        out = []
        for r in rows:
            r["first_detected_at"] = _iso(r.get("first_detected_at"))
            r["last_detected_at"] = _iso(r.get("last_detected_at"))
            out.append(r)

        total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
        if page > total_pages:
            page = total_pages

        return JSONResponse(
            {
                "ok": True,
                "rows": out,
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": total_pages,
            }
        )
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.get("/export/remote-access")
async def export_remote_access(
    request: Request,
    phone: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)

    if not DB_ENABLED:
        return JSONResponse({"ok": False, "error": "DB required"}, status_code=400)

    conn = _get_conn()
    if conn is None:
        return JSONResponse(
            {"ok": False, "error": "DB connection failed"}, status_code=500
        )

    phone = (phone or "").strip() or None
    q = (q or "").strip() or None
    start_date = (start_date or "").strip() or None
    end_date = (end_date or "").strip() or None

    where = ["1=1"]
    params = []

    if phone:
        where.append("rar.phone LIKE %s")
        params.append(f"%{phone}%")

    if start_date:
        where.append("DATE(rar.first_detected_at) >= %s")
        params.append(start_date)

    if end_date:
        where.append("DATE(rar.first_detected_at) <= %s")
        params.append(end_date)

    if q:
        where.append(
            "("
            "rar.call_sid LIKE %s OR rar.matched_phrase LIKE %s OR rar.transcript_snippet LIKE %s OR "
            "ct.reference LIKE %s OR ct.company_name LIKE %s"
            ")"
        )
        like = f"%{q}%"
        params.extend([like, like, like, like, like])

    where_sql = " AND ".join(where)

    try:
        with conn.cursor(buffered=True, dictionary=True) as cur:
            cur.execute(
                f"""
                SELECT
                  rar.call_sid,
                  rar.phone,
                  rar.matched_phrase,
                  rar.mention_count,
                  rar.first_detected_at,
                  rar.last_detected_at,
                  rar.status,
                  ct.reference,
                  ct.company_name,
                  rar.transcript_snippet
                FROM remote_access_requests rar
                LEFT JOIN contacts ct
                  ON ct.phone = rar.phone AND (ct.is_delete=0 OR ct.is_delete IS NULL)
                WHERE {where_sql}
                ORDER BY rar.last_detected_at DESC
                """,
                params,
            )
            rows = cur.fetchall() or []

        # CSV
        out = StringIO()
        w = csv.writer(out)
        w.writerow(
            [
                "Call SID",
                "Phone",
                "Reference",
                "Company",
                "Matched Phrase",
                "Mentions",
                "First Detected (UTC)",
                "Last Detected (UTC)",
                "Status",
                "Transcript Snippet",
            ]
        )

        for r in rows:
            w.writerow(
                [
                    _excel_safe(r.get("call_sid")),
                    _excel_safe(r.get("phone")),
                    _excel_safe(r.get("reference") or ""),
                    _excel_safe(r.get("company_name") or ""),
                    _excel_safe(r.get("matched_phrase") or ""),
                    _excel_safe(r.get("mention_count") or 0),
                    _excel_safe(_iso(r.get("first_detected_at"))),
                    _excel_safe(_iso(r.get("last_detected_at"))),
                    _excel_safe(r.get("status") or ""),
                    _excel_safe(r.get("transcript_snippet") or ""),
                ]
            )

        csv_text = out.getvalue()
        headers = {"Content-Disposition": 'attachment; filename="remote-access.csv"'}
        return Response(
            content=_csv_bytes_with_bom(csv_text),
            media_type="text/csv; charset=utf-8",
            headers=headers,
        )
    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.get("/connect-requests", response_class=HTMLResponse)
async def connect_requests_page(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse("connect_requests.html", {"request": request})


@router.get("/api/connect-requests", response_class=JSONResponse)
async def api_connect_requests(
    phone: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    target_type: Optional[str] = Query(default=None),  # 'department' or 'person'
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
):
    if not DB_ENABLED:
        return JSONResponse({"ok": False, "error": "DB required"}, status_code=400)

    conn = _get_conn()
    if conn is None:
        return JSONResponse(
            {"ok": False, "error": "DB connection failed"}, status_code=500
        )

    page_size = 20
    phone = (phone or "").strip() or None
    q = (q or "").strip() or None
    target_type = (target_type or "").strip() or None
    start_date = (start_date or "").strip() or None
    end_date = (end_date or "").strip() or None

    where = ["1=1"]
    params = []

    if phone:
        where.append("cr.phone LIKE %s")
        params.append(f"%{phone}%")

    if target_type in ("department", "person"):
        where.append("cr.target_type = %s")
        params.append(target_type)

    if start_date:
        where.append("DATE(cr.first_detected_at) >= %s")
        params.append(start_date)

    if end_date:
        where.append("DATE(cr.first_detected_at) <= %s")
        params.append(end_date)

    if q:
        where.append(
            "("
            "cr.call_sid LIKE %s OR cr.target_value LIKE %s OR cr.matched_phrase LIKE %s OR cr.transcript_snippet LIKE %s OR "
            "ct.reference LIKE %s OR ct.company_name LIKE %s"
            ")"
        )
        like = f"%{q}%"
        params.extend([like, like, like, like, like, like])

    where_sql = " AND ".join(where)
    offset = (page - 1) * page_size

    try:
        with conn.cursor(buffered=True, dictionary=True) as cur:
            cur.execute(
                f"""
                SELECT COUNT(*) AS total
                FROM connect_requests cr
                LEFT JOIN contacts ct
                  ON ct.phone = cr.phone AND (ct.is_delete=0 OR ct.is_delete IS NULL)
                WHERE {where_sql}
                """,
                params,
            )
            total = int((cur.fetchone() or {}).get("total") or 0)

            cur.execute(
                f"""
                SELECT
                  cr.call_sid,
                  cr.phone,
                  cr.target_type,
                  cr.target_value,
                  cr.matched_phrase,
                  cr.transcript_snippet,
                  cr.mention_count,
                  cr.first_detected_at,
                  cr.last_detected_at,
                  cr.status,
                  ct.reference,
                  ct.company_name
                FROM connect_requests cr
                LEFT JOIN contacts ct
                  ON ct.phone = cr.phone AND (ct.is_delete=0 OR ct.is_delete IS NULL)
                WHERE {where_sql}
                ORDER BY cr.last_detected_at DESC
                LIMIT %s OFFSET %s
                """,
                params + [page_size, offset],
            )
            rows = cur.fetchall() or []

        out = []
        for r in rows:
            r["first_detected_at"] = _iso(r.get("first_detected_at"))
            r["last_detected_at"] = _iso(r.get("last_detected_at"))
            out.append(r)

        total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
        if page > total_pages:
            page = total_pages

        return JSONResponse(
            {
                "ok": True,
                "rows": out,
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": total_pages,
            }
        )
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.get("/export/connect-requests")
async def export_connect_requests(
    request: Request,
    phone: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    target_type: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)

    if not DB_ENABLED:
        return JSONResponse({"ok": False, "error": "DB required"}, status_code=400)

    conn = _get_conn()
    if conn is None:
        return JSONResponse(
            {"ok": False, "error": "DB connection failed"}, status_code=500
        )

    phone = (phone or "").strip() or None
    q = (q or "").strip() or None
    target_type = (target_type or "").strip() or None
    start_date = (start_date or "").strip() or None
    end_date = (end_date or "").strip() or None

    where = ["1=1"]
    params = []

    if phone:
        where.append("cr.phone LIKE %s")
        params.append(f"%{phone}%")

    if target_type in ("department", "person"):
        where.append("cr.target_type = %s")
        params.append(target_type)

    if start_date:
        where.append("DATE(cr.first_detected_at) >= %s")
        params.append(start_date)

    if end_date:
        where.append("DATE(cr.first_detected_at) <= %s")
        params.append(end_date)

    if q:
        where.append(
            "("
            "cr.call_sid LIKE %s OR cr.target_value LIKE %s OR cr.matched_phrase LIKE %s OR cr.transcript_snippet LIKE %s OR "
            "ct.reference LIKE %s OR ct.company_name LIKE %s"
            ")"
        )
        like = f"%{q}%"
        params.extend([like, like, like, like, like, like])

    where_sql = " AND ".join(where)

    try:
        with conn.cursor(buffered=True, dictionary=True) as cur:
            cur.execute(
                f"""
                SELECT
                  cr.call_sid,
                  cr.phone,
                  ct.reference,
                  ct.company_name,
                  cr.target_type,
                  cr.target_value,
                  cr.matched_phrase,
                  cr.mention_count,
                  cr.first_detected_at,
                  cr.last_detected_at,
                  cr.status,
                  cr.transcript_snippet
                FROM connect_requests cr
                LEFT JOIN contacts ct
                  ON ct.phone = cr.phone AND (ct.is_delete=0 OR ct.is_delete IS NULL)
                WHERE {where_sql}
                ORDER BY cr.last_detected_at DESC
                """,
                params,
            )
            rows = cur.fetchall() or []

        out = StringIO()
        w = csv.writer(out)
        w.writerow(
            [
                "Call SID",
                "Phone",
                "Reference",
                "Company",
                "Target Type",
                "Target",
                "Matched Phrase",
                "Mentions",
                "First Detected (UTC)",
                "Last Detected (UTC)",
                "Status",
                "Transcript Snippet",
            ]
        )

        for r in rows:
            w.writerow(
                [
                    _excel_safe(r.get("call_sid")),
                    _excel_safe(r.get("phone")),
                    _excel_safe(r.get("reference") or ""),
                    _excel_safe(r.get("company_name") or ""),
                    _excel_safe(r.get("target_type") or ""),
                    _excel_safe(r.get("target_value") or ""),
                    _excel_safe(r.get("matched_phrase") or ""),
                    _excel_safe(r.get("mention_count") or 0),
                    _excel_safe(_iso(r.get("first_detected_at"))),
                    _excel_safe(_iso(r.get("last_detected_at"))),
                    _excel_safe(r.get("status") or ""),
                    _excel_safe(r.get("transcript_snippet") or ""),
                ]
            )

        csv_text = out.getvalue()
        headers = {"Content-Disposition": 'attachment; filename="connect-requests.csv"'}
        return Response(
            content=_csv_bytes_with_bom(csv_text),
            media_type="text/csv; charset=utf-8",
            headers=headers,
        )
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ---------- FOLLOW-UP REPORT PAGE + XLSX EXPORT ----------


@router.get("/followup-report", response_class=HTMLResponse)
async def followup_report_page(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse("followup_report.html", {"request": request})


@router.get("/export/followup-report")
async def export_followup_report(
    request: Request,
    stage: Optional[int] = Query(
        default=None, description="7, 45, 90, or 180. Leave blank for all sheets."
    ),
    start_date: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    end_date: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    phone: Optional[str] = Query(default=None, description="Partial phone filter"),
    all_statuses: bool = Query(
        default=True,
        description="Include every dialed call regardless of status (no-answer/busy/failed/callback), not just completed follow-ups.",
    ),
    call_type: Optional[str] = Query(
        default=None,
        description="fresh = first-ever attempt only. rescheduled = retries only. Leave blank for both.",
    ),
):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=302)

    if not DB_ENABLED:
        return JSONResponse({"ok": False, "error": "DB required"}, status_code=400)

    stages = None
    if stage is not None:
        if stage not in (7, 45, 90, 180):
            return JSONResponse(
                {"ok": False, "error": "stage must be 7, 45, 90, or 180"},
                status_code=400,
            )
        stages = [stage]

    start_date = (start_date or "").strip() or None
    end_date = (end_date or "").strip() or None
    phone = (phone or "").strip() or None
    call_type = (call_type or "").strip().lower() or None
    if call_type not in (None, "fresh", "rescheduled"):
        return JSONResponse(
            {"ok": False, "error": "call_type must be 'fresh' or 'rescheduled'"},
            status_code=400,
        )

    try:
        xlsx_bytes, sheet_count = generate_followup_report_xlsx(
            stages=stages,
            start_date_str=start_date,
            end_date_str=end_date,
            phone_filter=phone,
            include_all_statuses=True,  # download always lists every call status
            call_type=call_type,
        )

        if not xlsx_bytes or not sheet_count:
            return JSONResponse(
                {"ok": False, "error": "No follow-up report data found for the selected filters."},
                status_code=404,
            )

        timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        stage_label = f"_{stage}day" if stage else "_all"
        filename = f"followup_report{stage_label}_{timestamp}.xlsx"

        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    except Exception as e:
        print(f"[REPORT] followup report generation failed: {e}")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@router.get("/api/followup-report/count", response_class=JSONResponse)
async def api_followup_report_count(
    request: Request,
    stage: Optional[int] = Query(default=None),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    phone: Optional[str] = Query(default=None),
    all_statuses: bool = Query(default=True),
    call_type: Optional[str] = Query(default=None),
):
    """
    Returns the count of follow-up records per stage for the given filters —
    used by the Preview button on the report page. Mirrors the all_statuses
    default of /export/followup-report so the preview count matches what the
    download will actually contain.
    """
    if not request.session.get("user"):
        return JSONResponse(
            {"ok": False, "error": "Not authenticated"}, status_code=401
        )

    if not DB_ENABLED:
        return JSONResponse({"ok": False, "error": "DB required"}, status_code=400)

    stages = [stage] if stage in (7, 45, 90, 180) else [7, 45, 90, 180]
    start_date = (start_date or "").strip() or None
    end_date = (end_date or "").strip() or None
    phone = (phone or "").strip() or None
    call_type = (call_type or "").strip().lower() or None

    from services.db_mysql import fetch_followup_report_rows as _fetch_rows

    counts = {}
    try:
        for s in stages:
            rows = _fetch_rows(
                stage=s,
                start_date_str=start_date,
                end_date_str=end_date,
                phone_filter=phone,
                include_all_statuses=True,
                call_type=call_type,
            )
            counts[str(s)] = len(rows)
        return JSONResponse({"ok": True, "counts": counts})
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


# ---------- MANUAL TRIGGER: SEND FOLLOW-UP REPORT EMAIL ----------


@router.post("/api/followup-report/send-email", response_class=JSONResponse)
async def api_send_followup_report_email(
    request: Request,
    report_date: Optional[str] = Query(
        default=None,
        description="YYYY-MM-DD (default: previous working day). Alias for start_date.",
    ),
    start_date: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    end_date: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
):
    """
    Manually trigger the follow-up report email for a date (or date range).

    No stage/status/call_type filters here — data extraction always matches
    the full, unfiltered /followup-report view (all 4 stages, every call
    status), so the emailed report matches the portal's "Download Excel" for
    the same date range whenever no filters are applied there. Useful for
    testing or re-sending a missed report.
    """
    if not request.session.get("user"):
        return JSONResponse(
            {"ok": False, "error": "Not authenticated"}, status_code=401
        )

    from datetime import date as _date

    from starlette.concurrency import run_in_threadpool

    from services.followup_email_reporter import send_daily_report

    start_str = (start_date or report_date or "").strip()
    end_str = (end_date or "").strip()

    parsed_start = None
    parsed_end = None
    try:
        if start_str:
            parsed_start = _date.fromisoformat(start_str)
        if end_str:
            parsed_end = _date.fromisoformat(end_str)
    except ValueError:
        return JSONResponse(
            {"ok": False, "error": "Invalid date format. Use YYYY-MM-DD"},
            status_code=400,
        )

    try:
        result = await run_in_threadpool(send_daily_report, parsed_start, parsed_end)
        return JSONResponse(result)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


# ---------- RE-PROCESS BLANK FOLLOW-UP Q&A ----------


@router.post("/api/followup/reprocess", response_class=JSONResponse)
async def api_reprocess_followup_qa(
    request: Request,
    call_sid: Optional[str] = Query(default=None, description="call_sid to re-process"),
):
    """
    Re-trigger follow-up Q&A extraction for a completed call whose
    question columns are blank in the report.

    Use this when a record shows in the sheet but Q1-Qn are empty.
    The call must already be completed (call_status=1 in user_call_logs).
    """
    if not request.session.get("user"):
        return JSONResponse(
            {"ok": False, "error": "Not authenticated"}, status_code=401
        )

    call_sid = (call_sid or "").strip()
    if not call_sid:
        return JSONResponse(
            {"ok": False, "error": "call_sid is required"}, status_code=400
        )

    if not DB_ENABLED:
        return JSONResponse({"ok": False, "error": "DB required"}, status_code=400)

    try:
        from services.followup_calling import process_followup_call_data

        result = await process_followup_call_data(call_sid)
        return JSONResponse(result)
    except Exception as e:
        print(f"[REPROCESS] Failed for {call_sid}: {e}")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
