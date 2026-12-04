# -*- coding: utf-8 -*-
"""
MODULE 3: tools.py — Fast Text-Only Domain Tools (Fuzzy Roster Guard, Pipeline/Project Mover, GPAC & Text MOM Parser)
"""
import os
import re
import json
import sqlite3
import difflib
from datetime import date
from typing import Optional, Union

from config import (
    SALESPERSON, STAKEHOLDER_LAYERS, SALES_STAGES, PROJECT_PHASES,
    PARALLEL_STATUSES, GPAC_STAGE_PROBS, INTERNAL_TO_GPAC_STAGE,
    GPAC_ACTIVITY_TYPES, GPAC_COLLECTION_TYPES, GPAC_COLLECTION_STATUSES,
    GPAC_MARKETING_TYPES, DRIVE_ATTACHMENT_CATEGORIES, STAGE_SYNONYM_MAP,
    PHASE_SYNONYM_MAP, DEPT_ALIAS_MAP, LAYER_KEYWORD_MAP, CLIENT_ALIASES,
    STAKEHOLDER_ALIASES, TEAM_ROSTER, get_google_workspace_config
)
from database import get_db, next_gpac_id, rebuild_fts_once


def _phonetic_key(word: str) -> str:
    w = re.sub(r"[^a-z0-9]", "", word.lower())
    w = w.replace("ph", "f").replace("v", "w").replace("z", "s").replace("sh", "s").replace("th", "t").replace("dh", "d")
    w = re.sub(r"(.)\1+", r"\1", w)
    return w


def clean_person_query(raw: Optional[str]) -> str:
    if not raw:
        return ""
    s = re.sub(r"^(?:mr\.?|mrs\.?|ms\.?|dr\.?|eng\.?|ask|tell|inform|assign|to|with|@)\s+", "", raw.strip(), flags=re.IGNORECASE)
    return s.strip()


def standardize_client_name(raw_name: Optional[str]) -> str:
    if not raw_name:
        return "Unassigned"
    clean = raw_name.strip()
    low = clean.lower()

    for alias, canon in CLIENT_ALIASES.items():
        if low == alias or alias in low:
            return canon

    best_alias = difflib.get_close_matches(low, list(CLIENT_ALIASES.keys()), n=1, cutoff=0.72)
    if best_alias:
        return CLIENT_ALIASES[best_alias[0]]

    p_low = _phonetic_key(low)
    for alias, canon in CLIENT_ALIASES.items():
        if p_low and p_low == _phonetic_key(alias):
            return canon

    return clean


def resolve_internal_stakeholder(
    conn,
    raw_person_or_hint: Optional[str] = None,
    content_hint: str = "",
    explicit_layer: Optional[str] = None,
    forbid_client_assignee: bool = True
) -> tuple[Optional[int], str, str]:
    """
    CLOSED-ROSTER FUZZY & PHONETIC RESOLVER:
    Matches mobile transcription typos against the 42-member TEAM_ROSTER.
    NEVER creates a new stakeholder in the database.
    """
    clean_p = clean_person_query(raw_person_or_hint)
    combined_low = f"{clean_p} {content_hint}".lower()

    def _lookup_db_member(canon_name: str, canon_layer: str) -> tuple[Optional[int], str, str]:
        row = conn.execute(
            "SELECT id, name, layer FROM stakeholders WHERE LOWER(name) = LOWER(?) AND layer != 'Client' LIMIT 1",
            (canon_name,)
        ).fetchone()
        if row:
            return row["id"], row["name"], row["layer"]
        return None, canon_name, canon_layer

    if clean_p and clean_p.lower() in STAKEHOLDER_ALIASES:
        c_name, c_lyr = STAKEHOLDER_ALIASES[clean_p.lower()]
        return _lookup_db_member(c_name, c_lyr)

    for alias_key in sorted(STAKEHOLDER_ALIASES.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(alias_key)}\b", combined_low):
            c_name, c_lyr = STAKEHOLDER_ALIASES[alias_key]
            return _lookup_db_member(c_name, c_lyr)

    alias_keys = list(STAKEHOLDER_ALIASES.keys())
    if clean_p and len(clean_p) >= 3:
        p_target = _phonetic_key(clean_p)
        for ak in alias_keys:
            if len(ak) >= 3 and _phonetic_key(ak) == p_target:
                c_name, c_lyr = STAKEHOLDER_ALIASES[ak]
                return _lookup_db_member(c_name, c_lyr)

        close = difflib.get_close_matches(clean_p.lower(), alias_keys, n=1, cutoff=0.70)
        if close:
            c_name, c_lyr = STAKEHOLDER_ALIASES[close[0]]
            return _lookup_db_member(c_name, c_lyr)

    stopwords = {
        "ask", "tell", "follow", "with", "from", "project", "drawing", "sample", "quote",
        "quotation", "stage", "status", "change", "update", "move", "pipeline", "client",
        "meeting", "visit", "tomorrow", "today", "monday", "tuesday", "wednesday", "thursday",
        "friday", "saturday", "sunday", "check", "send", "prepare", "revise", "layout", "team"
    }
    tokens = [t for t in re.findall(r"[a-zA-Z]{4,}", combined_low) if t not in stopwords]
    raw_words = re.findall(r"[a-zA-Z]{2,}", combined_low)
    bigrams = [raw_words[i] + raw_words[i + 1] for i in range(len(raw_words) - 1)]

    for candidate in bigrams + tokens:
        p_cand = _phonetic_key(candidate)
        for ak in alias_keys:
            if len(ak) >= 4 and _phonetic_key(ak) == p_cand:
                c_name, c_lyr = STAKEHOLDER_ALIASES[ak]
                return _lookup_db_member(c_name, c_lyr)
        close_tok = difflib.get_close_matches(candidate, alias_keys, n=1, cutoff=0.76)
        if close_tok:
            c_name, c_lyr = STAKEHOLDER_ALIASES[close_tok[0]]
            return _lookup_db_member(c_name, c_lyr)

    resolved_layer = explicit_layer if explicit_layer in STAKEHOLDER_LAYERS else None
    if resolved_layer == "Client" and forbid_client_assignee:
        resolved_layer = "Management"

    if not resolved_layer:
        for lyr, kw_tuple in LAYER_KEYWORD_MAP.items():
            if any(kw in combined_low for kw in kw_tuple):
                resolved_layer = lyr
                break

    if not resolved_layer:
        resolved_layer = "Management"

    return None, "Mohammed", resolved_layer


def purge_ghost_stakeholders() -> str:
    valid_internal = {name.lower() for name, _, _, _ in TEAM_ROSTER}
    relinked = 0
    deleted = 0
    with get_db() as conn:
        valid_clients = {r["client_name"].lower() for r in conn.execute("SELECT DISTINCT client_name FROM engagements").fetchall() if r["client_name"]}
        valid_clients.update({c.lower() for c in CLIENT_ALIASES.values()})

        all_stks = conn.execute("SELECT id, name, layer FROM stakeholders").fetchall()
        for s in all_stks:
            s_low = (s["name"] or "").strip().lower()
            is_valid = (s_low in valid_internal) if s["layer"] != "Client" else (s_low in valid_clients)
            if not is_valid:
                new_id, _, new_lyr = resolve_internal_stakeholder(conn, raw_person_or_hint=s["name"])
                if new_id and new_id != s["id"]:
                    conn.execute("UPDATE items SET stakeholder_id = ?, target_layer = ? WHERE stakeholder_id = ?", (new_id, new_lyr, s["id"]))
                    relinked += 1
                else:
                    conn.execute("UPDATE items SET stakeholder_id = NULL WHERE stakeholder_id = ?", (s["id"],))
                conn.execute("DELETE FROM stakeholders WHERE id = ?", (s["id"],))
                deleted += 1
    return f"🧹 [Roster Hygiene] Purged **{deleted}** ghost/misspelled stakeholder(s) and re-linked **{relinked}** task(s) to canonical roster members."


def find_matching_engagements(conn, query_hint: str) -> list:
    if not query_hint or not query_hint.strip():
        return []
    q = query_hint.strip()
    m_code = re.search(r"\b(OP-M\d{3,5})\b", q, flags=re.IGNORECASE)
    if m_code:
        exact = conn.execute("SELECT * FROM engagements WHERE UPPER(code) = UPPER(?)", (m_code.group(1),)).fetchall()
        if exact:
            return exact

    std_cli = standardize_client_name(q)
    all_engs = conn.execute("SELECT * FROM engagements ORDER BY updated_at DESC, code ASC").fetchall()
    matches = []
    q_low = q.lower()
    for e in all_engs:
        c_low = (e["client_name"] or "").lower()
        t_low = (e["title"] or "").lower()
        code_low = (e["code"] or "").lower()
        if (
            code_low in q_low
            or (c_low and c_low != "unassigned" and c_low in q_low)
            or (t_low and len(t_low) >= 4 and t_low in q_low)
            or (std_cli.lower() != "unassigned" and std_cli.lower() == c_low)
        ):
            matches.append(e)
    return matches


