# -*- coding: utf-8 -*-
"""
MODULE 1: config.py — Constants, 42-Member Roster, GPAC Schemas & Low-Usage API Config
System: 800Retail Multi-Agent Executive Console v3.5 (Port 8002)
"""
import os
import json

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("APP_DB_PATH", os.path.join(BASE_DIR, "executive_assistant.db"))
KEYS_FILE = os.path.join(BASE_DIR, "api_keys.json")
MICRO_MODEL_WEIGHTS_PATH = os.path.join(BASE_DIR, "micro_model_weights.json")
MOM_UPLOAD_DIR = os.path.join(BASE_DIR, "mom_uploads")
os.makedirs(MOM_UPLOAD_DIR, exist_ok=True)

APP_PORT = int(os.getenv("EXEC_APP_PORT", "8002"))
ACCESS_TOKEN = "2321-thambi-0311"  # Hard-locked: prevents env var override
COOKIE_NAME = "exec_auth_token_v3"        # Rotated cookie name
PERSONAL_COOKIE_NAME = "exec_personal_unlock_v1"
PERSONAL_PASSCODE = os.getenv("PERSONAL_PASSCODE", "2321").strip() or "2321"
SALESPERSON = "Mohammed"

# Default: Free Abu Dhabi IFM API Key (10M+ free tokens/day)
# Or paste a standard "AIzaSy..." key in Tab 1 to use the cheapest Gemini Flash model
DEFAULT_GEMINI_KEY = "IFM-v1_IJDDSFif0SC-wO4EKbUCVeT3fql0mXkgchFvz8uVUAyHXQStgOOFpqpITZl60VLK"
IFM_BASE_URL = "https://api.ifm.ai/v1"
IFM_API_URL = "https://api.ifm.ai/v1/chat/completions"
IFM_MODEL = os.getenv("IFM_MODEL", "IFM/K2-Horizon-375B-A23B").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
BACKUP_LLM_ENABLED = False

# Google Calendar & Google Drive Integration Settings (Metadata/Link-Only — Zero Local Blobs)
GCAL_CALENDAR_ID = os.getenv("GCAL_CALENDAR_ID", "primary").strip()
GCAL_TIMEZONE = os.getenv("GCAL_TIMEZONE", "Asia/Dubai").strip()
GCAL_WEBHOOK_URL = os.getenv("GCAL_WEBHOOK_URL", "").strip()
GDRIVE_ROOT_FOLDER_ID = os.getenv("GDRIVE_ROOT_FOLDER_ID", "").strip()
GDRIVE_ROOT_FOLDER_NAME = os.getenv("GDRIVE_ROOT_FOLDER_NAME", "800Retail Executive Assistant").strip()
GDRIVE_WEBHOOK_URL = os.getenv("GDRIVE_WEBHOOK_URL", "").strip()
GOOGLE_OAUTH_CREDENTIALS_FILE = os.getenv(
    "GOOGLE_OAUTH_CREDENTIALS_FILE", os.path.join(BASE_DIR, "google_credentials.json")
).strip()
GOOGLE_OAUTH_TOKEN_FILE = os.getenv(
    "GOOGLE_OAUTH_TOKEN_FILE", os.path.join(BASE_DIR, "google_token.json")
).strip()


