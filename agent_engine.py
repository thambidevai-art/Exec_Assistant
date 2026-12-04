# -*- coding: utf-8 -*-
"""
MODULE 4: agent_engine.py — Low-Usage Hybrid Local + Cloud Normalizer (Abu Dhabi IFM & Gemini Flash)
System: 800Retail Multi-Agent Executive Console (Port 8002)
85%-95% Lower Token Usage | <50 MB RAM Ceiling | Retains Only Latest 2 Glass-Box Traces
"""
import os
import re
import time
import json
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from typing import Optional

from config import (
    get_gemini_api_key, get_google_workspace_config,
    GEMINI_MODEL, IFM_BASE_URL, IFM_MODEL,
    STAGE_SYNONYM_MAP, PHASE_SYNONYM_MAP, PARALLEL_STATUSES,
    STAKEHOLDER_ALIASES, CLIENT_PHONETIC_ALIASES,
    NOTE_DOMAINS, NOTE_CATEGORIES, DRIVE_ATTACHMENT_CATEGORIES
)
from database import get_db
from tools import (
    manage_project_status, delete_opportunity, deduplicate_opportunities,
    audit_project_portfolio, purge_ghost_stakeholders,
    add_item, update_item_status, log_gpac_entry,
    schedule_appointment, find_matching_engagements,
    create_meeting_minutes, get_meeting_minutes,
    add_drive_attachment, list_drive_attachments,
    ensure_engagement_drive_folder,
)


def get_db_counts() -> dict:
    today_str = date.today().isoformat()
    ws_str = (date.today() - timedelta(days=date.today().weekday())).isoformat()
    with get_db() as conn:
        gpac_week = (
            conn.execute("SELECT COUNT(*) FROM gpac_activities WHERE log_date >= ?", (ws_str,)).fetchone()[0]
            + conn.execute("SELECT COUNT(*) FROM gpac_collections WHERE followup_date >= ?", (ws_str,)).fetchone()[0]
            + conn.execute("SELECT COUNT(*) FROM gpac_sales_actuals WHERE log_date >= ?", (ws_str,)).fetchone()[0]
            + conn.execute("SELECT COUNT(*) FROM gpac_marketing WHERE log_date >= ?", (ws_str,)).fetchone()[0]
        )
        return {
            "tasks": conn.execute("SELECT COUNT(*) FROM items WHERE is_personal = 0 AND status = 'Pending'").fetchone()[0],
            "personal": conn.execute("SELECT COUNT(*) FROM items WHERE is_personal = 1 AND status = 'Pending'").fetchone()[0],
            "opps": conn.execute("SELECT COUNT(*) FROM engagements WHERE domain = 'SALES_PIPELINE'").fetchone()[0],
            "active_projs": conn.execute("SELECT COUNT(*) FROM engagements WHERE domain = 'ACTIVE_PROJECT'").fetchone()[0],
            "stks": conn.execute("SELECT COUNT(*) FROM stakeholders").fetchone()[0],
            "appts": conn.execute("SELECT COUNT(*) FROM appointments WHERE status IN ('Scheduled', 'Postponed')").fetchone()[0],
            "appts_today": conn.execute("SELECT COUNT(*) FROM appointments WHERE status IN ('Scheduled', 'Postponed') AND appt_date = ?", (today_str,)).fetchone()[0],
            "gpac_week": gpac_week,
            "gpac": (
                conn.execute("SELECT COUNT(*) FROM gpac_activities").fetchone()[0]
                + conn.execute("SELECT COUNT(*) FROM gpac_collections").fetchone()[0]
                + conn.execute("SELECT COUNT(*) FROM gpac_sales_actuals").fetchone()[0]
                + conn.execute("SELECT COUNT(*) FROM gpac_marketing").fetchone()[0]
            ),
            "notes": conn.execute("SELECT COUNT(*) FROM notes_ideas WHERE is_personal = 0").fetchone()[0],
            "personal_notes": conn.execute("SELECT COUNT(*) FROM notes_ideas WHERE is_personal = 1").fetchone()[0],
            "moms": conn.execute("SELECT COUNT(*) FROM meeting_minutes").fetchone()[0],
            "drive_links": conn.execute("SELECT COUNT(*) FROM drive_attachments").fetchone()[0],
        }