# =====================================================================
# AGENT 1 TOOLSET: PROJECT STATUS, LIFECYCLE & DEDUPLICATION AGENT
# =====================================================================
def manage_project_status(
    project_or_client_query: str,
    new_sales_stage: Optional[str] = None,
    target_domain: Optional[str] = None,
    quoted_value_aed: Optional[float] = None,
    value_delta_aed: Optional[float] = None,
    project_phase: Optional[str] = None,
    tech_drawing_status: Optional[str] = None,
    sample_status: Optional[str] = None,
    advance_collected: Optional[bool] = None,
    progress_payment_collected: Optional[bool] = None,
    final_payment_collected: Optional[bool] = None,
    next_action: Optional[str] = None,
    next_action_date: Optional[str] = None,
    notes: Optional[str] = None,
    create_if_missing: bool = False,
    new_project_title: Optional[str] = None,
    sector: str = "Hypermarket"
) -> str:
    today_str = date.today().isoformat()

    canon_stage = None
    if new_sales_stage:
        s_clean = new_sales_stage.strip()
        if s_clean in SALES_STAGES:
            canon_stage = s_clean
        elif s_clean.lower() in STAGE_SYNONYM_MAP:
            canon_stage = STAGE_SYNONYM_MAP[s_clean.lower()]

    canon_phase = None
    if project_phase:
        p_clean = project_phase.strip()
        if p_clean in PROJECT_PHASES:
            canon_phase = p_clean
        elif p_clean.lower() in PHASE_SYNONYM_MAP:
            canon_phase = PHASE_SYNONYM_MAP[p_clean.lower()]

    norm_target_dom = None
    if target_domain:
        td_up = target_domain.strip().upper()
        if "PIPE" in td_up:
            norm_target_dom = "SALES_PIPELINE"
        elif "ACT" in td_up or "PROJ" in td_up:
            norm_target_dom = "ACTIVE_PROJECT"

    with get_db() as conn:
        matches = find_matching_engagements(conn, project_or_client_query)

        if not matches and create_if_missing:
            std_cli = standardize_client_name(project_or_client_query)
            title_init = (new_project_title or "General Project").strip()
            dup_check = conn.execute(
                "SELECT * FROM engagements WHERE LOWER(client_name) = LOWER(?) AND LOWER(title) = LOWER(?)",
                (std_cli, title_init)
            ).fetchall()
            if dup_check:
                matches = dup_check

        if not matches:
            if not create_if_missing:
                return (
                    f"⚠️ [ProjectStatusAgent] Could not find an existing project matching '{project_or_client_query}'. "
                    f"Specify the OP-Mxxxx code or say 'Create new project for {project_or_client_query}'."
                )
            code_new = next_gpac_id(conn, "OP")
            std_cli = standardize_client_name(project_or_client_query)
            stg_init = canon_stage or "Client Discussion"
            gpac_init = INTERNAL_TO_GPAC_STAGE.get(stg_init, "Qualified")
            dom_init = "ACTIVE_PROJECT" if (stg_init == "Converted to Project" or norm_target_dom == "ACTIVE_PROJECT") else "SALES_PIPELINE"
            ph_init = canon_phase if dom_init == "ACTIVE_PROJECT" else ("Pre-Production (Tech & Samples)" if dom_init == "ACTIVE_PROJECT" else None)
            val_init = float(quoted_value_aed or value_delta_aed or 0.0)
            prob_init = GPAC_STAGE_PROBS.get(gpac_init, 0.25)
            title_init = (new_project_title or "General Project").strip()

            conn.execute("""
                INSERT INTO engagements (
                    code, title, client_name, sector, domain, sales_stage, gpac_stage,
                    quoted_price, project_phase, tech_drawing_status, sample_status,
                    advance_collected, progress_payment_collected, final_payment_collected,
                    next_action, next_action_date, notes, date_added
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                code_new, title_init, std_cli, sector,
                dom_init, stg_init, gpac_init, val_init, ph_init,
                tech_drawing_status or "Pending", sample_status or "Pending",
                1 if advance_collected else 0, 1 if progress_payment_collected else 0, 1 if final_payment_collected else 0,
                next_action, next_action_date, notes, today_str
            ))
            conn.execute("""
                INSERT OR REPLACE INTO gpac_pipeline_logs (
                    opportunity_id, date_added, salesperson, client, project, sector,
                    stage, value_aed, probability, weighted_value, expected_close,
                    next_action, next_action_date, status, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, 'Open', ?)
            """, (
                code_new, today_str, SALESPERSON, std_cli, title_init, sector,
                gpac_init, val_init, prob_init, round(val_init * prob_init, 2),
                next_action or "", next_action_date or "", notes or ""
            ))
            rebuild_fts_once(conn)
            return (
                f"🏗️ [ProjectStatusAgent] Created **{code_new}** ({std_cli} — {title_init}) in **{dom_init}** | "
                f"Stage: **{stg_init}** [GPAC: {gpac_init}] | Value: **AED {val_init:,.0f}**"
            )

        if len(matches) > 1 and not re.search(r"OP-M\d+", project_or_client_query, re.I):
            opts = ", ".join([f"{m['code']} ({m['client_name']} - {m['title']})" for m in matches])
            return f"❓ [ProjectStatusAgent] Multiple projects found for '{project_or_client_query}': {opts}. Please specify the OP-Mxxxx code."

        existing = matches[0]
        eng_id = existing["id"]
        code_val = existing["code"]
        changes_logged = []

        if norm_target_dom == "SALES_PIPELINE" or (canon_stage is not None and canon_stage != "Converted to Project"):
            new_dom = "SALES_PIPELINE"
            if canon_stage and canon_stage != "Converted to Project":
                new_stg = canon_stage
            elif existing["sales_stage"] == "Converted to Project":
                new_stg = "Quotation & Negotiation"
            else:
                new_stg = existing["sales_stage"]
            new_ph = None
        elif canon_stage == "Converted to Project" or norm_target_dom == "ACTIVE_PROJECT":
            new_dom = "ACTIVE_PROJECT"
            new_stg = "Converted to Project"
            new_ph = canon_phase or existing["project_phase"] or "Pre-Production (Tech & Samples)"
        elif existing["domain"] == "ACTIVE_PROJECT":
            new_dom = "ACTIVE_PROJECT"
            new_stg = "Converted to Project"
            new_ph = canon_phase or existing["project_phase"] or "Pre-Production (Tech & Samples)"
        else:
            new_dom = "SALES_PIPELINE"
            new_stg = canon_stage or existing["sales_stage"]
            new_ph = None

        new_gpac = INTERNAL_TO_GPAC_STAGE.get(new_stg, "Qualified")

        if new_dom != existing["domain"]:
            changes_logged.append(("domain", existing["domain"], new_dom))
        if new_stg != existing["sales_stage"]:
            changes_logged.append(("sales_stage", existing["sales_stage"], new_stg))

        old_val = float(existing["quoted_price"] or 0.0)
        if quoted_value_aed is not None:
            new_val = float(quoted_value_aed)
        elif value_delta_aed is not None:
            new_val = round(old_val + float(value_delta_aed), 2)
        else:
            new_val = old_val

        if abs(new_val - old_val) > 0.01:
            diff_sign = "+" if (new_val - old_val) >= 0 else ""
            changes_logged.append(("quoted_price", f"AED {old_val:,.0f}", f"AED {new_val:,.0f} ({diff_sign}{new_val - old_val:,.0f})"))

        new_td = tech_drawing_status if tech_drawing_status in PARALLEL_STATUSES else (existing["tech_drawing_status"] or "Pending")
        new_sm = sample_status if sample_status in PARALLEL_STATUSES else (existing["sample_status"] or "Pending")

        cascade_note = ""
        if new_dom == "ACTIVE_PROJECT" and new_td == "Approved" and new_sm == "Approved" and new_ph == "Pre-Production (Tech & Samples)" and not canon_phase:
            new_ph = "Production"
            cascade_note = " ⚡ [Stage-Gate Auto-Advanced Phase -> Production]"

        if str(new_ph or "None") != str(existing["project_phase"] or "None"):
            changes_logged.append(("project_phase", str(existing["project_phase"] or "None"), str(new_ph or "None")))
        if new_td != existing["tech_drawing_status"]:
            changes_logged.append(("tech_drawing_status", existing["tech_drawing_status"], new_td))
        if new_sm != existing["sample_status"]:
            changes_logged.append(("sample_status", existing["sample_status"], new_sm))

        new_adv = (1 if advance_collected else 0) if advance_collected is not None else int(existing["advance_collected"] or 0)
        new_prog = (1 if progress_payment_collected else 0) if progress_payment_collected is not None else int(existing["progress_payment_collected"] or 0)
        new_fin = (1 if final_payment_collected else 0) if final_payment_collected is not None else int(existing["final_payment_collected"] or 0)

        if new_adv != int(existing["advance_collected"] or 0):
            changes_logged.append(("advance_collected", str(existing["advance_collected"]), str(new_adv)))
        if new_prog != int(existing["progress_payment_collected"] or 0):
            changes_logged.append(("progress_payment_collected", str(existing["progress_payment_collected"]), str(new_prog)))
        if new_fin != int(existing["final_payment_collected"] or 0):
            changes_logged.append(("final_payment_collected", str(existing["final_payment_collected"]), str(new_fin)))

        new_na = next_action if next_action is not None else existing["next_action"]
        new_nad = next_action_date if next_action_date is not None else existing["next_action_date"]
        new_notes = f"{existing['notes'] or ''}\n[{today_str}] {notes}".strip() if notes else existing["notes"]

        conn.execute("""
            UPDATE engagements SET
                domain = ?, sales_stage = ?, gpac_stage = ?, quoted_price = ?,
                project_phase = ?, tech_drawing_status = ?, sample_status = ?,
                advance_collected = ?, progress_payment_collected = ?, final_payment_collected = ?,
                next_action = ?, next_action_date = ?, notes = ?,
                converted_date = CASE WHEN ? = 'ACTIVE_PROJECT' THEN COALESCE(converted_date, ?) ELSE NULL END,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (
            new_dom, new_stg, new_gpac, new_val, new_ph, new_td, new_sm,
            new_adv, new_prog, new_fin, new_na, new_nad, new_notes,
            new_dom, today_str, eng_id
        ))

        prob = GPAC_STAGE_PROBS.get(new_gpac, 0.25)
        gpac_status = "Closed/Won" if new_gpac == "Won" else "Open"
        conn.execute("""
            INSERT OR REPLACE INTO gpac_pipeline_logs (
                opportunity_id, date_added, salesperson, client, project, sector,
                stage, value_aed, probability, weighted_value, expected_close,
                next_action, next_action_date, status, notes
            ) VALUES (?, COALESCE((SELECT date_added FROM engagements WHERE id=?), ?), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            code_val, eng_id, today_str, SALESPERSON, existing["client_name"], existing["title"],
            existing["sector"] or "Hypermarket", new_gpac, new_val, prob, round(new_val * prob, 2),
            existing["expected_close"] or "", new_na or "", new_nad or "", gpac_status, new_notes or ""
        ))

        for field_name, old_v, new_v in changes_logged:
            conn.execute("""
                INSERT INTO engagement_history (engagement_id, code, agent_name, field_changed, old_value, new_value, note)
                VALUES (?, ?, 'ProjectStatusAgent', ?, ?, ?, ?)
            """, (eng_id, code_val, field_name, str(old_v), str(new_v), notes or ""))

        risk_alert = ""
        if new_dom == "ACTIVE_PROJECT" and new_ph in ("Production", "Installation", "Snag/Completion") and new_adv == 0:
            risk_alert = " ⚠️ [Alert: In Production/Installation but Advance Payment is UNCOLLECTED]"

        rebuild_fts_once(conn)

        diff_summary = " | ".join([f"{f}: {o} → **{n}**" for f, o, n in changes_logged]) if changes_logged else "State verified"
        return (
            f"🏗️ **[ProjectStatusAgent Updated {code_val} — {existing['client_name']} ({existing['title']})]**\n"
            f"• Changes: {diff_summary}{cascade_note}{risk_alert}\n"
            f"• Location: **{new_dom}** | Stage: **{new_stg}** [GPAC: {new_gpac}] | Value: **AED {new_val:,.0f}**"
        )


def delete_opportunity(opportunity_code_or_query: str) -> str:
    with get_db() as conn:
        matches = find_matching_engagements(conn, opportunity_code_or_query)
        if not matches:
            return f"⚠️ [ProjectStatusAgent] Opportunity '{opportunity_code_or_query}' not found."
        if len(matches) > 1 and not re.search(r"^OP-M\d+$", opportunity_code_or_query.strip(), re.I):
            opts = ", ".join([f"{m['code']} ({m['client_name']} - {m['title']})" for m in matches])
            return f"❓ Multiple opportunities matched '{opportunity_code_or_query}': {opts}. Specify the exact OP-Mxxxx code."

        target = matches[0]
        code_val = target["code"]
        cli_val = target["client_name"]
        title_val = target["title"]

        conn.execute("DELETE FROM gpac_pipeline_logs WHERE UPPER(opportunity_id) = UPPER(?)", (code_val,))
        conn.execute("DELETE FROM engagements WHERE id = ?", (target["id"],))
        rebuild_fts_once(conn)
    return f"🗑️ [ProjectStatusAgent] Permanently deleted opportunity **{code_val}** ({cli_val} — {title_val})."


def deduplicate_opportunities() -> str:
    removed_codes = []
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM engagements ORDER BY id ASC").fetchall()
        seen: dict[tuple[str, str], sqlite3.Row] = {}
        for r in rows:
            key = ((r["client_name"] or "").strip().lower(), (r["title"] or "").strip().lower())
            if key not in seen:
                seen[key] = r
            else:
                keeper = seen[key]
                dup_id = r["id"]
                dup_code = r["code"]
                conn.execute("UPDATE items SET engagement_id = ? WHERE engagement_id = ?", (keeper["id"], dup_id))
                conn.execute("UPDATE appointments SET engagement_id = ? WHERE engagement_id = ?", (keeper["id"], dup_id))
                conn.execute("UPDATE gpac_activities SET opportunity_id = ? WHERE UPPER(opportunity_id) = UPPER(?)", (keeper["code"], dup_code))
                if float(r["quoted_price"] or 0) > float(keeper["quoted_price"] or 0):
                    conn.execute("UPDATE engagements SET quoted_price = ? WHERE id = ?", (r["quoted_price"], keeper["id"]))
                conn.execute("DELETE FROM gpac_pipeline_logs WHERE UPPER(opportunity_id) = UPPER(?)", (dup_code,))
                conn.execute("DELETE FROM engagements WHERE id = ?", (dup_id,))
                removed_codes.append(f"{dup_code} (merged into {keeper['code']})")
        rebuild_fts_once(conn)

    if not removed_codes:
        return "✅ [ProjectStatusAgent] Zero duplicate opportunities found — Pipeline is clean."
    return f"🧹 [ProjectStatusAgent] Merged & removed **{len(removed_codes)}** duplicate opportunity record(s): " + ", ".join(removed_codes)


def audit_project_portfolio() -> str:
    with get_db() as conn:
        engs = conn.execute("SELECT * FROM engagements ORDER BY code ASC").fetchall()
        hist = conn.execute("SELECT code, field_changed, old_value, new_value, changed_at FROM engagement_history ORDER BY id DESC LIMIT 8").fetchall()

    if not engs:
        return "ℹ️ [ProjectStatusAgent] No projects in database."

    pipe_list = [e for e in engs if e["domain"] == "SALES_PIPELINE"]
    act_list = [e for e in engs if e["domain"] == "ACTIVE_PROJECT"]
    total_pipe = sum(float(e["quoted_price"] or 0) for e in pipe_list)
    total_active = sum(float(e["quoted_price"] or 0) for e in act_list)

    lines = [
        "📊 **[ProjectStatusAgent — Portfolio Health & Stage Audit]**",
        f"• Sales Pipeline ({len(pipe_list)} opps): **AED {total_pipe:,.0f}** | Active Projects ({len(act_list)} mobilized): **AED {total_active:,.0f}**",
    ]
    if hist:
        lines.append("• Latest Stage/Domain/Value Transitions:")
        for h in hist[:6]:
            lines.append(f"   - [{h['code']}] {h['field_changed']}: {h['old_value']} -> {h['new_value']} ({h['changed_at'][:16]})")
    return "\n".join(lines)


def upsert_engagement(
    code: str = "AUTO",
    title: str = "General Project",
    client_name: str = "Unassigned",
    sector: str = "Hypermarket",
    sales_stage: Optional[str] = None,
    quoted_price: Optional[float] = None,
    project_phase: Optional[str] = None,
    tech_drawing_status: Optional[str] = None,
    sample_status: Optional[str] = None,
    advance_collected: Optional[bool] = None,
    progress_payment_collected: Optional[bool] = None,
    final_payment_collected: Optional[bool] = None,
    next_action: Optional[str] = None,
    next_action_date: Optional[str] = None,
    notes: Optional[str] = None
) -> str:
    query_key = code if (code and code.upper() != "AUTO") else f"{client_name} {title}"
    return manage_project_status(
        project_or_client_query=query_key,
        new_sales_stage=sales_stage,
        quoted_value_aed=quoted_price,
        project_phase=project_phase,
        tech_drawing_status=tech_drawing_status,
        sample_status=sample_status,
        advance_collected=advance_collected,
        progress_payment_collected=progress_payment_collected,
        final_payment_collected=final_payment_collected,
        next_action=next_action,
        next_action_date=next_action_date,
        notes=notes,
        create_if_missing=True,
        new_project_title=title,
        sector=sector
    )


# =====================================================================
# AGENT 2 TOOLSET: 9-LAYER TASK & STAKEHOLDER AGENT
# =====================================================================
def upsert_stakeholder(
    name: str,
    layer: str = "Key Accounts",
    organization: str = "",
    linked_engagement_code: str = ""
) -> str:
    clean_n = clean_person_query(name)
    canon_layer = DEPT_ALIAS_MAP.get(layer.strip().lower(), layer.strip())
    if canon_layer not in STAKEHOLDER_LAYERS:
        canon_layer = "Key Accounts"
    with get_db() as conn:
        conn.execute("""
            INSERT INTO stakeholders (name, organization, layer, linked_engagement_code)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(name, layer) DO UPDATE SET
                organization = COALESCE(NULLIF(excluded.organization, ''), stakeholders.organization),
                linked_engagement_code = COALESCE(NULLIF(excluded.linked_engagement_code, ''), stakeholders.linked_engagement_code)
        """, (clean_n, organization.strip(), canon_layer, linked_engagement_code.strip().upper() or None))
    return f"👤 [TaskStakeholderAgent] Registered/Updated **{clean_n}** under **{canon_layer}**."


def add_item(
    content: str,
    tag: str = "Todo/Task",
    stakeholder_name: Optional[str] = None,
    target_layer: Optional[str] = None,
    engagement_query: Optional[str] = None,
    due_date: Optional[str] = None,
    is_personal: bool = False
) -> str:
    clean_tag = "Discussion" if (tag and "disc" in tag.lower()) else "Todo/Task"
    with get_db() as conn:
        if is_personal:
            cur = conn.execute(
                "INSERT INTO items (tag, is_personal, content, status, due_date) VALUES ('Todo/Task', 1, ?, 'Pending', ?)",
                (content.strip(), due_date)
            )
            return f"🔒 [PersonalAgent] Saved Personal Task **#{cur.lastrowid}** (Isolated from GPAC): {content.strip()}"

        stk_id, stk_label, res_layer = resolve_internal_stakeholder(
            conn,
            raw_person_or_hint=stakeholder_name,
            content_hint=content,
            explicit_layer=target_layer,
            forbid_client_assignee=(clean_tag == "Todo/Task")
        )

        eng_id = None
        eng_code_label = "General"
        search_hint = f"{engagement_query or ''} {content}".strip()
        matches = find_matching_engagements(conn, search_hint)
        if len(matches) == 1:
            eng_id = matches[0]["id"]
            eng_code_label = f"{matches[0]['code']} ({matches[0]['client_name']})"

        cur = conn.execute("""
            INSERT INTO items (engagement_id, stakeholder_id, target_layer, tag, is_personal, content, status, due_date)
            VALUES (?, ?, ?, ?, 0, ?, 'Pending', ?)
        """, (eng_id, stk_id, res_layer, clean_tag, content.strip(), due_date))
        item_id = cur.lastrowid
        rebuild_fts_once(conn)

    due_lbl = f" | Due: {due_date}" if due_date else ""
    return f"✅ [TaskStakeholderAgent] Saved **{clean_tag} #{item_id}** -> **@{stk_label}** [{res_layer}] | Project: **{eng_code_label}**{due_lbl}: {content.strip()}"


def update_item_status(
    item_id: Optional[int] = None,
    new_status: Optional[str] = "Completed",
    new_content: Optional[str] = None,
    new_due_date: Optional[str] = None,
    new_stakeholder_name: Optional[str] = None,
    search_hint: Optional[str] = None
) -> str:
    with get_db() as conn:
        target_id = item_id
        if not target_id and search_hint:
            matches = conn.execute("""
                SELECT i.id, i.content, s.name AS stk_name, e.client_name
                FROM items i
                LEFT JOIN stakeholders s ON i.stakeholder_id = s.id
                LEFT JOIN engagements e ON i.engagement_id = e.id
                WHERE i.status = 'Pending' AND (
                    LOWER(i.content) LIKE LOWER(?) OR LOWER(s.name) LIKE LOWER(?) OR LOWER(e.client_name) LIKE LOWER(?)
                )
                ORDER BY i.id DESC LIMIT 1
            """, (f"%{search_hint}%", f"%{search_hint}%", f"%{search_hint}%")).fetchone()
            if matches:
                target_id = matches["id"]

        if not target_id:
            return "⚠️ [TaskStakeholderAgent] Could not locate matching task ID to update."

        row = conn.execute("SELECT * FROM items WHERE id = ?", (target_id,)).fetchone()
        if not row:
            return f"⚠️ Task #{target_id} not found."

        eff_status = new_status or row["status"]
        eff_content = new_content if new_content is not None else row["content"]
        eff_due = new_due_date if new_due_date is not None else row["due_date"]
        stk_id = row["stakeholder_id"]
        res_lyr = row["target_layer"]

        if new_stakeholder_name:
            stk_id, _, res_lyr = resolve_internal_stakeholder(conn, new_stakeholder_name, eff_content, forbid_client_assignee=(row["tag"] == "Todo/Task"))

        conn.execute("""
            UPDATE items SET status = ?, content = ?, due_date = ?, stakeholder_id = ?, target_layer = ?,
            completed_at = CASE WHEN ? = 'Completed' THEN CURRENT_TIMESTAMP ELSE NULL END
            WHERE id = ?
        """, (eff_status, eff_content, eff_due or None, stk_id, res_lyr, eff_status, target_id))
        rebuild_fts_once(conn)
    return f"✅ [TaskStakeholderAgent] Updated Task **#{target_id}** -> **{eff_status}** ({eff_content})"


# =====================================================================
# AGENT 3 TOOLSET: GPAC CRM & REVENUE ENGINE AGENT (5-TAB COMPATIBLE)
# =====================================================================
def log_gpac_entry(
    target_tab: str = "Activities",
    client_name: str = "Unassigned",
    activity_or_type: str = "Client Meeting",
    summary_or_result: str = "",
    amount_aed: float = 0.0,
    amount_received_aed: float = 0.0,
    opportunity_id: str = "",
    order_invoice_id: str = "",
    collection_status: str = "Open",
    gross_margin_pct: float = 0.30,
    next_action: str = "",
    next_action_date: str = "",
    channel_platform: str = "",
    notes: str = ""
) -> str:
    today_str = date.today().isoformat()
    std_client = standardize_client_name(client_name)
    combined_low = f"{target_tab} {activity_or_type} {summary_or_result} {notes}".lower()

    routed_tab = target_tab.strip()
    if routed_tab not in ("Activities", "Collection", "Marketing", "Sales Actuals", "Pipeline"):
        routed_tab = "Activities"

    if any(k in combined_low for k in ["cheque", "payment", "collection", "soa", "overdue", "invoice follow", "promise to pay", "amount due"]):
        if routed_tab == "Activities":
            routed_tab = "Collection"
    elif any(k in combined_low for k in ["linkedin", "instagram", "whatsapp status", "exhibition", "trade show", "reddit", "marketing"]):
        if routed_tab == "Activities":
            routed_tab = "Marketing"
    elif any(k in combined_low for k in ["sales actual", "lpo received", "order booked", "actual order"]):
        if routed_tab == "Activities":
            routed_tab = "Sales Actuals"

    with get_db() as conn:
        matches = find_matching_engagements(conn, f"{opportunity_id} {std_client} {summary_or_result}")
        opp_code = matches[0]["code"] if matches else (opportunity_id or "")
        proj_title = matches[0]["title"] if matches else "General Project"
        proj_sector = matches[0]["sector"] if matches else "Hypermarket"

        if routed_tab == "Collection":
            col_id = next_gpac_id(conn, "COL")
            f_type = activity_or_type if activity_or_type in GPAC_COLLECTION_TYPES else (
                "Visit" if "visit" in combined_low else ("WhatsApp" if "whatsapp" in combined_low else ("Email" if "email" in combined_low else "Call"))
            )
            c_stat = collection_status if collection_status in GPAC_COLLECTION_STATUSES else (
                "Fully Paid" if (amount_received_aed and amount_received_aed >= amount_aed > 0) else (
                    "Partial Payment" if amount_received_aed > 0 else (
                        "Promise to Pay" if "promise" in combined_low else "Open"
                    )
                )
            )
            inv_ref = order_invoice_id or opp_code or "INV-GEN"
            conn.execute("""
                INSERT INTO gpac_collections (
                    collection_id, followup_date, salesperson, client, order_invoice_id,
                    amount_due_aed, amount_received_aed, followup_type, followup_result,
                    next_action, next_followup_date, status, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                col_id, today_str, SALESPERSON, std_client, inv_ref,
                float(amount_aed or 0.0), float(amount_received_aed or 0.0),
                f_type, summary_or_result or "Payment follow-up", next_action, next_action_date,
                c_stat, notes
            ))
            return (
                f"💰 [GPACAgent -> Collection] Logged **{col_id}** | Client: **{std_client}** ({inv_ref}) | "
                f"Type: {f_type} | Due: AED {amount_aed or 0:,.0f} | Rcvd: AED {amount_received_aed or 0:,.0f} | Status: **{c_stat}**"
            )

        if routed_tab == "Sales Actuals":
            ord_id = next_gpac_id(conn, "ORD")
            ord_val = float(amount_aed or 0.0)
            col_val = float(amount_received_aed or 0.0)
            out_val = max(0.0, round(ord_val - col_val, 2))
            act_stat = "Fully Collected" if (ord_val > 0 and out_val == 0) else ("Partially Collected" if col_val > 0 else "Invoice Pending")
            conn.execute("""
                INSERT INTO gpac_sales_actuals (
                    order_id, log_date, salesperson, client, project, sector,
                    order_value_aed, gross_margin_pct, collected_amount_aed,
                    outstanding_amount_aed, collection_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                ord_id, today_str, SALESPERSON, std_client, proj_title, proj_sector,
                ord_val, float(gross_margin_pct or 0.30), col_val, out_val, act_stat
            ))
            return (
                f"🏆 [GPACAgent -> Sales Actuals] Logged **{ord_id}** | Client: **{std_client}** ({proj_title}) | "
                f"Order: AED {ord_val:,.0f} | Collected: AED {col_val:,.0f} | Outstanding: AED {out_val:,.0f}"
            )

        if routed_tab == "Marketing":
            mkt_id = next_gpac_id(conn, "MKT")
            m_type = activity_or_type if activity_or_type in GPAC_MARKETING_TYPES else (
                "LinkedIn Post" if "linkedin" in combined_low else (
                    "Instagram Post" if "instagram" in combined_low else (
                        "WhatsApp Status" if "whatsapp" in combined_low else (
                            "Exhibition / Trade Show" if "exhibition" in combined_low else "Other Marketing"
                        )
                    )
                )
            )
            conn.execute("""
                INSERT INTO gpac_marketing (
                    marketing_id, log_date, salesperson, marketing_type, channel_platform,
                    description_content, reach_audience, engagement, count, related_opportunity, next_action, notes
                ) VALUES (?, ?, ?, ?, ?, ?, 'B2B Retail', 'Active', 1, ?, ?, ?)
            """, (
                mkt_id, today_str, SALESPERSON, m_type,
                channel_platform or m_type.split()[0], summary_or_result, opp_code, next_action, notes
            ))
            return f"📣 [GPACAgent -> Marketing] Logged **{mkt_id}** ({m_type}): {summary_or_result}"

        act_id = next_gpac_id(conn, "ACT")
        a_type = activity_or_type if activity_or_type in GPAC_ACTIVITY_TYPES else (
            "Site Visit" if "site" in combined_low or "visit" in combined_low else (
                "Quotation Submitted" if "quot" in combined_low else (
                    "Sample Submission" if "sample" in combined_low else (
                        "RFQ Received" if "rfq" in combined_low else "Client Meeting"
                    )
                )
            )
        )
        conn.execute("""
            INSERT INTO gpac_activities (
                activity_id, log_date, salesperson, client, activity_type,
                purpose_result, opportunity_id, count, quality_score, next_action, next_action_date, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 100, ?, ?, ?)
        """, (
            act_id, today_str, SALESPERSON, std_client, a_type,
            summary_or_result, opp_code, next_action, next_action_date, notes
        ))
        return f"🗂️ [GPACAgent -> Activities] Logged **{act_id}** ({a_type}) for **{std_client}** [{opp_code or 'General'}]: {summary_or_result}"


# =====================================================================
# AGENT 4 TOOLSET: EXECUTIVE CALENDAR & EXTERNAL TEXT MOM PARSER
# =====================================================================
def schedule_appointment(
    title: str,
    appt_date: str,
    appt_time: str = "10:00",
    appt_type: str = "Client Meeting",
    client_name: Optional[str] = None,
    engagement_code: Optional[str] = None,
    location: Optional[str] = None
) -> str:
    std_cli = standardize_client_name(client_name or "Unassigned")
    with get_db() as conn:
        matches = find_matching_engagements(conn, f"{engagement_code or ''} {std_cli} {title}")
        eng_id = matches[0]["id"] if matches else None
        cur = conn.execute("""
            INSERT INTO appointments (appt_date, appt_time, title, appt_type, client_name, engagement_id, location, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'Scheduled')
        """, (appt_date, appt_time, title.strip(), appt_type, std_cli, eng_id, location or ""))
        cal_id = cur.lastrowid
    return f"📅 [CalendarMOMAgent] Booked **CAL-#{cal_id}** ({appt_type}) on **{appt_date} at {appt_time}** with **{std_cli}**: {title}"


def postpone_appointment(appt_id: int, new_date: str, new_time: str = "10:00", reason: Optional[str] = None) -> str:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM appointments WHERE id = ?", (appt_id,)).fetchone()
        if not row:
            return f"⚠️ Appointment CAL-#{appt_id} not found."
        conn.execute("""
            UPDATE appointments SET postponed_from_date = appt_date, appt_date = ?, appt_time = ?,
            postpone_reason = COALESCE(?, postpone_reason), status = 'Postponed'
            WHERE id = ?
        """, (new_date, new_time, reason, appt_id))
    return f"⏳ [CalendarMOMAgent] Postponed **CAL-#{appt_id}** ({row['client_name']}) from {row['appt_date']} to **{new_date} at {new_time}**."


def conclude_appointment_with_mom(
    appt_id: int,
    mom_input: str = "",
    auto_allocate_tasks: bool = True
) -> str:
    """
    Accepts structured or plain-text MOM generated by external Gemini/LLM agents.
    Deterministically extracts action items (zero extra API latency), logs the GPAC activity,
    and marks the appointment Done.
    """
    with get_db() as conn:
        ap = conn.execute(
            "SELECT a.*, e.code AS eng_code FROM appointments a LEFT JOIN engagements e ON a.engagement_id = e.id WHERE a.id = ?",
            (appt_id,)
        ).fetchone()
        if not ap:
            return f"⚠️ Appointment CAL-#{appt_id} not found."

    raw_txt = (mom_input or "").strip()
    mom_summary = raw_txt or ap["mom_summary"] or f"Completed {ap['appt_type']} with {ap['client_name']} — {ap['title']}"
    allocated_msgs = []

    if auto_allocate_tasks and raw_txt:
        for line in re.split(r"[\n;]+", raw_txt):
            clean_l = line.strip(" -•*\t1234567890.)")
            if len(clean_l) > 6 and (
                clean_l.upper().startswith("ACTION")
                or clean_l.upper().startswith("TODO")
                or any(k in clean_l.lower() for k in [" to ", "ask ", "draw", "quote", "sample", "follow", "send", "prepare", "check", "revise"])
            ):
                act_body = re.sub(r"^(?:ACTION|TODO|TASK)\s*[:\-]\s*", "", clean_l, flags=re.I).strip()
                allocated_msgs.append(add_item(content=act_body, tag="Todo/Task", engagement_query=ap["eng_code"] or ap["client_name"]))

    with get_db() as conn:
        conn.execute("""
            UPDATE appointments SET status = 'Done', mom_summary = ?, mom_json = ?, completed_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (mom_summary, json.dumps({"summary": mom_summary, "tasks_created": len(allocated_msgs)}), appt_id))

    gpac_msg = log_gpac_entry(
        target_tab="Activities",
        client_name=ap["client_name"],
        activity_or_type=ap["appt_type"] or "Client Meeting",
        summary_or_result=mom_summary[:200],
        opportunity_id=ap["eng_code"] or ""
    )

    extra = ("\n" + "\n".join(allocated_msgs)) if allocated_msgs else ""
    return f"✅ [CalendarMOMAgent] Concluded **CAL-#{appt_id}** as Done + Saved Text MOM.\n{gpac_msg}{extra}"


