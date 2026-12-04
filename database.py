# -*- coding: utf-8 -*-
"""
MODULE 2: database.py — High-Speed Indexed SQLite WAL Engine (<50 MB RAM, Text-Only Lean Schema)
"""
import sqlite3
from contextlib import contextmanager
from config import DB_PATH, TEAM_ROSTER


@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    conn.execute("PRAGMA cache_size = -8000;")  # Strict 8 MB max cache
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def next_gpac_id(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute(
        "SELECT prefix, next_val, pad_width FROM gpac_counters WHERE key = ?",
        (key.upper(),)
    ).fetchone()
    if not row:
        raise ValueError(f"Unknown counter key: {key}")
    code = f"{row['prefix']}{int(row['next_val']):0{int(row['pad_width'])}d}"
    conn.execute("UPDATE gpac_counters SET next_val = next_val + 1 WHERE key = ?", (key.upper(),))
    return code


def sync_gpac_counters(conn: sqlite3.Connection) -> None:
    specs = [
        ("OP", "engagements", "code", "OP-M"),
        ("ACT", "gpac_activities", "activity_id", "ACT-"),
        ("COL", "gpac_collections", "collection_id", "COL-"),
        ("MKT", "gpac_marketing", "marketing_id", "MKT-"),
        ("ORD", "gpac_sales_actuals", "order_id", "ORD-"),
    ]
    for key, tbl, col, pfx in specs:
        rows = conn.execute(f"SELECT {col} FROM {tbl} WHERE {col} LIKE '{pfx}%'").fetchall()
        max_v = 0
        for r in rows:
            raw = str(r[0] or "").replace(pfx, "").strip()
            if raw.isdigit():
                max_v = max(max_v, int(raw))
        if max_v > 0:
            conn.execute("UPDATE gpac_counters SET next_val = MAX(next_val, ?) WHERE key = ?", (max_v + 1, key))


def rebuild_fts_once(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS fts_index USING fts5(doc_type, ref_id, code, title, body);")
        conn.execute("DELETE FROM fts_index;")
        for r in conn.execute("SELECT id, code, client_name, title, COALESCE(notes,'') AS n, COALESCE(next_action,'') AS na FROM engagements").fetchall():
            conn.execute("INSERT INTO fts_index VALUES ('PROJECT', ?, ?, ?, ?)", (str(r["id"]), r["code"], f"{r['client_name']} {r['title']}", f"{r['n']} {r['na']}"))
        for r in conn.execute("SELECT i.id, COALESCE(e.code,'General') AS c, COALESCE(s.name,'Mohammed') AS s, i.content FROM items i LEFT JOIN engagements e ON i.engagement_id=e.id LEFT JOIN stakeholders s ON i.stakeholder_id=s.id WHERE i.is_personal=0").fetchall():
            conn.execute("INSERT INTO fts_index VALUES ('TASK', ?, ?, ?, ?)", (str(r["id"]), r["c"], r["s"], r["content"]))
    except Exception:
        pass


def _ensure_columns(conn: sqlite3.Connection, table: str, columns: list[tuple[str, str]]) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if not existing:
        return
    for col_name, col_def in columns:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")


def init_db() -> None:
    with get_db() as conn:
        hist_cols = {r[1] for r in conn.execute("PRAGMA table_info(engagement_history)").fetchall()}
        if hist_cols and ("changed_at" not in hist_cols or "field_changed" not in hist_cols):
            conn.execute("DROP TABLE IF EXISTS engagement_history")

        conn.executescript("""
        CREATE TABLE IF NOT EXISTS stakeholders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            organization TEXT,
            layer TEXT NOT NULL,
            linked_engagement_code TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(name, layer)
        );

        CREATE TABLE IF NOT EXISTS engagements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            client_name TEXT NOT NULL DEFAULT 'Unassigned',
            sector TEXT DEFAULT 'General',
            client_id INTEGER REFERENCES stakeholders(id) ON DELETE SET NULL,
            domain TEXT NOT NULL DEFAULT 'SALES_PIPELINE',
            sales_stage TEXT NOT NULL DEFAULT 'Initial Discovery',
            gpac_stage TEXT NOT NULL DEFAULT 'Qualified',
            gpac_status TEXT NOT NULL DEFAULT 'Open',
            quoted_price REAL DEFAULT 0.0,
            currency TEXT DEFAULT 'AED',
            quote_date DATE,
            expected_close DATE,
            converted_date DATE,
            next_action TEXT,
            next_action_date DATE,
            notes TEXT,
            project_phase TEXT,
            tech_drawing_status TEXT DEFAULT 'Pending',
            sample_status TEXT DEFAULT 'Pending',
            advance_collected INTEGER DEFAULT 0,
            progress_payment_collected INTEGER DEFAULT 0,
            final_payment_collected INTEGER DEFAULT 0,
            drive_folder_id TEXT,
            drive_folder_url TEXT,
            date_added DATE DEFAULT (DATE('now')),
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS engagement_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            engagement_id INTEGER REFERENCES engagements(id) ON DELETE CASCADE,
            code TEXT,
            agent_name TEXT DEFAULT 'ProjectStatusAgent',
            field_changed TEXT,
            old_value TEXT,
            new_value TEXT,
            note TEXT,
            changed_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            engagement_id INTEGER REFERENCES engagements(id) ON DELETE CASCADE,
            stakeholder_id INTEGER REFERENCES stakeholders(id) ON DELETE SET NULL,
            target_layer TEXT,
            tag TEXT NOT NULL DEFAULT 'Todo/Task',
            is_personal INTEGER DEFAULT 0,
            content TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending',
            due_date DATE,
            gcal_event_id TEXT,
            gcal_sync_status TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            completed_at DATETIME
        );

        CREATE TABLE IF NOT EXISTS appointments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            appt_date DATE NOT NULL,
            appt_time TEXT DEFAULT '10:00',
            title TEXT NOT NULL,
            appt_type TEXT DEFAULT 'Client Meeting',
            client_name TEXT DEFAULT 'Unassigned',
            engagement_id INTEGER REFERENCES engagements(id) ON DELETE SET NULL,
            stakeholder_id INTEGER REFERENCES stakeholders(id) ON DELETE SET NULL,
            location TEXT,
            status TEXT DEFAULT 'Scheduled',
            postponed_from_date DATE,
            postpone_reason TEXT,
            mom_summary TEXT,
            mom_json TEXT,
            gcal_event_id TEXT,
            gcal_sync_status TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            completed_at DATETIME
        );

        CREATE TABLE IF NOT EXISTS agent_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT NOT NULL,
            message TEXT NOT NULL,
            staged_actions_json TEXT,
            status TEXT DEFAULT 'Committed',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS gpac_counters (
            key TEXT PRIMARY KEY,
            prefix TEXT NOT NULL,
            next_val INTEGER NOT NULL,
            pad_width INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS gpac_pipeline_logs (
            opportunity_id TEXT PRIMARY KEY,
            date_added TEXT,
            salesperson TEXT,
            client TEXT,
            project TEXT,
            sector TEXT,
            stage TEXT,
            value_aed REAL DEFAULT 0.0,
            probability REAL DEFAULT 0.25,
            weighted_value REAL DEFAULT 0.0,
            expected_close TEXT,
            next_action TEXT,
            next_action_date TEXT,
            status TEXT DEFAULT 'Open',
            notes TEXT
        );

        CREATE TABLE IF NOT EXISTS gpac_activities (
            activity_id TEXT PRIMARY KEY,
            log_date TEXT,
            salesperson TEXT,
            client TEXT,
            activity_type TEXT,
            purpose_result TEXT,
            opportunity_id TEXT,
            count INTEGER DEFAULT 1,
            quality_score INTEGER DEFAULT 100,
            next_action TEXT,
            next_action_date TEXT,
            notes TEXT
        );

        CREATE TABLE IF NOT EXISTS gpac_sales_actuals (
            order_id TEXT PRIMARY KEY,
            log_date TEXT,
            salesperson TEXT,
            client TEXT,
            project TEXT,
            sector TEXT,
            order_value_aed REAL DEFAULT 0.0,
            gross_margin_pct REAL DEFAULT 0.30,
            collected_amount_aed REAL DEFAULT 0.0,
            outstanding_amount_aed REAL DEFAULT 0.0,
            collection_status TEXT DEFAULT 'Invoice Pending'
        );

        CREATE TABLE IF NOT EXISTS gpac_collections (
            collection_id TEXT PRIMARY KEY,
            followup_date TEXT,
            salesperson TEXT,
            client TEXT,
            order_invoice_id TEXT,
            amount_due_aed REAL DEFAULT 0.0,
            amount_received_aed REAL DEFAULT 0.0,
            followup_type TEXT DEFAULT 'Call',
            followup_result TEXT,
            next_action TEXT,
            next_followup_date TEXT,
            status TEXT DEFAULT 'Open',
            notes TEXT
        );

        CREATE TABLE IF NOT EXISTS gpac_marketing (
            marketing_id TEXT PRIMARY KEY,
            log_date TEXT,
            salesperson TEXT,
            marketing_type TEXT,
            channel_platform TEXT,
            description_content TEXT,
            reach_audience TEXT,
            engagement TEXT,
            count INTEGER DEFAULT 1,
            related_opportunity TEXT,
            next_action TEXT,
            notes TEXT
        );

        CREATE TABLE IF NOT EXISTS notes_ideas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain TEXT NOT NULL DEFAULT 'WORK',
            is_personal INTEGER NOT NULL DEFAULT 0,
            category TEXT NOT NULL DEFAULT 'Note',
            title TEXT NOT NULL,
            body_md TEXT DEFAULT '',
            tags TEXT DEFAULT '',
            engagement_id INTEGER REFERENCES engagements(id) ON DELETE SET NULL,
            gpac_activity_id TEXT REFERENCES gpac_activities(activity_id) ON DELETE SET NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS meeting_minutes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            gpac_activity_id TEXT REFERENCES gpac_activities(activity_id) ON DELETE SET NULL,
            engagement_id INTEGER REFERENCES engagements(id) ON DELETE SET NULL,
            appointment_id INTEGER REFERENCES appointments(id) ON DELETE SET NULL,
            meeting_date DATE DEFAULT (DATE('now')),
            client_name TEXT NOT NULL DEFAULT 'Unassigned',
            attendees TEXT DEFAULT '',
            summary_md TEXT DEFAULT '',
            decisions_md TEXT DEFAULT '',
            action_items_json TEXT DEFAULT '[]',
            drive_doc_url TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS drive_attachments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            drive_file_id TEXT,
            drive_folder_id TEXT,
            drive_url TEXT NOT NULL,
            file_name TEXT NOT NULL,
            category TEXT DEFAULT 'General',
            engagement_id INTEGER REFERENCES engagements(id) ON DELETE SET NULL,
            gpac_activity_id TEXT REFERENCES gpac_activities(activity_id) ON DELETE SET NULL,
            mom_id INTEGER REFERENCES meeting_minutes(id) ON DELETE SET NULL,
            notes TEXT DEFAULT '',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS inbox_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            raw_text TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'orchestrator',
            routed_target TEXT NOT NULL DEFAULT 'notes_ideas',
            target_id INTEGER,
            is_personal INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'Triaged',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        -- High-speed B-Tree Indexes for sub-millisecond filtering
        CREATE INDEX IF NOT EXISTS idx_items_status_personal ON items(is_personal, status, due_date);
        CREATE INDEX IF NOT EXISTS idx_items_stk ON items(stakeholder_id);
        CREATE INDEX IF NOT EXISTS idx_items_eng ON items(engagement_id);
        CREATE INDEX IF NOT EXISTS idx_items_layer ON items(target_layer);
        CREATE INDEX IF NOT EXISTS idx_eng_domain ON engagements(domain, code);
        CREATE INDEX IF NOT EXISTS idx_act_date ON gpac_activities(log_date);
        CREATE INDEX IF NOT EXISTS idx_col_date ON gpac_collections(followup_date);
        CREATE INDEX IF NOT EXISTS idx_mkt_date ON gpac_marketing(log_date);
        CREATE INDEX IF NOT EXISTS idx_ord_date ON gpac_sales_actuals(log_date);
        """)

        # Idempotent column migrations for existing live databases
        _ensure_columns(conn, "items", [
            ("gcal_event_id", "TEXT"),
            ("gcal_sync_status", "TEXT"),
        ])
        _ensure_columns(conn, "appointments", [
            ("gcal_event_id", "TEXT"),
            ("gcal_sync_status", "TEXT"),
        ])
        _ensure_columns(conn, "engagements", [
            ("drive_folder_id", "TEXT"),
            ("drive_folder_url", "TEXT"),
        ])

        # Indexes on newly added columns and tables (run after ALTER TABLE migrations)
        conn.executescript("""
        CREATE INDEX IF NOT EXISTS idx_items_gcal_event ON items(gcal_event_id);
        CREATE INDEX IF NOT EXISTS idx_appt_gcal_event ON appointments(gcal_event_id);
        CREATE INDEX IF NOT EXISTS idx_eng_drive_folder ON engagements(drive_folder_id);
        CREATE INDEX IF NOT EXISTS idx_notes_domain_personal ON notes_ideas(domain, is_personal, updated_at);
        CREATE INDEX IF NOT EXISTS idx_notes_eng ON notes_ideas(engagement_id);
        CREATE INDEX IF NOT EXISTS idx_notes_act ON notes_ideas(gpac_activity_id);
        CREATE INDEX IF NOT EXISTS idx_mom_act ON meeting_minutes(gpac_activity_id);
        CREATE INDEX IF NOT EXISTS idx_mom_eng ON meeting_minutes(engagement_id);
        CREATE INDEX IF NOT EXISTS idx_mom_appt ON meeting_minutes(appointment_id);
        CREATE INDEX IF NOT EXISTS idx_mom_date ON meeting_minutes(meeting_date);
        CREATE INDEX IF NOT EXISTS idx_drive_att_file ON drive_attachments(drive_file_id);
        CREATE INDEX IF NOT EXISTS idx_drive_att_eng ON drive_attachments(engagement_id);
        CREATE INDEX IF NOT EXISTS idx_drive_att_act ON drive_attachments(gpac_activity_id);
        CREATE INDEX IF NOT EXISTS idx_drive_att_mom ON drive_attachments(mom_id);
        CREATE INDEX IF NOT EXISTS idx_inbox_status ON inbox_items(status, is_personal, created_at);
        """)

        default_counters = [
            ("OP", "OP-M", 1, 4),
            ("ACT", "ACT-", 1, 3),
            ("COL", "COL-", 1, 3),
            ("MKT", "MKT-", 1, 3),
            ("ORD", "ORD-", 1, 3),
        ]
        for k, pfx, nv, pw in default_counters:
            conn.execute(
                "INSERT OR IGNORE INTO gpac_counters (key, prefix, next_val, pad_width) VALUES (?, ?, ?, ?)",
                (k, pfx, nv, pw)
            )

        for t_name, t_layer, t_role, _aliases in TEAM_ROSTER:
            conn.execute(
                "INSERT OR IGNORE INTO stakeholders (name, organization, layer) VALUES (?, ?, ?)",
                (t_name, t_role, t_layer)
            )

        sync_gpac_counters(conn)
        rebuild_fts_once(conn)
