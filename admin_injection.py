# -*- coding: utf-8 -*-
"""
Direct SQLite Admin Reset & Clean Seed Injector for C:\\Exec_Assistant_V3\\
Preserves the 42-member stakeholders table while resetting engagements, items, and appointments.
"""
from datetime import date
from config import SALESPERSON, INTERNAL_TO_GPAC_STAGE, GPAC_STAGE_PROBS
from database import get_db, init_db, next_gpac_id, rebuild_fts_once, sync_gpac_counters
from tools import standardize_client_name, resolve_internal_stakeholder

CLEAN_SEED_DATA = {
    "clear_client_stakeholders": False,
    "engagements": [
        {
            "code": "OP-M0001", "client_name": "AD Coops", "title": "Mega Mall",
            "sector": "Hypermarket", "domain": "SALES_PIPELINE", "sales_stage": "Client Discussion",
            "quoted_price": 0.0, "next_action": "Follow up on vendor portal registration"
        },
        {
            "code": "OP-M0002", "client_name": "Wanzl", "title": "Project Al Khail Geant",
            "sector": "Hypermarket", "domain": "ACTIVE_PROJECT", "sales_stage": "Converted to Project",
            "project_phase": "Pre-Production (Tech & Samples)", "tech_drawing_status": "In Progress",
            "sample_status": "Submitted", "quoted_price": 39000.0, "advance_collected": 1
        },
        {
            "code": "OP-M0009", "client_name": "Ajman Cooperative Society", "title": "Project Jurf - Lighting",
            "sector": "Hypermarket", "domain": "SALES_PIPELINE", "sales_stage": "Quotation & Negotiation",
            "quoted_price": 85000.0
        },
        {
            "code": "OP-M0010", "client_name": "Ajman Cooperative Society", "title": "Project Jurf - Fruits & Veg",
            "sector": "Hypermarket", "domain": "SALES_PIPELINE", "sales_stage": "Concept Design",
            "quoted_price": 62000.0
        }
    ],
    "items": [
        {
            "engagement_code": "OP-M0002", "stakeholder_name": "Ashwin",
            "tag": "Todo/Task", "content": "Finalize checkout shop drawings for Wanzl Al Khail Geant",
            "due_date": date.today().isoformat()
        }
    ],
    "appointments": [
        {
            "appt_date": date.today().isoformat(), "appt_time": "10:30 AM",
            "appt_type": "Client Meeting", "client_name": "Wanzl",
            "engagement_code": "OP-M0002", "title": "Review sample finishes and shop drawings",
            "location": "Al Khail Geant Site"
        }
    ]
}

def run_direct_admin_inject(payload: dict):
    init_db()
    with get_db() as conn:
        for table in ["gpac_pipeline_logs", "gpac_activities", "gpac_sales_actuals", "gpac_collections", "gpac_marketing", "appointments", "items", "engagement_history", "agent_messages", "engagements"]:
            conn.execute(f"DELETE FROM {table}")
            conn.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
        for eng in payload.get("engagements", []):
            code_val = eng.get("code") or next_gpac_id(conn, "OP")
            cli_val = standardize_client_name(eng.get("client_name", "Unassigned"))
            stg_val = eng.get("sales_stage", "Client Discussion")
            gpac_stg = INTERNAL_TO_GPAC_STAGE.get(stg_val, "Qualified")
            val_aed = float(eng.get("quoted_price", 0.0) or 0.0)
            prob = GPAC_STAGE_PROBS.get(gpac_stg, 0.25)
            conn.execute("INSERT OR IGNORE INTO stakeholders (name, organization, layer, linked_engagement_code) VALUES (?, ?, 'Client', ?)", (cli_val, cli_val, code_val))
            c_row = conn.execute("SELECT id FROM stakeholders WHERE LOWER(name) = LOWER(?) AND layer = 'Client'", (cli_val,)).fetchone()
            conn.execute("""
                INSERT INTO engagements (code, title, client_name, sector, client_id, domain, sales_stage, gpac_stage, quoted_price, project_phase, tech_drawing_status, sample_status, advance_collected)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (code_val, eng.get("title"), cli_val, eng.get("sector", "General"), c_row["id"] if c_row else None, eng.get("domain", "SALES_PIPELINE"), stg_val, gpac_stg, val_aed, eng.get("project_phase"), eng.get("tech_drawing_status", "Pending"), eng.get("sample_status", "Pending"), 1 if eng.get("advance_collected") else 0))
            conn.execute("""
                INSERT OR REPLACE INTO gpac_pipeline_logs (opportunity_id, date_added, salesperson, client, project, sector, stage, value_aed, probability, weighted_value, status)
                VALUES (?, DATE('now'), ?, ?, ?, ?, ?, ?, ?, ?, 'Open')
            """, (code_val, SALESPERSON, cli_val, eng.get("title"), eng.get("sector", "General"), gpac_stg, val_aed, prob, round(val_aed * prob, 2)))
        for item in payload.get("items", []):
            stk_id, _, res_lyr = resolve_internal_stakeholder(conn, item.get("stakeholder_name"), item.get("content", ""), forbid_client_assignee=True)
            e_row = conn.execute("SELECT id FROM engagements WHERE UPPER(code) = UPPER(?)", (item.get("engagement_code", ""),)).fetchone()
            conn.execute("INSERT INTO items (engagement_id, stakeholder_id, target_layer, tag, is_personal, content, due_date) VALUES (?, ?, ?, ?, 0, ?, ?)", (e_row["id"] if e_row else None, stk_id, res_lyr, item.get("tag", "Todo/Task"), item.get("content"), item.get("due_date")))
        for ap in payload.get("appointments", []):
            e_row = conn.execute("SELECT id FROM engagements WHERE UPPER(code) = UPPER(?)", (ap.get("engagement_code", ""),)).fetchone()
            conn.execute("INSERT INTO appointments (appt_date, appt_time, title, appt_type, client_name, engagement_id, location) VALUES (?, ?, ?, ?, ?, ?, ?)", (ap.get("appt_date"), ap.get("appt_time"), ap.get("title"), ap.get("appt_type"), standardize_client_name(ap.get("client_name")), e_row["id"] if e_row else None, ap.get("location", "")))
        rebuild_fts_once(conn)
        sync_gpac_counters(conn)
    print("✅ Clean Seed Injection Complete in C:\\Exec_Assistant_V3\\executive_assistant.db!")

if __name__ == "__main__":
    run_direct_admin_inject(CLEAN_SEED_DATA)