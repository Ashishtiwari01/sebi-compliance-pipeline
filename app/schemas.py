# =============================================================================
# app/schemas.py  —  Pydantic Models for Request/Response Validation
# =============================================================================
# Senior Engineer's Explanation:
# SQLAlchemy models (models.py) define how data is STORED in the database.
# Pydantic schemas (this file) define how data is TRANSMITTED over the API —
# what the client sends in requests and what the server sends back in responses.
# Keeping these separate is the "Schema vs Model" separation pattern.
#
# FastAPI uses these schemas to:
#   1. Auto-generate JSON validation (wrong types → 422 Unprocessable Entity)
#   2. Auto-generate the OpenAPI spec shown in /docs
#   3. Serialise Python objects to JSON responses
#
# For a SEBI system, explicit response schemas are critical because they
# define the API contract that downstream consumers (reporting systems, BI
# dashboards) depend on. Changing a schema is a breaking change.
# =============================================================================

from pydantic import BaseModel
from typing import Optional
import datetime


# ── Upload Response ───────────────────────────────────────────────────────────
class UploadAcceptedResponse(BaseModel):
    """
    Returned immediately (HTTP 202) when a CSV is accepted for processing.
    The client uses tracking_id to poll GET /job/{tracking_id} for results.
    """
    message     : str
    tracking_id : str
    poll_url    : str
    submitted_at: str

    class Config:
        json_schema_extra = {
            "example": {
                "message"     : "File accepted. Processing started in background.",
                "tracking_id" : "6b2dcd83-659d-47e5-9c52-5be307a2a2d2",
                "poll_url"    : "/job/6b2dcd83-659d-47e5-9c52-5be307a2a2d2",
                "submitted_at": "2024-01-15T10:23:44.123456",
            }
        }


# ── Individual Alert ──────────────────────────────────────────────────────────
class AlertRecord(BaseModel):
    """
    Represents a single flagged transaction in the job results.
    One AlertRecord per row that triggered a compliance rule.
    """
    transaction_id  : str
    party_name      : str
    amount          : float
    transaction_type: Optional[str] = None
    date            : Optional[str] = None
    risk_flag       : str            # "HIGH_RISK", "CASH_ALERT", or "HIGH_RISK+CASH"
    breach_amount   : float          # amount - threshold (0 for CASH_ALERT only)
    job_id          : str


# ── Compliance Summary ────────────────────────────────────────────────────────
class ComplianceSummary(BaseModel):
    """Aggregate statistics for a completed compliance job."""
    job_id                    : str
    total_transactions_scanned: int
    total_alerts_raised       : int
    alert_rate_percent        : float
    total_flagged_value_inr   : float
    rules_applied             : list[str]


# ── Data Quality Report ───────────────────────────────────────────────────────
class DQReportSchema(BaseModel):
    """Schema for the data quality check results included in job responses."""
    checks_run: int
    passed    : bool
    failures  : list[str]
    warnings  : list[str]


# ── Job Status Response ───────────────────────────────────────────────────────
class JobStatusResponse(BaseModel):
    """
    Full response from GET /job/{tracking_id}.
    Fields are Optional because they are populated progressively:
    - PENDING: only status and filename
    - PROCESSING: status updated
    - COMPLETED: all fields populated
    - FAILED / FAILED_DQ: error/data_quality fields populated
    """
    status      : str
    filename    : Optional[str]          = None
    submitted_at: Optional[str]          = None
    completed_at: Optional[str]          = None
    data_quality: Optional[DQReportSchema] = None
    summary     : Optional[ComplianceSummary] = None
    alerts      : Optional[list[AlertRecord]] = None
    message     : Optional[str]          = None   # human-readable status message
    error       : Optional[str]          = None   # populated on FAILED status


# ── Audit Log Entry ───────────────────────────────────────────────────────────
class AuditLogEntry(BaseModel):
    """Single row from the upload_audit_log table, returned by GET /audit-log."""
    job_id       : str
    filename     : Optional[str]
    uploader_ip  : Optional[str]
    status       : str
    rows_scanned : Optional[int]
    alerts_raised: Optional[int]
    started_at   : Optional[str]
    completed_at : Optional[str]


# ── Health Check Response ─────────────────────────────────────────────────────
class HealthResponse(BaseModel):
    """Response from GET /health — used by load balancers to check liveness."""
    status   : str      # "healthy" or "degraded"
    version  : str
    database : str      # "connected" or "error: <message>"
    timestamp: str