def get_gpac_weekly_stats(week_start_iso: Optional[str] = None) -> dict:
    today = date.today()
    if week_start_iso:
        try:
            ws = date.fromisoformat(week_start_iso)
        except ValueError:
            ws = today - timedelta(days=today.weekday())
    else:
        ws = today - timedelta(days=today.weekday())
    we = ws + timedelta(days=6)
    ws_str, we_str = ws.isoformat(), we.isoformat()

    with get_db() as conn:
        act_rows = conn.execute("""
            SELECT activity_type, COUNT(*) AS cnt
            FROM gpac_activities WHERE log_date BETWEEN ? AND ?
            GROUP BY activity_type
        """, (ws_str, we_str)).fetchall()
        act_by_type = {r["activity_type"]: int(r["cnt"]) for r in act_rows}
        act_week_total = sum(act_by_type.values())
        act_all_total = conn.execute("SELECT COUNT(*) FROM gpac_activities").fetchone()[0]

        col_week = conn.execute("""
            SELECT COUNT(*) AS cnt, COALESCE(SUM(amount_due_aed), 0) AS due_aed, COALESCE(SUM(amount_received_aed), 0) AS rcvd_aed
            FROM gpac_collections WHERE followup_date BETWEEN ? AND ?
        """, (ws_str, we_str)).fetchone()

        col_by_type = conn.execute("""
            SELECT followup_type, COUNT(*) AS cnt, COALESCE(SUM(amount_received_aed), 0) AS rcvd_aed
            FROM gpac_collections WHERE followup_date BETWEEN ? AND ?
            GROUP BY followup_type
        """, (ws_str, we_str)).fetchall()

        ord_week = conn.execute("""
            SELECT COUNT(*) AS cnt, COALESCE(SUM(order_value_aed), 0) AS ord_aed,
                   COALESCE(SUM(collected_amount_aed), 0) AS col_aed, COALESCE(SUM(outstanding_amount_aed), 0) AS out_aed
            FROM gpac_sales_actuals WHERE log_date BETWEEN ? AND ?
        """, (ws_str, we_str)).fetchone()

        mkt_week_rows = conn.execute("""
            SELECT marketing_type, COUNT(*) AS cnt
            FROM gpac_marketing WHERE log_date BETWEEN ? AND ?
            GROUP BY marketing_type ORDER BY cnt DESC
        """, (ws_str, we_str)).fetchall()
        mkt_week_total = sum(int(r["cnt"]) for r in mkt_week_rows)

        pipe_rows = conn.execute("""
            SELECT stage, COUNT(*) AS cnt, COALESCE(SUM(value_aed), 0) AS val_aed, COALESCE(SUM(weighted_value), 0) AS w_aed
            FROM gpac_pipeline_logs GROUP BY stage ORDER BY val_aed DESC
        """).fetchall()
        pipe_week_new = conn.execute(
            "SELECT COUNT(*) FROM gpac_pipeline_logs WHERE date_added BETWEEN ? AND ?", (ws_str, we_str)
        ).fetchone()[0]

        recent_acts = conn.execute("SELECT * FROM gpac_activities ORDER BY activity_id DESC LIMIT 12").fetchall()
        recent_cols = conn.execute("SELECT * FROM gpac_collections ORDER BY collection_id DESC LIMIT 10").fetchall()
        recent_mkts = conn.execute("SELECT * FROM gpac_marketing ORDER BY marketing_id DESC LIMIT 8").fetchall()
        recent_ords = conn.execute("SELECT * FROM gpac_sales_actuals ORDER BY order_id DESC LIMIT 8").fetchall()

    return {
        "week_start": ws_str,
        "week_end": we_str,
        "prev_week_start": (ws - timedelta(days=7)).isoformat(),
        "next_week_start": (ws + timedelta(days=7)).isoformat(),
        "act_week_total": act_week_total,
        "act_all_total": act_all_total,
        "act_by_type": act_by_type,
        "col_week_cnt": int(col_week["cnt"] or 0),
        "col_week_due": float(col_week["due_aed"] or 0.0),
        "col_week_rcvd": float(col_week["rcvd_aed"] or 0.0),
        "col_by_type": [dict(r) for r in col_by_type],
        "ord_week_cnt": int(ord_week["cnt"] or 0),
        "ord_week_val": float(ord_week["ord_aed"] or 0.0),
        "ord_week_col": float(ord_week["col_aed"] or 0.0),
        "ord_week_out": float(ord_week["out_aed"] or 0.0),
        "mkt_week_total": mkt_week_total,
        "mkt_by_type": [dict(r) for r in mkt_week_rows],
        "pipe_week_new": int(pipe_week_new or 0),
        "pipe_stages": [dict(r) for r in pipe_rows],
        "recent_acts": [dict(r) for r in recent_acts],
        "recent_cols": [dict(r) for r in recent_cols],
        "recent_mkts": [dict(r) for r in recent_mkts],
        "recent_ords": [dict(r) for r in recent_ords],
    }


