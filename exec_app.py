# -*- coding: utf-8 -*-
"""
MODULE 5: exec_app.py — FastAPI Web Server, Sporty Mobile-First UI, VPS Data Merger & GPAC Weekly Dashboard
Bound strictly to Port 8002 | Text-Only Lean Architecture (<50 MB RAM) | PRG Double-Entry Prevention | Strict Token Gate
"""
import os
import io
import re
import csv
import time
import json
import html
import hmac
import hashlib
import tempfile
import urllib.parse
import subprocess
from datetime import date
from typing import Optional

import uvicorn
from fastapi import FastAPI, Request, Form, File, UploadFile, HTTPException, status
from fastapi.responses import HTMLResponse, Response, JSONResponse, RedirectResponse

from config import (
    APP_PORT, SALESPERSON, PERSONAL_COOKIE_NAME,
    STAKEHOLDER_LAYERS, SALES_STAGES, PROJECT_PHASES,
    PARALLEL_STATUSES, GPAC_ACTIVITY_TYPES, NOTE_CATEGORIES,
    DRIVE_ATTACHMENT_CATEGORIES, get_gemini_api_key, save_gemini_api_key,
    get_personal_passcode
)
from database import get_db, init_db
from tools import (
    clean_person_query, upsert_stakeholder, upsert_engagement,
    manage_project_status, delete_opportunity, deduplicate_opportunities,
    audit_project_portfolio, purge_ghost_stakeholders,
    add_item, update_item_status, log_gpac_entry,
    schedule_appointment, postpone_appointment,
    conclude_appointment_with_mom, format_shareable_mom, generate_ics_invite,
    create_meeting_minutes, get_meeting_minutes,
    add_drive_attachment, list_drive_attachments, ensure_engagement_drive_folder
)
from agent_engine import (
    get_db_counts, get_gpac_weekly_stats, run_conversable_agent,
    push_to_google_calendar, _sync_appointment_to_gcal, _sync_item_to_gcal,
    save_note_or_idea
)
from vps_data_migrator import import_legacy_vps_db, preload_dec4_tasks

# HARD-LOCKED ACCESS CONTROL: Ignores stale environment variables and invalidates old cookies
ACCESS_TOKEN = "2321-thambi-0311"
COOKIE_NAME = "exec_auth_token_v3"

app = FastAPI(title="800Retail Multi-Agent Executive Console v3.5", docs_url=None, redoc_url=None)
init_db()
if os.getenv("EXEC_SKIP_PRELOAD", "").strip() != "1":
    preload_dec4_tasks(force=False)

# Store the latest banner message in memory for Post/Redirect/Get (PRG) so browser refresh never double-posts
_LAST_BANNER_MSG: str = ""


def pop_flash_banner(explicit_msg: str = "") -> str:
    global _LAST_BANNER_MSG
    if explicit_msg:
        return explicit_msg
    msg = _LAST_BANNER_MSG
    _LAST_BANNER_MSG = ""
    return msg


def set_flash_banner(msg: str) -> None:
    global _LAST_BANNER_MSG
    _LAST_BANNER_MSG = msg or ""


