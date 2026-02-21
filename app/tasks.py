# =============================================================================
# app/tasks.py  —  LAYER 8: Background Task Worker
# =============================================================================
# Senior Engineer's Explanation:
# This module contains the heavy processing that runs AFTER the HTTP response
# has been sent to the client. This is the "Forget" half of Fire-and-Forget.
#
# Why a separate module?
# Keeping the background worker separate from main.py enforces the principle
# that HTTP concerns (request parsing, response formatting) and business
# concerns (data processing, DB writes) should not share a file. This makes
# the worker independently testable: you can call process_compliance_job()
# directly in a unit test without an HTTP request.
#
# Error handling philosophy:
# Every exception is caught at the outermost level, logged with a full stack
# trace, and written to the audit log with status=FAILED. This guarantees
# the client can always poll /job/{id} and receive a TERMINAL status — the
# job never gets stuck in PROCESSING forever. This is critical for a
# regulatory system where an operator must always be able to explain the
# outcome of every submitted batch.
#
# INTERVIEW POWER STATEMENT:
# "I implemented Fire-and-Forget using FastAPI's BackgroundTasks, returning
#  HTTP 202 with a UUID tracking token in under 50ms regardless of file size,
#  because synchronous processing would cause load-balancer timeout cascades
#  on large regulatory batch uploads — the client polls /job/{id} for results
#  while the pipeline processes independently."
# =============================================================================

import io
import datetime
import pandas as pd
from sqlalchemy.orm import Session

from app.config import COMPLIANCE_CONFIG, JOB_STORE
from app.models  import SessionLocal, FlaggedTransaction, UploadAuditLog, update_audit_record
from app.data_quality import run_data_quality_checks
from app.rules_engine  import run_compliance_rules
from app.logger        import audit_log