def _parse_start_end_iso(start_date: str, start_time: str = "") -> tuple[Optional[str], Optional[str], bool]:
    """Parses YYYY-MM-DD and optional time ('10:00', '2:30 PM', '14:30') into ISO datetimes."""
    clean_d = (start_date or "").strip() or date.today().isoformat()
    clean_t = (start_time or "").strip()
    if not clean_t:
        return clean_d, clean_d, True

    m = re.match(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$", clean_t, flags=re.IGNORECASE)
    if not m:
        return f"{clean_d}T10:00:00", f"{clean_d}T11:00:00", False

    hour = int(m.group(1))
    minute = int(m.group(2) or "0")
    ampm = (m.group(3) or "").lower()
    if ampm == "pm" and hour < 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    hour = max(0, min(hour, 23))
    minute = max(0, min(minute, 59))
    try:
        dt_start = datetime.fromisoformat(f"{clean_d}T{hour:02d}:{minute:02d}:00")
        dt_end = dt_start + timedelta(hours=1)
        return dt_start.isoformat(timespec="seconds"), dt_end.isoformat(timespec="seconds"), False
    except ValueError:
        return clean_d, clean_d, True


def push_to_google_calendar(
    title: str,
    start_date: str,
    start_time: str = "10:00",
    description: str = "",
    existing_event_id: str = "",
) -> dict:
    """
    Safely pushes or updates a scheduled event in Google Calendar via Apps Script
    webhook or Google Calendar REST API v3 (if configured in config.py / api_keys.json).
    Falls back cleanly without crashing when unconfigured or offline.
    """
    gcfg = get_google_workspace_config()
    cal_id = gcfg.get("gcal_calendar_id") or "primary"
    tz = gcfg.get("gcal_timezone") or "Asia/Dubai"
    webhook_url = (gcfg.get("gcal_webhook_url") or os.getenv("GCAL_WEBHOOK_URL", "")).strip()
    token_file = (gcfg.get("oauth_token_file") or "").strip()
    clean_event_id = (existing_event_id or "").strip()

    start_iso, end_iso, is_all_day = _parse_start_end_iso(start_date, start_time)

    # 1. Apps Script Webhook Path
    if webhook_url:
        try:
            payload = {
                "action": "update_event" if clean_event_id else "create_event",
                "calendar_id": cal_id,
                "timezone": tz,
                "title": (title or "800Retail Event").strip(),
                "start_date": (start_date or date.today().isoformat()).strip(),
                "start_time": (start_time or "").strip(),
                "start_iso": start_iso,
                "end_iso": end_iso,
                "all_day": is_all_day,
                "description": (description or "").strip(),
                "existing_event_id": clean_event_id,
            }
            req = urllib.request.Request(
                webhook_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw = resp.read().decode("utf-8") or "{}"
                body = json.loads(raw)
            ev_id = str(body.get("event_id") or body.get("id") or clean_event_id or "").strip()
            if body.get("ok", True):
                return {
                    "ok": True,
                    "status": "Synced",
                    "event_id": ev_id,
                    "provider": "apps_script_webhook",
                    "message": "Synced to Google Calendar via Apps Script webhook.",
                }
            return {
                "ok": False,
                "status": "Failed",
                "event_id": ev_id,
                "provider": "apps_script_webhook",
                "message": str(body.get("error") or body.get("message") or "Webhook rejected event."),
            }
        except Exception as exc:
            return {
                "ok": False,
                "status": "Failed",
                "event_id": clean_event_id,
                "provider": "apps_script_webhook",
                "message": f"Calendar webhook offline/failed ({type(exc).__name__}).",
            }

    # 2. Direct Google Calendar REST API v3 Path (if OAuth access token available)
    access_token = os.getenv("GCAL_ACCESS_TOKEN", "").strip()
    if not access_token and token_file and os.path.exists(token_file):
        try:
            with open(token_file, "r", encoding="utf-8") as tf:
                tok_data = json.load(tf)
            access_token = str(tok_data.get("token") or tok_data.get("access_token") or "").strip()
        except Exception:
            access_token = ""

    if access_token:
        try:
            encoded_cal = urllib.parse.quote(cal_id, safe="")
            if clean_event_id:
                encoded_ev = urllib.parse.quote(clean_event_id, safe="")
                api_url = f"https://www.googleapis.com/calendar/v3/calendars/{encoded_cal}/events/{encoded_ev}"
                method = "PATCH"
            else:
                api_url = f"https://www.googleapis.com/calendar/v3/calendars/{encoded_cal}/events"
                method = "POST"

            if is_all_day:
                end_day = (date.fromisoformat(start_iso) + timedelta(days=1)).isoformat()
                event_body = {
                    "summary": (title or "800Retail Event").strip(),
                    "description": (description or "").strip(),
                    "start": {"date": start_iso},
                    "end": {"date": end_day},
                }
            else:
                event_body = {
                    "summary": (title or "800Retail Event").strip(),
                    "description": (description or "").strip(),
                    "start": {"dateTime": start_iso, "timeZone": tz},
                    "end": {"dateTime": end_iso, "timeZone": tz},
                }

            req = urllib.request.Request(
                api_url,
                data=json.dumps(event_body).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {access_token}",
                },
                method=method,
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                body = json.loads(resp.read().decode("utf-8") or "{}")
            ev_id = str(body.get("id") or clean_event_id or "").strip()
            return {
                "ok": True,
                "status": "Synced",
                "event_id": ev_id,
                "provider": "google_calendar_api",
                "message": "Synced to Google Calendar API.",
            }
        except Exception as exc:
            return {
                "ok": False,
                "status": "Failed",
                "event_id": clean_event_id,
                "provider": "google_calendar_api",
                "message": f"Calendar API offline/failed ({type(exc).__name__}).",
            }

    # 3. Clean Unconfigured Fallback
    return {
        "ok": False,
        "status": "Not Synced",
        "event_id": clean_event_id,
        "provider": "unconfigured",
        "message": "Google Calendar not configured; saved locally.",
    }


def _sync_appointment_to_gcal(appt_id: int) -> dict:
    with get_db() as conn:
        ap = conn.execute("SELECT * FROM appointments WHERE id = ?", (int(appt_id),)).fetchone()
    if not ap:
        return {"ok": False, "status": "Not Synced", "event_id": "", "message": "Appointment not found."}

    sync_res = push_to_google_calendar(
        title=f"{ap['appt_type'] or 'Meeting'} — {ap['client_name']}: {ap['title']}",
        start_date=ap["appt_date"] or date.today().isoformat(),
        start_time=ap["appt_time"] or "10:00",
        description=f"CAL-#{ap['id']} | Client: {ap['client_name']} | Location: {ap['location'] or 'UAE'}",
        existing_event_id=ap["gcal_event_id"] or "",
    )
    with get_db() as conn:
        conn.execute(
            """
            UPDATE appointments
            SET gcal_event_id = COALESCE(NULLIF(?, ''), gcal_event_id),
                gcal_sync_status = ?
            WHERE id = ?
            """,
            (sync_res.get("event_id") or "", sync_res.get("status") or "Not Synced", int(appt_id)),
        )
    return sync_res


def _sync_item_to_gcal(item_id: int) -> dict:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM items WHERE id = ?", (int(item_id),)).fetchone()
    if not row or not row["due_date"]:
        return {"ok": False, "status": "Not Synced", "event_id": "", "message": "No due_date on task."}

    prefix = "[Personal Task]" if int(row["is_personal"] or 0) == 1 else f"[Task #{row['id']}]"
    sync_res = push_to_google_calendar(
        title=f"{prefix} {row['content'][:90]}",
        start_date=row["due_date"],
        start_time="",
        description=row["content"],
        existing_event_id=row["gcal_event_id"] or "",
    )
    with get_db() as conn:
        conn.execute(
            """
            UPDATE items
            SET gcal_event_id = COALESCE(NULLIF(?, ''), gcal_event_id),
                gcal_sync_status = ?
            WHERE id = ?
            """,
            (sync_res.get("event_id") or "", sync_res.get("status") or "Not Synced", int(item_id)),
        )
    return sync_res


def _ensure_inbox_items_table(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS inbox_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            raw_text TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'orchestrator',
            routed_target TEXT NOT NULL DEFAULT 'notes_ideas',
            target_id INTEGER,
            is_personal INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'Triaged',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def _record_inbox_triage(
    conn,
    raw_text: str,
    routed_target: str,
    target_id: Optional[int] = None,
    is_personal: bool = False,
    source: str = "orchestrator",
) -> int:
    _ensure_inbox_items_table(conn)
    cur = conn.execute(
        """
        INSERT INTO inbox_items (raw_text, source, routed_target, target_id, is_personal, status)
        VALUES (?, ?, ?, ?, ?, 'Triaged')
        """,
        ((raw_text or "").strip(), source, routed_target, target_id, 1 if is_personal else 0),
    )
    return int(cur.lastrowid)


def save_note_or_idea(
    title: str,
    body_md: str = "",
    is_personal: bool = False,
    domain: Optional[str] = None,
    category: str = "Note",
    tags: str = "",
    engagement_query: Optional[str] = None,
    gpac_activity_id: Optional[str] = None,
    raw_text: Optional[str] = None,
) -> dict:
    """
    Saves a work or personal note/idea/brainstorm into notes_ideas and records
    triage provenance in inbox_items. Personal notes and ideas NEVER touch GPAC tables.
    """
    clean_body = (body_md or title or "").strip()
    clean_title = (title or clean_body.splitlines()[0] if clean_body else "Untitled Note").strip()[:90]

    canon_cat = "Note"
    cat_low = (category or "").strip().lower()
    for c in NOTE_CATEGORIES:
        if c.lower() == cat_low:
            canon_cat = c
            break
    if is_personal and canon_cat == "Note":
        canon_cat = "Personal"

    with get_db() as conn:
        resolved_eng_id = None
        resolved_act_id = None

        if is_personal:
            eff_domain = "PERSONAL"
        else:
            if engagement_query and engagement_query.strip():
                matches = find_matching_engagements(conn, engagement_query)
                if len(matches) == 1 or (
                    matches and re.search(r"\bOP-M\d{3,5}\b", engagement_query, flags=re.IGNORECASE)
                ):
                    resolved_eng_id = matches[0]["id"]
                    if not domain:
                        domain = matches[0]["domain"]

            if gpac_activity_id and gpac_activity_id.strip():
                act_row = conn.execute(
                    "SELECT activity_id FROM gpac_activities WHERE UPPER(activity_id) = UPPER(?)",
                    (gpac_activity_id.strip(),),
                ).fetchone()
                if act_row:
                    resolved_act_id = act_row["activity_id"]

            eff_domain = domain if domain in NOTE_DOMAINS else "WORK"

        cur = conn.execute(
            """
            INSERT INTO notes_ideas (
                domain, is_personal, category, title, body_md, tags,
                engagement_id, gpac_activity_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                eff_domain,
                1 if is_personal else 0,
                canon_cat,
                clean_title,
                clean_body,
                (tags or "").strip(),
                resolved_eng_id,
                resolved_act_id,
            ),
        )
        note_id = int(cur.lastrowid)
        inbox_id = _record_inbox_triage(
            conn,
            raw_text=raw_text or clean_body,
            routed_target="notes_ideas",
            target_id=note_id,
            is_personal=is_personal,
        )
        row = conn.execute("SELECT * FROM notes_ideas WHERE id = ?", (note_id,)).fetchone()
        out = dict(row)
        out["inbox_id"] = inbox_id
        return out


def normalize_phonetic_aliases(text: str) -> str:
    out = text
    for bad_phrase, canonical in CLIENT_PHONETIC_ALIASES.items():
        out = re.sub(rf"\b{re.escape(bad_phrase)}\b", canonical, out, flags=re.IGNORECASE)
    return out


def detect_named_agent_prefix(text: str) -> tuple[Optional[str], str]:
    """Detects explicit voice/text agent prefixes ('Calendar,', 'GPAC agent:', 'Note:', 'MOM:') and strips them."""
    t = text.strip()
    patterns = [
        (r"^(?:personal\s+(?:note|idea|brainstorm|journal)\s*(?:agent)?)\s*[,:\-]\s*", "PERSONAL_NOTE"),
        (r"^(?:note\s+agent|notes\s+agent|idea\s+agent|brainstorm\s+agent|notes?|ideas?|brainstorm|memo)\s*[,:\-]\s*", "NOTE_IDEA"),
        (r"^(?:mom\s+agent|meeting\s+minutes|mom)\s*[,:\-]\s*", "MOM_LOG"),
        (r"^(?:drive\s+agent|drive\s+link|google\s+drive|drive|attach)\s*[,:\-]\s*", "DRIVE_LINK"),
        (r"^(?:project\s+agent|pipeline\s+agent|project)\s*[,:\-]\s*", "PROJECT_STATUS"),
        (r"^(?:stakeholder\s+agent|task\s+agent|task)\s*[,:\-]\s*", "TASK_ADD"),
        (r"^(?:personal\s+task\s+agent|personal\s+agent|personal)\s*[,:\-]\s*", "PERSONAL_TASK"),
        (r"^(?:gpac\s+agent|g-pack\s+agent|g\s+pack\s+agent|gpac|g-pack)\s*[,:\-]\s*", "GPAC_AUTO"),
        (r"^(?:calendar\s+agent|calendar)\s*[,:\-]\s*", "CALENDAR_BOOK"),
    ]
    for pat, agent_intent in patterns:
        m = re.match(pat, t, flags=re.IGNORECASE)
        if m:
            stripped = t[m.end():].strip()
            return agent_intent, (stripped or t)
    return None, t


def parse_shorthand_aed(text: str) -> tuple[Optional[float], Optional[float]]:
    low = text.lower()
    m_k = re.search(r"(\+)?\b(\d+(?:\.\d+)?)\s*([km])\b", low)
    if m_k:
        is_plus = bool(m_k.group(1)) or any(w in low for w in ["add value", "increase by", "plus "])
        mult = 1_000.0 if m_k.group(3) == "k" else 1_000_000.0
        val = float(m_k.group(2)) * mult
        return (None, val) if is_plus else (val, None)

    m_aed = re.search(r"(?:aed\s*)?(\d{1,3}(?:,\d{3})+|\d{4,})(?:\s*aed)?", low)
    if m_aed:
        val = float(m_aed.group(1).replace(",", ""))
        if any(w in low for w in ["add value", "increase value", "increase by", "add aed", "plus "]):
            return None, val
        return val, None
    return None, None


def resolve_relative_date_in_text(text: str) -> Optional[str]:
    today = date.today()
    low = text.lower()
    if "today" in low:
        return today.isoformat()
    if "tomorrow" in low:
        return (today + timedelta(days=1)).isoformat()
    m_days = re.search(r"\bin\s+(\d+)\s+days?\b", low)
    if m_days:
        return (today + timedelta(days=int(m_days.group(1)))).isoformat()
    weekdays = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    for idx, wd in enumerate(weekdays):
        if wd in low:
            days_ahead = (idx - today.weekday() + 7) % 7
            if days_ahead == 0:
                days_ahead = 7
            return (today + timedelta(days=days_ahead)).isoformat()
    m_iso = re.search(r"\b(202\d-\d{2}-\d{2})\b", text)
    return m_iso.group(1) if m_iso else None


def is_clear_local_fastpath(text: str) -> bool:
    """Returns True if the prompt matches a clear deterministic pattern (executes in <5 ms at $0.00 cost)."""
    prefix_intent, _ = detect_named_agent_prefix(text)
    if prefix_intent:
        return True
    low = text.lower().strip()
    if re.match(r"^(?:/done|done|complete|completed|/undo|undo|personal)\b", low):
        return True
    if any(k in low for k in [
        "ask ", "tell ", "remind ", "create a task", "add a task", "task for me",
        "visited ", "site visit", "collected cheque", "received payment",
        "book appointment", "schedule appointment", "back to pipeline", "mobilize",
        "purge ghost", "deduplicate", "audit project", "delete opportunity",
        "brainstorm", "save note", "save a note", "save idea", "jot down",
        "personal note", "personal idea", "note to self",
        "log mom", "save mom", "create mom", "meeting minutes",
        "drive.google.com", "docs.google.com", "attach drive", "drive folder", "project folder"
    ]):
        return True
    if any(syn in low for syn in STAGE_SYNONYM_MAP) or any(ph in low for ph in PHASE_SYNONYM_MAP):
        return True
    return False


def build_lean_context_pack(user_prompt: str) -> str:
    """Entity-filtered context pack: injects ONLY matching engagements + top 6 recent tasks (cuts input tokens by 75%)."""
    with get_db() as conn:
        matched = find_matching_engagements(conn, user_prompt)
        if not matched:
            matched = conn.execute("SELECT code, client_name, title, sales_stage FROM engagements ORDER BY id DESC LIMIT 8").fetchall()
        tasks = conn.execute("SELECT id, content FROM items WHERE is_personal = 0 AND status = 'Pending' ORDER BY id DESC LIMIT 6").fetchall()

    eng_lines = [f"- {e['code']}: {e['client_name']} ({e['title']}) [{e['sales_stage']}]" for e in matched[:8]]
    tsk_lines = [f"- #{t['id']}: {t['content']}" for t in tasks]
    return (
        f"Today: {date.today().isoformat()}\n"
        f"Matching Projects:\n" + ("\n".join(eng_lines) or "None") + "\n"
        f"Recent Pending Tasks:\n" + ("\n".join(tsk_lines) or "None")
    )


def _sanitize_cloud_lines(raw_content: str) -> Optional[str]:
    """Strips <think> blocks and strictly keeps ONLY canonical agent prefix commands."""
    clean_c = re.sub(r"<think>.*?</think>", "", raw_content or "", flags=re.DOTALL | re.IGNORECASE).strip()
    valid_prefixes = (
        "stakeholder agent:", "project agent:", "gpac agent:",
        "personal task agent:", "personal note agent:", "note agent:",
        "calendar agent:", "mom agent:", "drive agent:"
    )
    valid_lines = []
    for line in clean_c.splitlines():
        s_line = line.strip().lstrip("-•*0123456789. ").strip()
        if s_line.lower().startswith(valid_prefixes):
            valid_lines.append(s_line)
    return "; ".join(valid_lines) if valid_lines else None


def call_cloud_normalizer(user_prompt: str, api_key: str) -> tuple[Optional[str], str]:
    """
    Dual-Provider Low-Usage Normalizer:
    - If api_key starts with 'IFM-v1_', calls the free Abu Dhabi IFM API (IFM/K2-Horizon-375B-A23B).
    - If api_key starts with 'AIza', calls Google's ultra-low-cost Gemini Flash REST endpoint.
    Single turn only, max 250 output tokens, zero multi-turn tool schema bloat.
    """
    context_pack = build_lean_context_pack(user_prompt)
    sys_msg = (
        "You are a strict Command Normalizer for 800Retail CRM. Do NOT explain or think out loud.\n"
        "Convert the user's message into 1 or more single-line commands starting with ONLY these exact prefixes:\n"
        "- Stakeholder agent: <task or discussion>\n"
        "- Project agent: <stage/value update or new project command>\n"
        "- GPAC agent: <site visit, client meeting, collection, or marketing log>\n"
        "- Personal task agent: <personal task>\n"
        "- Personal note agent: <personal note, idea, or brainstorm>\n"
        "- Note agent: <work note, idea, strategy, or brainstorm>\n"
        "- Calendar agent: <appointment booking>\n"
        "- MOM agent: <meeting minutes summary linked to GPAC activity>\n"
        "- Drive agent: <Google Drive file/photo link or project folder action>\n\n"
        f"{context_pack}"
    )

    # 1. Free Abu Dhabi IFM Model (IFM-v1_...)
    if api_key.startswith("IFM-"):
        url = f"{IFM_BASE_URL}/chat/completions"
        payload = {
            "model": IFM_MODEL,
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": user_prompt},
            ],
            "reasoning_effort": "low",
            "temperature": 0.2,
            "top_p": 0.9,
            "max_tokens": 250,
            "stream": False,
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            choices = body.get("choices") or []
            if choices:
                raw_txt = ((choices[0].get("message") or {}).get("content") or "").strip()
                return _sanitize_cloud_lines(raw_txt), f"Abu Dhabi {IFM_MODEL}"
        return None, f"Abu Dhabi {IFM_MODEL}"

    # 2. Cheapest Gemini Flash Endpoint (AIzaSy...)
    target_model = GEMINI_MODEL if ("flash" in GEMINI_MODEL.lower() and "3.8" not in GEMINI_MODEL) else "gemini-2.0-flash"
    g_url = f"https://generativelanguage.googleapis.com/v1beta/models/{target_model}:generateContent?key={api_key}"
    g_payload = {
        "systemInstruction": {"parts": [{"text": sys_msg}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 220},
    }
    req = urllib.request.Request(
        g_url,
        data=json.dumps(g_payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = json.loads(resp.read().decode("utf-8"))
        cands = body.get("candidates") or []
        if cands:
            parts = ((cands[0].get("content") or {}).get("parts") or [{}])
            raw_txt = (parts[0].get("text") or "").strip()
            return _sanitize_cloud_lines(raw_txt), f"Gemini ({target_model})"
    return None, f"Gemini ({target_model})"


def classify_and_execute_clause(clause: str, trace_steps: list) -> str:
    prefix_intent, cleaned = detect_named_agent_prefix(clause)
    text = normalize_phonetic_aliases(cleaned)
    low = text.lower().strip()
    due_dt = resolve_relative_date_in_text(text)
    val_abs, val_delta = parse_shorthand_aed(text)

    with get_db() as conn:
        matched_engs = find_matching_engagements(conn, text)

    # 1. Task Done / Undo
    m_done = re.match(r"^(?:/done|done|complete|completed|finish|mark\s+done|close)\s+#?(\d+)\b", low)
    if m_done:
        return update_item_status(item_id=int(m_done.group(1)), new_status="Completed")
    m_undo = re.match(r"^(?:/undo|undo|reopen|pending)\s+#?(\d+)\b", low)
    if m_undo:
        return update_item_status(item_id=int(m_undo.group(1)), new_status="Pending")

    # 2. Admin Utilities
    if any(k in low for k in ["purge ghost", "deduplicate", "audit project", "portfolio health", "delete opportunity"]):
        if "purge" in low or "ghost" in low:
            return purge_ghost_stakeholders()
        if "deduplicate" in low:
            return deduplicate_opportunities()
        if "delete" in low:
            m_op = re.search(r"\b(OP-M\d{3,5})\b", text, re.I)
            q_del = m_op.group(1) if m_op else (matched_engs[0]["code"] if len(matched_engs) == 1 else text)
            return delete_opportunity(q_del)
        return audit_project_portfolio()

    # 3. Personal Notes/Ideas & Personal Tasks (STRICTLY ISOLATED — NEVER ENTER GPAC)
    is_personal_note = (
        prefix_intent == "PERSONAL_NOTE"
        or any(k in low for k in ["personal note", "personal idea", "personal brainstorm", "note to self"])
        or (
            (prefix_intent == "PERSONAL_TASK" or low.startswith("personal"))
            and any(k in low for k in ["idea", "brainstorm", "note", "journal", "thought"])
        )
    )
    if is_personal_note:
        clean_pn = re.sub(
            r"^(?:personal\s+)?(?:note\s+to\s+self|note|idea|brainstorm|journal|thought)[:\-\s]*",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip() or text
        cat = "Idea" if any(k in low for k in ["idea", "brainstorm"]) else "Personal"
        saved = save_note_or_idea(
            title=clean_pn[:90],
            body_md=clean_pn,
            is_personal=True,
            category=cat,
            raw_text=clause,
        )
        trace_steps.append({"stage": "2. PersonalNoteTriage", "detail": f"note #{saved['id']} | inbox #{saved['inbox_id']}"})
        return f"🔒 [PersonalNotesAgent] Saved Personal {cat} **NOTE-#{saved['id']}** (Isolated from GPAC | Inbox #{saved['inbox_id']}): {saved['title']}"

    if prefix_intent == "PERSONAL_TASK" or low.startswith("personal"):
        clean_p = re.sub(r"^personal(?:\s+task)?[:\s]*", "", text, flags=re.IGNORECASE).strip()
        res_msg = add_item(content=clean_p or text, tag="Todo/Task", is_personal=True, due_date=due_dt)
        m_tid = re.search(r"#(\d+)", res_msg)
        task_id = int(m_tid.group(1)) if m_tid else None
        with get_db() as conn:
            _record_inbox_triage(conn, raw_text=clause, routed_target="items", target_id=task_id, is_personal=True)
        if task_id and due_dt:
            gcal = _sync_item_to_gcal(task_id)
            trace_steps.append({"stage": "2. GCal Task Sync", "detail": f"Task #{task_id} -> {gcal['status']}"})
            res_msg += f" | GCal: **{gcal['status']}**"
        return res_msg

    # 3B. Work Notes, Ideas & Brainstorms (Routed to notes_ideas + inbox_items; NEVER creates GPAC entries)
    is_work_note = (
        prefix_intent == "NOTE_IDEA"
        or any(k in low for k in [
            "brainstorm", "save note", "save a note", "add note", "add a note",
            "save idea", "save an idea", "add idea", "jot down", "strategy idea", "client insight"
        ])
    )
    if is_work_note and prefix_intent not in ("MOM_LOG", "DRIVE_LINK", "GPAC_AUTO", "PROJECT_STATUS", "CALENDAR_BOOK"):
        clean_wn = re.sub(
            r"^(?:please\s+)?(?:save\s+(?:a|an)\s+|save\s+|add\s+(?:a|an)\s+|add\s+|jot\s+down\s+)?(?:work\s+)?(?:note|idea|brainstorm|memo)[:\-\s]*",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip() or text
        if any(k in low for k in ["idea", "brainstorm"]):
            w_cat = "Idea"
        elif "strategy" in low:
            w_cat = "Strategy"
        elif "insight" in low:
            w_cat = "Client Insight"
        elif "prep" in low:
            w_cat = "Meeting Prep"
        else:
            w_cat = "Note"
        m_act = re.search(r"\b(ACT-\d{2,5})\b", text, flags=re.IGNORECASE)
        eng_q = matched_engs[0]["code"] if len(matched_engs) == 1 else None
        saved = save_note_or_idea(
            title=clean_wn[:90],
            body_md=clean_wn,
            is_personal=False,
            category=w_cat,
            engagement_query=eng_q,
            gpac_activity_id=m_act.group(1).upper() if m_act else None,
            raw_text=clause,
        )
        trace_steps.append({"stage": "2. NotesIdeasTriage", "detail": f"note #{saved['id']} ({w_cat}) | inbox #{saved['inbox_id']}"})
        eng_lbl = f" | Project: **{eng_q}**" if eng_q else ""
        return f"💡 [NotesIdeasAgent] Saved **{w_cat} NOTE-#{saved['id']}** [{saved['domain']}]{eng_lbl} (Inbox #{saved['inbox_id']}): {saved['title']}"

    # 3C. MOM Linkage Routing (meeting_minutes linked to valid or newly logged gpac_activity_id)
    is_mom_intent = (
        prefix_intent == "MOM_LOG"
        or any(k in low for k in ["log mom", "save mom", "create mom", "record mom", "meeting minutes"])
    )
    if is_mom_intent and prefix_intent != "DRIVE_LINK":
        m_act = re.search(r"\b(ACT-\d{2,5})\b", text, flags=re.IGNORECASE)
        m_cal = re.search(r"\bCAL-#?(\d+)\b", text, flags=re.IGNORECASE)
        m_url = re.search(r"(https?://(?:drive|docs)\.google\.com/\S+)", text)
        doc_url = m_url.group(1).rstrip(".,);]") if m_url else None

        body_clean = re.sub(r"^(?:log|save|create|record)\s+(?:mom|meeting\s+minutes)[:\-\s]*", "", text, flags=re.IGNORECASE).strip() or text
        decisions_part = ""
        m_dec = re.search(r"\bdecisions?\s*:\s*([^\n;]+)", body_clean, flags=re.IGNORECASE)
        if m_dec:
            decisions_part = m_dec.group(1).strip()

        actions_list = []
        m_acts = re.search(r"\baction\s*(?:items?)?\s*:\s*([^\n]+)", body_clean, flags=re.IGNORECASE)
        if m_acts:
            actions_list = [a.strip(" -•*") for a in re.split(r"[;,]+", m_acts.group(1)) if a.strip(" -•*")]

        eng_id = matched_engs[0]["id"] if len(matched_engs) == 1 else None
        cli = matched_engs[0]["client_name"] if matched_engs else "Unassigned"
        mom = create_meeting_minutes(
            client_name=cli,
            summary_md=body_clean,
            decisions_md=decisions_part,
            action_items=actions_list,
            meeting_date=due_dt,
            gpac_activity_id=m_act.group(1).upper() if m_act else None,
            engagement_id=eng_id,
            appointment_id=int(m_cal.group(1)) if m_cal else None,
            drive_doc_url=doc_url,
            activity_type="Site Visit" if "visit" in low else "Client Meeting",
            auto_create_activity=True,
        )
        if doc_url:
            add_drive_attachment(
                drive_url=doc_url,
                file_name=f"MOM-{mom['id']}_{mom['client_name']}.gdoc",
                category="MOM",
                engagement_id=mom["engagement_id"],
                gpac_activity_id=mom["gpac_activity_id"],
                mom_id=mom["id"],
                notes="Attached via MOM orchestrator",
            )
        act_tag = "new GPAC activity" if mom.get("activity_created") else "linked GPAC activity"
        trace_steps.append({"stage": "2. MOMAgent", "detail": f"MOM-#{mom['id']} -> {mom['gpac_activity_id']} ({act_tag})"})
        doc_lbl = " | Drive Doc Linked" if doc_url else ""
        return (
            f"📝 [MOMAgent] Saved **MOM-#{mom['id']}** linked to **{mom['gpac_activity_id']}** ({act_tag}) | "
            f"Client: **{mom['client_name']}** [{mom.get('engagement_code') or 'General'}]{doc_lbl}"
        )

    # 3D. Google Drive Link & Project Folder Routing (metadata/links only — zero blobs)
    m_drive_url = re.search(r"(https?://(?:drive|docs)\.google\.com/\S+)", text)
    is_drive_folder_cmd = any(k in low for k in ["drive folder", "project folder", "ensure folder", "create folder"])
    if prefix_intent == "DRIVE_LINK" or m_drive_url or is_drive_folder_cmd:
        found_url = m_drive_url.group(1).rstrip(".,);]") if m_drive_url else None
        eng_id = matched_engs[0]["id"] if len(matched_engs) == 1 else None
        eng_code = matched_engs[0]["code"] if len(matched_engs) == 1 else None

        if (is_drive_folder_cmd or (found_url and "/folders/" in found_url)) and not any(
            k in low for k in ["photo", "image", "pdf", "drawing", "quote", "invoice", "attach file"]
        ):
            proj_q = eng_code or text
            f_res = ensure_engagement_drive_folder(
                proj_q,
                drive_folder_url=found_url,
                create_remote=(found_url is None),
            )
            trace_steps.append({"stage": "2. DriveFolderHelper", "detail": f"{f_res.get('code')} -> {f_res.get('status')}"})
            if not f_res.get("ok"):
                return f"⚠️ [DriveAgent] {f_res.get('message')}"
            url_part = f" | URL: {f_res['drive_folder_url']}" if f_res.get("drive_folder_url") else ""
            return (
                f"📁 [DriveAgent] **{f_res['code']}** Drive Folder [{f_res['status']}]: "
                f"`{f_res['folder_path']}`{url_part}"
            )

        if found_url:
            m_act = re.search(r"\b(ACT-\d{2,5})\b", text, flags=re.IGNORECASE)
            m_mom = re.search(r"\bMOM-#?(\d+)\b", text, flags=re.IGNORECASE)
            if any(k in low for k in ["photo", "site pic", "image", ".jpg", ".png"]):
                d_cat = "Site Photo"
            elif any(k in low for k in ["mom", "minutes"]):
                d_cat = "MOM"
            elif any(k in low for k in ["quot", "proposal"]):
                d_cat = "Quotation"
            elif any(k in low for k in ["cad", "dwg", "technical", "drawing"]):
                d_cat = "Technical Drawing"
            elif any(k in low for k in ["concept", "3d", "render"]):
                d_cat = "Concept Design"
            elif "boq" in low:
                d_cat = "BOQ"
            elif any(k in low for k in ["lpo", "contract"]):
                d_cat = "LPO / Contract"
            elif any(k in low for k in ["invoice", "soa"]):
                d_cat = "Invoice / SOA"
            elif "sample" in low:
                d_cat = "Sample / Spec"
            else:
                d_cat = "General"

            label_text = text.replace(found_url, "").strip(" :-,")
            label_text = re.sub(r"^(?:attach|link|save|add)\s+(?:drive\s+)?(?:file|photo|link|doc)?[:\-\s]*", "", label_text, flags=re.IGNORECASE).strip()
            file_name = label_text[:80] if label_text else f"{d_cat} Link"
            att = add_drive_attachment(
                drive_url=found_url,
                file_name=file_name,
                category=d_cat,
                engagement_id=eng_id,
                gpac_activity_id=m_act.group(1).upper() if m_act else None,
                mom_id=int(m_mom.group(1)) if m_mom else None,
                notes=text[:250],
            )
            trace_steps.append({"stage": "2. DriveAttachment", "detail": f"DRV-#{att['id']} ({d_cat})"})
            return (
                f"📎 [DriveAgent] Linked **DRV-#{att['id']}** ({att['category']}) — **{att['file_name']}** "
                f"| File ID: `{att['drive_file_id'] or 'URL-only'}` | Project: **{eng_code or 'General'}**"
            )
        return "⚠️ [DriveAgent] Include a Google Drive/Docs link (`https://drive.google.com/...`) or specify a project code for folder setup."

    # 4. Calendar Booking (with safe Google Calendar sync)
    if prefix_intent == "CALENDAR_BOOK" or any(k in low for k in ["book appointment", "schedule appointment", "schedule a visit", "book a visit"]):
        m_time = re.search(r"\b(\d{1,2}(?::\d{2})?\s*(?:am|pm))\b", low)
        appt_t = m_time.group(1).upper() if m_time else "10:00 AM"
        appt_type = "Site Visit" if "visit" in low else "Client Meeting"
        cli = matched_engs[0]["client_name"] if matched_engs else "Unassigned"
        code = matched_engs[0]["code"] if matched_engs else ""
        res_msg = schedule_appointment(
            title=text, appt_date=due_dt or date.today().isoformat(),
            appt_time=appt_t, appt_type=appt_type, client_name=cli, engagement_code=code
        )
        m_cal = re.search(r"CAL-#(\d+)", res_msg)
        if m_cal:
            gcal = _sync_appointment_to_gcal(int(m_cal.group(1)))
            trace_steps.append({"stage": "2. GCal Appt Sync", "detail": f"CAL-#{m_cal.group(1)} -> {gcal['status']}"})
            res_msg += f" | GCal: **{gcal['status']}**"
        return res_msg

    # 5. GPAC Field / Collection / Marketing / Actuals
    is_gpac = prefix_intent == "GPAC_AUTO" or any(k in low for k in [
        "visited ", "site visit", "client meeting", "collected cheque", "received payment",
        "overdue invoice", "lpo received", "linkedin", "instagram", "marketing post"
    ])
    if is_gpac and prefix_intent not in ("TASK_ADD", "PROJECT_STATUS"):
        cli = matched_engs[0]["client_name"] if matched_engs else "Unassigned"
        code = matched_engs[0]["code"] if matched_engs else ""
        if any(k in low for k in ["cheque", "payment", "collected", "received", "invoice", "soa"]):
            t_tab = "Collection"
        elif any(k in low for k in ["linkedin", "instagram", "marketing", "campaign"]):
            t_tab = "Marketing"
        elif any(k in low for k in ["lpo", "sales actual", "order confirmed", "billed"]):
            t_tab = "Sales Actuals"
        else:
            t_tab = "Activities"
        return log_gpac_entry(
            target_tab=t_tab, client_name=cli,
            activity_or_type="Site Visit" if "visit" in low else "Client Meeting",
            summary_or_result=text, amount_aed=val_abs or 0.0,
            amount_received_aed=(val_abs or 0.0) if t_tab == "Collection" else 0.0,
            opportunity_id=code, next_action_date=due_dt or ""
        )

    # 6. Project Status & Pipeline Updates (Protected against task creation phrases)
    has_task_words = prefix_intent == "TASK_ADD" or any(k in low for k in ["create a task", "task for me", "ask ", "tell ", "remind "])
    is_proj_update = prefix_intent == "PROJECT_STATUS" or (
        not has_task_words and (
            any(syn in low for syn in STAGE_SYNONYM_MAP)
            or any(ph in low for ph in PHASE_SYNONYM_MAP)
            or any(k in low for k in ["back to pipeline", "mobilize", "convert to project", "new opportunity", "new project", "quoted price"])
        )
    )
    if is_proj_update:
        target_dom = None
        if any(p in low for p in ["back to pipeline", "return to pipeline", "move to pipeline", "unmobilize"]):
            target_dom = "SALES_PIPELINE"
        elif any(p in low for p in ["move to active project", "mobilize", "convert to project", "promote to project"]):
            target_dom = "ACTIVE_PROJECT"

        detected_stage = next((STAGE_SYNONYM_MAP[k] for k in sorted(STAGE_SYNONYM_MAP, key=len, reverse=True) if k in low), None)
        detected_phase = next((PHASE_SYNONYM_MAP[k] for k in sorted(PHASE_SYNONYM_MAP, key=len, reverse=True) if k in low), None)

        td_status, sm_status = None, None
        for st in PARALLEL_STATUSES:
            if st.lower() in low:
                if any(k in low for k in ["tech", "drawing", "cad"]):
                    td_status = st
                if any(k in low for k in ["sample", "mockup"]):
                    sm_status = st

        is_new_proj = any(k in low for k in ["new project", "new opportunity", "create project", "create new opportunity"])
        proj_query = matched_engs[0]["code"] if len(matched_engs) == 1 else text
        return manage_project_status(
            project_or_client_query=proj_query, new_sales_stage=detected_stage,
            target_domain=target_dom, quoted_value_aed=val_abs, value_delta_aed=val_delta,
            project_phase=detected_phase, tech_drawing_status=td_status, sample_status=sm_status,
            next_action_date=due_dt, create_if_missing=is_new_proj
        )

    # 7. Default: Internal 9-Layer Stakeholder Task / Discussion (with GCal sync if due_date present)
    clean_t = re.sub(r"^(?:please\s+)?(?:create\s+a\s+task\s+for\s+me\s+to|remind\s+me\s+to|add\s+a\s+task\s+to)\s+", "", text, flags=re.I).strip()
    tag_type = "Discussion" if "discuss" in low else "Todo/Task"
    res_msg = add_item(content=clean_t or text, tag=tag_type, due_date=due_dt)
    if due_dt:
        m_tid = re.search(r"#(\d+)", res_msg)
        if m_tid:
            gcal = _sync_item_to_gcal(int(m_tid.group(1)))
            trace_steps.append({"stage": "2. GCal Task Sync", "detail": f"Task #{m_tid.group(1)} -> {gcal['status']}"})
            res_msg += f" | GCal: **{gcal['status']}**"
    return res_msg


def split_into_atomic_clauses(raw_prompt: str) -> list[str]:
    text = raw_prompt.strip()
    if re.match(
        r"^(?:calendar|book\s+appointment|schedule\s+appointment|personal|gpac|g-pack|project|task|note|idea|brainstorm|memo|mom|meeting\s+minutes|drive|attach)\b",
        text,
        re.I,
    ) and ";" not in text and "\n" not in text:
        return [text]
    return [
        c.strip()
        for c in re.split(r"(?:\r?\n|;|\band\s+(?:also|ask|tell|change|update|set|move|bring|return|book|log|delete)\b)", text)
        if c and c.strip()
    ]


def _save_and_prune_trace(conn, role: str, message: str, trace_steps: Optional[list] = None) -> None:
    conn.execute(
        "INSERT INTO agent_messages (role, message, staged_actions_json, status) VALUES (?, ?, ?, 'Committed')",
        (role, message, json.dumps(trace_steps) if trace_steps is not None else None)
    )
    conn.execute("DELETE FROM agent_messages WHERE id NOT IN (SELECT id FROM agent_messages ORDER BY id DESC LIMIT 4)")


def run_conversable_agent(user_prompt: str) -> str:
    t0 = time.perf_counter()
    text = (user_prompt or "").strip()
    if not text:
        return "⚠️ Please enter or dictate a text note first."

    trace_steps = [{"stage": "0. Raw Entry Received", "detail": text}]
    with get_db() as conn:
        _save_and_prune_trace(conn, "user", text)

    working_text = text
    engine_label = "Local Fast-Path ($0.00)"

    # Only call Cloud Normalizer (IFM or Gemini Flash) if the prompt is unstructured/ambiguous
    if not is_clear_local_fastpath(text):
        api_key = get_gemini_api_key()
        if api_key:
            try:
                norm_text, provider_lbl = call_cloud_normalizer(text, api_key)
                if norm_text:
                    working_text = norm_text
                    engine_label = f"{provider_lbl} -> Local Sub-Agents"
                    trace_steps.append({"stage": f"1A. {provider_lbl} Normalized", "detail": norm_text})
            except Exception as e:
                trace_steps.append({"stage": "1A. Cloud Fallback Skipped", "detail": f"{type(e).__name__}: Executed locally"})

    clauses = split_into_atomic_clauses(working_text)
    trace_steps.append({"stage": "1B. Clause Split", "detail": f"{len(clauses)} clause(s): {clauses}"})

    results = [classify_and_execute_clause(c, trace_steps) for c in clauses]
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    final_msg = f"🧭 **[AdminOrchestrator ({engine_label} | {elapsed_ms} ms)]**\n" + "\n".join(results)

    with get_db() as conn:
        _save_and_prune_trace(conn, "assistant", final_msg, trace_steps)
    return final_msg