def format_shareable_mom(appt_id: int) -> str:
    with get_db() as conn:
        ap = conn.execute("SELECT a.*, e.code AS eng_code, e.title AS eng_title FROM appointments a LEFT JOIN engagements e ON a.engagement_id = e.id WHERE a.id = ?", (appt_id,)).fetchone()
    if not ap:
        return f"Appointment #{appt_id} not found."
    return (
        f"============================================================\n"
        f"MINUTES OF MEETING (MOM) — 800RETAIL / AL AMEEN GROUP\n"
        f"============================================================\n"
        f"Ref ID   : CAL-#{ap['id']} ({ap['appt_type']})\n"
        f"Date/Time: {ap['appt_date']} at {ap['appt_time']}\n"
        f"Client   : {ap['client_name']} [{ap['eng_code'] or 'General'}]\n"
        f"Location : {ap['location'] or 'Client Site / Office'}\n"
        f"Subject  : {ap['title']}\n"
        f"------------------------------------------------------------\n"
        f"SUMMARY & ACTION POINTS:\n"
        f"{ap['mom_summary'] or 'No MOM notes recorded yet.'}\n"
        f"============================================================"
    )


def generate_ics_invite(appt_id: int) -> str:
    with get_db() as conn:
        ap = conn.execute("SELECT * FROM appointments WHERE id = ?", (appt_id,)).fetchone()
    if not ap:
        return ""
    dt_clean = (ap["appt_date"] or date.today().isoformat()).replace("-", "")
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//800Retail//ExecutiveConsole//EN\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:800retail-cal-{ap['id']}@800retail.ae\r\n"
        f"DTSTART;VALUE=DATE:{dt_clean}\r\n"
        f"SUMMARY:{ap['appt_type']} - {ap['client_name']} ({ap['title']})\r\n"
        f"LOCATION:{ap['location'] or 'UAE'}\r\n"
        f"DESCRIPTION:{ap['mom_summary'] or ap['title']}\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )


def query_records(
    layer: Optional[str] = None,
    stakeholder_name: Optional[str] = None,
    engagement_query: Optional[str] = None
) -> str:
    search_term = (engagement_query or stakeholder_name or "").strip()
    sections = []
    with get_db() as conn:
        if engagement_query:
            engs = find_matching_engagements(conn, engagement_query)
            if engs:
                e_lines = ["🏗️ MATCHING PROJECTS & PIPELINE STATUS:"]
                for er in engs:
                    ph_info = f" | Phase: {er['project_phase']} (Tech: {er['tech_drawing_status']}, Sample: {er['sample_status']})" if er["domain"] == "ACTIVE_PROJECT" else ""
                    e_lines.append(
                        f"  • [{er['code']}] {er['client_name']} — {er['title']} ({er['domain']}) | "
                        f"Stage: {er['sales_stage']} [GPAC: {er['gpac_stage']}] | Value: AED {er['quoted_price'] or 0:,.0f}{ph_info}"
                    )
                sections.append("\n".join(e_lines))

        sql = """
            SELECT i.id, i.tag, i.status, i.content, i.target_layer, i.due_date,
                   COALESCE(s.name, 'Mohammed') AS stk_name, e.code AS eng_code, e.client_name
            FROM items i
            LEFT JOIN stakeholders s ON i.stakeholder_id = s.id
            LEFT JOIN engagements e ON i.engagement_id = e.id
            WHERE i.is_personal = 0
        """
        params = []
        if layer:
            sql += " AND i.target_layer = ?"
            params.append(layer)
        if stakeholder_name:
            c_stk = clean_person_query(stakeholder_name)
            sql += " AND (LOWER(s.name) LIKE LOWER(?) OR LOWER(i.content) LIKE LOWER(?))"
            params.extend([f"%{c_stk}%", f"%{c_stk}%"])
        if engagement_query:
            sql += " AND (UPPER(e.code) = UPPER(?) OR LOWER(e.client_name) LIKE LOWER(?) OR LOWER(e.title) LIKE LOWER(?) OR LOWER(i.content) LIKE LOWER(?))"
            params.extend([engagement_query, f"%{engagement_query}%", f"%{engagement_query}%", f"%{engagement_query}%"])
        sql += " ORDER BY CASE WHEN i.status='Pending' THEN 0 ELSE 1 END, i.id DESC LIMIT 35"
        rows = conn.execute(sql, params).fetchall()
        if rows:
            t_lines = [f"📋 9-LAYER TASKS & DISCUSSIONS ({len(rows)}):"]
            for r in rows:
                t_lines.append(f"  • #{r['id']} [{r['status']}] ({r['tag']}) @{r['stk_name']} [{r['target_layer']}] [{r['eng_code'] or 'General'}]: {r['content']}")
            sections.append("\n".join(t_lines))

    return "\n\n".join(sections) if sections else f"ℹ️ No matching records found for '{search_term or layer}'."