def process_compliance_job(
    tracking_id: str,
    file_bytes : bytes,
    filename   : str,
) -> None:
    """
    The full compliance pipeline — executes in the background after HTTP 202
    has been returned to the client.

    Pipeline sequence:
      1. Update status → PROCESSING
      2. Parse CSV bytes into a Pandas DataFrame (in-memory, zero disk I/O)
      3. Run 7-check Data Quality gate
         └─ If any hard failure → status FAILED_DQ, abort, log, return
      4. Run Compliance Rules Engine (vectorised Pandas)
      5. Persist flagged rows to database (bulk INSERT)
      6. Update UploadAuditLog → COMPLETED
      7. Write full result to JOB_STORE for client polling

    On any unhandled exception:
      → Rollback DB transaction
      → status FAILED
      → Full error written to audit log and JOB_STORE
      → Job remains queryable by client
    """
    db = SessionLocal()

    try:
        # ── Step 1: Mark as PROCESSING ────────────────────────────────────────
        # Update both the in-memory store (for immediate polling response) and
        # the database (for persistence across server restarts).
        JOB_STORE[tracking_id]["status"] = "PROCESSING"
        update_audit_record(db, tracking_id, status="PROCESSING")

        audit_log.info(
            "job_started",
            tracking_id=tracking_id,
            filename=filename,
        )

        # ── Step 2: Parse CSV ─────────────────────────────────────────────────
        # io.BytesIO wraps the raw bytes as a file-like object.
        # pd.read_csv() reads it entirely in RAM — zero disk writes.
        # This is the "in-memory pipeline" pattern essential for low-latency
        # background processing.
        df = pd.read_csv(io.BytesIO(file_bytes))
        df.columns = df.columns.str.strip().str.lower()  # normalise column names

        # ── Step 3: Data Quality Gate ─────────────────────────────────────────
        dq_report = run_data_quality_checks(df)

        audit_log.info(
            "data_quality_complete",
            tracking_id=tracking_id,
            checks_run =dq_report.checks_run,
            passed     =dq_report.passed,
            failures   =dq_report.failures,
        )

        if not dq_report.passed:
            # Hard DQ failure: reject the batch entirely.
            # The intermediary must correct the data and resubmit.
            # The rejection is permanently recorded in the audit log —
            # the intermediary cannot claim the data was accepted.
            update_audit_record(
                db, tracking_id,
                status      ="FAILED_DQ",
                dq_failures =str(dq_report.failures),
                completed_at=datetime.datetime.utcnow(),
            )
            JOB_STORE[tracking_id].update({
                "status"      : "FAILED_DQ",
                "data_quality": dq_report.summary(),
                "message"     : (
                    "File rejected: Data Quality checks failed. "
                    "Correct the issues listed in 'data_quality.failures' and resubmit."
                ),
                "completed_at": datetime.datetime.utcnow().isoformat(),
            })
            audit_log.warning(
                "job_rejected_dq",
                tracking_id=tracking_id,
                failures   =dq_report.failures,
            )
            return  # Exit cleanly — no exception, no rollback needed

        # ── Step 4: Run Compliance Rules Engine ───────────────────────────────
        alerts, summary = run_compliance_rules(df, tracking_id)

        # ── Step 5: Persist Flagged Transactions to Database ──────────────────
        # bulk_save_objects() sends ALL INSERT statements in a SINGLE database
        # round-trip. For 500 alerts: 1 round-trip instead of 500.
        # This is critical at scale — each round-trip to MySQL costs ~1ms.
        if alerts:
            db_rows = [
                FlaggedTransaction(
                    job_id          =tracking_id,
                    transaction_id  =str(a.get("transaction_id", "")),
                    party_name      =str(a.get("party_name", "")),
                    amount          =float(a.get("amount", 0)),
                    transaction_type=str(a.get("transaction_type", "")),
                    date            =str(a.get("date", "")),
                    risk_flag       =str(a.get("risk_flag", "HIGH_RISK")),
                    breach_amount   =float(a.get("breach_amount", 0)),
                )
                for a in alerts
            ]
            db.bulk_save_objects(db_rows)
            db.commit()

            audit_log.info(
                "alerts_persisted",
                tracking_id=tracking_id,
                alert_count=len(alerts),
            )

        # ── Step 6: Update Audit Log → COMPLETED ──────────────────────────────
        update_audit_record(
            db, tracking_id,
            status      ="COMPLETED",
            rows_scanned=int(len(df)),
            alerts_raised=int(len(alerts)),
            completed_at=datetime.datetime.utcnow(),
        )

        # ── Step 7: Write Full Result to JOB_STORE ────────────────────────────
        # This is what the client receives when they poll GET /job/{tracking_id}.
        JOB_STORE[tracking_id].update({
            "status"      : "COMPLETED",
            "data_quality": dq_report.summary(),
            "summary"     : summary,
            "alerts"      : alerts,
            "completed_at": datetime.datetime.utcnow().isoformat(),
        })

        audit_log.info(
            "job_completed",
            tracking_id  =tracking_id,
            alerts_raised=len(alerts),
            rows_scanned =len(df),
        )

    except Exception as exc:
        # ── Global Exception Handler ──────────────────────────────────────────
        # Rollback any partial DB writes from this job.
        # Write a FAILED terminal state so the client always gets a clear answer.
        # exc_info=True causes structlog to capture the full Python stack trace.
        db.rollback()
        error_msg = str(exc)

        update_audit_record(
            db, tracking_id,
            status      ="FAILED",
            error_message=error_msg,
            completed_at=datetime.datetime.utcnow(),
        )
        JOB_STORE[tracking_id].update({
            "status"      : "FAILED",
            "error"       : error_msg,
            "completed_at": datetime.datetime.utcnow().isoformat(),
        })
        audit_log.error(
            "job_failed",
            tracking_id=tracking_id,
            error      =error_msg,
            exc_info   =True,   # captures full stack trace into the log line
        )

    finally:
        # Always close the DB session — whether success, DQ failure, or exception.
        db.close()
