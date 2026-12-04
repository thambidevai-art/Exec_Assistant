# -*- coding: utf-8 -*-
"""
MODULE 6: vps_data_migrator.py — Safe VPS Legacy SQLite Merger & Idempotent Dec 4 Task Preloader
Preserves 100% of existing VPS data while merging into the upgraded schema,
and additively preloads the 31 Dec 4 action items (with strict Personal Vault isolation).
"""
import os
import shutil
import sqlite3
import argparse
from datetime import datetime
from pathlib import Path
from typing import Optional

from config import DB_PATH
from database import get_db, init_db, sync_gpac_counters, rebuild_fts_once
from tools import resolve_internal_stakeholder, find_matching_engagements

PRELOAD_BATCH_KEY = "DEC4_2026_TASKS_V1"

# 31 Preloaded Action Items (Items 1-29 Business Tasks, Items 30-31 Personal Vault)
DEC4_PRELOAD_TASKS: list[dict] = [
    {
        "num": 1, "assignee": "Sandra", "self_owned": False, "is_personal": False,
        "project": "Milano – Kuwait (Alshaya)",
        "content": "[Milano – Kuwait (Alshaya)] Draft & send reply email addressing client feedback from Team Alshaya. [URGENT & IMPORTANT — Today 12:00 PM]",
        "due_date": "2026-12-04", "layer_hint": "Key Accounts",
    },
    {
        "num": 2, "assignee": "Sandra", "self_owned": False, "is_personal": False,
        "project": "Milano – Kuwait (Alshaya)",
        "content": "[Milano – Kuwait (Alshaya)] Follow up on additional accessories required & finalize shipment details. [Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Key Accounts",
    },
    {
        "num": 3, "assignee": "Sandra", "self_owned": False, "is_personal": False,
        "project": "Citymax",
        "content": "[Citymax] Prepare and issue quotation for client-approved design. [Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Key Accounts",
    },
    {
        "num": 4, "assignee": "Sandra", "self_owned": False, "is_personal": False,
        "project": "Alshaya Group (Portal)",
        "content": "[Alshaya Group (Portal)] Check portal for any new inquiries and send out acknowledgment. [Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Key Accounts",
    },
    {
        "num": 5, "assignee": "Noufal", "self_owned": False, "is_personal": False,
        "project": "Centerpoint (Prototype)",
        "content": "[Centerpoint (Prototype)] Finalize pricing, incorporate prototype timeline from Dushyanth & send quote. [In Progress (Dushyanth reverting) — Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Key Accounts",
    },
    {
        "num": 6, "assignee": "Noufal", "self_owned": False, "is_personal": False,
        "project": "Centerpoint (2nd Table)",
        "content": "[Centerpoint (2nd Table)] Get delivery/execution timeline from Dushyanth for approved quote & share with client. [Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Key Accounts",
    },
    {
        "num": 7, "assignee": "Noufal", "self_owned": False, "is_personal": False,
        "project": "Wanzl",
        "content": "[Wanzl] (Noufal & Dushyanth) Finalize technical solution for hinge mechanism. [In Progress (Dushyanth arranging new hinge) — Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Key Accounts",
    },
    {
        "num": 8, "assignee": "Noufal", "self_owned": False, "is_personal": False,
        "project": "Day To Day – Oman",
        "content": "[Day To Day – Oman] Compile project quotation for upcoming Oman project. [Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Key Accounts",
    },
    {
        "num": 9, "assignee": "Noufal", "self_owned": False, "is_personal": False,
        "project": "Day To Day (Overall)",
        "content": "[Day To Day (Overall)] (Noufal & Thambi) Compile all quotations and payment details together ahead of next week's closure. [Tomorrow (Dec 5)]",
        "due_date": "2026-12-05", "layer_hint": "Key Accounts",
    },
    {
        "num": 10, "assignee": "Noufal", "self_owned": False, "is_personal": False,
        "project": "Day To Day – Satwa",
        "content": "[Day To Day – Satwa] (Noufal & Thambi) Check current project status & compile all details (Thambi to discuss install dates). [Tomorrow (Dec 5)]",
        "due_date": "2026-12-05", "layer_hint": "Key Accounts",
    },
    {
        "num": 11, "assignee": "Noufal", "self_owned": False, "is_personal": False,
        "project": "Prakash Trading",
        "content": "[Prakash Trading] (Noufal & Thambi) Compile quotation/financial values, identify friction points & conclude internal review. [Tomorrow (Dec 5)]",
        "due_date": "2026-12-05", "layer_hint": "Key Accounts",
    },
    {
        "num": 12, "assignee": "Dushyanth", "self_owned": False, "is_personal": False,
        "project": "AD Coops",
        "content": "[Adcoop (Shelves)] Complete shelves rectification work for despatch. [URGENT — Ongoing; ready for despatch tomorrow (Dec 5)]",
        "due_date": "2026-12-05", "layer_hint": "Production Team",
    },
    {
        "num": 13, "assignee": "Dushyanth", "self_owned": False, "is_personal": False,
        "project": "Centerpoint (Timelines)",
        "content": "[Centerpoint (Timelines)] Revert on prototype timeline (confirmed) & provide 2nd table timeline to Noufal. [In Progress — Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Production Team",
    },
    {
        "num": 14, "assignee": "Dushyanth", "self_owned": False, "is_personal": False,
        "project": "Nihal Residences",
        "content": "[Nihal Residences (Kitchen)] Arrange team member/technician to visit site & verify measurement accuracy. [Action Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Production Team",
    },
    {
        "num": 15, "assignee": "Dushyanth", "self_owned": False, "is_personal": False,
        "project": "Ajman Cooperative Society",
        "content": "[Ajman Coop – Lighting] (Dushyanth & Salman) Arrange site visit for Ajman Coop Lighting Project. [In Progress (Salman confirmed existing light removal feasible) — Today]",
        "due_date": "2026-12-04", "layer_hint": "Production Team",
    },
    {
        "num": 16, "assignee": "Hisham", "self_owned": False, "is_personal": False,
        "project": "Ajman Cooperative Society",
        "content": "[Ajman Coop (Bulkhead)] Deliver bulkhead design (handoff to Merin). [In Progress (Promised for today) — Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Concept Design Team",
    },
    {
        "num": 17, "assignee": "Merin", "self_owned": False, "is_personal": False,
        "project": "Ajman Cooperative Society",
        "content": "[Ajman Coop (Bulkhead)] Prepare & provide quotation for bulkhead design to send to client. [Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Key Accounts",
    },
    {
        "num": 18, "assignee": "Nandhana", "self_owned": False, "is_personal": False,
        "project": "Pitstop (Pi Stop)",
        "content": "[Pitstop (Pi Stop)] Complete layout work started on client plan & follow up. [In Progress (Completion expected today) — Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Concept Design Team",
    },
    {
        "num": 19, "assignee": "Attiya", "self_owned": False, "is_personal": False,
        "project": "AD Coops",
        "content": "[Adcoop (Completed)] (Athiya & Thambi) Discuss & finalize all invoice details ahead of Monday's client meeting. [Tomorrow (Dec 5)]",
        "due_date": "2026-12-05", "layer_hint": "Key Accounts",
    },
    {
        "num": 20, "assignee": None, "self_owned": True, "is_personal": False,
        "project": "Dalma Mall",
        "content": "[Dalma Mall, Abu Dhabi] Review ready quotation (style, tone/manner, contents) & send to client. [NOON DEADLINE — Today 12:00 PM]",
        "due_date": "2026-12-04", "layer_hint": "Management",
    },
    {
        "num": 21, "assignee": None, "self_owned": True, "is_personal": False,
        "project": "Nihal Residences",
        "content": "[Nihal Residences (Kitchen)] Call & follow up with Mr. Nihal; brief Dushyanth on site measurement check. [NOON DEADLINE — Today 12:00 PM]",
        "due_date": "2026-12-04", "layer_hint": "Management",
    },
    {
        "num": 22, "assignee": None, "self_owned": True, "is_personal": False,
        "project": "Viva Supermarket",
        "content": "[Viva Supermarket] Start layout & design improvement proposal today; conclude full proposal tomorrow. [URGENT & IMPORTANT — Tomorrow (Dec 5)]",
        "due_date": "2026-12-05", "layer_hint": "Management",
    },
    {
        "num": 23, "assignee": None, "self_owned": True, "is_personal": False,
        "project": "Annual Report & 2027 Plan",
        "content": "[Annual Report & 2027 Plan] Compile completed projects, full open pipeline & update all relevant project data. [In Progress — Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Management",
    },
    {
        "num": 24, "assignee": None, "self_owned": True, "is_personal": False,
        "project": "Sales Head Proposal (Fahad)",
        "content": "[Sales Head Proposal (Fahad)] Review Fahad's company proposal & add input points for tomorrow's presentation. [Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Management",
    },
    {
        "num": 25, "assignee": None, "self_owned": True, "is_personal": False,
        "project": "Wanzl",
        "content": "[Wanzl] Check client email on additional sample requirement, verify need & close matter. [Today (Dec 4)]",
        "due_date": "2026-12-04", "layer_hint": "Management",
    },
    {
        "num": 26, "assignee": None, "self_owned": True, "is_personal": False,
        "project": "Ajman Cooperative Society",
        "content": "[Ajman Coop – Lighting] Discuss with Mr. Fahad removal of existing lighting structure. [Tomorrow (Dec 5)]",
        "due_date": "2026-12-05", "layer_hint": "Management",
    },
    {
        "num": 27, "assignee": None, "self_owned": True, "is_personal": False,
        "project": "AD Coops",
        "content": "[Adcoop (Shelves Despatch)] Speak with Despatch Department to schedule delivery once rectified shelves are ready. [Tomorrow (Dec 5)]",
        "due_date": "2026-12-05", "layer_hint": "Execution Team",
    },
    {
        "num": 28, "assignee": None, "self_owned": True, "is_personal": False,
        "project": "AD Coops",
        "content": "[Adcoop (Completed)] Attend client meeting with finalized invoice package. [Monday (Dec 7)]",
        "due_date": "2026-12-07", "layer_hint": "Management",
    },
    {
        "num": 29, "assignee": None, "self_owned": True, "is_personal": False,
        "project": "Day To Day",
        "content": "[Day To Day / Satwa / Prakash] Conclude payment discussions, Satwa install dates & Prakash settlement with clients. [Next Week]",
        "due_date": "2026-12-08", "layer_hint": "Management",
    },
    {
        "num": 30, "assignee": None, "self_owned": True, "is_personal": True,
        "project": "Sharjah Islamic School (Personal)",
        "content": "[Sharjah Islamic School (Personal)] Discuss with Mr. Najib to request influence for son Azad's KG1 admission. [NOON DEADLINE — Today 12:00 PM]",
        "due_date": "2026-12-04", "layer_hint": "Management",
    },
    {
        "num": 31, "assignee": None, "self_owned": True, "is_personal": True,
        "project": "HR – Vacation (Personal)",
        "content": "[HR – Vacation (Personal)] Check available vacation leave days with HR and discuss vacation dates. [Tomorrow (Dec 5)]",
        "due_date": "2026-12-05", "layer_hint": "Management",
    },
]