# =====================================================================
# SPRINT HELPERS: GPAC-LINKED MEETING MINUTES & GOOGLE DRIVE METADATA
# =====================================================================
def _extract_drive_id(url_or_id: Optional[str]) -> Optional[str]:
    raw = (url_or_id or "").strip()
    if not raw:
        return None
    for pat in (
        r"/folders/([a-zA-Z0-9_-]{10,})",
        r"/(?:file|document|spreadsheets|presentation|forms)/d/([a-zA-Z0-9_-]{10,})",
        r"[?&]id=([a-zA-Z0-9_-]{10,})",
    ):
        m = re.search(pat, raw)
        if m:
            return m.group(1)
    if not raw.startswith(("http://", "https://")) and re.fullmatch(r"[a-zA-Z0-9_-]{10,}", raw):
        return raw
    return None


def _normalize_drive_category(category: Optional[str]) -> str:
    clean = (category or "").strip()
    if not clean:
        return "General"
    low = clean.lower()
    for canon in DRIVE_ATTACHMENT_CATEGORIES:
        if canon.lower() == low:
            return canon
    return "General"


def _serialize_action_items(action_items: Optional[Union[list, str]]) -> str:
    if action_items is None:
        return "[]"
    if isinstance(action_items, str):
        raw = action_items.strip()
        if not raw:
            return "[]"
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return json.dumps(parsed, ensure_ascii=False)
            return json.dumps([parsed], ensure_ascii=False)
        except Exception:
            return json.dumps([raw], ensure_ascii=False)
    if isinstance(action_items, list):
        return json.dumps(action_items, ensure_ascii=False)
    return json.dumps([action_items], ensure_ascii=False)