def _load_keys_json() -> dict:
    if os.path.exists(KEYS_FILE):
        try:
            with open(KEYS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_keys_json(data: dict) -> None:
    with open(KEYS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def get_gemini_api_key() -> str:
    data = _load_keys_json()
    saved_k = (data.get("gemini_api_key") or "").strip()
    if saved_k and not saved_k.startswith("AQ."):
        return saved_k
    env_k = os.getenv("GEMINI_API_KEY", "").strip()
    if env_k and not env_k.startswith("AQ."):
        return env_k
    return DEFAULT_GEMINI_KEY


def save_gemini_api_key(new_key: str) -> None:
    data = _load_keys_json()
    data["gemini_api_key"] = (new_key or "").strip()
    _save_keys_json(data)


def get_personal_passcode() -> str:
    data = _load_keys_json()
    saved = str(data.get("PERSONAL_PASSCODE") or data.get("personal_passcode") or "").strip()
    if saved:
        return saved
    env_p = os.getenv("PERSONAL_PASSCODE", "").strip()
    if env_p:
        return env_p
    return PERSONAL_PASSCODE


def get_whatsapp_config() -> dict:
    data = _load_keys_json()
    return {
        "provider": data.get("WA_PROVIDER", "meta"),
        "phone_number_id": data.get("WA_PHONE_NUMBER_ID", ""),
        "api_url": data.get("WA_API_URL", ""),
        "api_token": data.get("WA_API_TOKEN", ""),
    }


def save_whatsapp_config(provider: str, phone_number_id: str, api_url: str, api_token: str) -> None:
    data = _load_keys_json()
    data["WA_PROVIDER"] = (provider or "meta").strip()
    data["WA_PHONE_NUMBER_ID"] = (phone_number_id or "").strip()
    data["WA_API_URL"] = (api_url or "").strip()
    if api_token and api_token.strip():
        data["WA_API_TOKEN"] = api_token.strip()
    _save_keys_json(data)


def get_google_workspace_config() -> dict:
    data = _load_keys_json()
    return {
        "gcal_calendar_id": (data.get("GCAL_CALENDAR_ID") or GCAL_CALENDAR_ID or "primary").strip(),
        "gcal_timezone": (data.get("GCAL_TIMEZONE") or GCAL_TIMEZONE or "Asia/Dubai").strip(),
        "gcal_webhook_url": (data.get("GCAL_WEBHOOK_URL") or GCAL_WEBHOOK_URL or "").strip(),
        "gdrive_root_folder_id": (data.get("GDRIVE_ROOT_FOLDER_ID") or GDRIVE_ROOT_FOLDER_ID or "").strip(),
        "gdrive_root_folder_name": (
            data.get("GDRIVE_ROOT_FOLDER_NAME") or GDRIVE_ROOT_FOLDER_NAME or "800Retail Executive Assistant"
        ).strip(),
        "gdrive_webhook_url": (data.get("GDRIVE_WEBHOOK_URL") or GDRIVE_WEBHOOK_URL or "").strip(),
        "oauth_credentials_file": (
            data.get("GOOGLE_OAUTH_CREDENTIALS_FILE") or GOOGLE_OAUTH_CREDENTIALS_FILE
        ).strip(),
        "oauth_token_file": (
            data.get("GOOGLE_OAUTH_TOKEN_FILE") or GOOGLE_OAUTH_TOKEN_FILE
        ).strip(),
    }


def save_google_workspace_config(
    gcal_calendar_id: str = "",
    gcal_timezone: str = "",
    gdrive_root_folder_id: str = "",
    gdrive_root_folder_name: str = "",
) -> None:
    data = _load_keys_json()
    if gcal_calendar_id and gcal_calendar_id.strip():
        data["GCAL_CALENDAR_ID"] = gcal_calendar_id.strip()
    if gcal_timezone and gcal_timezone.strip():
        data["GCAL_TIMEZONE"] = gcal_timezone.strip()
    if gdrive_root_folder_id and gdrive_root_folder_id.strip():
        data["GDRIVE_ROOT_FOLDER_ID"] = gdrive_root_folder_id.strip()
    if gdrive_root_folder_name and gdrive_root_folder_name.strip():
        data["GDRIVE_ROOT_FOLDER_NAME"] = gdrive_root_folder_name.strip()
    _save_keys_json(data)


STAKEHOLDER_LAYERS = (
    "Client",
    "Key Accounts",
    "Concept Design Team",
    "Technical Drawing Team",
    "Production Team",
    "Execution Team",
    "Procurement",
    "Finance",
    "Management",
)

SALES_STAGES = (
    "Initial Discovery",
    "Client Discussion",
    "Project Identified",
    "Requirement Collected",
    "Layout",
    "Concept Design",
    "Layout & Concept Frozen",
    "Quotation & Negotiation",
    "Converted to Project",
)

PROJECT_PHASES = (
    "Pre-Production (Tech & Samples)",
    "Production",
    "Installation",
    "Snag/Completion",
)

PARALLEL_STATUSES = ("Pending", "In Progress", "Submitted", "Approved")

GPAC_STAGE_PROBS = {
    "New Prospect": 0.10,
    "Qualified": 0.25,
    "Quotation": 0.50,
    "Negotiation": 0.70,
    "PO Expected": 0.90,
    "Won": 1.00,
    "Lost": 0.00,
    "On Hold": 0.00,
}

INTERNAL_TO_GPAC_STAGE = {
    "Initial Discovery": "New Prospect",
    "Client Discussion": "New Prospect",
    "Project Identified": "Qualified",
    "Requirement Collected": "Qualified",
    "Layout": "Qualified",
    "Concept Design": "Qualified",
    "Layout & Concept Frozen": "Quotation",
    "Quotation & Negotiation": "Negotiation",
    "Converted to Project": "Won",
}

GPAC_ACTIVITY_TYPES = (
    "New Prospect",
    "Client Meeting",
    "Site Visit",
    "RFQ Received",
    "Quotation Submitted",
    "Follow-up",
    "Presentation",
    "Sample Submission",
    "Negotiation",
    "Entertainment",
    "Other",
)

GPAC_COLLECTION_TYPES = ("Call", "Email", "Visit", "WhatsApp", "Letter", "Other")

GPAC_COLLECTION_STATUSES = (
    "Open",
    "Promise to Pay",
    "Partial Payment",
    "Fully Paid",
    "Disputed",
    "Escalated",
)

GPAC_MARKETING_TYPES = (
    "Exhibition / Trade Show",
    "WhatsApp Status",
    "LinkedIn Post",
    "Instagram Post",
    "Reddit Post",
    "Networking Event",
    "Content / Blog",
    "Other Marketing",
)

GPAC_ACTUALS_STATUSES = (
    "Invoice Pending",
    "Partially Collected",
    "Fully Collected",
    "Overdue",
)

GCAL_SYNC_STATUSES = (
    "Not Synced",
    "Pending",
    "Synced",
    "Failed",
    "Deleted",
)

NOTE_DOMAINS = (
    "WORK",
    "PERSONAL",
    "SALES_PIPELINE",
    "ACTIVE_PROJECT",
    "GENERAL",
)

NOTE_CATEGORIES = (
    "Idea",
    "Note",
    "Strategy",
    "Meeting Prep",
    "Client Insight",
    "Follow-up",
    "Personal",
    "Other",
)

DRIVE_ATTACHMENT_CATEGORIES = (
    "MOM",
    "Quotation",
    "Concept Design",
    "Technical Drawing",
    "BOQ",
    "LPO / Contract",
    "Site Photo",
    "Sample / Spec",
    "Invoice / SOA",
    "General",
)

STAGE_SYNONYM_MAP = {
    "initial discovery": "Initial Discovery",
    "discovery": "Initial Discovery",
    "new prospect": "Initial Discovery",
    "client discussion": "Client Discussion",
    "discussion": "Client Discussion",
    "project identified": "Project Identified",
    "identified": "Project Identified",
    "requirement collected": "Requirement Collected",
    "requirements collected": "Requirement Collected",
    "requirement": "Requirement Collected",
    "layout": "Layout",
    "concept design": "Concept Design",
    "concept": "Concept Design",
    "layout & concept frozen": "Layout & Concept Frozen",
    "design frozen": "Layout & Concept Frozen",
    "concept frozen": "Layout & Concept Frozen",
    "frozen": "Layout & Concept Frozen",
    "quotation & negotiation": "Quotation & Negotiation",
    "quotation": "Quotation & Negotiation",
    "quoted": "Quotation & Negotiation",
    "negotiation": "Quotation & Negotiation",
    "converted to project": "Converted to Project",
    "converted": "Converted to Project",
    "mobilize": "Converted to Project",
    "mobilized": "Converted to Project",
    "active project": "Converted to Project",
    "won": "Converted to Project",
}

PHASE_SYNONYM_MAP = {
    "pre-production": "Pre-Production (Tech & Samples)",
    "pre production": "Pre-Production (Tech & Samples)",
    "tech & samples": "Pre-Production (Tech & Samples)",
    "production": "Production",
    "factory": "Production",
    "manufacturing": "Production",
    "installation": "Installation",
    "site installation": "Installation",
    "snag": "Snag/Completion",
    "snagging": "Snag/Completion",
    "completion": "Snag/Completion",
    "handover": "Snag/Completion",
}

TEAM_ROSTER = [
    ("Noufal", "Key Accounts", "Key Accounts", ["noufal", "mr noufal", "naufal", "nofal"]),
    ("Sandra", "Key Accounts", "Key Accounts", ["sandra", "ms sandra", "mrs sandra"]),
    ("Attiya", "Key Accounts", "Key Accounts", ["attiya", "atiya", "ms attiya", "ms atiya", "athiya"]),
    ("Shubham", "Key Accounts", "Key Accounts", ["shubham", "shubam", "mr shubham", "subham"]),
    ("Merin", "Key Accounts", "Key Accounts", ["merin", "ms merin", "mrs merin", "marine", "meryn", "merlin"]),
    ("Jithin", "Key Accounts", "Key Accounts", ["jithin", "jitin", "mr jithin", "jatin"]),
    ("Sanchit", "Key Accounts", "Key Accounts", ["sanchit", "mr sanchit", "sanjit"]),
    ("Nandhana", "Concept Design Team", "Concept Designer", ["nandhana", "nandana", "ms nandhana", "nanthana"]),
    ("fariz", "Concept Design Team", "Concept Designer", ["fariz", "faris", "mr fariz", "fareez"]),
    ("Piyush", "Concept Design Team", "Concept Designer", ["piyush", "mr piyush", "peeyush"]),
    ("Salmanul", "Concept Design Team", "Concept Designer", ["salmanul", "salmanul faris"]),
    ("Olin", "Concept Design Team", "Concept Designer", ["olin", "ms olin", "mr olin"]),
    ("Hisham", "Concept Design Team", "Concept Designer", ["hisham", "mr hisham", "hisam"]),
    ("Riyas", "Concept Design Team", "Concept Designer", ["riyas", "riyaz", "mr riyas"]),
    ("Haseeb", "Concept Design Team", "Concept Designer", ["haseeb", "hasib", "mr haseeb"]),
    ("Kishore", "Concept Design Team", "Concept Designer", ["kishore", "kishor", "mr kishore"]),
    ("Ashwin", "Technical Drawing Team", "Tech Drawing", ["ashwin", "aswin", "mr ashwin", "ash win", "asween"]),
    ("Sachu", "Technical Drawing Team", "Tech Drawing", ["sachu", "mr sachu", "satchu"]),
    ("Roshan", "Technical Drawing Team", "Tech Drawing", ["roshan", "mr roshan", "roshan"]),
    ("Shinto", "Technical Drawing Team", "Tech Drawing", ["shinto", "mr shinto", "shintu"]),
    ("Abhijith", "Technical Drawing Team", "Tech Drawing", ["abhijith", "abhijit", "abijith"]),
    ("Alwin", "Technical Drawing Team", "Tech Drawing", ["alwin", "alvin", "allwin"]),
    ("Dushyanth", "Production Team", "Production PM", ["dushyanth", "dushyant", "production pm", "mr dushyanth", "dushanth"]),
    ("Sudheesh", "Production Team", "Production", ["sudheesh", "sudeesh", "sudish"]),
    ("Sarath", "Production Team", "Production", ["sarath", "sharath", "sarat"]),
    ("Sumesh", "Production Team", "Production", ["sumesh"]),
    ("Noel", "Production Team", "Production", ["noel", "nowel"]),
    ("Shyam", "Production Team", "Production", ["shyam", "syam"]),
    ("Rizwan", "Production Team", "Production", ["rizwan", "riswan"]),
    ("Ramees", "Production Team", "Production", ["ramees", "rameez", "ramis"]),
    ("Nizar", "Production Team", "Production", ["nizar", "nisar"]),
    ("Salman", "Production Team", "Production", ["salman"]),
    ("Danish", "Production Team", "Production", ["danish"]),
    ("Manaf", "Management", "CEO", ["manaf", "ceo", "mr manaf"]),
    ("Abbas", "Management", "Second-in-Command to CEO", ["abbas", "mr abbas"]),
    ("Fahad", "Management", "Sales Head", ["fahad", "sales head", "mr fahad"]),
    ("Mustafa", "Finance", "Finance Head (Management)", ["mustafa", "finance head", "mr mustafa", "musthafa"]),
    ("Shamsu", "Management", "HR Head", ["shamsu", "hr", "mr shamsu"]),
    ("Lalu", "Management", "Manager Without Portfolio", ["lalu", "mr lalu"]),
    ("Valentine", "Management", "Executive Secretary to CEO", ["valentine", "exec secretary", "ms valentine"]),
    ("Hafzeer", "Execution Team", "Operations Manager", ["hafzeer", "hafseer", "ops manager", "operations manager", "half seer", "halfseer", "hafzir"]),
    ("Risham", "Execution Team", "Project / Execution", ["risham", "rishad"]),
    ("Zulfi", "Execution Team", "Project / Execution", ["zulfi", "zulfikar", "sulfi"]),
    ("Kabeer", "Execution Team", "Project / Execution", ["kabeer", "kabir"]),
    ("Shaan", "Execution Team", "Project / Execution", ["shaan", "shan"]),
    ("Anas", "Procurement", "Procurement", ["anas", "mr anas", "annas"]),
    ("Hari", "Procurement", "Procurement", ["hari", "mr hari"]),
    ("Zubair", "Procurement", "Procurement", ["zubair", "mr zubair", "subair"]),
]

DEPT_ALIAS_MAP = {
    "client": "Client", "clients": "Client", "customer": "Client",
    "key accounts": "Key Accounts", "key account": "Key Accounts", "kam": "Key Accounts",
    "concept": "Concept Design Team", "concept design": "Concept Design Team", "3d": "Concept Design Team",
    "technical drawing": "Technical Drawing Team", "tech drawing": "Technical Drawing Team", "cad": "Technical Drawing Team",
    "production": "Production Team", "factory": "Production Team",
    "execution": "Execution Team", "execution team": "Execution Team", "site": "Execution Team", "ops": "Execution Team",
    "procurement": "Procurement", "purchasing": "Procurement", "purchase": "Procurement",
    "finance": "Finance", "accounts": "Finance",
    "management": "Management", "mgmt": "Management",
}

LAYER_KEYWORD_MAP = {
    "Concept Design Team": ("concept", "3d render", "moodboard", "sketch", "visualiz", "walkthrough"),
    "Technical Drawing Team": ("shop drawing", "cad", "dwg", "technical drawing", "elevation", "cutting list", "boq"),
    "Production Team": ("fabricat", "manufactur", "factory", "joinery", "mdf", "powder coat", "sample", "mockup"),
    "Execution Team": ("install", "site", "mobiliz", "snag", "handover", "night shift", "work permit"),
    "Procurement": ("procure", "lpo", "purchase", "vendor", "supplier", "acrylic", "led strip", "hardware"),
    "Finance": ("invoice", "soa", "cheque", "payment", "advance", "retention", "vat", "finance"),
    "Management": ("approve margin", "discount approval", "ceo", "capex", "sign off", "escalat"),
    "Key Accounts": ("tender portal", "vendor registration", "prequal", "key account"),
}

CLIENT_ALIASES = {
    "ad coop": "AD Coops",
    "ad coops": "AD Coops",
    "abu dhabi coop": "AD Coops",
    "wanzl": "Wanzl",
    "wenzel": "Wanzl",
    "wanzel": "Wanzl",
    "al madina": "Al Madina",
    "madina": "Al Madina",
    "foot locker": "Foot Locker",
    "footlocker": "Foot Locker",
    "day to day mazay": "Day To Day Mazaya",
    "day to day mazaya": "Day To Day Mazaya",
    "day to day abudhabi": "Day To Day Abudhabi",
    "day to day muraqqabad": "Day To Day Muraqqabad",
    "dalma mall": "Dalma Mall",
    "ajman coop": "Ajman Cooperative Society",
    "ajman cooperative": "Ajman Cooperative Society",
    "baniyas coop": "Baniyas Coop",
    "nihal residences": "Nihal Residences",
    "davies group": "Davies Group",
    "machine trading": "Machine Trading",
    "blue mart": "Blue Mart",
    "close out": "Close Out",
    "amber": "Amber",
    "day to day": "Day To Day",
}

CLIENT_PHONETIC_ALIASES = {
    "ajaman": "Ajman Cooperative Society",
    "ajman cope": "Ajman Cooperative Society",
    "cope lighting": "Ajman Cooperative Society",
    "coop lighting": "Ajman Cooperative Society",
    "wanzel": "Wanzl",
    "ad coops": "AD Coops",
    "ad coop": "AD Coops",
}

STAKEHOLDER_ALIASES: dict[str, tuple[str, str]] = {}
for _name, _lyr, _role, _aliases in TEAM_ROSTER:
    STAKEHOLDER_ALIASES[_name.lower()] = (_name, _lyr)
    for _al in _aliases:
        STAKEHOLDER_ALIASES[_al.lower()] = (_name, _lyr)

