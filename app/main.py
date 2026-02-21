# =============================================================================
# app/main.py  —  LAYER 7: FastAPI Application, Endpoints & Middleware
# =============================================================================
# Senior Engineer's Explanation:
# This is the thin orchestration layer — it handles HTTP concerns only.
# It does NOT contain business logic, database queries, or data processing.
# Each endpoint's job is: validate input → hand off to the right module
# → return a response. This separation means the entire HTTP layer can be
# replaced (e.g. switching to gRPC) without touching the business logic.
#
# Middleware order matters in FastAPI/Starlette: middleware is applied in
# REVERSE registration order (last registered = outermost wrapper). Our
# size guard runs outermost (registered last), so it rejects oversized
# requests before they reach the security headers middleware.
#
# HOW TO RUN:
#   From the sebi-compliance-pipeline/ directory:
#   python -m uvicorn app.main:app --reload
#
# HOW TO TEST:
#   curl -X POST "http://127.0.0.1:8000/upload-transactions/" \
#        -F "file=@data/sample_transactions.csv"
# =============================================================================

import uuid
import datetime
from sqlalchemy import inspect as sa_inspect

from fastapi import FastAPI, File, UploadFile, HTTPException, BackgroundTasks, Request
from fastapi.responses import JSONResponse

from app.config   import COMPLIANCE_CONFIG, JOB_STORE
from app.models   import engine, SessionLocal, UploadAuditLog, init_db
from app.security import limiter, SECURITY_HEADERS, RateLimitExceeded, _rate_limit_exceeded_handler
from app.tasks    import process_compliance_job
from app.logger   import audit_log

# ── Initialise Database Tables ────────────────────────────────────────────────
# Creates flagged_transactions and upload_audit_log tables if they don't exist.
# Idempotent — safe to run on every startup.
init_db()

# ── FastAPI Application Instance ──────────────────────────────────────────────
app = FastAPI(
    title      ="SEBI Regulatory Ingestion Pipeline",
    description="Production-grade compliance screening for financial intermediaries.",
    version    ="2.0.0",
    docs_url   ="/docs",
    redoc_url  ="/redoc",
)

# Attach rate limiter state and its HTTP 429 error handler
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


# ── MIDDLEWARE 1: Security Headers ────────────────────────────────────────────
# Injects OWASP security headers into every HTTP response — including error
# responses (404, 500). The middleware wraps every request/response cycle.
@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    """
    ASGI middleware: runs around every endpoint.
    call_next(request) executes the endpoint; we then inject headers
    before the response is sent to the client.
    """
    response = await call_next(request)
    for header, value in SECURITY_HEADERS.items():
        response.headers[header] = value
    return response


# ── MIDDLEWARE 2: Request Size Guard ─────────────────────────────────────────
# Rejects uploads that exceed the configured size cap BEFORE reading the body.
# Prevents memory exhaustion from maliciously large file uploads (DoS vector).
@app.middleware("http")
async def enforce_max_upload_size(request: Request, call_next):
    """
    Reads Content-Length header and rejects oversized requests immediately.
    Note: Content-Length is client-declared and can be spoofed — this is a
    first-line guard, not a cryptographic guarantee. Production hardening
    would add server-side body streaming limits at the reverse proxy level.
    """
    content_length = request.headers.get("content-length")
    if content_length:
        max_bytes = COMPLIANCE_CONFIG["max_upload_size_bytes"]
        if int(content_length) > max_bytes:
            return JSONResponse(
                status_code=413,
                content={
                    "detail": (
                        f"File too large. Maximum allowed: "
                        f"{max_bytes // (1024 * 1024)} MB"
                    )
                },
            )
    return await call_next(request)