def _ensure_inbox_table(conn: sqlite3.Connection) -> None:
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


def preload_dec4_tasks(force: bool = False) -> dict:
    """
    Additively & idempotently preloads the 31 Dec 4 action items without disturbing
    existing VPS tasks or GPAC tables. Records a batch marker in inbox_items so
    restarts won't re-insert intentionally deleted tasks unless force=True.
    """
    init_db()
    inserted_work = 0
    inserted_personal = 0
    skipped = 0

    with get_db() as conn:
        _ensure_inbox_table(conn)
        already_applied = conn.execute(
            "SELECT id FROM inbox_items WHERE source = 'preload_batch' AND raw_text = ? LIMIT 1",
            (PRELOAD_BATCH_KEY,),
        ).fetchone()
        if already_applied and not force:
            return {
                "ok": True,
                "status": "already_applied",
                "inserted_work": 0,
                "inserted_personal": 0,
                "skipped": len(DEC4_PRELOAD_TASKS),
                "message": "Dec 4 task batch was already preloaded.",
            }

        for spec in DEC4_PRELOAD_TASKS:
            is_p = 1 if spec["is_personal"] else 0
            content = spec["content"].strip()
            exists = conn.execute(
                "SELECT id FROM items WHERE is_personal = ? AND LOWER(TRIM(content)) = LOWER(TRIM(?)) LIMIT 1",
                (is_p, content),
            ).fetchone()
            if exists:
                skipped += 1
                continue

            if is_p:
                conn.execute(
                    """
                    INSERT INTO items (tag, is_personal, content, status, due_date)
                    VALUES ('Todo/Task', 1, ?, 'Pending', ?)
                    """,
                    (content, spec["due_date"]),
                )
                inserted_personal += 1
                continue

            if spec["self_owned"]:
                stk_id = None
                res_layer = spec.get("layer_hint") or "Management"
            else:
                stk_id, _, res_layer = resolve_internal_stakeholder(
                    conn,
                    raw_person_or_hint=spec["assignee"],
                    content_hint=content,
                    explicit_layer=spec.get("layer_hint"),
                    forbid_client_assignee=True,
                )

            eng_id = None
            matches = find_matching_engagements(conn, spec["project"])
            if len(matches) == 1:
                eng_id = matches[0]["id"]

            conn.execute(
                """
                INSERT INTO items (
                    engagement_id, stakeholder_id, target_layer, tag,
                    is_personal, content, status, due_date
                ) VALUES (?, ?, ?, 'Todo/Task', 0, ?, 'Pending', ?)
                """,
                (eng_id, stk_id, res_layer, content, spec["due_date"]),
            )
            inserted_work += 1

        if not already_applied:
            conn.execute(
                """
                INSERT INTO inbox_items (raw_text, source, routed_target, target_id, is_personal, status)
                VALUES (?, 'preload_batch', 'items', ?, 0, 'Applied')
                """,
                (PRELOAD_BATCH_KEY, inserted_work + inserted_personal),
            )
        rebuild_fts_once(conn)

    total_ins = inserted_work + inserted_personal
    return {
        "ok": True,
        "status": "applied",
        "inserted_work": inserted_work,
        "inserted_personal": inserted_personal,
        "skipped": skipped,
        "message": (
            f"Preloaded {total_ins} Dec 4 tasks ({inserted_work} business, {inserted_personal} personal vault; "
            f"{skipped} already present)."
        ),
    }