LOGIN_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>800Retail Executive Console — Login</title>
<style>
body { background:radial-gradient(circle at top right,#162442 0%,#0B1220 60%); color:#F8FAFC; font-family:'Segoe UI',system-ui,-apple-system,sans-serif; display:flex; align-items:center; justify-content:center; min-height:100vh; margin:0; padding:1rem; box-sizing:border-box; }
.login-card { background:#162238; border:1px solid #263552; border-top:4px solid #00E5A0; padding:1.75rem; border-radius:16px; width:100%; max-width:380px; box-shadow:0 18px 40px rgba(0,0,0,0.45); }
.brand-tag { display:inline-block; font-size:.7rem; font-weight:800; letter-spacing:.12em; text-transform:uppercase; color:#0B1220; background:#00E5A0; padding:.22rem .55rem; border-radius:999px; margin-bottom:.75rem; }
h2 { margin:0 0 1rem 0; font-size:1.3rem; font-weight:800; color:#F8FAFC; letter-spacing:-.01em; }
input { width:100%; box-sizing:border-box; padding:.85rem .95rem; margin-bottom:1rem; border-radius:10px; border:1px solid #263552; background:#0B1220; color:#F8FAFC; font-size:16px; min-height:48px; }
input:focus { outline:none; border-color:#00E5A0; box-shadow:0 0 0 3px rgba(0,229,160,0.18); }
button { width:100%; padding:.85rem; background:linear-gradient(135deg,#00E5A0,#00B884); color:#06121A; border:none; border-radius:10px; font-weight:800; font-size:1rem; min-height:48px; cursor:pointer; letter-spacing:.02em; }
button:hover { filter:brightness(1.06); }
</style></head><body>
<form class="login-card" method="POST" action="/login">
  <div class="brand-tag">800RETAIL // EXEC</div>
  <h2>🔒 Executive Console</h2>
  <input type="password" name="token" placeholder="Enter Secret Access Token..." required autofocus>
  <button type="submit">Unlock Console →</button>
</form></body></html>"""


def is_authenticated(request: Request, form_token: str = "") -> bool:
    if not ACCESS_TOKEN:
        return False

    # 1. If a query token is explicitly present in the URL, it MUST match ACCESS_TOKEN.
    #    Prevents wrong tokens (e.g., ?token=alpha_wolf_123) from bypassing via a cached cookie.
    if "token" in request.query_params:
        query_token = request.query_params.get("token", "").strip()
        return hmac.compare_digest(query_token, ACCESS_TOKEN)

    # 2. If a form token is explicitly submitted, it MUST match ACCESS_TOKEN.
    if form_token:
        return hmac.compare_digest(form_token.strip(), ACCESS_TOKEN)

    # 3. Check Authorization Bearer header (used by AJAX item toggle)
    header_auth = request.headers.get("Authorization", "").strip()
    if header_auth.startswith("Bearer "):
        bearer_token = header_auth.replace("Bearer ", "", 1).strip()
        return hmac.compare_digest(bearer_token, ACCESS_TOKEN)

    # 4. Fall back to the signed HttpOnly session cookie (only when no URL/form token was supplied)
    cookie_token = request.cookies.get(COOKIE_NAME, "").strip()
    if cookie_token and hmac.compare_digest(cookie_token, ACCESS_TOKEN):
        return True

    return False


def require_auth(request: Request, form_token: str = ""):
    if not is_authenticated(request, form_token=form_token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing access token"
        )


def attach_auth_cookie(resp: Response) -> Response:
    resp.set_cookie(
        key=COOKIE_NAME,
        value=ACCESS_TOKEN,
        max_age=14 * 86400,
        path="/",
        httponly=True,
        samesite="lax"
    )
    return resp


def _personal_cookie_token() -> str:
    passcode = get_personal_passcode()
    return hmac.new(
        ACCESS_TOKEN.encode("utf-8"),
        f"personal:{passcode}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def is_personal_unlocked(request: Request) -> bool:
    cookie_val = request.cookies.get(PERSONAL_COOKIE_NAME, "").strip()
    if not cookie_val:
        return False
    return hmac.compare_digest(cookie_val, _personal_cookie_token())


def require_personal_unlocked(request: Request) -> None:
    if not is_personal_unlocked(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Personal vault is locked. Unlock with PERSONAL_PASSCODE first."
        )


def redirect_to_tab(tab: str, msg: str = "", extra_query: str = "") -> Response:
    """PRG (Post/Redirect/Get) helper: prevents duplicate submissions on mobile pull-to-refresh or F5."""
    if msg:
        set_flash_banner(msg)
    q_sfx = f"&{extra_query.lstrip('&')}" if extra_query else ""
    resp = RedirectResponse(url=f"/?tab={tab}&token={ACCESS_TOKEN}{q_sfx}", status_code=status.HTTP_303_SEE_OTHER)
    return attach_auth_cookie(resp)


@app.middleware("http")
async def strict_auth_gate_middleware(request: Request, call_next):
    path = request.url.path
    # Allow login form submission and logout to reach their handlers directly
    if (path == "/login" and request.method == "POST") or path == "/logout":
        return await call_next(request)

    # If ?token= is in the URL and does NOT match ACCESS_TOKEN, block immediately and wipe cookies
    if "token" in request.query_params:
        q_tok = request.query_params.get("token", "").strip()
        if not hmac.compare_digest(q_tok, ACCESS_TOKEN):
            resp = HTMLResponse(
                LOGIN_HTML.replace("Unlock Console", "Invalid Token — Access Denied"),
                status_code=status.HTTP_401_UNAUTHORIZED
            )
            resp.delete_cookie(COOKIE_NAME, path="/")
            resp.delete_cookie("exec_auth_token", path="/")
            resp.delete_cookie(PERSONAL_COOKIE_NAME, path="/")
            return resp

    # Block any unauthenticated GET request across the entire application
    if request.method == "GET" and not is_authenticated(request):
        resp = HTMLResponse(LOGIN_HTML, status_code=status.HTTP_401_UNAUTHORIZED)
        resp.delete_cookie(COOKIE_NAME, path="/")
        resp.delete_cookie("exec_auth_token", path="/")
        resp.delete_cookie(PERSONAL_COOKIE_NAME, path="/")
        return resp

    return await call_next(request)


@app.post("/login")
def login_submit(token: str = Form(...)):
    if not hmac.compare_digest(token.strip(), ACCESS_TOKEN):
        resp = HTMLResponse(
            LOGIN_HTML.replace("Unlock Console", "Invalid Token — Retry"),
            status_code=status.HTTP_401_UNAUTHORIZED
        )
        resp.delete_cookie(COOKIE_NAME, path="/")
        resp.delete_cookie("exec_auth_token", path="/")
        return resp
    return redirect_to_tab("entry")


@app.get("/logout")
def logout_session():
    resp = HTMLResponse(LOGIN_HTML, status_code=status.HTTP_200_OK)
    resp.delete_cookie(COOKIE_NAME, path="/")
    resp.delete_cookie("exec_auth_token", path="/")
    resp.delete_cookie(PERSONAL_COOKIE_NAME, path="/")
    return resp


@app.post("/api/personal-unlock")
def handle_personal_unlock(request: Request, passcode: str = Form(""), token: str = Form("")):
    require_auth(request, form_token=token)
    expected = get_personal_passcode()
    if not passcode.strip() or not hmac.compare_digest(passcode.strip(), expected):
        resp = redirect_to_tab("personal", "❌ Invalid Personal Passcode. Vault remains locked.")
        resp.delete_cookie(PERSONAL_COOKIE_NAME, path="/")
        return resp
    resp = redirect_to_tab("personal", "🔓 Personal Vault unlocked.")
    resp.set_cookie(
        key=PERSONAL_COOKIE_NAME,
        value=_personal_cookie_token(),
        max_age=4 * 3600,
        path="/",
        httponly=True,
        samesite="lax",
    )
    return resp


@app.post("/api/personal-lock")
def handle_personal_lock(request: Request, token: str = Form("")):
    require_auth(request, form_token=token)
    resp = redirect_to_tab("personal", "🔒 Personal Vault locked.")
    resp.delete_cookie(PERSONAL_COOKIE_NAME, path="/")
    return resp


def generate_morning_stakeholder_reminders() -> list[dict]:
    today_str = date.today().isoformat()
    with get_db() as conn:
        rows = conn.execute("""
            SELECT i.id, i.tag, i.content, i.target_layer, i.due_date,
                   COALESCE(s.name, 'Mohammed') AS stk_name,
                   e.code AS eng_code, e.client_name
            FROM items i
            LEFT JOIN stakeholders s ON i.stakeholder_id = s.id
            LEFT JOIN engagements e ON i.engagement_id = e.id
            WHERE i.status = 'Pending' AND i.is_personal = 0
            ORDER BY stk_name ASC, COALESCE(i.due_date, '9999-12-31') ASC, i.id ASC
        """).fetchall()

    grouped: dict[tuple[str, str], list] = {}
    for r in rows:
        key = (r["stk_name"], r["target_layer"] or "Management")
        grouped.setdefault(key, []).append(r)

    cards = []
    for (stk_name, lyr), items in grouped.items():
        msg_lines = [f"Good morning {stk_name},", f"Here is your pending 800Retail action list for today ({today_str}):"]
        for idx, it in enumerate(items, 1):
            proj_tag = f"[{it['eng_code']} {it['client_name']}] " if it["eng_code"] else ""
            due_tag = f" (Due: {it['due_date']})" if it["due_date"] else ""
            msg_lines.append(f"{idx}. #{it['id']} [{it['tag']}] {proj_tag}{it['content']}{due_tag}")
        msg_lines.append("\nPlease share an update once completed. — Mohammed")
        full_txt = "\n".join(msg_lines)
        wa_link = f"https://wa.me/?text={urllib.parse.quote(full_txt)}"
        cards.append({
            "stakeholder": stk_name,
            "layer": lyr,
            "count": len(items),
            "whatsapp_text": full_txt,
            "wa_link": wa_link,
        })
    return cards


def generate_executive_agenda(target_date: Optional[str] = None) -> str:
    """
    Generates a shareable Executive Agenda for business operations.
    STRICT ISOLATION: Excludes is_personal = 1 items and personal notes/ideas.
    """
    dt = (target_date or "").strip() or date.today().isoformat()
    with get_db() as conn:
        appts = conn.execute("""
            SELECT id, appt_date, appt_time, appt_type, client_name, title, status, gcal_sync_status
            FROM appointments
            WHERE status IN ('Scheduled', 'Postponed') AND appt_date >= ?
            ORDER BY appt_date ASC, appt_time ASC LIMIT 20
        """, (dt,)).fetchall()
        tasks = conn.execute("""
            SELECT i.id, i.tag, i.content, i.due_date, i.target_layer,
                   COALESCE(s.name, 'Mohammed') AS stk_name, e.code AS eng_code, e.client_name
            FROM items i
            LEFT JOIN stakeholders s ON i.stakeholder_id = s.id
            LEFT JOIN engagements e ON i.engagement_id = e.id
            WHERE i.is_personal = 0 AND i.status = 'Pending'
            ORDER BY COALESCE(i.due_date, '9999-12-31') ASC, i.id DESC LIMIT 40
        """).fetchall()
        work_notes = conn.execute("""
            SELECT n.id, n.category, n.title, n.domain, e.code AS eng_code
            FROM notes_ideas n
            LEFT JOIN engagements e ON n.engagement_id = e.id
            WHERE n.is_personal = 0
            ORDER BY n.updated_at DESC, n.id DESC LIMIT 10
        """).fetchall()

    lines = [
        "============================================================",
        f"800RETAIL EXECUTIVE AGENDA ({dt}) — BUSINESS ONLY",
        "============================================================",
        "",
        f"UPCOMING APPOINTMENTS ({len(appts)}):",
    ]
    if appts:
        for a in appts:
            sync_tag = f" [GCal: {a['gcal_sync_status']}]" if a["gcal_sync_status"] else ""
            lines.append(f"  - CAL-#{a['id']} | {a['appt_date']} {a['appt_time']} | {a['client_name']} — {a['title']} ({a['appt_type']}){sync_tag}")
    else:
        lines.append("  - None scheduled.")

    lines.append("")
    lines.append(f"OPEN BUSINESS TASKS & DISCUSSIONS ({len(tasks)}):")
    if tasks:
        for t in tasks:
            proj_tag = f"[{t['eng_code']} {t['client_name']}] " if t["eng_code"] else ""
            due_tag = f" (Due: {t['due_date']})" if t["due_date"] else ""
            lines.append(f"  - #{t['id']} [{t['tag']}] @{t['stk_name']} [{t['target_layer'] or 'Management'}] {proj_tag}{t['content']}{due_tag}")
    else:
        lines.append("  - No pending business tasks.")

    lines.append("")
    lines.append(f"RECENT WORK NOTES & IDEAS ({len(work_notes)}):")
    if work_notes:
        for n in work_notes:
            proj_tag = f"[{n['eng_code']}] " if n["eng_code"] else ""
            lines.append(f"  - NOTE-#{n['id']} ({n['category']}) {proj_tag}{n['title']}")
    else:
        lines.append("  - None.")

    lines.append("============================================================")
    return "\n".join(lines)


def generate_eod_bundle(target_date: Optional[str] = None) -> dict:
    """
    100% GPAC Google Sheets Compatible 5-Tab Export Bundle.
    STRICT ISOLATION: Queries ONLY the 5 `gpac_*` tables. Internal `items` (Tasks/Discussions)
    and Personal items NEVER enter the GPAC export.
    """
    dt = target_date or date.today().isoformat()
    tabs_spec = [
        ("Pipeline", "SELECT opportunity_id, date_added, salesperson, client, project, sector, stage, value_aed, probability, weighted_value, expected_close, next_action, next_action_date, status, notes FROM gpac_pipeline_logs", "date_added"),
        ("Activities", "SELECT activity_id, log_date, salesperson, client, activity_type, purpose_result, opportunity_id, count, quality_score, next_action, next_action_date, notes FROM gpac_activities", "log_date"),
        ("Sales Actuals", "SELECT order_id, log_date, salesperson, client, project, sector, order_value_aed, gross_margin_pct, collected_amount_aed, outstanding_amount_aed, collection_status FROM gpac_sales_actuals", "log_date"),
        ("Collection", "SELECT collection_id, followup_date, salesperson, client, order_invoice_id, amount_due_aed, amount_received_aed, followup_type, followup_result, next_action, next_followup_date, status, notes FROM gpac_collections", "followup_date"),
        ("Marketing", "SELECT marketing_id, log_date, salesperson, marketing_type, channel_platform, description_content, reach_audience, engagement, count, related_opportunity, next_action, notes FROM gpac_marketing", "log_date"),
    ]
    json_payload = {}
    with get_db() as conn:
        for tab_name, base_query, date_col in tabs_spec:
            if dt.upper() == "ALL":
                rows = conn.execute(f"{base_query} ORDER BY 1 DESC").fetchall()
            else:
                rows = conn.execute(f"{base_query} WHERE {date_col} = ? ORDER BY 1 ASC", (dt,)).fetchall()
            json_payload[tab_name] = [[str(cell if cell is not None else "") for cell in r] for r in rows]
    return {"date": dt, "json_str": json.dumps(json_payload, indent=2)}


@app.post("/api/save-api-key")
def handle_save_api_key(request: Request, gemini_key: str = Form(""), token: str = Form("")):
    require_auth(request, form_token=token)
    save_gemini_api_key(gemini_key)
    masked = (gemini_key[:6] + "..." + gemini_key[-4:]) if len(gemini_key) > 10 else "Cleared/Empty"
    return redirect_to_tab("entry", f"🔑 Saved GEMINI_API_KEY ({masked}) to api_keys.json.")


@app.post("/api/entry")
def handle_entry(request: Request, prompt: str = Form(""), token: str = Form("")):
    require_auth(request, form_token=token)
    reply = run_conversable_agent(prompt)
    return redirect_to_tab("entry", reply)


@app.post("/api/project-audit")
def handle_project_audit(request: Request, tab: str = Form("entry"), token: str = Form("")):
    require_auth(request, form_token=token)
    report = audit_project_portfolio()
    return redirect_to_tab(tab, report)


@app.post("/api/purge-ghost-stakeholders")
def handle_purge_ghosts(request: Request, tab: str = Form("entry"), token: str = Form("")):
    require_auth(request, form_token=token)
    msg = purge_ghost_stakeholders()
    return redirect_to_tab(tab, msg)


@app.post("/api/admin/import-legacy-db")
async def handle_import_legacy_db(
    request: Request,
    source_db_path: str = Form(""),
    legacy_db_file: Optional[UploadFile] = File(None),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    tmp_path = ""
    try:
        if legacy_db_file is not None and legacy_db_file.filename:
            raw_bytes = await legacy_db_file.read()
            if not raw_bytes:
                return redirect_to_tab("entry", "⚠️ Uploaded legacy .db file was empty.")
            fd, tmp_path = tempfile.mkstemp(prefix="ea_legacy_", suffix=".db")
            with os.fdopen(fd, "wb") as tf:
                tf.write(raw_bytes)
            res = import_legacy_vps_db(tmp_path)
        elif source_db_path.strip():
            res = import_legacy_vps_db(source_db_path.strip())
        else:
            return redirect_to_tab("entry", "⚠️ Provide a VPS .db file path or upload an old executive_assistant.db backup.")
        prefix = "✅ [VPS Data Merge] " if res.get("ok") else "⚠️ [VPS Data Merge] "
        bak_note = f"\nBackup saved: {os.path.basename(res['backup_path'])}" if res.get("backup_path") else ""
        return redirect_to_tab("entry", f"{prefix}{res.get('message', '')}{bak_note}")
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


@app.post("/api/admin/preload-dec4")
def handle_preload_dec4(request: Request, token: str = Form("")):
    require_auth(request, form_token=token)
    res = preload_dec4_tasks(force=True)
    return redirect_to_tab("retrieval", f"📥 [Dec 4 Task Preloader] {res.get('message', '')}")


@app.post("/api/gpac-manual-log")
def handle_gpac_manual_log(
    request: Request,
    target_tab: str = Form("Activities"),
    client_name: str = Form(...),
    activity_or_type: str = Form("Client Meeting"),
    summary_or_result: str = Form(...),
    amount_aed: float = Form(0.0),
    amount_received_aed: float = Form(0.0),
    opportunity_id: str = Form(""),
    next_action: str = Form(""),
    next_action_date: str = Form(""),
    return_tab: str = Form("gpac"),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    msg = log_gpac_entry(
        target_tab=target_tab,
        client_name=client_name,
        activity_or_type=activity_or_type,
        summary_or_result=summary_or_result,
        amount_aed=amount_aed,
        amount_received_aed=amount_received_aed,
        opportunity_id=opportunity_id,
        next_action=next_action,
        next_action_date=next_action_date
    )
    return redirect_to_tab(return_tab, msg)


@app.post("/api/ajax/item-toggle")
async def ajax_item_toggle(request: Request):
    require_auth(request)
    data = await request.json()
    item_id = int(data.get("item_id", 0))
    with get_db() as conn:
        row = conn.execute("SELECT status, is_personal FROM items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return JSONResponse({"ok": False}, status_code=404)
        if int(row["is_personal"] or 0) == 1:
            require_personal_unlocked(request)
        next_status = "Completed" if row["status"] == "Pending" else "Pending"
    msg = update_item_status(item_id, new_status=next_status)
    return JSONResponse({"ok": True, "item_id": item_id, "new_status": next_status, "message": msg})


@app.post("/api/add-stakeholder")
def handle_add_stakeholder(request: Request, name: str = Form(...), layer: str = Form(...), organization: str = Form(""), linked_engagement_code: str = Form(""), token: str = Form("")):
    require_auth(request, form_token=token)
    msg = upsert_stakeholder(name=name, layer=layer, organization=organization, linked_engagement_code=linked_engagement_code)
    return redirect_to_tab("entry", msg)


@app.post("/api/item-edit")
def handle_item_edit(
    request: Request,
    item_id: int = Form(...),
    content: str = Form(...),
    due_date: str = Form(""),
    stakeholder_name: str = Form(""),
    tab: str = Form("retrieval"),
    stakeholder_q: str = Form(""),
    project_q: str = Form(""),
    layer_q: str = Form(""),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    msg = update_item_status(item_id=item_id, new_status=None, new_content=content.strip(), new_due_date=due_date.strip(), new_stakeholder_name=stakeholder_name.strip() or None)
    if due_date.strip():
        sync = _sync_item_to_gcal(item_id)
        msg += f" | GCal: {sync['status']}"
    q_extra = f"stakeholder_q={urllib.parse.quote(stakeholder_q)}&project_q={urllib.parse.quote(project_q)}&layer_q={urllib.parse.quote(layer_q)}"
    return redirect_to_tab(tab, msg, extra_query=q_extra)


@app.post("/api/item-delete")
def handle_item_delete(
    request: Request,
    item_id: int = Form(...),
    tab: str = Form("retrieval"),
    stakeholder_q: str = Form(""),
    project_q: str = Form(""),
    layer_q: str = Form(""),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    with get_db() as conn:
        row = conn.execute("SELECT is_personal FROM items WHERE id = ?", (item_id,)).fetchone()
        if row and int(row["is_personal"] or 0) == 1:
            require_personal_unlocked(request)
        conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
    q_extra = f"stakeholder_q={urllib.parse.quote(stakeholder_q)}&project_q={urllib.parse.quote(project_q)}&layer_q={urllib.parse.quote(layer_q)}"
    return redirect_to_tab(tab, f"🗑️ Deleted Item #{item_id}.", extra_query=q_extra)


@app.post("/api/personal-add")
def handle_personal_add(request: Request, content: str = Form(...), due_date: str = Form(""), token: str = Form("")):
    require_auth(request, form_token=token)
    require_personal_unlocked(request)
    msg = add_item(content=content, tag="Todo/Task", is_personal=True, due_date=due_date or None)
    if due_date.strip():
        m_tid = re.search(r"#(\d+)", msg)
        if m_tid:
            sync = _sync_item_to_gcal(int(m_tid.group(1)))
            msg += f" | GCal: {sync['status']}"
    return redirect_to_tab("personal", msg)


@app.post("/api/pipeline-stage-update")
def handle_pipeline_stage_update(
    request: Request,
    code: str = Form(...),
    sales_stage: str = Form(...),
    quoted_price: float = Form(0.0),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    target_dom = "ACTIVE_PROJECT" if sales_stage == "Converted to Project" else "SALES_PIPELINE"
    msg = manage_project_status(
        project_or_client_query=code,
        new_sales_stage=sales_stage,
        target_domain=target_dom,
        quoted_value_aed=quoted_price
    )
    dest_tab = "projects" if target_dom == "ACTIVE_PROJECT" else "sales"
    return redirect_to_tab(dest_tab, msg)


@app.post("/api/opportunity-delete")
def handle_opportunity_delete(request: Request, code: str = Form(...), return_tab: str = Form("sales"), token: str = Form("")):
    require_auth(request, form_token=token)
    msg = delete_opportunity(code)
    return redirect_to_tab(return_tab, msg)


@app.post("/api/opportunity-deduplicate")
def handle_opportunity_deduplicate(request: Request, return_tab: str = Form("sales"), token: str = Form("")):
    require_auth(request, form_token=token)
    msg = deduplicate_opportunities()
    return redirect_to_tab(return_tab, msg)


@app.post("/api/project-update")
def handle_project_update(
    request: Request,
    code: str = Form(...),
    quoted_price: Optional[float] = Form(None),
    tech_drawing_status: Optional[str] = Form(None),
    sample_status: Optional[str] = Form(None),
    project_phase: Optional[str] = Form(None),
    adv: Optional[int] = Form(0),
    prog: Optional[int] = Form(0),
    fin: Optional[int] = Form(0),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    msg = manage_project_status(
        project_or_client_query=code,
        target_domain="ACTIVE_PROJECT",
        quoted_value_aed=quoted_price,
        project_phase=project_phase,
        tech_drawing_status=tech_drawing_status,
        sample_status=sample_status,
        advance_collected=bool(adv),
        progress_payment_collected=bool(prog),
        final_payment_collected=bool(fin)
    )
    return redirect_to_tab("projects", msg)


@app.post("/api/pipeline-mobilize")
def handle_pipeline_mobilize(request: Request, code: str = Form(...), token: str = Form("")):
    require_auth(request, form_token=token)
    msg = manage_project_status(
        project_or_client_query=code,
        new_sales_stage="Converted to Project",
        target_domain="ACTIVE_PROJECT",
        project_phase="Pre-Production (Tech & Samples)"
    )
    f_info = ensure_engagement_drive_folder(code, only_if_active=True, create_remote=False)
    if f_info.get("ok") and f_info.get("folder_path"):
        msg += f"\n📁 Drive Folder [{f_info['status']}]: {f_info['folder_path']}"
    return redirect_to_tab("projects", msg)


@app.post("/api/project-return-to-pipeline")
def handle_project_return_to_pipeline(
    request: Request,
    code: str = Form(...),
    return_stage: str = Form("Quotation & Negotiation"),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    msg = manage_project_status(
        project_or_client_query=code,
        new_sales_stage=return_stage,
        target_domain="SALES_PIPELINE"
    )
    return redirect_to_tab("sales", msg)


@app.post("/api/pipeline-upsert")
def handle_pipeline_upsert(request: Request, code: str = Form("AUTO"), client_name: str = Form(...), title: str = Form(...), sector: str = Form("Hypermarket"), sales_stage: str = Form("Client Discussion"), quoted_price: float = Form(0.0), next_action: str = Form(""), next_action_date: str = Form(""), token: str = Form("")):
    require_auth(request, form_token=token)
    msg = upsert_engagement(code=code or "AUTO", title=title, client_name=client_name, sector=sector, sales_stage=sales_stage, quoted_price=quoted_price, next_action=next_action or None, next_action_date=next_action_date or None)
    return redirect_to_tab("sales", msg)


@app.post("/api/calendar-book")
def handle_calendar_book(request: Request, title: str = Form(...), appt_date: str = Form(...), appt_time: str = Form("10:00"), appt_type: str = Form("Client Meeting"), client_name: str = Form(""), engagement_code: str = Form(""), location: str = Form(""), token: str = Form("")):
    require_auth(request, form_token=token)
    msg = schedule_appointment(title=title, appt_date=appt_date, appt_time=appt_time, appt_type=appt_type, client_name=client_name or None, engagement_code=engagement_code or None, location=location or None)
    m_cal = re.search(r"CAL-#(\d+)", msg)
    if m_cal:
        sync = _sync_appointment_to_gcal(int(m_cal.group(1)))
        msg += f" | GCal: {sync['status']}"
    return redirect_to_tab("calendar", msg)


@app.post("/api/calendar-postpone")
def handle_calendar_postpone(request: Request, appt_id: int = Form(...), new_date: str = Form(...), new_time: str = Form("10:00"), reason: str = Form(""), token: str = Form("")):
    require_auth(request, form_token=token)
    msg = postpone_appointment(appt_id=appt_id, new_date=new_date, new_time=new_time, reason=reason or None)
    sync = _sync_appointment_to_gcal(appt_id)
    msg += f" | GCal: {sync['status']}"
    return redirect_to_tab("calendar", msg)


@app.post("/api/calendar-sync-gcal")
def handle_calendar_sync_gcal(
    request: Request,
    appt_id: Optional[int] = Form(None),
    item_id: Optional[int] = Form(None),
    return_tab: str = Form("calendar"),
    project_q: str = Form(""),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    if appt_id is not None:
        sync = _sync_appointment_to_gcal(int(appt_id))
        ev_part = f" (Event ID: {sync['event_id']})" if sync.get("event_id") else ""
        msg = f"📅 GCal Sync CAL-#{appt_id}: **{sync['status']}**{ev_part} — {sync.get('message', '')}"
    elif item_id is not None:
        with get_db() as conn:
            row = conn.execute("SELECT is_personal FROM items WHERE id = ?", (int(item_id),)).fetchone()
            if row and int(row["is_personal"] or 0) == 1:
                require_personal_unlocked(request)
        sync = _sync_item_to_gcal(int(item_id))
        ev_part = f" (Event ID: {sync['event_id']})" if sync.get("event_id") else ""
        msg = f"📅 GCal Sync Task #{item_id}: **{sync['status']}**{ev_part} — {sync.get('message', '')}"
    else:
        msg = "⚠️ Specify an appointment or scheduled task to sync."
    q_extra = f"project_q={urllib.parse.quote(project_q)}" if project_q else ""
    return redirect_to_tab(return_tab, msg, extra_query=q_extra)


@app.post("/api/calendar-conclude")
def handle_calendar_conclude(
    request: Request,
    appt_id: int = Form(...),
    mom_input: str = Form(""),
    auto_tasks: Optional[int] = Form(0),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    msg = conclude_appointment_with_mom(
        appt_id=appt_id,
        mom_input=mom_input,
        auto_allocate_tasks=bool(auto_tasks)
    )
    m_act = re.search(r"\b(ACT-\d{2,5})\b", msg)
    if m_act:
        mom_rec = create_meeting_minutes(
            summary_md=mom_input.strip() or f"Concluded CAL-#{appt_id}",
            gpac_activity_id=m_act.group(1),
            appointment_id=appt_id,
            auto_create_activity=False,
        )
        msg += f"\n📝 Linked structured **MOM-#{mom_rec['id']}** -> **{mom_rec['gpac_activity_id']}**."
    return redirect_to_tab("calendar", msg, extra_query=f"view_mom_id={appt_id}")


@app.post("/api/mom-create")
def handle_mom_create(
    request: Request,
    client_name: str = Form("Unassigned"),
    summary_md: str = Form(...),
    decisions_md: str = Form(""),
    action_items: str = Form(""),
    attendees: str = Form(""),
    meeting_date: str = Form(""),
    gpac_activity_id: str = Form(""),
    engagement_code: str = Form(""),
    appointment_id: Optional[int] = Form(None),
    drive_doc_url: str = Form(""),
    activity_type: str = Form("Client Meeting"),
    return_tab: str = Form("calendar"),
    project_q: str = Form(""),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    parsed_actions = [ln.strip(" -•*") for ln in re.split(r"[\r\n;]+", action_items or "") if ln.strip(" -•*")]
    mom = create_meeting_minutes(
        client_name=client_name or "Unassigned",
        summary_md=summary_md,
        decisions_md=decisions_md,
        action_items=parsed_actions,
        attendees=attendees,
        meeting_date=meeting_date or None,
        gpac_activity_id=gpac_activity_id or None,
        engagement_query=engagement_code or project_q or None,
        appointment_id=appointment_id,
        drive_doc_url=drive_doc_url or None,
        activity_type=activity_type or "Client Meeting",
        auto_create_activity=True,
    )
    if drive_doc_url.strip():
        add_drive_attachment(
            drive_url=drive_doc_url.strip(),
            file_name=f"MOM-{mom['id']}_{mom['client_name']}.gdoc",
            category="MOM",
            engagement_id=mom["engagement_id"],
            gpac_activity_id=mom["gpac_activity_id"],
            mom_id=mom["id"],
            notes="Linked from MOM form",
        )
    act_lbl = "auto-logged" if mom.get("activity_created") else "linked"
    msg = f"📝 Saved **MOM-#{mom['id']}** ({act_lbl} **{mom['gpac_activity_id']}**) for **{mom['client_name']}**."
    q_extra = f"project_q={urllib.parse.quote(project_q)}" if project_q else ""
    return redirect_to_tab(return_tab, msg, extra_query=q_extra)


@app.post("/api/drive-attach")
def handle_drive_attach(
    request: Request,
    drive_url: str = Form(...),
    file_name: str = Form(...),
    category: str = Form("General"),
    drive_file_id: str = Form(""),
    drive_folder_id: str = Form(""),
    engagement_code: str = Form(""),
    gpac_activity_id: str = Form(""),
    mom_id: Optional[int] = Form(None),
    notes: str = Form(""),
    return_tab: str = Form("projects"),
    project_q: str = Form(""),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    try:
        att = add_drive_attachment(
            drive_url=drive_url,
            file_name=file_name,
            category=category,
            drive_file_id=drive_file_id or None,
            drive_folder_id=drive_folder_id or None,
            engagement_query=engagement_code or project_q or None,
            gpac_activity_id=gpac_activity_id or None,
            mom_id=mom_id,
            notes=notes,
        )
        msg = f"📎 Linked Drive metadata **DRV-#{att['id']}** ({att['category']}): **{att['file_name']}** (ID: {att['drive_file_id'] or 'URL-only'})."
    except ValueError as exc:
        msg = f"⚠️ Could not attach Drive link: {exc}"
    q_extra = f"project_q={urllib.parse.quote(project_q)}" if project_q else ""
    return redirect_to_tab(return_tab, msg, extra_query=q_extra)


@app.post("/api/project-drive-folder")
def handle_project_drive_folder(
    request: Request,
    code: str = Form(...),
    drive_folder_url: str = Form(""),
    drive_folder_id: str = Form(""),
    create_remote: Optional[int] = Form(0),
    return_tab: str = Form("projects"),
    project_q: str = Form(""),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    res = ensure_engagement_drive_folder(
        code,
        drive_folder_id=drive_folder_id or None,
        drive_folder_url=drive_folder_url or None,
        create_remote=bool(create_remote),
    )
    if res.get("ok"):
        msg = f"📁 [{res['code']}] Drive Folder [{res['status']}]: {res['folder_path']} — {res.get('message', '')}"
    else:
        msg = f"⚠️ Drive Folder: {res.get('message', 'Unable to update folder.')}"
    q_extra = f"project_q={urllib.parse.quote(project_q)}" if project_q else ""
    return redirect_to_tab(return_tab, msg, extra_query=q_extra)


@app.post("/api/note-add")
def handle_note_add(
    request: Request,
    title: str = Form(...),
    body_md: str = Form(""),
    category: str = Form("Note"),
    tags: str = Form(""),
    engagement_code: str = Form(""),
    is_personal: Optional[int] = Form(0),
    return_tab: str = Form("notes"),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    personal_flag = bool(is_personal)
    if personal_flag:
        require_personal_unlocked(request)
    saved = save_note_or_idea(
        title=title,
        body_md=body_md or title,
        is_personal=personal_flag,
        category=category,
        tags=tags,
        engagement_query=None if personal_flag else (engagement_code or None),
        raw_text=f"{title}: {body_md}".strip(": "),
    )
    dest_tab = "personal" if personal_flag else return_tab
    scope_lbl = "Personal (Isolated)" if personal_flag else saved["domain"]
    return redirect_to_tab(dest_tab, f"💡 Saved **{saved['category']} NOTE-#{saved['id']}** [{scope_lbl}]: {saved['title']}")


@app.post("/api/note-delete")
def handle_note_delete(
    request: Request,
    note_id: int = Form(...),
    return_tab: str = Form("notes"),
    token: str = Form("")
):
    require_auth(request, form_token=token)
    with get_db() as conn:
        row = conn.execute("SELECT is_personal FROM notes_ideas WHERE id = ?", (note_id,)).fetchone()
        if row and int(row["is_personal"] or 0) == 1:
            require_personal_unlocked(request)
        conn.execute("DELETE FROM notes_ideas WHERE id = ?", (note_id,))
    return redirect_to_tab(return_tab, f"🗑️ Deleted NOTE-#{note_id}.")


@app.get("/api/export-agenda")
def export_agenda_file(request: Request, target_date: str = ""):
    require_auth(request)
    dt = target_date.strip() or date.today().isoformat()
    return Response(
        content=generate_executive_agenda(dt),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=800Retail_Agenda_{dt}.txt"},
    )


@app.get("/api/export-mom")
def export_mom_file(request: Request, appt_id: int):
    require_auth(request)
    return Response(content=format_shareable_mom(appt_id), media_type="text/plain; charset=utf-8", headers={"Content-Disposition": f"attachment; filename=MOM_CAL_{appt_id}.txt"})


@app.get("/api/export-ics")
def export_ics_file(request: Request, appt_id: int):
    require_auth(request)
    return Response(content=generate_ics_invite(appt_id), media_type="text/calendar; charset=utf-8", headers={"Content-Disposition": f"attachment; filename=800Retail_CAL_{appt_id}.ics"})


@app.get("/api/export-gpac-csv")
def export_gpac_csv(request: Request, table: str = "activities"):
    require_auth(request)
    queries = {
        "pipeline": ("SELECT opportunity_id, date_added, salesperson, client, project, sector, stage, value_aed, probability, weighted_value, expected_close, next_action, next_action_date, status, notes FROM gpac_pipeline_logs ORDER BY opportunity_id DESC", "GPAC_Pipeline.csv"),
        "activities": ("SELECT activity_id, log_date, salesperson, client, activity_type, purpose_result, opportunity_id, count, quality_score, next_action, next_action_date, notes FROM gpac_activities ORDER BY activity_id DESC", "GPAC_Activities.csv"),
        "actuals": ("SELECT order_id, log_date, salesperson, client, project, sector, order_value_aed, gross_margin_pct, collected_amount_aed, outstanding_amount_aed, collection_status FROM gpac_sales_actuals ORDER BY order_id DESC", "GPAC_Sales_Actuals.csv"),
        "collection": ("SELECT collection_id, followup_date, salesperson, client, order_invoice_id, amount_due_aed, amount_received_aed, followup_type, followup_result, next_action, next_followup_date, status, notes FROM gpac_collections ORDER BY collection_id DESC", "GPAC_Collection.csv"),
        "marketing": ("SELECT marketing_id, log_date, salesperson, marketing_type, channel_platform, description_content, reach_audience, engagement, count, related_opportunity, next_action, notes FROM gpac_marketing ORDER BY marketing_id DESC", "GPAC_Marketing.csv"),
    }
    if table not in queries:
        raise HTTPException(status_code=400, detail="Unknown GPAC table")
    sql, filename = queries[table]
    output = io.StringIO()
    writer = csv.writer(output)
    with get_db() as conn:
        cur = conn.execute(sql)
        if cur.description:
            writer.writerow([c[0] for c in cur.description])
        for r in cur.fetchall():
            writer.writerow(list(r))
    return Response(content=output.getvalue(), media_type="text/csv", headers={"Content-Disposition": f"attachment; filename={filename}"})


@app.get("/", response_class=HTMLResponse)
def index(
    request: Request,
    tab: str = "entry",
    show_gpac: int = 0,
    gpac_date: str = "",
    week_start: str = "",
    show_reminders: int = 0,
    view_mom_id: int = 0,
    stakeholder_q: str = "",
    project_q: str = "",
    layer_q: str = "",
    free_q: str = ""
):
    if not is_authenticated(request):
        return HTMLResponse(LOGIN_HTML, status_code=status.HTTP_401_UNAUTHORIZED)
    return attach_auth_cookie(render_dashboard(
        tab=tab,
        show_gpac=bool(show_gpac),
        gpac_date=gpac_date,
        week_start=week_start,
        show_reminders=bool(show_reminders),
        view_mom_id=view_mom_id,
        stakeholder_q=stakeholder_q,
        project_q=project_q,
        layer_q=layer_q,
        free_q=free_q,
        personal_unlocked=is_personal_unlocked(request),
    ))


def render_dashboard(
    tab: str = "entry",
    banner_msg: str = "",
    show_gpac: bool = False,
    gpac_date: str = "",
    week_start: str = "",
    show_reminders: bool = False,
    view_mom_id: int = 0,
    stakeholder_q: str = "",
    project_q: str = "",
    layer_q: str = "",
    free_q: str = "",
    personal_unlocked: bool = False,
) -> HTMLResponse:
    tok = ACCESS_TOKEN
    counts = get_db_counts()
    today_str = date.today().isoformat()
    active_key = get_gemini_api_key()
    key_badge = f"🟢 Gemini Key Active ({active_key[:5]}...{active_key[-3:]})" if len(active_key) > 8 else "🟡 Local Deterministic Multi-Agent Router Active"
    eff_banner = pop_flash_banner(banner_msg)

    with get_db() as conn:
        all_opps = conn.execute("SELECT code, client_name, title, domain, sales_stage, quoted_price FROM engagements ORDER BY code ASC").fetchall()
        all_stks = conn.execute("SELECT id, name, layer, organization FROM stakeholders ORDER BY CASE WHEN layer='Client' THEN 2 ELSE 1 END, layer, name").fetchall()
        opp_options = "<option value=''>-- Optional: Link to Project / Opportunity --</option>" + "".join([f"<option value='{o['code']}'>{o['code']} — {html.escape(o['client_name'])} ({html.escape(o['title'])})</option>" for o in all_opps])
        layer_options = "".join([f"<option value='{l}'>{'Client (Customer Contact Person)' if l=='Client' else l}</option>" for l in STAKEHOLDER_LAYERS])

        body_html = ""
        # =====================================================================
        # TAB 1: AGENTS CONSOLE + SINGLE-ENTRY GLASS BOX
        # =====================================================================
        if tab == "entry":
            trace_rows = conn.execute("""
                SELECT id, message, staged_actions_json, created_at
                FROM agent_messages
                WHERE role = 'assistant' AND staged_actions_json IS NOT NULL
                ORDER BY id DESC LIMIT 2
            """).fetchall()
            trace_cards_list = []
            for idx, tr in enumerate(trace_rows):
                try:
                    steps = json.loads(tr["staged_actions_json"] or "[]")
                except Exception:
                    steps = []
                steps_li = "".join([
                    f"<div style='padding:.35rem .55rem;border-left:3px solid #FF5E1A;background:#111A2E;margin-bottom:.3rem;font-size:.79rem;'>"
                    f"<b style='color:#00E5A0;'>{html.escape(s.get('stage','Step'))}:</b> {html.escape(s.get('detail',''))}</div>"
                    for s in steps
                ])
                open_attr = "open" if idx == 0 else ""
                label_tag = "Latest Entry Feedback" if idx == 0 else "Previous Entry"
                trace_cards_list.append(
                    f"<details style='margin-bottom:.45rem;border:1px solid #263552;border-radius:6px;padding:.5rem .7rem;background:#0B1220;' {open_attr}>"
                    f"<summary style='cursor:pointer;font-weight:700;color:#F8FAFC;font-size:.82rem;'>"
                    f"🔬 {label_tag} (#{tr['id']} at {tr['created_at'][11:19]})</summary>"
                    f"<div style='margin-top:.45rem;'>{steps_li}</div></details>"
                )
            trace_box_html = "".join(trace_cards_list) or "<p style='color:#94A3B8;font-size:.82rem;margin:0;'>Submit an entry above to see the instant Glass-Box Execution Trace.</p>"

            recent_hist = conn.execute("SELECT code, field_changed, old_value, new_value, changed_at FROM engagement_history ORDER BY id DESC LIMIT 5").fetchall()
            hist_rows = "".join([
                f"<tr><td><b>{h['code']}</b></td><td>{h['field_changed']}</td><td>{html.escape(str(h['old_value']))} → <b>{html.escape(str(h['new_value']))}</b></td><td>{h['changed_at'][:16]}</td></tr>"
                for h in recent_hist
            ]) or "<tr><td colspan='4'>No project status transitions logged yet.</td></tr>"

            body_html = f"""
            <div class="card">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:.5rem;margin-bottom:.6rem;">
                <h3 style="margin:0;color:#00E5A0;">🧭 AdminOrchestrator + 4 Specialist Sub-Agents (Text-Only Fast Engine)</h3>
                <details style="font-size:.78rem;">
                  <summary style="cursor:pointer;color:#CBD5E1;font-weight:600;">{key_badge} (Configure Key)</summary>
                  <form method="POST" action="/api/save-api-key" style="display:flex;gap:.4rem;margin-top:.4rem;">
                    <input type="hidden" name="token" value="{tok}">
                    <input type="password" name="gemini_key" placeholder="Paste AIzaSy... Gemini API Key" style="min-width:240px;">
                    <button type="submit" class="btn-sm">Save Key</button>
                  </form>
                </details>
              </div>
              <form id="entry-form" method="POST" action="/api/entry" onsubmit="const b=document.getElementById('submit-btn');b.disabled=true;b.innerText='⏳ Routing & Saving...';">
                <input type="hidden" name="token" value="{tok}">
                <textarea id="dictation-input" class="dictation-box" name="prompt" rows="4" required autofocus
                  placeholder="Type or dictate text commands — field clears automatically after submission:&#10;• ProjectStatusAgent: 'Change AD Coops to Layout stage for 48000 AED' or 'Move Wanzl back to pipeline'&#10;• TaskStakeholderAgent (Fuzzy Roster Guard): 'Ask Ashwin to revise Wanzl layout by tomorrow'&#10;• GPACAgent: 'Collected cheque 25000 AED from Wanzl' or 'Visited Dalma Mall for Pop Up Kiosks'"></textarea>
                <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:.6rem;">
                  <div style="display:flex;gap:.45rem;flex-wrap:wrap;align-items:center;">
                    <button type="submit" id="submit-btn" class="btn-exec">🚀 Dispatch to Multi-Agent Engine</button>
                    <button type="button" class="btn-secondary" onclick="const d=document.getElementById('dictation-input');d.value='';d.focus();">Clear Text</button>
                  </div>
                  <div style="display:flex;gap:.45rem;flex-wrap:wrap;">
                    <a href="/?tab=retrieval&show_reminders=1&token={tok}" class="btn-agenda">📲 Free WhatsApp Reminders</a>
                    <a href="/?tab=gpac&token={tok}" class="btn-gpac">📈 GPAC Weekly Dashboard</a>
                  </div>
                </div>
              </form>
              <div style="display:flex;gap:.5rem;flex-wrap:wrap;margin-top:.65rem;">
                <form method="POST" action="/api/project-audit" style="margin:0;">
                  <input type="hidden" name="token" value="{tok}"><input type="hidden" name="tab" value="entry">
                  <button type="submit" class="btn-secondary">📊 Run Portfolio Health Audit</button>
                </form>
                <form method="POST" action="/api/purge-ghost-stakeholders" style="margin:0;">
                  <input type="hidden" name="token" value="{tok}"><input type="hidden" name="tab" value="entry">
                  <button type="submit" class="btn-secondary">🧹 Purge Misspelled Ghost Stakeholders</button>
                </form>
                <form method="POST" action="/api/opportunity-deduplicate" style="margin:0;">
                  <input type="hidden" name="token" value="{tok}"><input type="hidden" name="return_tab" value="entry">
                  <button type="submit" class="btn-secondary">🔄 Deduplicate Double Opportunities</button>
                </form>
              </div>
            </div>
            <div class="card">
              <h4 style="margin:0 0 .5rem 0;color:#00E5A0;">🔬 Glass-Box Feedback (Latest Entry Only)</h4>
              {trace_box_html}
            </div>
            <div class="card">
              <details>
                <summary style="cursor:pointer;font-weight:700;color:#00E5A0;">🗄️ VPS Legacy Data Migration & Dec 4 Preload (Safe Additive Merge)</summary>
                <p style="margin:.5rem 0;font-size:.82rem;color:#94A3B8;">
                  Merge an existing VPS <code>executive_assistant.db</code> (preserves all old projects, tasks, appointments &amp; GPAC logs with automatic <code>.bak</code> backup), or verify the 31 Dec 4 preloaded tasks.
                </p>
                <form method="POST" action="/api/admin/import-legacy-db" enctype="multipart/form-data" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:.5rem;margin-bottom:.65rem;">
                  <input type="hidden" name="token" value="{tok}">
                  <input type="text" name="source_db_path" placeholder="Server path e.g. /opt/old_app/executive_assistant.db">
                  <input type="file" name="legacy_db_file" accept=".db,.sqlite,.sqlite3">
                  <button type="submit" class="btn-exec">⬆️ Merge Legacy VPS DB</button>
                </form>
                <form method="POST" action="/api/admin/preload-dec4" style="margin:0;">
                  <input type="hidden" name="token" value="{tok}">
                  <button type="submit" class="btn-secondary">📥 Load / Verify 31 Dec 4 Preloaded Tasks</button>
                </form>
              </details>
            </div>
            <div class="card">
              <details>
                <summary style="cursor:pointer;font-weight:700;color:#CBD5E1;">👤 Manual Stakeholder Registration (Closed-Roster Admin)</summary>
                <form method="POST" action="/api/add-stakeholder" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:.5rem;margin-top:.65rem;">
                  <input type="hidden" name="token" value="{tok}">
                  <input type="text" name="name" placeholder="Colleague / Client Name" required>
                  <select name="layer">{layer_options}</select>
                  <select name="linked_engagement_code">{opp_options}</select>
                  <input type="text" name="organization" placeholder="Role / Company Note">
                  <button type="submit" class="btn-exec">+ Register Stakeholder</button>
                </form>
              </details>
            </div>
            <div class="card">
              <h4 style="margin:0 0 .5rem 0;color:#00E5A0;">🏗️ Latest ProjectStatusAgent Stage, Domain & Value Audit Trail</h4>
              <div class="table-wrap"><table class="resp-table"><thead><tr><th>Project</th><th>Field Modified</th><th>Transition</th><th>Timestamp</th></tr></thead>
              <tbody>{hist_rows}</tbody></table></div>
            </div>"""

        # =====================================================================
        # TAB 2: SEARCHABLE STAKEHOLDER AGENDA & APPEALING FILTERED DOSSIER CARDS
        # =====================================================================
        elif tab == "retrieval":
            stk_datalist_opts = "".join([
                f"<option value='{html.escape(s['name'])}'>{html.escape(s['name'])} — {s['layer']} ({html.escape(s['organization'] or '')})</option>"
                for s in all_stks
            ])
            proj_opts = "<option value=''>-- All Projects / Customers --</option>" + "".join([
                f"<option value='{o['code']}' {'selected' if project_q.upper()==o['code'].upper() else ''}>{o['code']} — {html.escape(o['client_name'])} ({html.escape(o['title'])})</option>"
                for o in all_opps
            ])
            lyr_opts = "<option value=''>-- All 9 Department Layers --</option>" + "".join([
                f"<option value='{l}' {'selected' if layer_q==l else ''}>{l}</option>"
                for l in STAKEHOLDER_LAYERS
            ])

            active_stk_chips = conn.execute("""
                SELECT COALESCE(s.name, 'Mohammed') AS sname, COUNT(*) AS cnt
                FROM items i LEFT JOIN stakeholders s ON i.stakeholder_id = s.id
                WHERE i.is_personal = 0 AND i.status = 'Pending'
                GROUP BY sname ORDER BY cnt DESC LIMIT 12
            """).fetchall()
            quick_chips_html = "".join([
                f"<a href='/?tab=retrieval&stakeholder_q={urllib.parse.quote(r['sname'])}&token={tok}' "
                f"class='pill {'active' if stakeholder_q.lower()==r['sname'].lower() else ''}'>@{html.escape(r['sname'])} ({r['cnt']})</a>"
                for r in active_stk_chips
            ])

            reminders_block_html = ""
            if show_reminders:
                cards_ui = "".join([
                    f"""<div style="background:#111A2E;border:1px solid #263552;border-radius:8px;padding:.8rem;">
                      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:.35rem;margin-bottom:.4rem;">
                        <strong>@{html.escape(rc['stakeholder'])} <small style="color:#00E5A0;">[{rc['layer']}] ({rc['count']})</small></strong>
                        <div style="display:flex;gap:.3rem;">
                          <button type="button" class="btn-sm" onclick="navigator.clipboard.writeText(document.getElementById('wa-rem-{idx}').innerText);this.innerText='✅ Copied!';">📋 Copy</button>
                          <a href="{rc['wa_link']}" target="_blank" class="pill active">💬 WhatsApp</a>
                        </div>
                      </div>
                      <pre id="wa-rem-{idx}" class="codeblock" style="max-height:135px;font-size:.78rem;">{html.escape(rc['whatsapp_text'])}</pre>
                    </div>"""
                    for idx, rc in enumerate(generate_morning_stakeholder_reminders())
                ])
                reminders_block_html = f"<div class='card'><h3>📲 Morning Stakeholder WhatsApp Reminders</h3><div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:.75rem;'>{cards_ui or '<p>No pending tasks.</p>'}</div></div>"

            sql = """
                SELECT i.*, COALESCE(s.name, 'Mohammed') AS stk_name,
                       e.code AS eng_code, e.client_name, e.title AS eng_title,
                       e.sales_stage, e.quoted_price, e.domain
                FROM items i
                LEFT JOIN stakeholders s ON i.stakeholder_id = s.id
                LEFT JOIN engagements e ON i.engagement_id = e.id
                WHERE i.is_personal = 0
            """
            params = []
            if stakeholder_q:
                clean_s = clean_person_query(stakeholder_q)
                sql += " AND (LOWER(s.name) LIKE LOWER(?) OR LOWER(i.content) LIKE LOWER(?))"
                params.extend([f"%{clean_s}%", f"%{clean_s}%"])
            if project_q:
                sql += " AND (UPPER(e.code) = UPPER(?) OR LOWER(e.client_name) LIKE LOWER(?))"
                params.extend([project_q.strip(), f"%{project_q.strip()}%"])
            if layer_q:
                sql += " AND i.target_layer = ?"
                params.append(layer_q)
            if free_q:
                if free_q.strip().upper() == "DUE_TODAY":
                    sql += " AND i.due_date IS NOT NULL AND i.due_date <= ? AND i.status = 'Pending'"
                    params.append(today_str)
                else:
                    sql += " AND (LOWER(i.content) LIKE LOWER(?) OR LOWER(s.name) LIKE LOWER(?) OR LOWER(e.client_name) LIKE LOWER(?))"
                    params.extend([f"%{free_q}%", f"%{free_q}%", f"%{free_q}%"])
            sql += " ORDER BY CASE WHEN i.status = 'Pending' THEN 0 ELSE 1 END, COALESCE(i.due_date, '9999-12-31') ASC, i.id DESC LIMIT 100"
            ret_items = conn.execute(sql, params).fetchall()

            total_cnt = len(ret_items)
            pending_items = [it for it in ret_items if it["status"] == "Pending"]
            done_cnt = total_cnt - len(pending_items)
            overdue_cnt = sum(1 for it in pending_items if it["due_date"] and it["due_date"] < today_str)
            due_today_cnt = sum(1 for it in pending_items if it["due_date"] == today_str)
            pct_done = int(round((done_cnt / total_cnt) * 100)) if total_cnt > 0 else 0

            filter_title_parts = []
            if stakeholder_q:
                filter_title_parts.append(f"Stakeholder: @{stakeholder_q}")
            if project_q:
                filter_title_parts.append(f"Project: {project_q}")
            if layer_q:
                filter_title_parts.append(f"Layer: {layer_q}")
            if free_q:
                filter_title_parts.append(f"Search: {free_q}")
            filter_label = " | ".join(filter_title_parts) if filter_title_parts else "All Business Tasks & Discussions"

            wa_filter_lines = [f"📋 *800Retail Action Dossier ({filter_label} — {today_str})*"]
            for idx, it in enumerate(pending_items, 1):
                p_str = f"[{it['eng_code']} {it['client_name']}] " if it["eng_code"] else ""
                d_str = f" (Due: {it['due_date']})" if it["due_date"] else ""
                wa_filter_lines.append(f"{idx}. #{it['id']} @{it['stk_name']}: {p_str}{it['content']}{d_str}")
            wa_filter_text = "\n".join(wa_filter_lines)

            proj_context_strip = ""
            if project_q:
                p_match = conn.execute("SELECT * FROM engagements WHERE UPPER(code) = UPPER(?)", (project_q.strip(),)).fetchone()
                if p_match:
                    p_code_esc = html.escape(p_match["code"])
                    p_folder_btn = (
                        f"<a href='{html.escape(p_match['drive_folder_url'])}' target='_blank' rel='noopener' class='pill active'>📁 Open Drive Folder</a>"
                        if p_match["drive_folder_url"] else
                        f"<form method='POST' action='/api/project-drive-folder' style='display:inline;margin:0;'>"
                        f"<input type='hidden' name='token' value='{tok}'><input type='hidden' name='code' value='{p_code_esc}'>"
                        f"<input type='hidden' name='return_tab' value='retrieval'><input type='hidden' name='project_q' value='{p_code_esc}'>"
                        f"<button type='submit' class='btn-sm'>📁 Ensure Drive Folder</button></form>"
                    )
                    p_moms = get_meeting_minutes(engagement_id=p_match["id"], limit=6)
                    p_atts = list_drive_attachments(engagement_id=p_match["id"], limit=8)
                    p_moms_li = "".join([
                        f"<div style='font-size:.79rem;padding:.28rem 0;border-bottom:1px solid #1E2D4A;'>"
                        f"<b>MOM-#{m['id']}</b> <span class='badge'>{html.escape(m.get('gpac_activity_id') or 'No ACT')}</span> "
                        f"({html.escape(m.get('meeting_date') or '')}): {html.escape((m.get('summary_md') or '')[:140])}"
                        f"{(' — <a href=\"' + html.escape(m['drive_doc_url']) + '\" target=\"_blank\" style=\"color:#00E5A0;\">📄 Doc</a>') if m.get('drive_doc_url') else ''}"
                        f"</div>"
                        for m in p_moms
                    ]) or "<div style='font-size:.78rem;color:#94A3B8;'>No linked MOMs yet.</div>"
                    p_atts_li = "".join([
                        f"<div style='font-size:.79rem;padding:.28rem 0;border-bottom:1px solid #1E2D4A;'>"
                        f"<span class='badge'>{html.escape(a.get('category') or 'General')}</span> "
                        f"<a href='{html.escape(a['drive_url'])}' target='_blank' rel='noopener' style='color:#00E5A0;font-weight:600;'>📎 {html.escape(a['file_name'])}</a>"
                        f"{(' <small style=\"color:#94A3B8;\">[' + html.escape(a['gpac_activity_id']) + ']</small>') if a.get('gpac_activity_id') else ''}"
                        f"</div>"
                        for a in p_atts
                    ]) or "<div style='font-size:.78rem;color:#94A3B8;'>No Drive links attached yet.</div>"
                    drv_cat_opts_360 = "".join([f"<option value='{html.escape(c)}'>{html.escape(c)}</option>" for c in DRIVE_ATTACHMENT_CATEGORIES])

                    proj_context_strip = f"""
                    <div style="margin-top:.65rem;padding:.75rem .9rem;background:#111A2E;border:1px solid #38BDF8;border-radius:8px;">
                      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:.5rem;">
                        <div>
                          <strong style="color:#00E5A0;font-size:.95rem;">🏗️ {p_code_esc} — {html.escape(p_match['client_name'])} ({html.escape(p_match['title'])})</strong><br>
                          <small style="color:#CBD5E1;">Domain: <b>{p_match['domain']}</b> | Stage: <b>{p_match['sales_stage']}</b> [GPAC: {p_match['gpac_stage']}] | Phase: <b>{p_match['project_phase'] or 'Pipeline'}</b></small>
                        </div>
                        <div style="text-align:right;">
                          <span style="font-size:1.05rem;font-weight:800;color:#F8FAFC;">AED {float(p_match['quoted_price'] or 0):,.0f}</span><br>
                          <small style="color:#94A3B8;">Tech: {p_match['tech_drawing_status']} | Sample: {p_match['sample_status']}</small>
                          <div style="margin-top:.3rem;">{p_folder_btn}</div>
                        </div>
                      </div>
                      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:.75rem;margin-top:.65rem;padding-top:.6rem;border-top:1px solid #162238;">
                        <div>
                          <strong style="color:#CBD5E1;font-size:.82rem;">📝 Project MOMs ({len(p_moms)})</strong>
                          {p_moms_li}
                          <details style="margin-top:.35rem;">
                            <summary style="cursor:pointer;color:#00E5A0;font-size:.76rem;font-weight:600;">+ Log MOM Linked to GPAC</summary>
                            <form method="POST" action="/api/mom-create" style="display:flex;flex-direction:column;gap:.3rem;margin-top:.35rem;">
                              <input type="hidden" name="token" value="{tok}">
                              <input type="hidden" name="engagement_code" value="{p_code_esc}">
                              <input type="hidden" name="client_name" value="{html.escape(p_match['client_name'])}">
                              <input type="hidden" name="return_tab" value="retrieval">
                              <input type="hidden" name="project_q" value="{p_code_esc}">
                              <input type="text" name="gpac_activity_id" placeholder="Existing ACT-xxx (or leave blank to auto-log)">
                              <input type="text" name="summary_md" placeholder="MOM summary..." required>
                              <input type="text" name="decisions_md" placeholder="Key decisions (optional)">
                              <input type="url" name="drive_doc_url" placeholder="Google Doc URL (optional)">
                              <button type="submit" class="btn-sm">Save MOM</button>
                            </form>
                          </details>
                        </div>
                        <div>
                          <strong style="color:#CBD5E1;font-size:.82rem;">📎 Drive Links ({len(p_atts)} — Metadata Only)</strong>
                          {p_atts_li}
                          <details style="margin-top:.35rem;">
                            <summary style="cursor:pointer;color:#00E5A0;font-size:.76rem;font-weight:600;">+ Attach Google Drive Link</summary>
                            <form method="POST" action="/api/drive-attach" style="display:flex;flex-direction:column;gap:.3rem;margin-top:.35rem;">
                              <input type="hidden" name="token" value="{tok}">
                              <input type="hidden" name="engagement_code" value="{p_code_esc}">
                              <input type="hidden" name="return_tab" value="retrieval">
                              <input type="hidden" name="project_q" value="{p_code_esc}">
                              <input type="text" name="file_name" placeholder="File / Photo Name" required>
                              <input type="url" name="drive_url" placeholder="https://drive.google.com/..." required>
                              <select name="category">{drv_cat_opts_360}</select>
                              <button type="submit" class="btn-sm">Attach Drive Link</button>
                            </form>
                          </details>
                        </div>
                      </div>
                    </div>"""

            task_cards_list = []
            for it in ret_items:
                is_done = it["status"] == "Completed"
                due_val = it["due_date"] or ""
                c_upper = (it["content"] or "").upper()
                is_urgent_flag = ("URGENT" in c_upper or "NOON DEADLINE" in c_upper)
                if is_done:
                    border_col = "#263552"
                    urg_badge = "<span class='badge' style='background:#1E293B;color:#94A3B8;'>✅ Completed</span>"
                    card_opacity = "opacity:0.65;"
                elif is_urgent_flag:
                    border_col = "#FF5E1A"
                    urg_badge = f"<span class='badge' style='background:#FF5E1A;color:#0B1220;font-weight:800;'>🔥 URGENT ({due_val or 'Today'})</span>"
                    card_opacity = ""
                elif due_val and due_val < today_str:
                    border_col = "#EF4444"
                    urg_badge = f"<span class='badge' style='background:#EF4444;color:#F8FAFC;font-weight:700;'>🔥 Overdue ({due_val})</span>"
                    card_opacity = ""
                elif due_val == today_str:
                    border_col = "#00E5A0"
                    urg_badge = f"<span class='badge' style='background:#00E5A0;color:#0B1220;font-weight:800;'>⚡ Today ({due_val})</span>"
                    card_opacity = ""
                elif due_val:
                    border_col = "#38BDF8"
                    urg_badge = f"<span class='badge'>🗓️ Due: {due_val}</span>"
                    card_opacity = ""
                else:
                    border_col = "#263552"
                    urg_badge = "<span class='badge'>Open</span>"
                    card_opacity = ""

                strike = "text-decoration:line-through;color:#94A3B8;" if is_done else "color:#F8FAFC;"
                safe_c = html.escape(it["content"] or "")
                btn_lbl = "↺ Reopen" if is_done else "✓ Complete"
                proj_pill = (
                    f"<a href='/?tab=retrieval&project_q={html.escape(it['eng_code'])}&token={tok}' class='pill active'>"
                    f"🏗️ {html.escape(it['eng_code'])} — {html.escape(it['client_name'] or '')}</a>"
                ) if it["eng_code"] else "<span class='pill'>General</span>"

                gcal_status = it["gcal_sync_status"] or ""
                gcal_badge = f"<span class='badge' title='{html.escape(it['gcal_event_id'] or '')}'>📅 {html.escape(gcal_status)}</span>" if gcal_status else ""
                gcal_sync_btn = (
                    f"<form method='POST' action='/api/calendar-sync-gcal' style='margin:0;'>"
                    f"<input type='hidden' name='token' value='{tok}'><input type='hidden' name='item_id' value='{it['id']}'>"
                    f"<input type='hidden' name='return_tab' value='retrieval'><input type='hidden' name='project_q' value='{html.escape(project_q)}'>"
                    f"<button type='submit' class='btn-sm' style='padding:.2rem .45rem;font-size:.72rem;'>🔄 GCal</button></form>"
                ) if due_val else ""

                task_cards_list.append(f"""
                <div class="task-card" style="border-left:5px solid {border_col};{card_opacity}">
                  <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:.5rem;margin-bottom:.45rem;flex-wrap:wrap;">
                    <div style="display:flex;gap:.35rem;align-items:center;flex-wrap:wrap;">
                      <button type="button" class="btn-sm" onclick="ajaxToggleItem({it['id']}, this)">{btn_lbl}</button>
                      <b>#{it['id']}</b>
                      <span class="badge">{it['tag']}</span>
                      {urg_badge}
                      {gcal_badge}
                    </div>
                    <div style="display:flex;gap:.35rem;align-items:center;">
                      <a href="/?tab=retrieval&stakeholder_q={urllib.parse.quote(it['stk_name'])}&token={tok}" class="pill">👤 @{html.escape(it['stk_name'])} [{it['target_layer'] or 'Management'}]</a>
                      {proj_pill}
                    </div>
                  </div>
                  <div id="item-text-{it['id']}" style="font-size:.93rem;line-height:1.45;margin-bottom:.45rem;{strike}">{safe_c}</div>
                  <div style="display:flex;justify-content:space-between;align-items:center;border-top:1px solid #162238;padding-top:.35rem;gap:.4rem;flex-wrap:wrap;">
                    <details>
                      <summary style="cursor:pointer;color:#00E5A0;font-size:.76rem;font-weight:600;">✏️ Edit Task / Reassign</summary>
                      <form method="POST" action="/api/item-edit" style="display:flex;gap:.35rem;flex-wrap:wrap;margin-top:.35rem;">
                        <input type="hidden" name="token" value="{tok}">
                        <input type="hidden" name="item_id" value="{it['id']}">
                        <input type="hidden" name="stakeholder_q" value="{html.escape(stakeholder_q)}">
                        <input type="hidden" name="project_q" value="{html.escape(project_q)}">
                        <input type="hidden" name="layer_q" value="{html.escape(layer_q)}">
                        <input type="text" name="content" value="{safe_c}" style="min-width:220px;flex:1;" required>
                        <input type="text" name="stakeholder_name" list="stk-datalist" value="{html.escape(it['stk_name'])}" style="width:120px;">
                        <input type="date" name="due_date" value="{due_val}">
                        <button type="submit" class="btn-sm">Save</button>
                      </form>
                    </details>
                    <div style="display:flex;gap:.3rem;align-items:center;">
                      {gcal_sync_btn}
                      <form method="POST" action="/api/item-delete" style="margin:0;">
                        <input type="hidden" name="token" value="{tok}">
                        <input type="hidden" name="item_id" value="{it['id']}">
                        <input type="hidden" name="stakeholder_q" value="{html.escape(stakeholder_q)}">
                        <input type="hidden" name="project_q" value="{html.escape(project_q)}">
                        <input type="hidden" name="layer_q" value="{html.escape(layer_q)}">
                        <button type="submit" class="btn-sm" style="background:#991B1B;padding:.2rem .5rem;font-size:.72rem;">✕ Delete</button>
                      </form>
                    </div>
                  </div>
                </div>""")

            cards_grid_html = "".join(task_cards_list) or "<div class='card'><p style='margin:0;color:#CBD5E1;'>No matching tasks found for this filter.</p></div>"

            body_html = f"""
            <datalist id="stk-datalist">{stk_datalist_opts}</datalist>
            <div class="card">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:.5rem;margin-bottom:.65rem;">
                <h3 style="margin:0;color:#00E5A0;">🔍 Searchable Stakeholder & Project Dossier</h3>
                <div style="display:flex;gap:.4rem;flex-wrap:wrap;">
                  <a href="/api/export-agenda?token={tok}" class="btn-gpac">⬇ Export Agenda (.TXT)</a>
                  <a href="/?tab=retrieval&show_reminders=1&token={tok}" class="btn-agenda">📲 All Morning WhatsApp Cards</a>
                  <a href="/?tab=retrieval&token={tok}" class="btn-secondary" style="text-decoration:none;">↺ Reset Filter</a>
                </div>
              </div>
              <form method="GET" action="/" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(185px,1fr));gap:.55rem;">
                <input type="hidden" name="tab" value="retrieval"><input type="hidden" name="token" value="{tok}">
                <input type="text" name="stakeholder_q" list="stk-datalist" value="{html.escape(stakeholder_q)}"
                  placeholder="👤 Type Stakeholder Name..." onchange="this.form.submit()">
                <select name="project_q" onchange="this.form.submit()">{proj_opts}</select>
                <select name="layer_q" onchange="this.form.submit()">{lyr_opts}</select>
                <input type="text" name="free_q" value="{html.escape(free_q)}" placeholder="🔎 Keyword Search...">
                <button type="submit" class="btn-exec">🔍 Apply Filter</button>
              </form>
              <div class="chip-strip">
                <a href="/?tab=retrieval&token={tok}" class="pill {'active' if not (stakeholder_q or project_q or layer_q or free_q) else ''}">All ({counts['tasks']})</a>
                <a href="/?tab=retrieval&free_q=DUE_TODAY&token={tok}" class="pill {'active' if free_q.upper()=='DUE_TODAY' else ''}" style="border-color:#FF5E1A;">🔥 Due Today / Urgent</a>
                {quick_chips_html}
              </div>
            </div>
            {reminders_block_html}
            <div class="card" style="border-color:#38BDF8;">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:.6rem;">
                <div>
                  <h4 style="margin:0;color:#00E5A0;">🎯 {html.escape(filter_label)}</h4>
                  <small style="color:#CBD5E1;">Showing <b>{len(pending_items)} Pending</b> ({overdue_cnt} Overdue, {due_today_cnt} Due Today) & <b>{done_cnt} Completed</b> ({pct_done}% Completion Rate)</small>
                </div>
                <div style="display:flex;gap:.4rem;align-items:center;">
                  <textarea id="filtered-wa-box" style="display:none;">{html.escape(wa_filter_text)}</textarea>
                  <button type="button" class="btn-sm" onclick="navigator.clipboard.writeText(document.getElementById('filtered-wa-box').value);this.innerText='✅ Copied Filtered List!';">📋 Copy Filtered WhatsApp List</button>
                </div>
              </div>
              <div style="width:100%;height:7px;background:#111A2E;border-radius:99px;margin-top:.55rem;overflow:hidden;">
                <div style="width:{pct_done}%;height:100%;background:#38BDF8;"></div>
              </div>
              {proj_context_strip}
            </div>
            <div class="task-grid">{cards_grid_html}</div>"""

        # =====================================================================
        # TAB 3: SALES PIPELINE (WITH DELETE & DEDUPLICATE)
        # =====================================================================
        elif tab == "sales":
            leads = conn.execute("SELECT * FROM engagements WHERE domain = 'SALES_PIPELINE' ORDER BY code ASC").fetchall()
            stg_opts = "".join([f"<option value='{s}'>{s}</option>" for s in SALES_STAGES])
            rows_list = []
            for ld in leads:
                code_esc = html.escape(ld["code"])
                cli_esc = html.escape(ld["client_name"])
                title_esc = html.escape(ld["title"])
                row_stg_opts = "".join([f"<option value='{s}' {'selected' if ld['sales_stage']==s else ''}>{s}</option>" for s in SALES_STAGES])
                mob_btn = (
                    f'<form method="POST" action="/api/pipeline-mobilize" style="margin:0;">'
                    f'<input type="hidden" name="token" value="{tok}">'
                    f'<input type="hidden" name="code" value="{code_esc}">'
                    f'<button type="submit" class="btn-sm" style="background:#263552;" title="Promote to Active Projects (Tab 4)">🚀 Mobilize</button></form>'
                )
                del_btn = (
                    f'<form method="POST" action="/api/opportunity-delete" style="margin:0;" onsubmit="return confirm(\'Delete opportunity {code_esc}?\');">'
                    f'<input type="hidden" name="token" value="{tok}">'
                    f'<input type="hidden" name="code" value="{code_esc}">'
                    f'<input type="hidden" name="return_tab" value="sales">'
                    f'<button type="submit" class="btn-sm" style="background:#991B1B;" title="Delete mistaken entry">🗑️</button></form>'
                )

                rows_list.append(f"""<tr>
                  <td><b>{code_esc}</b></td>
                  <td><b>{cli_esc}</b><br><small>{title_esc}</small></td>
                  <td colspan="2">
                    <form method="POST" action="/api/pipeline-stage-update" style="display:flex;gap:.35rem;flex-wrap:wrap;align-items:center;margin:0;">
                      <input type="hidden" name="token" value="{tok}">
                      <input type="hidden" name="code" value="{code_esc}">
                      <select name="sales_stage">{row_stg_opts}</select>
                      <input type="number" step="any" name="quoted_price" value="{ld['quoted_price'] or 0}" style="width:110px;">
                      <button type="submit" class="btn-sm">💾 Save Stage / Value</button>
                    </form>
                  </td>
                  <td style="display:flex;gap:.35rem;flex-wrap:wrap;align-items:center;">
                    <a href="/?tab=retrieval&project_q={code_esc}&token={tok}" class="pill active">🔍 Dossier</a>
                    {mob_btn}
                    {del_btn}
                  </td>
                </tr>""")
            rows_html = "".join(rows_list)

            body_html = f"""
            <div class="card">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:.5rem;margin-bottom:.6rem;">
                <h3 style="margin:0;color:#00E5A0;">➕ Add Opportunity to Sales Pipeline (Double-Entry Guard Active)</h3>
                <form method="POST" action="/api/opportunity-deduplicate" style="margin:0;">
                  <input type="hidden" name="token" value="{tok}"><input type="hidden" name="return_tab" value="sales">
                  <button type="submit" class="btn-secondary">🔄 Merge & Remove Duplicate Entries</button>
                </form>
              </div>
              <form method="POST" action="/api/pipeline-upsert" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));gap:.5rem;">
                <input type="hidden" name="token" value="{tok}"><input type="text" name="code" value="AUTO">
                <input type="text" name="client_name" placeholder="Client Name" required>
                <input type="text" name="title" placeholder="Project Title" required>
                <select name="sales_stage">{stg_opts}</select>
                <input type="number" step="any" name="quoted_price" placeholder="Value (AED)">
                <button type="submit" class="btn-exec">Save Opportunity</button>
              </form>
            </div>
            <div class="card">
              <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:.5rem;">
                <h4 style="margin:0;color:#00E5A0;">📊 Active Sales Pipeline ({len(leads)} Opportunities)</h4>
                <small style="color:#CBD5E1;">💡 Deals stay in Pipeline until 'Converted to Project' or clicking 🚀 Mobilize.</small>
              </div>
              <div class="table-wrap"><table class="resp-table"><thead><tr><th>Code</th><th>Client & Project</th><th>Pipeline Stage</th><th>Quoted Value (AED)</th><th>Actions</th></tr></thead><tbody>{rows_html or '<tr><td colspan="5">No opportunities in pipeline.</td></tr>'}</tbody></table></div>
            </div>"""

        # =====================================================================
        # TAB 4: ACTIVE PROJECTS (WITH DRIVE FOLDERS, DRIVE LINKS & RETURN TO PIPELINE)
        # =====================================================================
        elif tab == "projects":
            projs = conn.execute("SELECT * FROM engagements WHERE domain = 'ACTIVE_PROJECT' ORDER BY updated_at DESC").fetchall()
            drv_cat_opts = "".join([f"<option value='{html.escape(c)}'>{html.escape(c)}</option>" for c in DRIVE_ATTACHMENT_CATEGORIES])
            rows_html = ""
            for p in projs:
                code_esc = html.escape(p["code"])
                ph_opts = "".join([f"<option value='{ph}' {'selected' if p['project_phase']==ph else ''}>{ph}</option>" for ph in PROJECT_PHASES])
                td_opts = "".join([f"<option value='{st}' {'selected' if p['tech_drawing_status']==st else ''}>{st}</option>" for st in PARALLEL_STATUSES])
                sm_opts = "".join([f"<option value='{st}' {'selected' if p['sample_status']==st else ''}>{st}</option>" for st in PARALLEL_STATUSES])
                adv_chk = "checked" if p["advance_collected"] else ""
                prog_chk = "checked" if p["progress_payment_collected"] else ""
                fin_chk = "checked" if p["final_payment_collected"] else ""
                drv_open_pill = (
                    f"<a href='{html.escape(p['drive_folder_url'])}' target='_blank' rel='noopener' class='pill active'>📁 Open Drive</a>"
                    if p["drive_folder_url"] else ""
                )
                rows_html += f"""
                <tr>
                  <td>
                    <b>{code_esc}</b><br><small>{html.escape(p['client_name'])} — {html.escape(p['title'])}</small>
                    <div style="display:flex;gap:.3rem;margin-top:.35rem;flex-wrap:wrap;">
                      <a href="/?tab=retrieval&project_q={code_esc}&token={tok}" class="pill active">🔍 Dossier</a>
                      {drv_open_pill}
                      <form method="POST" action="/api/project-return-to-pipeline" style="margin:0;">
                        <input type="hidden" name="token" value="{tok}">
                        <input type="hidden" name="code" value="{code_esc}">
                        <input type="hidden" name="return_stage" value="Quotation & Negotiation">
                        <button type="submit" class="btn-sm" style="background:#FF5E1A;font-size:.72rem;padding:.22rem .5rem;">↩️ Return to Pipeline</button>
                      </form>
                      <form method="POST" action="/api/opportunity-delete" style="margin:0;" onsubmit="return confirm('Delete {code_esc}?');">
                        <input type="hidden" name="token" value="{tok}">
                        <input type="hidden" name="code" value="{code_esc}">
                        <input type="hidden" name="return_tab" value="projects">
                        <button type="submit" class="btn-sm" style="background:#991B1B;font-size:.72rem;padding:.22rem .5rem;">🗑️</button>
                      </form>
                    </div>
                    <details style="margin-top:.35rem;">
                      <summary style="cursor:pointer;color:#00E5A0;font-size:.75rem;font-weight:600;">📁 Drive Folder ({html.escape(p['drive_folder_id'] or 'Not linked')})</summary>
                      <form method="POST" action="/api/project-drive-folder" style="display:flex;gap:.3rem;flex-wrap:wrap;margin-top:.3rem;">
                        <input type="hidden" name="token" value="{tok}">
                        <input type="hidden" name="code" value="{code_esc}">
                        <input type="hidden" name="return_tab" value="projects">
                        <input type="url" name="drive_folder_url" value="{html.escape(p['drive_folder_url'] or '')}" placeholder="Paste Google Drive folder URL (or leave blank to format/ensure)" style="flex:1;min-width:190px;">
                        <button type="submit" class="btn-sm">Save / Ensure</button>
                      </form>
                    </details>
                  </td>
                  <td colspan="6">
                    <form method="POST" action="/api/project-update" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:.4rem;align-items:center;margin:0;">
                      <input type="hidden" name="token" value="{tok}">
                      <input type="hidden" name="code" value="{code_esc}">
                      <select name="project_phase">{ph_opts}</select>
                      <select name="tech_drawing_status">{td_opts}</select>
                      <select name="sample_status">{sm_opts}</select>
                      <input type="number" step="any" name="quoted_price" value="{p['quoted_price'] or 0}">
                      <div style="font-size:.78rem;">
                        <label><input type="checkbox" name="adv" value="1" {adv_chk}> Adv</label>
                        <label><input type="checkbox" name="prog" value="1" {prog_chk}> Prog</label>
                        <label><input type="checkbox" name="fin" value="1" {fin_chk}> Fin</label>
                      </div>
                      <button type="submit" class="btn-sm">💾 Save Project</button>
                    </form>
                  </td>
                </tr>"""

            recent_drive_atts = list_drive_attachments(limit=25)
            drive_att_rows = "".join([
                f"<tr><td><b>DRV-#{a['id']}</b></td><td><span class='badge'>{html.escape(a.get('category') or 'General')}</span></td>"
                f"<td><a href='{html.escape(a['drive_url'])}' target='_blank' rel='noopener' style='color:#00E5A0;font-weight:700;'>📎 {html.escape(a['file_name'])}</a></td>"
                f"<td>{html.escape(a.get('engagement_code') or 'General')}</td>"
                f"<td>{html.escape(a.get('gpac_activity_id') or '—')}</td>"
                f"<td><code>{html.escape(a.get('drive_file_id') or '—')}</code></td></tr>"
                for a in recent_drive_atts
            ]) or "<tr><td colspan='6'>No Drive links attached yet.</td></tr>"

            body_html = f"""
            <div class="card"><h3>🏗️ Active Projects ({len(projs)} Mobilized)</h3>
              <div class="table-wrap"><table class="resp-table"><thead><tr><th>Project, Drive Folder & Pipeline Return</th><th>Macro Phase / Tech Drawing / Samples / Value (AED) / Payments / Save</th></tr></thead>
              <tbody>{rows_html or '<tr><td colspan="2">No active projects yet. Click 🚀 Mobilize on any deal in Tab 3.</td></tr>'}</tbody></table></div>
            </div>
            <div class="card">
              <h4 style="margin:0 0 .55rem 0;color:#00E5A0;">📎 Attach Google Drive File / Photo Link (Metadata Only — Zero Binary Blobs)</h4>
              <form method="POST" action="/api/drive-attach" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:.5rem;margin-bottom:.85rem;">
                <input type="hidden" name="token" value="{tok}">
                <input type="hidden" name="return_tab" value="projects">
                <select name="engagement_code">{opp_options}</select>
                <select name="category">{drv_cat_opts}</select>
                <input type="text" name="file_name" placeholder="File / Photo Name" required>
                <input type="url" name="drive_url" placeholder="https://drive.google.com/..." required>
                <input type="text" name="gpac_activity_id" placeholder="GPAC ACT-xxx (optional)">
                <input type="text" name="notes" placeholder="Notes (optional)">
                <button type="submit" class="btn-exec">+ Link Drive File</button>
              </form>
              <div class="table-wrap"><table class="resp-table"><thead><tr><th>ID</th><th>Category</th><th>File Link</th><th>Project</th><th>GPAC ACT</th><th>Drive File ID</th></tr></thead>
              <tbody>{drive_att_rows}</tbody></table></div>
            </div>"""

        # =====================================================================
        # TAB 5: PASSCODE-GATED PERSONAL VAULT (TASKS + PERSONAL NOTES/IDEAS)
        # =====================================================================
        elif tab == "personal":
            if not personal_unlocked:
                body_html = f"""
                <div class="card" style="max-width:440px;margin:1.5rem auto;border-color:#38BDF8;">
                  <h3 style="margin:0 0 .5rem 0;color:#00E5A0;">🔒 Personal Vault Locked</h3>
                  <p style="margin:0 0 .9rem 0;color:#CBD5E1;font-size:.86rem;">
                    Enter your Personal Passcode to view Personal Tasks and Personal Notes/Ideas.
                    Personal records are strictly isolated from GPAC exports and Executive Agendas.
                  </p>
                  <form method="POST" action="/api/personal-unlock" style="display:flex;gap:.5rem;flex-wrap:wrap;">
                    <input type="hidden" name="token" value="{tok}">
                    <input type="password" name="passcode" placeholder="Enter Personal Passcode..." required autofocus style="flex:1;">
                    <button type="submit" class="btn-exec">🔓 Unlock Vault</button>
                  </form>
                </div>"""
            else:
                p_items = conn.execute("SELECT * FROM items WHERE is_personal = 1 ORDER BY id DESC").fetchall()
                p_notes = conn.execute("SELECT * FROM notes_ideas WHERE is_personal = 1 ORDER BY updated_at DESC, id DESC LIMIT 100").fetchall()
                p_list = []
                for pit in p_items:
                    p_done = pit["status"] == "Completed"
                    p_btn = "↺" if p_done else "✓"
                    p_style = "text-decoration:line-through;color:#94A3B8;" if p_done else ""
                    p_sync_badge = f"<span class='badge'>{html.escape(pit['gcal_sync_status'])}</span>" if pit["gcal_sync_status"] else ""
                    p_sync_btn = (
                        f"<form method='POST' action='/api/calendar-sync-gcal' style='display:inline;margin:0;'>"
                        f"<input type='hidden' name='token' value='{tok}'><input type='hidden' name='item_id' value='{pit['id']}'>"
                        f"<input type='hidden' name='return_tab' value='personal'>"
                        f"<button type='submit' class='btn-sm' style='padding:.2rem .45rem;font-size:.72rem;'>🔄 GCal</button></form>"
                    ) if pit["due_date"] else ""
                    p_list.append(f"""<tr>
                      <td><button type="button" class="btn-sm" onclick="ajaxToggleItem({pit['id']}, this)">{p_btn}</button></td>
                      <td>#{pit['id']}</td>
                      <td id="item-text-{pit['id']}" style="{p_style}">{html.escape(pit['content'])} {p_sync_badge}</td>
                      <td>{pit['due_date'] or '—'} {p_sync_btn}</td>
                      <td><form method="POST" action="/api/item-delete" style="margin:0;"><input type="hidden" name="token" value="{tok}"><input type="hidden" name="item_id" value="{pit['id']}"><input type="hidden" name="tab" value="personal"><button type="submit" class="btn-sm" style="background:#991B1B;">✕</button></form></td>
                    </tr>""")
                rows_html = "".join(p_list)

                p_note_rows = "".join([
                    f"""<tr>
                      <td><b>NOTE-#{pn['id']}</b></td>
                      <td><span class="badge">{html.escape(pn['category'] or 'Personal')}</span></td>
                      <td><b>{html.escape(pn['title'])}</b><br><small style="color:#CBD5E1;white-space:pre-wrap;">{html.escape(pn['body_md'] or '')}</small></td>
                      <td><small>{html.escape(pn['tags'] or '—')}</small></td>
                      <td><form method="POST" action="/api/note-delete" style="margin:0;"><input type="hidden" name="token" value="{tok}"><input type="hidden" name="note_id" value="{pn['id']}"><input type="hidden" name="return_tab" value="personal"><button type="submit" class="btn-sm" style="background:#991B1B;">✕</button></form></td>
                    </tr>"""
                    for pn in p_notes
                ]) or "<tr><td colspan='5'>No personal notes or ideas yet.</td></tr>"

                p_cat_opts = "".join([f"<option value='{html.escape(c)}' {'selected' if c=='Personal' else ''}>{html.escape(c)}</option>" for c in NOTE_CATEGORIES])

                body_html = f"""
                <div class="card">
                  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:.5rem;margin-bottom:.75rem;">
                    <h3 style="margin:0;color:#00E5A0;">🔓 Personal Vault — Tasks & Notes (Strictly Isolated from GPAC & Agendas)</h3>
                    <form method="POST" action="/api/personal-lock" style="margin:0;">
                      <input type="hidden" name="token" value="{tok}">
                      <button type="submit" class="btn-sm" style="background:#991B1B;">🔒 Lock Personal Vault</button>
                    </form>
                  </div>
                  <form method="POST" action="/api/personal-add" style="display:flex;gap:.5rem;flex-wrap:wrap;margin-bottom:1rem;">
                    <input type="hidden" name="token" value="{tok}"><input type="text" name="content" placeholder="Personal task..." required style="flex:1;"><input type="date" name="due_date"><button type="submit" class="btn-exec">+ Add Task</button>
                  </form>
                  <div class="table-wrap"><table class="resp-table"><thead><tr><th>Done</th><th>ID</th><th>Task</th><th>Due / GCal</th><th>Del</th></tr></thead><tbody>{rows_html or '<tr><td colspan="5">None</td></tr>'}</tbody></table></div>
                </div>
                <div class="card">
                  <h4 style="margin:0 0 .55rem 0;color:#00E5A0;">💡 Personal Notes & Ideas ({len(p_notes)})</h4>
                  <form method="POST" action="/api/note-add" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:.5rem;margin-bottom:.85rem;">
                    <input type="hidden" name="token" value="{tok}">
                    <input type="hidden" name="is_personal" value="1">
                    <input type="hidden" name="return_tab" value="personal">
                    <input type="text" name="title" placeholder="Personal note or idea title..." required>
                    <select name="category">{p_cat_opts}</select>
                    <input type="text" name="tags" placeholder="Tags (comma-separated)">
                    <input type="text" name="body_md" placeholder="Details / brainstorm..." style="grid-column:1 / -1;">
                    <button type="submit" class="btn-exec">+ Save Personal Note</button>
                  </form>
                  <div class="table-wrap"><table class="resp-table"><thead><tr><th>ID</th><th>Category</th><th>Note / Idea</th><th>Tags</th><th>Del</th></tr></thead><tbody>{p_note_rows}</tbody></table></div>
                </div>"""

        # =====================================================================
        # TAB 6: CALENDAR, GOOGLE CALENDAR SYNC & GPAC-LINKED MOM REPOSITORY
        # =====================================================================
        elif tab == "calendar":
            appts = conn.execute("SELECT a.*, e.code AS eng_code FROM appointments a LEFT JOIN engagements e ON a.engagement_id = e.id ORDER BY a.appt_date ASC").fetchall()
            recent_acts_for_mom = conn.execute("SELECT activity_id, log_date, client, activity_type FROM gpac_activities ORDER BY activity_id DESC LIMIT 30").fetchall()
            act_opts = "<option value=''>-- Auto-log new GPAC Activity (ACT-xxx) --</option>" + "".join([
                f"<option value='{html.escape(a['activity_id'])}'>{html.escape(a['activity_id'])} — {html.escape(a['client'] or '')} ({html.escape(a['activity_type'] or '')}, {html.escape(a['log_date'] or '')})</option>"
                for a in recent_acts_for_mom
            ])
            drv_cat_opts_cal = "".join([f"<option value='{html.escape(c)}'>{html.escape(c)}</option>" for c in DRIVE_ATTACHMENT_CATEGORIES])

            mom_modal = ""
            if view_mom_id:
                mom_txt_esc = html.escape(format_shareable_mom(view_mom_id))
                mom_modal = f"""<div class="card" style="border:2px solid #38BDF8;">
                  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:.5rem;">
                    <h3 style="margin:0;color:#00E5A0;">📑 Shareable MOM (CAL-#{view_mom_id})</h3>
                    <div>
                      <button type="button" class="btn-sm" onclick="navigator.clipboard.writeText(document.getElementById('mom-box').innerText);this.innerText='✅ Copied!';">📋 Copy MOM</button>
                      <a href="/api/export-mom?appt_id={view_mom_id}&token={tok}" class="pill active">⬇ .TXT</a>
                      <a href="/api/export-ics?appt_id={view_mom_id}&token={tok}" class="pill">📅 .ICS</a>
                    </div>
                  </div>
                  <pre id="mom-box" class="codeblock">{mom_txt_esc}</pre>
                </div>"""

            cal_rows = ""
            for ap in appts:
                aid = ap["id"]
                safe_mom = html.escape(ap["mom_summary"] or "")
                mom_snip = f"<div style='margin-top:.3rem;padding:.45rem;background:#111A2E;border-radius:6px;font-size:.79rem;white-space:pre-wrap;'>{safe_mom[:280]}</div>" if safe_mom else ""
                gcal_st = ap["gcal_sync_status"] or "Not Synced"
                gcal_ev_title = f"Event ID: {ap['gcal_event_id']}" if ap["gcal_event_id"] else "Not yet pushed to Google Calendar"

                cal_rows += f"""
                <tr>
                  <td><b>CAL-#{aid}</b><br><span class="badge">{ap['status']}</span><br><span class="badge" style="margin-top:.2rem;" title="{html.escape(gcal_ev_title)}">GCal: {html.escape(gcal_st)}</span></td>
                  <td><b>{ap['appt_date']}</b><br><small>{html.escape(ap['appt_time'] or '10:00')} ({ap['appt_type']})</small></td>
                  <td>
                    <b>{html.escape(ap['client_name'])}</b> — {html.escape(ap['title'])}
                    {mom_snip}
                  </td>
                  <td>
                    <details style="margin-bottom:.35rem;">
                      <summary style="cursor:pointer;color:#00E5A0;font-size:.8rem;font-weight:700;">📝 Paste External Text MOM & Conclude</summary>
                      <form method="POST" action="/api/calendar-conclude" style="margin-top:.4rem;background:#111A2E;padding:.55rem;border-radius:6px;border:1px solid #263552;">
                        <input type="hidden" name="token" value="{tok}">
                        <input type="hidden" name="appt_id" value="{aid}">
                        <textarea name="mom_input" rows="4" style="width:100%;background:#0D1526;color:#F8FAFC;border:1px solid #263552;border-radius:6px;margin-bottom:.35rem;padding:.4rem;" placeholder="Paste text MOM generated from Gemini or notes here...&#10;Lines starting with 'ACTION: Ashwin to...' auto-allocate tasks.">{safe_mom}</textarea>
                        <label style="font-size:.75rem;display:block;margin-bottom:.35rem;"><input type="checkbox" name="auto_tasks" value="1" checked> 📋 Auto-allocate 9-layer tasks from MOM action lines</label>
                        <button type="submit" class="btn-sm">💾 Save Text MOM & Mark Done</button>
                      </form>
                    </details>
                    <details style="margin-bottom:.35rem;">
                      <summary style="cursor:pointer;color:#CBD5E1;font-size:.78rem;">⏳ Postpone</summary>
                      <form method="POST" action="/api/calendar-postpone" style="display:flex;gap:.3rem;flex-wrap:wrap;margin-top:.3rem;">
                        <input type="hidden" name="token" value="{tok}"><input type="hidden" name="appt_id" value="{aid}">
                        <input type="date" name="new_date" value="{ap['appt_date']}" required>
                        <input type="text" name="new_time" value="{html.escape(ap['appt_time'] or '10:00')}" style="width:70px;">
                        <button type="submit" class="btn-sm">Update Date</button>
                      </form>
                    </details>
                    <div style="display:flex;gap:.3rem;flex-wrap:wrap;align-items:center;">
                      <form method="POST" action="/api/calendar-sync-gcal" style="margin:0;">
                        <input type="hidden" name="token" value="{tok}">
                        <input type="hidden" name="appt_id" value="{aid}">
                        <input type="hidden" name="return_tab" value="calendar">
                        <button type="submit" class="btn-sm">🔄 Sync GCal</button>
                      </form>
                      <a href="/?tab=calendar&view_mom_id={aid}&token={tok}" class="pill active">📤 View MOM</a>
                      <a href="/api/export-ics?appt_id={aid}&token={tok}" class="pill">📅 .ICS</a>
                    </div>
                  </td>
                </tr>"""

            structured_moms = get_meeting_minutes(limit=25)
            mom_rows_html = ""
            for m in structured_moms:
                m_doc_link = (
                    f"<a href='{html.escape(m['drive_doc_url'])}' target='_blank' rel='noopener' class='pill active'>📄 Drive Doc</a>"
                    if m.get("drive_doc_url") else ""
                )
                m_dec_snip = f"<br><small style='color:#00E5A0;'>Decisions: {html.escape(m['decisions_md'][:160])}</small>" if m.get("decisions_md") else ""
                mom_rows_html += f"""<tr>
                  <td><b>MOM-#{m['id']}</b><br><span class="badge">{html.escape(m.get('gpac_activity_id') or 'Unlinked')}</span></td>
                  <td>{html.escape(m.get('meeting_date') or '')}<br><small>{html.escape(m.get('engagement_code') or 'General')}</small></td>
                  <td><b>{html.escape(m.get('client_name') or 'Unassigned')}</b><br><small style="white-space:pre-wrap;">{html.escape((m.get('summary_md') or '')[:220])}</small>{m_dec_snip}</td>
                  <td>
                    {m_doc_link}
                    <details style="margin-top:.3rem;">
                      <summary style="cursor:pointer;color:#00E5A0;font-size:.75rem;font-weight:600;">📎 Attach Drive Link</summary>
                      <form method="POST" action="/api/drive-attach" style="display:flex;flex-direction:column;gap:.28rem;margin-top:.3rem;">
                        <input type="hidden" name="token" value="{tok}">
                        <input type="hidden" name="mom_id" value="{m['id']}">
                        <input type="hidden" name="gpac_activity_id" value="{html.escape(m.get('gpac_activity_id') or '')}">
                        <input type="hidden" name="return_tab" value="calendar">
                        <input type="text" name="file_name" placeholder="File / Photo Name" required>
                        <input type="url" name="drive_url" placeholder="https://drive.google.com/..." required>
                        <select name="category">{drv_cat_opts_cal}</select>
                        <button type="submit" class="btn-sm">Attach</button>
                      </form>
                    </details>
                  </td>
                </tr>"""

            body_html = f"""
            {mom_modal}
            <div class="card"><h3>📅 Executive Calendar, Google Calendar Sync & Text MOM Repository</h3>
              <form method="POST" action="/api/calendar-book" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:.5rem;">
                <input type="hidden" name="token" value="{tok}">
                <select name="appt_type"><option value="Client Meeting">🤝 Client Meeting</option><option value="Site Visit">🏗️ Site Visit</option></select>
                <input type="date" name="appt_date" value="{today_str}" required>
                <input type="text" name="appt_time" value="10:00">
                <input type="text" name="client_name" placeholder="Client Name">
                <select name="engagement_code">{opp_options}</select>
                <input type="text" name="title" placeholder="Meeting Purpose" required>
                <button type="submit" class="btn-exec">+ Book & Sync GCal</button>
              </form>
            </div>
            <div class="card"><div class="table-wrap"><table class="resp-table"><thead><tr><th>ID & GCal</th><th>Date</th><th>Visit & Text MOM</th><th>MOM Entry, GCal Sync & ICS</th></tr></thead><tbody>{cal_rows or '<tr><td colspan="4">No appointments booked yet.</td></tr>'}</tbody></table></div></div>
            <div class="card">
              <h4 style="margin:0 0 .55rem 0;color:#00E5A0;">📝 Structured Meeting Minutes Linked to GPAC (`meeting_minutes`)</h4>
              <form method="POST" action="/api/mom-create" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:.5rem;margin-bottom:.85rem;">
                <input type="hidden" name="token" value="{tok}">
                <input type="hidden" name="return_tab" value="calendar">
                <select name="gpac_activity_id">{act_opts}</select>
                <select name="engagement_code">{opp_options}</select>
                <input type="text" name="client_name" placeholder="Client Name">
                <input type="date" name="meeting_date" value="{today_str}">
                <input type="text" name="attendees" placeholder="Attendees">
                <input type="url" name="drive_doc_url" placeholder="Google Doc URL (optional)">
                <input type="text" name="summary_md" placeholder="Meeting summary..." required style="grid-column:1 / -1;">
                <input type="text" name="decisions_md" placeholder="Key decisions (optional)">
                <input type="text" name="action_items" placeholder="Action items (semicolon-separated)">
                <button type="submit" class="btn-exec">+ Save Linked MOM</button>
              </form>
              <div class="table-wrap"><table class="resp-table"><thead><tr><th>MOM / GPAC</th><th>Date / Project</th><th>Client & Summary</th><th>Drive Links</th></tr></thead>
              <tbody>{mom_rows_html or '<tr><td colspan="4">No structured MOMs logged yet.</td></tr>'}</tbody></table></div>
            </div>"""

        # =====================================================================
        # TAB 7: GPAC WEEKLY DASHBOARD & EXPORT CENTER
        # =====================================================================
        elif tab == "gpac":
            stats = get_gpac_weekly_stats(week_start or None)
            eff_date = gpac_date or "ALL"
            bundle = generate_eod_bundle(eff_date)

            act_pills = "".join([
                f"<div style='background:#111A2E;border:1px solid #263552;border-radius:6px;padding:.45rem .7rem;display:flex;justify-content:space-between;align-items:center;'>"
                f"<span>{html.escape(atype)}</span><strong style='color:#00E5A0;font-size:1rem;'>{ stats['act_by_type'].get(atype, 0) }</strong></div>"
                for atype in GPAC_ACTIVITY_TYPES
                if stats["act_by_type"].get(atype, 0) > 0
            ]) or "<p style='margin:0;color:#94A3B8;font-size:.82rem;'>No field activities logged for this week range yet.</p>"

            pipe_stage_rows = "".join([
                f"<tr><td><b>{html.escape(ps['stage'])}</b></td><td>{ps['cnt']}</td><td>AED {float(ps['val_aed']):,.0f}</td><td>AED {float(ps['w_aed']):,.0f}</td></tr>"
                for ps in stats["pipe_stages"]
            ]) or "<tr><td colspan='4'>No pipeline records.</td></tr>"

            rec_act_rows = "".join([
                f"<tr><td><b>{a['activity_id']}</b></td><td>{a['log_date']}</td><td><b>{html.escape(a['client'])}</b></td><td><span class='badge'>{html.escape(a['activity_type'])}</span></td><td>{html.escape(a['purpose_result'])}</td></tr>"
                for a in stats["recent_acts"]
            ]) or "<tr><td colspan='5'>None</td></tr>"

            rec_col_rows = "".join([
                f"<tr><td><b>{c['collection_id']}</b></td><td>{c['followup_date']}</td><td><b>{html.escape(c['client'])}</b></td><td>AED {float(c['amount_due_aed'] or 0):,.0f}</td><td>AED {float(c['amount_received_aed'] or 0):,.0f}</td><td><span class='badge'>{c['status']}</span></td></tr>"
                for c in stats["recent_cols"]
            ]) or "<tr><td colspan='6'>None</td></tr>"

            body_html = f"""
            <div class="card">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:.5rem;margin-bottom:.75rem;">
                <div>
                  <h3 style="margin:0;color:#00E5A0;">📈 GPAC Weekly Performance Dashboard ({stats['week_start']} to {stats['week_end']})</h3>
                  <small style="color:#CBD5E1;">100% Isolated from Internal Tasks — Tracks Field Activities, Collections, Sales Actuals, Marketing & Pipeline</small>
                </div>
                <div style="display:flex;gap:.35rem;flex-wrap:wrap;">
                  <a href="/?tab=gpac&week_start={stats['prev_week_start']}&token={tok}" class="pill">◀ Prev Week</a>
                  <a href="/?tab=gpac&token={tok}" class="pill active">This Week</a>
                  <a href="/?tab=gpac&week_start={stats['next_week_start']}&token={tok}" class="pill">Next Week ▶</a>
                </div>
              </div>
              <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:.7rem;margin-bottom:.85rem;">
                <div style="background:#111A2E;border:1px solid #38BDF8;border-radius:8px;padding:.8rem;">
                  <small style="color:#94A3B8;">🗂️ ACTIVITIES (THIS WEEK)</small>
                  <div style="font-size:1.55rem;font-weight:800;color:#F8FAFC;margin:.2rem 0;">{stats['act_week_total']} <span style="font-size:.8rem;color:#CBD5E1;font-weight:400;">({stats['act_all_total']} Total)</span></div>
                  <small style="color:#00E5A0;">Quality Score: 100%</small>
                </div>
                <div style="background:#111A2E;border:1px solid #38BDF8;border-radius:8px;padding:.8rem;">
                  <small style="color:#94A3B8;">💰 COLLECTIONS (THIS WEEK)</small>
                  <div style="font-size:1.55rem;font-weight:800;color:#F8FAFC;margin:.2rem 0;">{stats['col_week_cnt']} Follow-ups</div>
                  <small style="color:#00E5A0;">Rcvd: AED {stats['col_week_rcvd']:,.0f} / Due: AED {stats['col_week_due']:,.0f}</small>
                </div>
                <div style="background:#111A2E;border:1px solid #38BDF8;border-radius:8px;padding:.8rem;">
                  <small style="color:#94A3B8;">🏆 SALES ACTUALS (THIS WEEK)</small>
                  <div style="font-size:1.55rem;font-weight:800;color:#F8FAFC;margin:.2rem 0;">{stats['ord_week_cnt']} Orders</div>
                  <small style="color:#00E5A0;">Booked: AED {stats['ord_week_val']:,.0f}</small>
                </div>
                <div style="background:#111A2E;border:1px solid #38BDF8;border-radius:8px;padding:.8rem;">
                  <small style="color:#94A3B8;">📣 MARKETING & NEW OPPS</small>
                  <div style="font-size:1.55rem;font-weight:800;color:#F8FAFC;margin:.2rem 0;">{stats['mkt_week_total']} Posts | {stats['pipe_week_new']} Opps</div>
                  <small style="color:#00E5A0;">Active B2B Reach</small>
                </div>
              </div>
              <h4 style="margin:0 0 .45rem 0;color:#CBD5E1;">🗂️ This Week's Activities Breakdown by Category</h4>
              <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:.45rem;">{act_pills}</div>
            </div>

            <div class="card">
              <h4 style="margin:0 0 .55rem 0;color:#00E5A0;">➕ Quick Manual GPAC Entry (Activities / Collection / Sales Actuals / Marketing)</h4>
              <form method="POST" action="/api/gpac-manual-log" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:.5rem;">
                <input type="hidden" name="token" value="{tok}">
                <input type="hidden" name="return_tab" value="gpac">
                <select name="target_tab">
                  <option value="Activities">🗂️ GPAC Activities</option>
                  <option value="Collection">💰 GPAC Collection</option>
                  <option value="Sales Actuals">🏆 GPAC Sales Actuals</option>
                  <option value="Marketing">📣 GPAC Marketing</option>
                </select>
                <input type="text" name="client_name" placeholder="Client Name" required>
                <select name="opportunity_id">{opp_options}</select>
                <input type="text" name="activity_or_type" placeholder="Sub-Type (Call / Site Visit)">
                <input type="number" step="any" name="amount_aed" placeholder="Amount / Due (AED)">
                <input type="number" step="any" name="amount_received_aed" placeholder="Collected (AED)">
                <input type="text" name="summary_or_result" placeholder="Purpose / Result Summary" required>
                <button type="submit" class="btn-exec">+ Log to GPAC</button>
              </form>
            </div>

            <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:1rem;">
              <div class="card">
                <h4 style="margin:0 0 .5rem 0;color:#00E5A0;">📊 GPAC Pipeline Value by Stage</h4>
                <div class="table-wrap"><table class="resp-table"><thead><tr><th>GPAC Stage</th><th>Count</th><th>Gross AED</th><th>Weighted AED</th></tr></thead><tbody>{pipe_stage_rows}</tbody></table></div>
              </div>
              <div class="card">
                <h4 style="margin:0 0 .5rem 0;color:#00E5A0;">💰 Latest GPAC Collection Logs</h4>
                <div class="table-wrap"><table class="resp-table"><thead><tr><th>ID</th><th>Date</th><th>Client</th><th>Due</th><th>Rcvd</th><th>Status</th></tr></thead><tbody>{rec_col_rows}</tbody></table></div>
              </div>
            </div>

            <div class="card">
              <h4 style="margin:0 0 .5rem 0;color:#00E5A0;">🗂️ Latest GPAC Field Activities</h4>
              <div class="table-wrap"><table class="resp-table"><thead><tr><th>ID</th><th>Date</th><th>Client</th><th>Category</th><th>Result</th></tr></thead><tbody>{rec_act_rows}</tbody></table></div>
            </div>

            <div class="card" style="border-color:#38BDF8;">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:.5rem;margin-bottom:.6rem;">
                <h3 style="margin:0;color:#00E5A0;">📦 GPAC 5-Tab Export Payload ({eff_date}) — Zero Task Leakage</h3>
                <div style="display:flex;gap:.35rem;flex-wrap:wrap;">
                  <button type="button" class="btn-sm" onclick="navigator.clipboard.writeText(document.getElementById('gpac-json-code').innerText);this.innerText='✅ Copied!';">📋 Copy JSON</button>
                  <a href="/?tab=gpac&gpac_date={today_str}&token={tok}" class="pill {'active' if eff_date==today_str else ''}">Today</a>
                  <a href="/?tab=gpac&gpac_date=ALL&token={tok}" class="pill {'active' if eff_date=='ALL' else ''}">All Rows</a>
                  <a href="/api/export-gpac-csv?table=pipeline&token={tok}" class="pill">⬇ Pipeline CSV</a>
                  <a href="/api/export-gpac-csv?table=activities&token={tok}" class="pill">⬇ Activities CSV</a>
                  <a href="/api/export-gpac-csv?table=collection&token={tok}" class="pill">⬇ Collection CSV</a>
                  <a href="/api/export-gpac-csv?table=actuals&token={tok}" class="pill">⬇ Actuals CSV</a>
                  <a href="/api/export-gpac-csv?table=marketing&token={tok}" class="pill">⬇ Marketing CSV</a>
                </div>
              </div>
              <pre id="gpac-json-code" class="codeblock">{html.escape(bundle['json_str'])}</pre>
            </div>"""

        # =====================================================================
        # TAB 8: WORK NOTES & IDEAS (STRICTLY is_personal = 0)
        # =====================================================================
        elif tab == "notes":
            w_notes = conn.execute("""
                SELECT n.*, e.code AS eng_code, e.client_name AS eng_client
                FROM notes_ideas n
                LEFT JOIN engagements e ON n.engagement_id = e.id
                WHERE n.is_personal = 0
                ORDER BY n.updated_at DESC, n.id DESC LIMIT 100
            """).fetchall()
            n_cat_opts = "".join([
                f"<option value='{html.escape(c)}'>{html.escape(c)}</option>"
                for c in NOTE_CATEGORIES if c != "Personal"
            ])
            n_rows = "".join([
                f"""<tr>
                  <td><b>NOTE-#{n['id']}</b><br><span class="badge">{html.escape(n['category'] or 'Note')}</span></td>
                  <td><b>{html.escape(n['title'])}</b><br><small style="color:#CBD5E1;white-space:pre-wrap;">{html.escape(n['body_md'] or '')}</small></td>
                  <td>{html.escape(n['eng_code'] or n['domain'] or 'WORK')}{(' — ' + html.escape(n['eng_client'])) if n['eng_client'] else ''}</td>
                  <td><small>{html.escape(n['tags'] or '—')}</small></td>
                  <td><form method="POST" action="/api/note-delete" style="margin:0;"><input type="hidden" name="token" value="{tok}"><input type="hidden" name="note_id" value="{n['id']}"><input type="hidden" name="return_tab" value="notes"><button type="submit" class="btn-sm" style="background:#991B1B;">✕</button></form></td>
                </tr>"""
                for n in w_notes
            ]) or "<tr><td colspan='5'>No work notes or ideas captured yet.</td></tr>"

            body_html = f"""
            <div class="card">
              <h3 style="margin:0 0 .6rem 0;color:#00E5A0;">💡 Work Notes, Ideas & Brainstorms (Isolated from GPAC & Personal Vault)</h3>
              <form method="POST" action="/api/note-add" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));gap:.5rem;">
                <input type="hidden" name="token" value="{tok}">
                <input type="hidden" name="is_personal" value="0">
                <input type="hidden" name="return_tab" value="notes">
                <input type="text" name="title" placeholder="Note / Idea title..." required>
                <select name="category">{n_cat_opts}</select>
                <select name="engagement_code">{opp_options}</select>
                <input type="text" name="tags" placeholder="Tags (comma-separated)">
                <input type="text" name="body_md" placeholder="Details, strategy notes, or brainstorm..." style="grid-column:1 / -1;">
                <button type="submit" class="btn-exec">+ Save Work Note / Idea</button>
              </form>
            </div>
            <div class="card">
              <h4 style="margin:0 0 .5rem 0;color:#00E5A0;">📚 Captured Work Notes & Ideas ({len(w_notes)})</h4>
              <div class="table-wrap"><table class="resp-table"><thead><tr><th>ID / Category</th><th>Title & Notes</th><th>Project / Domain</th><th>Tags</th><th>Del</th></tr></thead>
              <tbody>{n_rows}</tbody></table></div>
            </div>"""

    banner_box = f"<div class='banner'>{html.escape(eff_banner)}</div>" if eff_banner else ""

    return HTMLResponse(f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>800Retail Executive Console</title>
<style>
:root {{
  --bg-deep: #0B1220;
  --bg-darker: #111A2E;
  --bg-card: #162238;
  --border-line: #263552;
  --text-muted: #94A3B8;
  --text-soft: #CBD5E1;
  --text-main: #F8FAFC;
  --accent-volt: #00E5A0;
  --accent-volt-dark: #00B884;
  --accent-orange: #FF5E1A;
  --accent-sky: #38BDF8;
  --danger: #DC2626;
  --danger-dark: #991B1B;
}}
* {{ box-sizing:border-box; }}
body {{
  background:radial-gradient(circle at top right, #14223D 0%, var(--bg-deep) 55%);
  color:var(--text-main);
  font-family:'Segoe UI',system-ui,-apple-system,BlinkMacSystemFont,sans-serif;
  margin:0;
  padding:.75rem .85rem 5.5rem .85rem;
  font-variant-numeric:tabular-nums;
  -webkit-tap-highlight-color:transparent;
}}
.container {{ max-width:1280px; margin:0 auto; }}
header {{
  display:flex;
  justify-content:space-between;
  align-items:center;
  background:rgba(17,26,46,0.92);
  backdrop-filter:blur(10px);
  border:1px solid var(--border-line);
  border-radius:14px;
  padding:.65rem .85rem;
  margin-bottom:.85rem;
  flex-wrap:wrap;
  gap:.6rem;
}}
.brand-row {{ display:flex; align-items:center; gap:.55rem; flex-wrap:wrap; }}
.brand-pill {{
  background:var(--accent-volt);
  color:#06121A;
  font-weight:900;
  font-size:.72rem;
  letter-spacing:.1em;
  text-transform:uppercase;
  padding:.24rem .55rem;
  border-radius:999px;
}}
.kpi-strip {{ display:flex; gap:.35rem; flex-wrap:wrap; align-items:center; }}
.kpi-chip {{
  font-size:.74rem;
  font-weight:700;
  color:var(--text-soft);
  background:var(--bg-deep);
  border:1px solid var(--border-line);
  padding:.22rem .55rem;
  border-radius:999px;
}}
.kpi-chip b {{ color:var(--accent-volt); }}
.nav-tabs {{ display:flex; gap:.38rem; flex-wrap:wrap; align-items:center; }}
.tab-link {{
  padding:.52rem .82rem;
  border-radius:999px;
  background:var(--bg-deep);
  color:var(--text-soft);
  text-decoration:none;
  font-size:.82rem;
  font-weight:700;
  border:1px solid var(--border-line);
  transition:transform .12s ease, border-color .15s ease, background .15s ease;
  white-space:nowrap;
  min-height:38px;
  display:inline-flex;
  align-items:center;
  gap:.28rem;
}}
.tab-link:hover {{ border-color:var(--accent-volt); color:#fff; transform:translateY(-1px); }}
.tab-link.active {{
  background:linear-gradient(135deg, var(--accent-volt), var(--accent-volt-dark));
  color:#06121A;
  border-color:var(--accent-volt);
  box-shadow:0 4px 14px rgba(0,229,160,0.28);
}}
.tab-link.lock-btn {{
  background:rgba(220,38,38,0.16);
  color:#FCA5A5;
  border-color:rgba(220,38,38,0.45);
}}
.card {{
  background:var(--bg-card);
  border:1px solid var(--border-line);
  padding:1rem;
  border-radius:14px;
  margin-bottom:.9rem;
  box-shadow:0 8px 24px rgba(0,0,0,0.28);
}}
.dictation-box {{
  width:100%;
  min-height:110px;
  padding:.85rem;
  border-radius:12px;
  border:2px solid var(--border-line);
  background:var(--bg-darker);
  color:var(--text-main);
  font-size:16px;
  line-height:1.45;
  margin-bottom:.65rem;
}}
.dictation-box:focus {{ outline:none; border-color:var(--accent-volt); box-shadow:0 0 0 3px rgba(0,229,160,0.16); }}
input, select, textarea {{
  background:var(--bg-darker);
  color:var(--text-main);
  border:1px solid var(--border-line);
  padding:.58rem .75rem;
  border-radius:10px;
  font-size:15px;
  min-height:42px;
}}
input:focus, select:focus, textarea:focus {{ outline:none; border-color:var(--accent-sky); }}
input[type="checkbox"] {{ min-height:auto; width:18px; height:18px; accent-color:var(--accent-volt); vertical-align:middle; }}
input::placeholder, textarea::placeholder {{ color:var(--text-muted); }}
.btn-exec {{
  padding:.65rem 1.2rem;
  border-radius:10px;
  border:none;
  background:linear-gradient(135deg, var(--accent-volt), var(--accent-volt-dark));
  color:#06121A;
  font-weight:800;
  font-size:.9rem;
  min-height:44px;
  cursor:pointer;
  box-shadow:0 4px 14px rgba(0,229,160,0.22);
}}
.btn-exec:hover {{ filter:brightness(1.07); }}
.btn-gpac {{
  padding:.58rem .95rem;
  border-radius:10px;
  border:1px solid rgba(255,94,26,0.55);
  background:rgba(255,94,26,0.16);
  color:#FF9E75;
  font-weight:800;
  font-size:.82rem;
  text-decoration:none;
  min-height:40px;
  display:inline-flex;
  align-items:center;
}}
.btn-agenda {{
  padding:.58rem .95rem;
  border-radius:10px;
  border:1px solid rgba(56,189,248,0.5);
  background:rgba(56,189,248,0.14);
  color:#7DD3FC;
  font-weight:800;
  font-size:.82rem;
  text-decoration:none;
  min-height:40px;
  display:inline-flex;
  align-items:center;
}}
.btn-secondary {{
  padding:.55rem .9rem;
  border-radius:10px;
  border:1px solid var(--border-line);
  background:var(--bg-darker);
  color:var(--text-soft);
  font-size:.82rem;
  font-weight:700;
  min-height:40px;
  cursor:pointer;
  display:inline-flex;
  align-items:center;
}}
.btn-secondary:hover {{ border-color:var(--accent-sky); color:#fff; }}
.btn-sm {{
  background:var(--accent-orange);
  color:#0B1220;
  border:none;
  padding:.38rem .72rem;
  border-radius:8px;
  cursor:pointer;
  font-size:.78rem;
  font-weight:800;
  min-height:34px;
}}
.btn-sm:hover {{ filter:brightness(1.08); }}
.banner {{
  background:linear-gradient(90deg, rgba(0,229,160,0.14), rgba(56,189,248,0.08));
  border:1px solid rgba(0,229,160,0.45);
  border-left:5px solid var(--accent-volt);
  padding:.85rem 1rem;
  border-radius:12px;
  margin-bottom:.9rem;
  white-space:pre-wrap;
  font-size:.86rem;
  color:var(--text-main);
}}
.codeblock {{
  background:var(--bg-darker);
  color:var(--accent-volt);
  border:1px solid var(--border-line);
  padding:.85rem;
  border-radius:10px;
  font-family:ui-monospace,SFMono-Regular,Consolas,monospace;
  font-size:.8rem;
  overflow-x:auto;
  max-height:350px;
  white-space:pre-wrap;
  margin:0;
}}
.chip-strip {{
  margin-top:.65rem;
  display:flex;
  gap:.4rem;
  overflow-x:auto;
  padding-bottom:.25rem;
  -webkit-overflow-scrolling:touch;
  scrollbar-width:thin;
}}
.pill {{
  padding:.34rem .7rem;
  border-radius:999px;
  background:var(--bg-darker);
  color:var(--text-soft);
  text-decoration:none;
  font-size:.77rem;
  font-weight:700;
  border:1px solid var(--border-line);
  display:inline-flex;
  align-items:center;
  white-space:nowrap;
  min-height:32px;
}}
.pill:hover {{ border-color:var(--accent-sky); color:#fff; }}
.pill.active {{
  background:var(--accent-volt);
  color:#06121A;
  font-weight:800;
  border-color:var(--accent-volt);
}}
.task-grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(360px,1fr)); gap:.8rem; margin-bottom:1rem; }}
.task-card {{
  background:var(--bg-darker);
  border:1px solid var(--border-line);
  border-radius:12px;
  padding:.9rem 1rem;
  box-shadow:0 4px 12px rgba(0,0,0,0.22);
}}
.table-wrap {{ width:100%; overflow-x:auto; -webkit-overflow-scrolling:touch; border-radius:10px; }}
table {{ width:100%; border-collapse:collapse; font-size:.84rem; }}
th, td {{ padding:.6rem .65rem; text-align:left; border-bottom:1px solid var(--border-line); vertical-align:top; }}
th {{ color:var(--accent-volt); background:var(--bg-darker); font-weight:800; font-size:.76rem; text-transform:uppercase; letter-spacing:.04em; }}
.badge {{
  padding:.18rem .5rem;
  border-radius:999px;
  font-size:.72rem;
  font-weight:700;
  background:#1E2D4A;
  color:var(--text-soft);
  display:inline-block;
}}
@media (max-width: 768px) {{
  body {{ padding:.55rem .55rem 5.4rem .55rem; }}
  .card {{ padding:.8rem; border-radius:12px; }}
  .task-grid {{ grid-template-columns:1fr; gap:.65rem; }}
  header {{ padding:.55rem .7rem; }}
  .nav-tabs {{
    position:fixed;
    bottom:0; left:0; right:0;
    background:rgba(11,18,32,0.96);
    backdrop-filter:blur(12px);
    border-top:1px solid var(--border-line);
    padding:.45rem .5rem calc(.45rem + env(safe-area-inset-bottom, 0px)) .5rem;
    z-index:999;
    flex-wrap:nowrap;
    overflow-x:auto;
    justify-content:flex-start;
    gap:.35rem;
    -webkit-overflow-scrolling:touch;
  }}
  .tab-link {{
    padding:.45rem .75rem;
    font-size:.78rem;
    min-height:42px;
    flex:0 0 auto;
  }}
  .btn-exec, .btn-secondary, .btn-agenda, .btn-gpac {{ width:auto; font-size:.82rem; }}
  table {{ min-width:560px; }}
}}
</style>
<script>
async function ajaxToggleItem(itemId, btnEl) {{
  const res = await fetch('/api/ajax/item-toggle', {{
    method: 'POST',
    headers: {{'Content-Type': 'application/json', 'Authorization': 'Bearer {tok}'}},
    body: JSON.stringify({{item_id: itemId}})
  }});
  const data = await res.json();
  if (data.ok) {{
    const txtCell = document.getElementById('item-text-' + itemId);
    btnEl.innerText = data.new_status === 'Completed' ? '↺ Reopen' : '✓ Complete';
    if (txtCell) txtCell.style.textDecoration = data.new_status === 'Completed' ? 'line-through' : 'none';
  }}
}}
</script></head><body>
<div class="container">
  <header>
    <div class="brand-row">
      <span class="brand-pill">800RETAIL</span>
      <strong style="font-size:1.05rem;color:var(--text-main);letter-spacing:-.01em;">Exec Console</strong>
      <div class="kpi-strip">
        <span class="kpi-chip">Tasks <b>{counts['tasks']}</b></span>
        <span class="kpi-chip">Today <b>{counts['appts_today']}</b></span>
        <span class="kpi-chip">GPAC <b>{counts['gpac_week']}</b></span>
      </div>
    </div>
    <nav class="nav-tabs">
      <a href="/?tab=entry&token={tok}" class="tab-link {'active' if tab=='entry' else ''}">🧭 Agents</a>
      <a href="/?tab=retrieval&token={tok}" class="tab-link {'active' if tab=='retrieval' else ''}">🔍 Tasks ({counts['tasks']})</a>
      <a href="/?tab=sales&token={tok}" class="tab-link {'active' if tab=='sales' else ''}">📊 Pipeline ({counts['opps']})</a>
      <a href="/?tab=projects&token={tok}" class="tab-link {'active' if tab=='projects' else ''}">🏗️ Projects ({counts['active_projs']})</a>
      <a href="/?tab=personal&token={tok}" class="tab-link {'active' if tab=='personal' else ''}">{'🔓 Personal (' + str(counts['personal']) + ')' if personal_unlocked else '🔒 Personal'}</a>
      <a href="/?tab=calendar&token={tok}" class="tab-link {'active' if tab=='calendar' else ''}">📅 Calendar ({counts['appts']})</a>
      <a href="/?tab=gpac&token={tok}" class="tab-link {'active' if tab=='gpac' else ''}">📈 GPAC ({counts['gpac_week']})</a>
      <a href="/?tab=notes&token={tok}" class="tab-link {'active' if tab=='notes' else ''}">💡 Notes ({counts['notes']})</a>
      <a href="/logout" class="tab-link lock-btn" title="Terminate Session & Clear Cookie">🔒 Lock</a>
    </nav>
  </header>
  {banner_box}{body_html}
</div></body></html>""")


def free_port_before_start(port: int):
    my_pid = os.getpid()
    killed_any = False
    try:
        out = subprocess.check_output(f"netstat -ano | findstr :{port}", shell=True, text=True)
        for line in out.splitlines():
            parts = line.strip().split()
            if len(parts) >= 5 and "LISTENING" in line:
                old_pid = int(parts[-1])
                if old_pid != my_pid and old_pid > 0:
                    subprocess.run(f"taskkill /PID {old_pid} /F", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    killed_any = True
    except Exception:
        pass
    if killed_any:
        time.sleep(0.5)


if __name__ == "__main__":
    free_port_before_start(APP_PORT)
    uvicorn.run(app, host="0.0.0.0", port=APP_PORT)