def _parse_action_items(raw_json: Optional[str]) -> list:
    if not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
        return parsed if isinstance(parsed, list) else [parsed]
    except Exception:
        return []


def create_meeting_minutes(
    client_name: str = "Unassigned",
    summary_md: str = "",
    decisions_md: str = "",
    action_items: Optional[Union[list, str]] = None,
    attendees: str = "",
    meeting_date: Optional[str] = None,
    gpac_activity_id: Optional[str] = None,
    engagement_id: Optional[int] = None,
    engagement_query: Optional[str] = None,
    appointment_id: Optional[int] = None,
    drive_doc_url: Optional[str] = None,
    activity_type: str = "Client Meeting",
    auto_create_activity: bool = True,
) -> dict:
    """
    Create a meeting_minutes record linked to a valid existing or newly logged
    gpac_activity_id (plus optional engagement_id and appointment_id).
    """
    eff_date = (meeting_date or "").strip() or None
    eff_client = (client_name or "").strip() or "Unassigned"
    eff_summary = (summary_md or "").strip()
    eff_decisions = (decisions_md or "").strip()
    eff_attendees = (attendees or "").strip()
    eff_doc_url = (drive_doc_url or "").strip() or None
    actions_json = _serialize_action_items(action_items)

    with get_db() as conn:
        resolved_appt_id = None
        resolved_eng_id = None
        opp_code = ""

        if appointment_id is not None:
            ap = conn.execute(
                "SELECT id, appt_date, client_name, engagement_id FROM appointments WHERE id = ?",
                (int(appointment_id),),
            ).fetchone()
            if ap:
                resolved_appt_id = ap["id"]
                if not eff_date and ap["appt_date"]:
                    eff_date = ap["appt_date"]
                if eff_client == "Unassigned" and ap["client_name"]:
                    eff_client = ap["client_name"]
                if engagement_id is None and ap["engagement_id"] is not None:
                    resolved_eng_id = ap["engagement_id"]

        if engagement_id is not None:
            eng = conn.execute(
                "SELECT id, code, client_name FROM engagements WHERE id = ?",
                (int(engagement_id),),
            ).fetchone()
            if eng:
                resolved_eng_id = eng["id"]
                opp_code = eng["code"] or ""
                if eff_client == "Unassigned" and eng["client_name"]:
                    eff_client = eng["client_name"]
        elif resolved_eng_id is not None:
            eng = conn.execute(
                "SELECT id, code, client_name FROM engagements WHERE id = ?",
                (resolved_eng_id,),
            ).fetchone()
            if eng:
                opp_code = eng["code"] or ""
                if eff_client == "Unassigned" and eng["client_name"]:
                    eff_client = eng["client_name"]
        elif engagement_query and engagement_query.strip():
            matches = find_matching_engagements(conn, engagement_query)
            if len(matches) == 1 or (
                matches and re.search(r"\bOP-M\d{3,5}\b", engagement_query, flags=re.IGNORECASE)
            ):
                resolved_eng_id = matches[0]["id"]
                opp_code = matches[0]["code"] or ""
                if eff_client == "Unassigned" and matches[0]["client_name"]:
                    eff_client = matches[0]["client_name"]

        resolved_act_id = None
        activity_created = False
        req_act_id = (gpac_activity_id or "").strip()
        if req_act_id:
            act_row = conn.execute(
                "SELECT activity_id, log_date, client, opportunity_id FROM gpac_activities WHERE UPPER(activity_id) = UPPER(?)",
                (req_act_id,),
            ).fetchone()
            if act_row:
                resolved_act_id = act_row["activity_id"]
                if not eff_date and act_row["log_date"]:
                    eff_date = act_row["log_date"]
                if eff_client == "Unassigned" and act_row["client"]:
                    eff_client = act_row["client"]
                if resolved_eng_id is None and act_row["opportunity_id"]:
                    eng_from_act = conn.execute(
                        "SELECT id, code FROM engagements WHERE UPPER(code) = UPPER(?)",
                        (act_row["opportunity_id"],),
                    ).fetchone()
                    if eng_from_act:
                        resolved_eng_id = eng_from_act["id"]
                        opp_code = eng_from_act["code"] or ""

        eff_date = eff_date or date.today().isoformat()
        std_client = standardize_client_name(eff_client)

        if not resolved_act_id and auto_create_activity:
            resolved_act_id = next_gpac_id(conn, "ACT")
            a_type = activity_type if activity_type in GPAC_ACTIVITY_TYPES else "Client Meeting"
            purpose_snippet = (eff_summary or f"MOM logged for {std_client}")[:250]
            conn.execute(
                """
                INSERT INTO gpac_activities (
                    activity_id, log_date, salesperson, client, activity_type,
                    purpose_result, opportunity_id, count, quality_score,
                    next_action, next_action_date, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 100, '', '', ?)
                """,
                (
                    resolved_act_id,
                    eff_date,
                    SALESPERSON,
                    std_client,
                    a_type,
                    purpose_snippet,
                    opp_code,
                    eff_decisions[:250],
                ),
            )
            activity_created = True

        cur = conn.execute(
            """
            INSERT INTO meeting_minutes (
                gpac_activity_id, engagement_id, appointment_id, meeting_date,
                client_name, attendees, summary_md, decisions_md,
                action_items_json, drive_doc_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                resolved_act_id,
                resolved_eng_id,
                resolved_appt_id,
                eff_date,
                std_client,
                eff_attendees,
                eff_summary,
                eff_decisions,
                actions_json,
                eff_doc_url,
            ),
        )
        row = conn.execute("SELECT * FROM meeting_minutes WHERE id = ?", (cur.lastrowid,)).fetchone()
        result = dict(row)
        result["action_items"] = _parse_action_items(result.get("action_items_json"))
        result["activity_created"] = activity_created
        result["engagement_code"] = opp_code or None
        return result


def get_meeting_minutes(
    mom_id: Optional[int] = None,
    gpac_activity_id: Optional[str] = None,
    engagement_id: Optional[int] = None,
    appointment_id: Optional[int] = None,
    client_name: Optional[str] = None,
    limit: int = 50,
) -> list[dict]:
    """
    Retrieve meeting_minutes records filtered by MOM ID, GPAC activity ID,
    engagement, appointment, or client name.
    """
    sql = """
        SELECT m.*, e.code AS engagement_code, e.title AS engagement_title,
               a.activity_type AS gpac_activity_type, a.log_date AS gpac_activity_date
        FROM meeting_minutes m
        LEFT JOIN engagements e ON m.engagement_id = e.id
        LEFT JOIN gpac_activities a ON m.gpac_activity_id = a.activity_id
        WHERE 1 = 1
    """
    params = []
    if mom_id is not None:
        sql += " AND m.id = ?"
        params.append(int(mom_id))
    if gpac_activity_id and gpac_activity_id.strip():
        sql += " AND UPPER(m.gpac_activity_id) = UPPER(?)"
        params.append(gpac_activity_id.strip())
    if engagement_id is not None:
        sql += " AND m.engagement_id = ?"
        params.append(int(engagement_id))
    if appointment_id is not None:
        sql += " AND m.appointment_id = ?"
        params.append(int(appointment_id))
    if client_name and client_name.strip():
        std_cli = standardize_client_name(client_name)
        sql += " AND (LOWER(m.client_name) LIKE LOWER(?) OR LOWER(m.client_name) = LOWER(?))"
        params.extend([f"%{client_name.strip()}%", std_cli])

    safe_limit = max(1, min(int(limit or 50), 200))
    sql += " ORDER BY m.meeting_date DESC, m.id DESC LIMIT ?"
    params.append(safe_limit)

    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()

    results = []
    for r in rows:
        item = dict(r)
        item["action_items"] = _parse_action_items(item.get("action_items_json"))
        results.append(item)
    return results


def add_drive_attachment(
    drive_url: str,
    file_name: str,
    category: str = "General",
    drive_file_id: Optional[str] = None,
    drive_folder_id: Optional[str] = None,
    engagement_id: Optional[int] = None,
    engagement_query: Optional[str] = None,
    gpac_activity_id: Optional[str] = None,
    mom_id: Optional[int] = None,
    notes: str = "",
) -> dict:
    """
    Store a Google Drive file/photo metadata link in drive_attachments
    (strictly URL/ID metadata only — zero binary blobs stored in SQLite).
    """
    clean_url = (drive_url or "").strip()
    clean_name = (file_name or "").strip()
    if not clean_url:
        raise ValueError("drive_url is required.")
    if not clean_name:
        raise ValueError("file_name is required.")

    eff_file_id = (drive_file_id or "").strip() or _extract_drive_id(clean_url)
    eff_folder_id = (drive_folder_id or "").strip() or None
    eff_category = _normalize_drive_category(category)
    eff_notes = (notes or "").strip()

    with get_db() as conn:
        resolved_mom_id = None
        resolved_eng_id = None
        resolved_act_id = None

        if mom_id is not None:
            mom_row = conn.execute(
                "SELECT id, engagement_id, gpac_activity_id FROM meeting_minutes WHERE id = ?",
                (int(mom_id),),
            ).fetchone()
            if mom_row:
                resolved_mom_id = mom_row["id"]
                if engagement_id is None and mom_row["engagement_id"] is not None:
                    resolved_eng_id = mom_row["engagement_id"]
                if not gpac_activity_id and mom_row["gpac_activity_id"]:
                    resolved_act_id = mom_row["gpac_activity_id"]

        if engagement_id is not None:
            eng_row = conn.execute(
                "SELECT id, drive_folder_id FROM engagements WHERE id = ?",
                (int(engagement_id),),
            ).fetchone()
            if eng_row:
                resolved_eng_id = eng_row["id"]
                if not eff_folder_id and eng_row["drive_folder_id"]:
                    eff_folder_id = eng_row["drive_folder_id"]
        elif resolved_eng_id is not None:
            eng_row = conn.execute(
                "SELECT id, drive_folder_id FROM engagements WHERE id = ?",
                (resolved_eng_id,),
            ).fetchone()
            if eng_row and not eff_folder_id and eng_row["drive_folder_id"]:
                eff_folder_id = eng_row["drive_folder_id"]
        elif engagement_query and engagement_query.strip():
            matches = find_matching_engagements(conn, engagement_query)
            if len(matches) == 1 or (
                matches and re.search(r"\bOP-M\d{3,5}\b", engagement_query, flags=re.IGNORECASE)
            ):
                resolved_eng_id = matches[0]["id"]
                if not eff_folder_id and matches[0]["drive_folder_id"]:
                    eff_folder_id = matches[0]["drive_folder_id"]

        req_act_id = (gpac_activity_id or "").strip()
        if req_act_id:
            act_row = conn.execute(
                "SELECT activity_id FROM gpac_activities WHERE UPPER(activity_id) = UPPER(?)",
                (req_act_id,),
            ).fetchone()
            if act_row:
                resolved_act_id = act_row["activity_id"]

        cur = conn.execute(
            """
            INSERT INTO drive_attachments (
                drive_file_id, drive_folder_id, drive_url, file_name, category,
                engagement_id, gpac_activity_id, mom_id, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                eff_file_id,
                eff_folder_id,
                clean_url,
                clean_name,
                eff_category,
                resolved_eng_id,
                resolved_act_id,
                resolved_mom_id,
                eff_notes,
            ),
        )
        row = conn.execute("SELECT * FROM drive_attachments WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def list_drive_attachments(
    engagement_id: Optional[int] = None,
    gpac_activity_id: Optional[str] = None,
    mom_id: Optional[int] = None,
    category: Optional[str] = None,
    limit: int = 100,
) -> list[dict]:
    """
    List stored Google Drive metadata links filtered by engagement, GPAC activity,
    meeting minutes ID, or category.
    """
    sql = """
        SELECT d.*, e.code AS engagement_code, e.client_name AS engagement_client
        FROM drive_attachments d
        LEFT JOIN engagements e ON d.engagement_id = e.id
        WHERE 1 = 1
    """
    params = []
    if engagement_id is not None:
        sql += " AND d.engagement_id = ?"
        params.append(int(engagement_id))
    if gpac_activity_id and gpac_activity_id.strip():
        sql += " AND UPPER(d.gpac_activity_id) = UPPER(?)"
        params.append(gpac_activity_id.strip())
    if mom_id is not None:
        sql += " AND d.mom_id = ?"
        params.append(int(mom_id))
    if category and category.strip():
        sql += " AND LOWER(d.category) = LOWER(?)"
        params.append(_normalize_drive_category(category))

    safe_limit = max(1, min(int(limit or 100), 250))
    sql += " ORDER BY d.created_at DESC, d.id DESC LIMIT ?"
    params.append(safe_limit)

    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def format_project_drive_folder_name(
    code: str,
    client_name: str,
    title: str = "",
    domain: str = "ACTIVE_PROJECT",
) -> dict:
    """
    Deterministically format the canonical 800Retail Google Drive folder name
    and hierarchical path for an engagement.
    """
    def _clean_segment(val: str) -> str:
        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", (val or "").strip())
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" .-_")
        return cleaned

    gcfg = get_google_workspace_config()
    root_name = _clean_segment(gcfg.get("gdrive_root_folder_name") or "800Retail Executive Assistant")
    bucket = "Active_Projects" if (domain or "").upper() == "ACTIVE_PROJECT" else "Sales_Pipeline"

    seg_code = _clean_segment(code or "OP-UNASSIGNED").upper()
    seg_client = _clean_segment(standardize_client_name(client_name))
    seg_title = _clean_segment(title)
    parts = [p for p in (seg_code, seg_client, seg_title if seg_title.lower() != "general project" else "") if p]
    folder_name = " - ".join(parts)[:100].strip(" -")

    return {
        "root_folder_name": root_name,
        "root_folder_id": gcfg.get("gdrive_root_folder_id") or None,
        "bucket": bucket,
        "folder_name": folder_name,
        "folder_path": f"{root_name}/{bucket}/{folder_name}",
    }


