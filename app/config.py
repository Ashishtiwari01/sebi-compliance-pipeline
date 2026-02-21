# =============================================================================
# app/config.py  —  LAYER 1: Configuration & Constants
# =============================================================================
# Senior Engineer's Note:
# All tuneable parameters live in ONE place. This is the Single Source of
# Truth principle. Changing the ₹50,000 threshold for a new SEBI notification
# requires editing exactly ONE line — here. No hunting through business logic.
#
# In a bank's production deployment, this module would be replaced by:
#   class Settings(pydantic.BaseSettings): ...
# which reads every value from environment variables / AWS Secrets Manager,
# giving you zero-touch config rotation without a redeployment — a hard
# requirement under SEBI's IT audit framework.
# =============================================================================

import os

# ── Database ─────────────────────────────────────────────────────────────────
# SQLite by default — zero config, works immediately, creates a local .db file.
# Switch to MySQL for production by setting this environment variable:
#   Windows : set DATABASE_URL=mysql+pymysql://user:pass@localhost/sebi_db
#   Linux   : export DATABASE_URL="mysql+pymysql://user:pass@localhost/sebi_db"
DATABASE_URL: str = os.getenv(
    "DATABASE_URL",
    "sqlite:///./sebi_compliance.db"
)

# ── Compliance Rules ──────────────────────────────────────────────────────────
COMPLIANCE_CONFIG: dict = {
    # PMLA (Prevention of Money Laundering Act) cash reporting threshold.
    # Any single transaction above this value must be flagged and reported.
    "high_risk_threshold_inr": 50_000,

    # Hard cap on uploaded file size. Prevents memory exhaustion DoS attacks
    # where an attacker uploads a 2GB CSV to crash the server.
    "max_upload_size_bytes": 10 * 1024 * 1024,   # 10 MB

    # Controlled vocabulary for transaction types.
    # DQ-05 rejects any CSV that contains a type outside this set.
    # This prevents free-text garbage (e.g. "wire", "transfer") from
    # entering the compliance database uncategorised.
    "allowed_transaction_types": {"NEFT", "RTGS", "IMPS", "UPI", "CASH"},

    # Every uploaded CSV must contain exactly these columns.
    # If any are missing, DQ-01 rejects the file immediately.
    "required_columns": [
        "transaction_id",
        "party_name",
        "amount",
        "transaction_type",
        "date",
    ],

    # slowapi rate limit string — parsed as "N requests per time_unit".
    # 10/minute per IP is appropriate for a compliance upload endpoint.
    # Tighten to 3/minute in production to resist automated flood attacks.
    "rate_limit": "10/minute",
}

# ── In-Memory Job Store ───────────────────────────────────────────────────────
# Maps tracking_id (UUID str) → job status dict.
# Used by the Fire-and-Forget pattern: the upload endpoint writes PENDING here,
# the background worker updates to PROCESSING → COMPLETED / FAILED.
#
# Production upgrade path: replace with Redis (TTL = 24 hours).
# Redis gives you persistence across server restarts and horizontal scaling
# (multiple uvicorn workers can all read/write the same store).
JOB_STORE: dict[str, dict] = {}