def _relink_unmatched_items(conn: sqlite3.Connection) -> int:
    """Attempts to link unlinked business tasks to uniquely matching engagements after a VPS import."""
    rows = conn.execute(
        "SELECT id, content FROM items WHERE is_personal = 0 AND engagement_id IS NULL"
    ).fetchall()
    linked = 0
    for r in rows:
        matches = find_matching_engagements(conn, r["content"] or "")
        if len(matches) == 1:
            conn.execute("UPDATE items SET engagement_id = ? WHERE id = ?", (matches[0]["id"], r["id"]))
            linked += 1
    return linked


def import_legacy_vps_db(source_db_path: str, dry_run: bool = False) -> dict:
    """
    Safely merges all data from an older VPS executive_assistant.db into the active
    database (DB_PATH) without deleting current data, remapping foreign keys and
    deduplicating rows idempotently. Creates a .bak backup before writing.
    """
    src_path = os.path.abspath((source_db_path or "").strip())
    if not src_path or not os.path.isfile(src_path):
        return {"ok": False, "message": f"Source database not found: {source_db_path}"}

    target_path = os.path.abspath(DB_PATH)
    if os.path.normcase(src_path) == os.path.normcase(target_path):
        init_db()
        return {
            "ok": True,
            "status": "in_place_upgraded",
            "backup_path": None,
            "counts": {},
            "message": "Source is already the active database — verified idempotent schema upgrade in place.",
        }

    init_db()
    backup_path = None
    if not dry_run and os.path.isfile(target_path):
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = f"{target_path}.{ts}.bak"
        shutil.copy2(target_path, backup_path)

    src_uri = Path(src_path).as_uri() + "?mode=ro"
    src_conn = sqlite3.connect(src_uri, uri=True)
    src_conn.row_factory = sqlite3.Row

    counts = {
        "stakeholders": 0,
        "engagements": 0,
        "engagement_history": 0,
        "items": 0,
        "appointments": 0,
        "gpac_pipeline_logs": 0,
        "gpac_activities": 0,
        "gpac_sales_actuals": 0,
        "gpac_collections": 0,
        "gpac_marketing": 0,
        "notes_ideas": 0,
        "meeting_minutes": 0,
        "drive_attachments": 0,
        "relinked_items": 0,
    }

    try:
        src_tables = {
            r[0] for r in src_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        def _src_cols(tbl: str) -> set[str]:
            if tbl not in src_tables:
                return set()
            return {r[1] for r in src_conn.execute(f"PRAGMA table_info({tbl})").fetchall()}

        with get_db() as dst_conn:
            def _dst_cols(tbl: str) -> set[str]:
                return {r[1] for r in dst_conn.execute(f"PRAGMA table_info({tbl})").fetchall()}

            # 1. Stakeholders (remap old id -> target id)
            stk_map: dict[int, int] = {}
            if "stakeholders" in src_tables:
                for s in src_conn.execute("SELECT * FROM stakeholders").fetchall():
                    s_dict = dict(s)
                    old_id = s_dict["id"]
                    existing = dst_conn.execute(
                        "SELECT id FROM stakeholders WHERE LOWER(name) = LOWER(?) AND layer = ? LIMIT 1",
                        (s_dict.get("name", ""), s_dict.get("layer", "Key Accounts")),
                    ).fetchone()
                    if existing:
                        stk_map[old_id] = existing["id"]
                    else:
                        if not dry_run:
                            cur = dst_conn.execute(
                                """
                                INSERT OR IGNORE INTO stakeholders (name, organization, layer, linked_engagement_code)
                                VALUES (?, ?, ?, ?)
                                """,
                                (
                                    s_dict.get("name", ""),
                                    s_dict.get("organization"),
                                    s_dict.get("layer", "Key Accounts"),
                                    s_dict.get("linked_engagement_code"),
                                ),
                            )
                            new_row = dst_conn.execute(
                                "SELECT id FROM stakeholders WHERE LOWER(name) = LOWER(?) AND layer = ? LIMIT 1",
                                (s_dict.get("name", ""), s_dict.get("layer", "Key Accounts")),
                            ).fetchone()
                            if new_row:
                                stk_map[old_id] = new_row["id"]
                            elif cur.lastrowid:
                                stk_map[old_id] = cur.lastrowid
                        counts["stakeholders"] += 1

            # 2. Engagements (match by code, remap old id -> target id)
            eng_map: dict[int, int] = {}
            if "engagements" in src_tables:
                common = sorted((_src_cols("engagements") & _dst_cols("engagements")) - {"id"})
                for e in src_conn.execute("SELECT * FROM engagements ORDER BY id ASC").fetchall():
                    ed = dict(e)
                    old_id = ed["id"]
                    code = (ed.get("code") or "").strip()
                    existing = dst_conn.execute(
                        "SELECT id FROM engagements WHERE UPPER(code) = UPPER(?) LIMIT 1", (code,)
                    ).fetchone()
                    if existing:
                        eng_map[old_id] = existing["id"]
                    else:
                        if "client_id" in ed and ed["client_id"] is not None:
                            ed["client_id"] = stk_map.get(ed["client_id"])
                        if not dry_run:
                            placeholders = ", ".join(["?"] * len(common))
                            cols_sql = ", ".join(common)
                            cur = dst_conn.execute(
                                f"INSERT INTO engagements ({cols_sql}) VALUES ({placeholders})",
                                [ed.get(c) for c in common],
                            )
                            eng_map[old_id] = cur.lastrowid
                        counts["engagements"] += 1

            # 3. Engagement History
            if "engagement_history" in src_tables:
                common = sorted((_src_cols("engagement_history") & _dst_cols("engagement_history")) - {"id"})
                if common:
                    for h in src_conn.execute("SELECT * FROM engagement_history ORDER BY id ASC").fetchall():
                        hd = dict(h)
                        if "engagement_id" in hd and hd["engagement_id"] is not None:
                            hd["engagement_id"] = eng_map.get(hd["engagement_id"])
                        dup = dst_conn.execute(
                            """
                            SELECT id FROM engagement_history
                            WHERE COALESCE(code,'') = COALESCE(?,'')
                              AND COALESCE(field_changed,'') = COALESCE(?,'')
                              AND COALESCE(new_value,'') = COALESCE(?,'')
                              AND COALESCE(changed_at,'') = COALESCE(?,'')
                            LIMIT 1
                            """,
                            (hd.get("code"), hd.get("field_changed"), hd.get("new_value"), hd.get("changed_at")),
                        ).fetchone()
                        if dup:
                            continue
                        if not dry_run:
                            placeholders = ", ".join(["?"] * len(common))
                            dst_conn.execute(
                                f"INSERT INTO engagement_history ({', '.join(common)}) VALUES ({placeholders})",
                                [hd.get(c) for c in common],
                            )
                        counts["engagement_history"] += 1

            # 4. Items (deduplicated by normalized content + is_personal + due_date)
            if "items" in src_tables:
                common = sorted((_src_cols("items") & _dst_cols("items")) - {"id"})
                for it in src_conn.execute("SELECT * FROM items ORDER BY id ASC").fetchall():
                    itd = dict(it)
                    if "engagement_id" in itd and itd["engagement_id"] is not None:
                        itd["engagement_id"] = eng_map.get(itd["engagement_id"])
                    if "stakeholder_id" in itd and itd["stakeholder_id"] is not None:
                        itd["stakeholder_id"] = stk_map.get(itd["stakeholder_id"])
                    dup = dst_conn.execute(
                        """
                        SELECT id FROM items
                        WHERE is_personal = ?
                          AND LOWER(TRIM(content)) = LOWER(TRIM(?))
                          AND COALESCE(due_date, '') = COALESCE(?, '')
                        LIMIT 1
                        """,
                        (int(itd.get("is_personal") or 0), itd.get("content") or "", itd.get("due_date") or ""),
                    ).fetchone()
                    if dup:
                        continue
                    if not dry_run:
                        placeholders = ", ".join(["?"] * len(common))
                        dst_conn.execute(
                            f"INSERT INTO items ({', '.join(common)}) VALUES ({placeholders})",
                            [itd.get(c) for c in common],
                        )
                    counts["items"] += 1

            # 5. Appointments (remap FKs & map old appointment id -> target id)
            appt_map: dict[int, int] = {}
            if "appointments" in src_tables:
                common = sorted((_src_cols("appointments") & _dst_cols("appointments")) - {"id"})
                for ap in src_conn.execute("SELECT * FROM appointments ORDER BY id ASC").fetchall():
                    apd = dict(ap)
                    old_id = apd["id"]
                    if "engagement_id" in apd and apd["engagement_id"] is not None:
                        apd["engagement_id"] = eng_map.get(apd["engagement_id"])
                    if "stakeholder_id" in apd and apd["stakeholder_id"] is not None:
                        apd["stakeholder_id"] = stk_map.get(apd["stakeholder_id"])
                    dup = dst_conn.execute(
                        """
                        SELECT id FROM appointments
                        WHERE appt_date = ? AND COALESCE(appt_time, '') = COALESCE(?, '')
                          AND LOWER(TRIM(title)) = LOWER(TRIM(?))
                        LIMIT 1
                        """,
                        (apd.get("appt_date"), apd.get("appt_time") or "", apd.get("title") or ""),
                    ).fetchone()
                    if dup:
                        appt_map[old_id] = dup["id"]
                        continue
                    if not dry_run:
                        placeholders = ", ".join(["?"] * len(common))
                        cur = dst_conn.execute(
                            f"INSERT INTO appointments ({', '.join(common)}) VALUES ({placeholders})",
                            [apd.get(c) for c in common],
                        )
                        appt_map[old_id] = cur.lastrowid
                    counts["appointments"] += 1

            # 6. All 5 GPAC Tables (INSERT OR IGNORE by natural primary keys)
            gpac_tables = [
                ("gpac_pipeline_logs", "opportunity_id"),
                ("gpac_activities", "activity_id"),
                ("gpac_sales_actuals", "order_id"),
                ("gpac_collections", "collection_id"),
                ("gpac_marketing", "marketing_id"),
            ]
            for tbl, pk_col in gpac_tables:
                if tbl not in src_tables:
                    continue
                common = sorted(_src_cols(tbl) & _dst_cols(tbl))
                if pk_col not in common:
                    continue
                for row in src_conn.execute(f"SELECT * FROM {tbl}").fetchall():
                    rd = dict(row)
                    exists = dst_conn.execute(
                        f"SELECT 1 FROM {tbl} WHERE {pk_col} = ? LIMIT 1", (rd.get(pk_col),)
                    ).fetchone()
                    if exists:
                        continue
                    if not dry_run:
                        placeholders = ", ".join(["?"] * len(common))
                        dst_conn.execute(
                            f"INSERT OR IGNORE INTO {tbl} ({', '.join(common)}) VALUES ({placeholders})",
                            [rd.get(c) for c in common],
                        )
                    counts[tbl] += 1

            # 7. Newer Sprint Tables (if source DB already had them)
            if "notes_ideas" in src_tables:
                common = sorted((_src_cols("notes_ideas") & _dst_cols("notes_ideas")) - {"id"})
                for n in src_conn.execute("SELECT * FROM notes_ideas ORDER BY id ASC").fetchall():
                    nd = dict(n)
                    if "engagement_id" in nd and nd["engagement_id"] is not None:
                        nd["engagement_id"] = eng_map.get(nd["engagement_id"])
                    dup = dst_conn.execute(
                        "SELECT id FROM notes_ideas WHERE is_personal = ? AND LOWER(TRIM(title)) = LOWER(TRIM(?)) LIMIT 1",
                        (int(nd.get("is_personal") or 0), nd.get("title") or ""),
                    ).fetchone()
                    if dup:
                        continue
                    if not dry_run:
                        placeholders = ", ".join(["?"] * len(common))
                        dst_conn.execute(
                            f"INSERT INTO notes_ideas ({', '.join(common)}) VALUES ({placeholders})",
                            [nd.get(c) for c in common],
                        )
                    counts["notes_ideas"] += 1

            mom_map: dict[int, int] = {}
            if "meeting_minutes" in src_tables:
                common = sorted((_src_cols("meeting_minutes") & _dst_cols("meeting_minutes")) - {"id"})
                for m in src_conn.execute("SELECT * FROM meeting_minutes ORDER BY id ASC").fetchall():
                    md = dict(m)
                    old_id = md["id"]
                    if "engagement_id" in md and md["engagement_id"] is not None:
                        md["engagement_id"] = eng_map.get(md["engagement_id"])
                    if "appointment_id" in md and md["appointment_id"] is not None:
                        md["appointment_id"] = appt_map.get(md["appointment_id"])
                    dup = dst_conn.execute(
                        "SELECT id FROM meeting_minutes WHERE COALESCE(gpac_activity_id,'') = COALESCE(?,'') AND LOWER(TRIM(summary_md)) = LOWER(TRIM(?)) LIMIT 1",
                        (md.get("gpac_activity_id"), md.get("summary_md") or ""),
                    ).fetchone()
                    if dup:
                        mom_map[old_id] = dup["id"]
                        continue
                    if not dry_run:
                        placeholders = ", ".join(["?"] * len(common))
                        cur = dst_conn.execute(
                            f"INSERT INTO meeting_minutes ({', '.join(common)}) VALUES ({placeholders})",
                            [md.get(c) for c in common],
                        )
                        mom_map[old_id] = cur.lastrowid
                    counts["meeting_minutes"] += 1

            if "drive_attachments" in src_tables:
                common = sorted((_src_cols("drive_attachments") & _dst_cols("drive_attachments")) - {"id"})
                for d in src_conn.execute("SELECT * FROM drive_attachments ORDER BY id ASC").fetchall():
                    dd = dict(d)
                    if "engagement_id" in dd and dd["engagement_id"] is not None:
                        dd["engagement_id"] = eng_map.get(dd["engagement_id"])
                    if "mom_id" in dd and dd["mom_id"] is not None:
                        dd["mom_id"] = mom_map.get(dd["mom_id"])
                    dup = dst_conn.execute(
                        "SELECT id FROM drive_attachments WHERE drive_url = ? AND file_name = ? LIMIT 1",
                        (dd.get("drive_url") or "", dd.get("file_name") or ""),
                    ).fetchone()
                    if dup:
                        continue
                    if not dry_run:
                        placeholders = ", ".join(["?"] * len(common))
                        dst_conn.execute(
                            f"INSERT INTO drive_attachments ({', '.join(common)}) VALUES ({placeholders})",
                            [dd.get(c) for c in common],
                        )
                    counts["drive_attachments"] += 1

            if not dry_run:
                counts["relinked_items"] = _relink_unmatched_items(dst_conn)
                sync_gpac_counters(dst_conn)
                rebuild_fts_once(dst_conn)
    finally:
        src_conn.close()

    total_merged = sum(v for k, v in counts.items() if k != "relinked_items")
    mode_lbl = "[DRY RUN] Would merge" if dry_run else "Merged"
    return {
        "ok": True,
        "status": "dry_run" if dry_run else "merged",
        "backup_path": backup_path,
        "counts": counts,
        "message": (
            f"{mode_lbl} {total_merged} legacy record(s) "
            f"(Engagements: {counts['engagements']}, Items: {counts['items']}, Appts: {counts['appointments']}, "
            f"GPAC Acts: {counts['gpac_activities']}, Pipeline: {counts['gpac_pipeline_logs']}, "
            f"Cols: {counts['gpac_collections']}, Actuals: {counts['gpac_sales_actuals']}, Mkt: {counts['gpac_marketing']}; "
            f"Relinked tasks: {counts['relinked_items']})."
        ),
    }


def main():
    parser = argparse.ArgumentParser(description="800Retail VPS Legacy DB Merger & Dec 4 Task Preloader")
    parser.add_argument("--source", type=str, default="", help="Path to old VPS executive_assistant.db to merge")
    parser.add_argument("--dry-run", action="store_true", help="Preview merge counts without modifying target DB")
    parser.add_argument("--preload-dec4", action="store_true", help="Preload the 31 Dec 4 action items")
    parser.add_argument("--force", action="store_true", help="Force re-check of Dec 4 preload items")
    args = parser.parse_args()

    if args.source:
        res = import_legacy_vps_db(args.source, dry_run=args.dry_run)
        print(res["message"])
        if res.get("backup_path"):
            print(f"Backup created at: {res['backup_path']}")
    if args.preload_dec4 or not args.source:
        res = preload_dec4_tasks(force=args.force)
        print(res["message"])


if __name__ == "__main__":
    main()