def ensure_engagement_drive_folder(
    engagement_id_or_query: Union[int, str],
    drive_folder_id: Optional[str] = None,
    drive_folder_url: Optional[str] = None,
    create_remote: bool = False,
    only_if_active: bool = False,
) -> dict:
    """
    Format and/or persist a Google Drive folder ID & URL on an engagement.
    Safely handles missing OAuth credentials or Drive webhook config without crashing.
    """
    with get_db() as conn:
        if isinstance(engagement_id_or_query, int) and not isinstance(engagement_id_or_query, bool):
            matches = conn.execute(
                "SELECT * FROM engagements WHERE id = ?", (engagement_id_or_query,)
            ).fetchall()
        else:
            matches = find_matching_engagements(conn, str(engagement_id_or_query or ""))

        if not matches:
            return {
                "ok": False,
                "status": "not_found",
                "engagement_id": None,
                "code": None,
                "domain": None,
                "folder_name": None,
                "folder_path": None,
                "drive_folder_id": None,
                "drive_folder_url": None,
                "message": f"Engagement matching '{engagement_id_or_query}' not found.",
            }

        if (
            len(matches) > 1
            and not isinstance(engagement_id_or_query, int)
            and not re.search(r"\bOP-M\d{3,5}\b", str(engagement_id_or_query), flags=re.IGNORECASE)
        ):
            opts = ", ".join([f"{m['code']} ({m['client_name']} - {m['title']})" for m in matches])
            return {
                "ok": False,
                "status": "ambiguous",
                "engagement_id": None,
                "code": None,
                "domain": None,
                "folder_name": None,
                "folder_path": None,
                "drive_folder_id": None,
                "drive_folder_url": None,
                "message": f"Multiple engagements matched '{engagement_id_or_query}': {opts}.",
            }

        eng = matches[0]
        fmt = format_project_drive_folder_name(
            eng["code"], eng["client_name"], eng["title"], eng["domain"]
        )
        gcfg = get_google_workspace_config()

        in_url = (drive_folder_url or "").strip() or None
        in_id = (drive_folder_id or "").strip() or _extract_drive_id(in_url)
        if in_id and not in_url:
            in_url = f"https://drive.google.com/drive/folders/{in_id}"

        base_resp = {
            "ok": True,
            "engagement_id": eng["id"],
            "code": eng["code"],
            "domain": eng["domain"],
            "folder_name": fmt["folder_name"],
            "folder_path": fmt["folder_path"],
            "root_folder_id": fmt["root_folder_id"],
            "drive_folder_id": eng["drive_folder_id"] or None,
            "drive_folder_url": eng["drive_folder_url"] or None,
        }

        if in_id or in_url:
            old_id = eng["drive_folder_id"] or ""
            conn.execute(
                """
                UPDATE engagements
                SET drive_folder_id = COALESCE(?, drive_folder_id),
                    drive_folder_url = COALESCE(?, drive_folder_url),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (in_id, in_url, eng["id"]),
            )
            if in_id and in_id != old_id:
                conn.execute(
                    """
                    INSERT INTO engagement_history (
                        engagement_id, code, agent_name, field_changed, old_value, new_value, note
                    ) VALUES (?, ?, 'DriveFolderHelper', 'drive_folder_id', ?, ?, ?)
                    """,
                    (eng["id"], eng["code"], old_id or "None", in_id, fmt["folder_path"]),
                )
            base_resp.update({
                "status": "linked",
                "drive_folder_id": in_id or eng["drive_folder_id"],
                "drive_folder_url": in_url or eng["drive_folder_url"],
                "message": f"Linked Google Drive folder for {eng['code']}.",
            })
            return base_resp

        if eng["drive_folder_id"] or eng["drive_folder_url"]:
            eff_id = eng["drive_folder_id"] or _extract_drive_id(eng["drive_folder_url"])
            eff_url = eng["drive_folder_url"] or (
                f"https://drive.google.com/drive/folders/{eff_id}" if eff_id else None
            )
            if eff_id != eng["drive_folder_id"] or eff_url != eng["drive_folder_url"]:
                conn.execute(
                    "UPDATE engagements SET drive_folder_id = ?, drive_folder_url = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (eff_id, eff_url, eng["id"]),
                )
            base_resp.update({
                "status": "existing",
                "drive_folder_id": eff_id,
                "drive_folder_url": eff_url,
                "message": f"Existing Google Drive folder found for {eng['code']}.",
            })
            return base_resp

        if only_if_active and eng["domain"] != "ACTIVE_PROJECT":
            base_resp.update({
                "status": "skipped_not_active",
                "message": f"{eng['code']} is in {eng['domain']} (Drive folder provisioned when ACTIVE_PROJECT).",
            })
            return base_resp

        if not create_remote:
            base_resp.update({
                "status": "formatted_only",
                "message": f"Prepared Drive folder path for {eng['code']} (not yet provisioned remotely).",
            })
            return base_resp

        webhook_url = os.getenv("GDRIVE_WEBHOOK_URL", "").strip()
        token_path = gcfg.get("oauth_token_file") or ""
        creds_path = gcfg.get("oauth_credentials_file") or ""
        has_oauth_files = bool(
            (token_path and os.path.exists(token_path))
            or (creds_path and os.path.exists(creds_path))
        )

        if not webhook_url and not has_oauth_files:
            base_resp.update({
                "status": "pending_credentials",
                "message": (
                    f"Formatted Drive path '{fmt['folder_path']}' for {eng['code']}, "
                    "but no Google Drive webhook or OAuth credentials are configured yet."
                ),
            })
            return base_resp

        if webhook_url:
            try:
                import urllib.request

                payload = json.dumps({
                    "action": "ensure_project_folder",
                    "code": eng["code"],
                    "client_name": eng["client_name"],
                    "title": eng["title"],
                    "domain": eng["domain"],
                    "folder_name": fmt["folder_name"],
                    "folder_path": fmt["folder_path"],
                    "root_folder_id": fmt["root_folder_id"],
                }).encode("utf-8")
                req = urllib.request.Request(
                    webhook_url,
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=8) as resp:
                    body = json.loads(resp.read().decode("utf-8") or "{}")
                r_url = (body.get("drive_folder_url") or body.get("folder_url") or "").strip() or None
                r_id = (body.get("drive_folder_id") or body.get("folder_id") or "").strip() or _extract_drive_id(r_url)
                if r_id and not r_url:
                    r_url = f"https://drive.google.com/drive/folders/{r_id}"
                if r_id or r_url:
                    conn.execute(
                        "UPDATE engagements SET drive_folder_id = ?, drive_folder_url = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (r_id, r_url, eng["id"]),
                    )
                    base_resp.update({
                        "status": "created_remote",
                        "drive_folder_id": r_id,
                        "drive_folder_url": r_url,
                        "message": f"Provisioned Google Drive folder for {eng['code']} via webhook.",
                    })
                    return base_resp
                base_resp.update({
                    "status": "remote_unavailable",
                    "message": f"Drive webhook returned no folder ID/URL; formatted path retained for {eng['code']}.",
                })
                return base_resp
            except Exception as exc:
                base_resp.update({
                    "status": "remote_unavailable",
                    "message": f"Drive webhook unavailable ({exc}); formatted path retained for {eng['code']}.",
                })
                return base_resp

        base_resp.update({
            "status": "pending_oauth_client",
            "message": (
                f"OAuth credentials detected for {eng['code']}; pass drive_folder_id/drive_folder_url "
                "or configure GDRIVE_WEBHOOK_URL to provision automatically."
            ),
        })
        return base_resp
