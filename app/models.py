# =============================================================================
# app/models.py  —  LAYER 3: Database ORM Models (SQLAlchemy)
# =============================================================================
# Senior Engineer's Explanation:
# SQLAlchemy's ORM (Object-Relational Mapper) lets us define the database
# schema as Python classes instead of raw SQL. Each class maps to a table;
# each class attribute maps to a column. SQLAlchemy translates Python
# operations (db.add, db.query) into the correct SQL dialect automatically —
# so the same code works on SQLite (development) and MySQL (production)
# without a single line change.
#
# The engine uses connection pooling: instead of opening a new TCP connection
# to the database on every request (expensive — ~10ms per handshake), it
# maintains a pool of persistent connections that requests borrow and return.
# pool_pre_ping=True sends a lightweight "SELECT 1" before each use to ensure
# the connection is still alive, preventing "MySQL server has gone away" errors.
#
# INTERVIEW POWER STATEMENT:
# "I used SQLAlchemy with connection pooling and bulk_save_objects() for batch
#  INSERTs, reducing N database round-trips to one per batch — the difference
#  between a system that works in a demo and one that holds up under SEBI's
#  concurrent submission load."
# =============================================================================

import datetime
from sqlalchemy import (
    create_engine, Column, String, Float,
    Integer, DateTime, Text
)
from sqlalchemy.orm import declarative_base, sessionmaker, Session
from app.config import DATABASE_URL

# ── Engine & Session Factory ──────────────────────────────────────────────────
# create_engine() sets up the connection pool. The engine is created ONCE
# at module import time and reused for the lifetime of the application.
engine = create_engine(
    DATABASE_URL,
    # SQLite-specific: allows the background worker thread to use the same
    # connection as the main thread. Not needed (or used) for MySQL.
    connect_args={"check_same_thread": False} if "sqlite" in DATABASE_URL else {},
    pool_pre_ping=True,   # validate connections before use
    echo=False,           # set True to print every SQL statement (dev debugging only)
)

# sessionmaker() creates a Session class bound to our engine.
# Each request/task creates one Session instance from this factory,
# uses it, then closes it — preventing connection leaks.
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Base class for all ORM models — holds the metadata registry that
# Base.metadata.create_all() uses to generate CREATE TABLE statements.
Base = declarative_base()


# ── ORM Model 1: FlaggedTransaction ──────────────────────────────────────────
class FlaggedTransaction(Base):
    """
    Maps to the `flagged_transactions` table.

    Purpose: Permanent, immutable record of every transaction that triggered
    a compliance rule (HIGH_RISK or CASH_ALERT). This is the core regulatory
    output — the data a compliance officer reviews and potentially reports
    to SEBI under PMLA obligations.

    Design decisions:
    - job_id is indexed: compliance officers query "show all alerts for batch X"
      frequently. An index on job_id makes this O(log n) instead of O(n).
    - flagged_at uses server-side UTC timestamp: not client-supplied, preventing
      timestamp manipulation.
    - Rows are NEVER deleted: regulatory records must be retained per SEBI norms.
    """
    __tablename__ = "flagged_transactions"

    id               = Column(Integer,     primary_key=True, autoincrement=True)
    job_id           = Column(String(36),  nullable=False, index=True)   # UUID batch reference
    transaction_id   = Column(String(64),  nullable=False)
    party_name       = Column(String(255), nullable=False)
    amount           = Column(Float,       nullable=False)
    transaction_type = Column(String(32),  nullable=True)
    date             = Column(String(32),  nullable=True)
    risk_flag        = Column(String(32),  nullable=False, default="HIGH_RISK")
    breach_amount    = Column(Float,       nullable=False)
    flagged_at       = Column(DateTime,    default=datetime.datetime.utcnow)


# ── ORM Model 2: UploadAuditLog ───────────────────────────────────────────────
class UploadAuditLog(Base):
    """
    Maps to the `upload_audit_log` table.

    Purpose: Immutable record of every upload ATTEMPT — whether it succeeded,
    failed DQ checks, or threw an exception. This provides non-repudiation:
    an intermediary cannot claim they never submitted a batch. The record
    exists with their IP, filename, and timestamp.

    Status lifecycle:
      PENDING → (background worker starts) → PROCESSING
              → COMPLETED  (all rules ran, alerts persisted)
              → FAILED_DQ  (data quality gate rejected the file)
              → FAILED      (unexpected exception — see error_message)

    Design rule: NEVER delete rows from this table. Update status only.
    """
    __tablename__ = "upload_audit_log"

    id            = Column(Integer,     primary_key=True, autoincrement=True)
    job_id        = Column(String(36),  unique=True, nullable=False)
    filename      = Column(String(255), nullable=True)
    uploader_ip   = Column(String(64),  nullable=True)
    status        = Column(String(32),  nullable=False, default="PENDING")
    rows_scanned  = Column(Integer,     nullable=True)
    alerts_raised = Column(Integer,     nullable=True)
    dq_failures   = Column(Text,        nullable=True)    # JSON-serialised failure list
    error_message = Column(Text,        nullable=True)    # exception message on FAILED
    started_at    = Column(DateTime,    default=datetime.datetime.utcnow)
    completed_at  = Column(DateTime,    nullable=True)


def init_db() -> None:
    """
    Creates all tables defined above if they don't already exist.
    Idempotent — safe to call on every application startup.
    In production (with Alembic migrations), replace this call with
    `alembic upgrade head` in the deployment pipeline.
    """
    Base.metadata.create_all(bind=engine)


def get_db() -> Session:
    """
    FastAPI dependency that yields a database session and guarantees it closes.
    Used with FastAPI's Depends() system for endpoints that need DB access.

    The try/finally pattern ensures the session is closed even if an
    exception is raised inside the endpoint — preventing connection leaks.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def update_audit_record(db: Session, job_id: str, **kwargs) -> None:
    """
    Helper: update specific columns of an UploadAuditLog row by job_id.

    Using **kwargs lets callers pass only the fields they want to update:
      update_audit_record(db, job_id, status="COMPLETED", rows_scanned=100)
    This avoids a full object fetch-and-overwrite for every status transition.
    """
    record = (
        db.query(UploadAuditLog)
        .filter(UploadAuditLog.job_id == job_id)
        .first()
    )
    if record:
        for key, value in kwargs.items():
            setattr(record, key, value)
        db.commit()
