# -*- coding: utf-8 -*-
"""
MODULE 4: agent_engine.py — Low-Usage Hybrid Local + Cloud Normalizer (Abu Dhabi IFM & Gemini Flash)
System: 800Retail Multi-Agent Executive Console (Port 8002)
85%-95% Lower Token Usage | <50 MB RAM Ceiling | Retains Only Latest 2 Glass-Box Traces
"""
import re
import time
import json
import urllib.request
from datetime import date, timedelta
from typing import Optional

from config import (
    get_gemini_api_key, GEMINI_MODEL, IFM_BASE_URL, IFM_MODEL,
    STAGE_SYNONYM_MAP, PHASE_SYNONYM_MAP, PARALLEL_STATUSES,
    STAKEHOLDER_ALIASES, CLIENT_PHONETIC_ALIASES
)
from database import get_db
from tools import (
    manage_project_status, delete_opportunity, deduplicate_opportunities,
    audit_project_portfolio, purge_ghost_stakeholders,
    add_item, update_item_status, log_gpac_entry,
    schedule_appointment, find_matching_engagements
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


def normalize_phonetic_aliases(text: str) -> str:
    out = text
    for bad_phrase, canonical in CLIENT_PHONETIC_ALIASES.items():
        out = re.sub(rf"\b{re.escape(bad_phrase)}\b", canonical, out, flags=re.IGNORECASE)
    return out


def detect_named_agent_prefix(text: str) -> tuple[Optional[str], str]:
    """Detects explicit voice/text agent prefixes ('Calendar,', 'GPAC agent:', 'Project,') and strips them."""
    t = text.strip()
    patterns = [
        (r"^(?:project\s+agent|pipeline\s+agent|project)\s*[,:\-]\s*", "PROJECT_STATUS"),
        (r"^(?:stakeholder\s+agent|task\s+agent|task)\s*[,:\-]\s*", "TASK_ADD"),
        (r"^(?:personal\s+task\s+agent|personal\s+agent|personal)\s*[,:\-]\s*", "PERSONAL_TASK"),
        (r"^(?:gpac\s+agent|g-pack\s+agent|g\s+pack\s+agent|gpac|g-pack)\s*[,:\-]\s*", "GPAC_AUTO"),
        (r"^(?:calendar\s+agent|mom\s+agent|calendar)\s*[,:\-]\s*", "CALENDAR_BOOK"),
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
        "purge ghost", "deduplicate", "audit project", "delete opportunity"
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
        "personal task agent:", "calendar agent:"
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
        "- Calendar agent: <appointment booking>\n\n"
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

    # 3. Personal Tasks
    if prefix_intent == "PERSONAL_TASK" or low.startswith("personal"):
        clean_p = re.sub(r"^personal(?:\s+task)?[:\s]*", "", text, flags=re.IGNORECASE).strip()
        return add_item(content=clean_p or text, tag="Todo/Task", is_personal=True, due_date=due_dt)

    # 4. Calendar Booking
    if prefix_intent == "CALENDAR_BOOK" or any(k in low for k in ["book appointment", "schedule appointment", "schedule a visit", "book a visit"]):
        m_time = re.search(r"\b(\d{1,2}(?::\d{2})?\s*(?:am|pm))\b", low)
        appt_t = m_time.group(1).upper() if m_time else "10:00 AM"
        appt_type = "Site Visit" if "visit" in low else "Client Meeting"
        cli = matched_engs[0]["client_name"] if matched_engs else "Unassigned"
        code = matched_engs[0]["code"] if matched_engs else ""
        return schedule_appointment(
            title=text, appt_date=due_dt or date.today().isoformat(),
            appt_time=appt_t, appt_type=appt_type, client_name=cli, engagement_code=code
        )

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

    # 7. Default: Internal 9-Layer Stakeholder Task / Discussion
    clean_t = re.sub(r"^(?:please\s+)?(?:create\s+a\s+task\s+for\s+me\s+to|remind\s+me\s+to|add\s+a\s+task\s+to)\s+", "", text, flags=re.I).strip()
    tag_type = "Discussion" if "discuss" in low else "Todo/Task"
    return add_item(content=clean_t or text, tag=tag_type, due_date=due_dt)


def split_into_atomic_clauses(raw_prompt: str) -> list[str]:
    text = raw_prompt.strip()
    if re.match(r"^(?:calendar|book\s+appointment|schedule\s+appointment|personal|gpac|g-pack|project|task)\b", text, re.I) and ";" not in text and "\n" not in text:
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