# ── ENDPOINT 1: Upload Transactions ──────────────────────────────────────────
@app.post(
    "/upload-transactions/",
    summary    ="Upload a transaction CSV for async compliance screening",
    tags       =["Compliance"],
    status_code=202,   # 202 Accepted: request received, processing not yet complete
)
@limiter.limit(COMPLIANCE_CONFIG["rate_limit"])
async def upload_transactions(
    request          : Request,           # Required by slowapi for IP extraction
    background_tasks : BackgroundTasks,   # FastAPI's built-in async task scheduler
    file             : UploadFile = File(...),
):
    """
    ── FIRE AND FORGET PATTERN ──────────────────────────────────────────────

    FIRE:   Assign UUID → write PENDING to DB → schedule background task
            → return HTTP 202 with tracking_id in under 50ms

    FORGET: Background worker runs independently:
            parse → DQ checks → rules engine → DB persist → update status

    The client polls GET /job/{tracking_id} to retrieve results.

    Why 202 and not 200?
    HTTP 200 means "request completed successfully".
    HTTP 202 means "request accepted for processing" — the correct REST
    semantics for async operations. Using 200 here would be semantically
    wrong and could mislead client code that checks status codes.
    """

    # Guard: only accept .csv files
    if not file.filename.endswith(".csv"):
        raise HTTPException(
            status_code=415,
            detail="Unsupported file type. Only .csv files are accepted."
        )

    # Read entire file into memory as bytes
    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    # Generate UUID tracking token — opaque to client, no info leakage
    tracking_id = str(uuid.uuid4())
    uploader_ip = request.client.host if request.client else "unknown"

    # ── Write PENDING to in-memory store ──────────────────────────────────────
    JOB_STORE[tracking_id] = {
        "status"      : "PENDING",
        "filename"    : file.filename,
        "submitted_at": datetime.datetime.utcnow().isoformat(),
    }

    # ── Write PENDING to database (non-repudiation) ───────────────────────────
    # We persist the audit record IMMEDIATELY — before background processing.
    # This ensures that even if the background task crashes before it starts,
    # there is a permanent record that this upload was ATTEMPTED.
    db = SessionLocal()
    try:
        audit_entry = UploadAuditLog(
            job_id      =tracking_id,
            filename    =file.filename,
            uploader_ip =uploader_ip,
            status      ="PENDING",
        )
        db.add(audit_entry)
        db.commit()
    finally:
        db.close()

    # ── Structured audit log entry ────────────────────────────────────────────
    audit_log.info(
        "upload_received",
        tracking_id=tracking_id,
        filename   =file.filename,
        size_bytes =len(file_bytes),
        uploader_ip=uploader_ip,
    )

    # ── THE FIRE ─────────────────────────────────────────────────────────────
    # Schedules process_compliance_job to run AFTER this response is sent.
    # FastAPI's ASGI event loop picks it up once the HTTP response is flushed.
    background_tasks.add_task(
        process_compliance_job,
        tracking_id=tracking_id,
        file_bytes =file_bytes,
        filename   =file.filename,
    )

    # ── THE FORGET (immediate HTTP 202 response) ──────────────────────────────
    return JSONResponse(
        status_code=202,
        content={
            "message"      : "File accepted. Processing started in background.",
            "tracking_id"  : tracking_id,
            "poll_url"     : f"/job/{tracking_id}",
            "submitted_at" : JOB_STORE[tracking_id]["submitted_at"],
        }
    )


# ── ENDPOINT 2: Poll Job Status ───────────────────────────────────────────────
@app.get(
    "/job/{tracking_id}",
    summary="Poll the status and results of an async compliance job",
    tags   =["Compliance"],
)
@limiter.limit("30/minute")
def get_job_status(request: Request, tracking_id: str):
    """
    Returns the current state of a compliance job.

    Status transitions:
      PENDING → PROCESSING → COMPLETED
                           → FAILED_DQ  (data quality rejection)
                           → FAILED     (unexpected error)

    Production upgrade: replace polling with Server-Sent Events or WebSockets
    to push results to the client without repeated HTTP requests.
    """
    job = JOB_STORE.get(tracking_id)
    if not job:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No job found for tracking_id '{tracking_id}'. "
                f"Job IDs are held in memory — restart clears them. "
                f"Check /audit-log for a permanent record."
            )
        )
    return JSONResponse(content=job)


# ── ENDPOINT 3: Health Check ──────────────────────────────────────────────────
@app.get("/health", tags=["System"])
def health_check():
    """
    Liveness probe used by load balancers, Kubernetes, and monitoring systems.
    Returns DB connectivity status. If DB is unreachable, status = "degraded"
    and the orchestrator can restart the pod or trigger an alert.
    """
    try:
        inspector = sa_inspect(engine)
        inspector.get_table_names()
        db_status = "connected"
    except Exception as e:
        db_status = f"error: {e}"

    return {
        "status"   : "healthy" if db_status == "connected" else "degraded",
        "version"  : "2.0.0",
        "database" : db_status,
        "timestamp": datetime.datetime.utcnow().isoformat(),
    }


# ── ENDPOINT 4: Audit Log Query ───────────────────────────────────────────────
@app.get("/audit-log", tags=["Audit"])
@limiter.limit("5/minute")
def get_audit_log(request: Request, limit: int = 20):
    """
    Returns the N most recent upload attempts from the immutable audit table.

    Production hardening required:
    - Add JWT/OAuth2 authentication: only compliance officers should access this.
    - Add date range filters: query by start_date, end_date, status.
    - The hard cap at 100 records prevents data scraping via the limit parameter.
    """
    db = SessionLocal()
    try:
        records = (
            db.query(UploadAuditLog)
            .order_by(UploadAuditLog.started_at.desc())
            .limit(min(limit, 100))   # hard cap — prevent scraping
            .all()
        )
        return [
            {
                "job_id"       : r.job_id,
                "filename"     : r.filename,
                "uploader_ip"  : r.uploader_ip,
                "status"       : r.status,
                "rows_scanned" : r.rows_scanned,
                "alerts_raised": r.alerts_raised,
                "started_at"   : r.started_at.isoformat() if r.started_at else None,
                "completed_at" : r.completed_at.isoformat() if r.completed_at else None,
            }
            for r in records
        ]
    finally:
        db.close()
