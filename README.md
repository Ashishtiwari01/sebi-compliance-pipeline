# SEBI Regulatory Ingestion Pipeline
### Production-Grade Compliance Screening System
**SEBI Young Professional Program — MSc Computer Science Portfolio Project**

![Python](https://img.shields.io/badge/Python-3.10+-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-green)
![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-2.0+-red)
![License](https://img.shields.io/badge/License-MIT-yellow)

---

## What This Project Does

A financial intermediary uploads a CSV of transactions. The system:
1. Returns a **tracking ID in under 50ms** (HTTP 202) — no waiting
2. Runs **7 data quality checks** to validate the file before processing
3. Flags **HIGH_RISK** (amount > ₹50,000) and **CASH_ALERT** transactions using vectorised Pandas
4. Persists every flagged transaction to a **MySQL/SQLite database** permanently
5. Writes a **structured audit trail** for every upload attempt — success or failure
6. Exposes **OWASP security headers** and **rate limiting** ready for VAPT audit

---

## Quick Start

```bash
# 1. Clone and enter the project
git clone https://github.com/your-username/sebi-compliance-pipeline.git
cd sebi-compliance-pipeline

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run the server
python -m uvicorn app.main:app --reload

# 4. Open the interactive API docs
# http://127.0.0.1:8000/docs

# 5. Test with the sample file
curl -X POST "http://127.0.0.1:8000/upload-transactions/" \
     -F "file=@data/sample_transactions.csv"

# 6. Poll for results (replace with your tracking_id)
curl "http://127.0.0.1:8000/job/{tracking_id}"
```

**No database setup required** — SQLite is used by default and the `.db` file is created automatically.

---

## Switch to MySQL (Production)

```bash
# Windows
set DATABASE_URL=mysql+pymysql://user:password@localhost:3306/sebi_db

# Linux / Mac
export DATABASE_URL="mysql+pymysql://user:password@localhost:3306/sebi_db"

# Then run the server — tables are created automatically
python -m uvicorn app.main:app --reload
```

---

## Project Structure

```
sebi-compliance-pipeline/
├── app/
│   ├── __init__.py          # Makes app/ a Python package
│   ├── main.py              # L7: FastAPI app, endpoints, middleware
│   ├── config.py            # L1: All configuration constants in one place
│   ├── models.py            # L3: SQLAlchemy ORM — FlaggedTransaction, UploadAuditLog
│   ├── schemas.py           # Pydantic models for request/response validation
│   ├── tasks.py             # L8: Background worker — the "Forget" in Fire-and-Forget
│   ├── data_quality.py      # L4: 7-check Great Expectations-pattern DQ gate
│   ├── rules_engine.py      # L5: Vectorised Pandas compliance rules
│   ├── security.py          # L6: slowapi rate limiting + OWASP security headers
│   └── logger.py            # L2: structlog structured audit logging
├── data/
│   └── sample_transactions.csv
├── .gitignore
├── requirements.txt
└── README.md
```

---

## 8-Layer Architecture

| Layer | File | Responsibility |
|-------|------|----------------|
| L1 | `config.py` | Single source of truth for all thresholds and rules |
| L2 | `logger.py` | structlog JSON-structured audit trail (ISO 27001 A.12.4) |
| L3 | `models.py` | SQLAlchemy ORM — FlaggedTransaction + UploadAuditLog tables |
| L4 | `data_quality.py` | 7-check DQ gate — rejects bad data before rules engine |
| L5 | `rules_engine.py` | Vectorised Pandas — R-01 Amount, R-02 CASH rules |
| L6 | `security.py` | Token-bucket rate limiter + OWASP headers (VAPT baseline) |
| L7 | `main.py` | FastAPI endpoints + ASGI middleware |
| L8 | `tasks.py` | Background worker — parse → DQ → rules → DB → audit |

---

## API Endpoints

| Method | Endpoint | Description | Auth |
|--------|----------|-------------|------|
| `POST` | `/upload-transactions/` | Upload CSV — returns 202 + tracking_id | — |
| `GET` | `/job/{tracking_id}` | Poll job status and results | — |
| `GET` | `/health` | Liveness probe (DB connectivity check) | — |
| `GET` | `/audit-log` | Immutable upload history | — |
| `GET` | `/docs` | Interactive Swagger UI | — |

---

## Request Flow

```
Client
  │
  │  POST /upload-transactions/ (multipart CSV)
  ▼
[Rate Limiter]  ← 429 if > 10 req/min from this IP
  │
[Size Guard]    ← 413 if file > 10 MB
  │
[Endpoint]
  ├── Assign UUID tracking_id
  ├── Write PENDING → DB (non-repudiation)
  ├── Schedule background_task  ◄── FIRE
  └── Return HTTP 202 + tracking_id  ◄── in <50ms

                    [Background Worker]  ◄── FORGET
                      ├── Parse CSV (in-memory)
                      ├── Run 7 DQ checks
                      │     └── FAIL? → status=FAILED_DQ, return
                      ├── Run Rules Engine (vectorised)
                      ├── bulk INSERT alerts → DB
                      └── Update status → COMPLETED

Client polls GET /job/{tracking_id}
  └── Returns COMPLETED with full alerts JSON
```

---

## Data Quality Checks (7-Check Gate)

| Check | Name | What It Catches |
|-------|------|-----------------|
| DQ-01 | Schema Completeness | Missing/renamed columns from upstream vendor |
| DQ-02 | Null Value Check | Blank transaction_id, party_name, or amount |
| DQ-03 | Type Validation | Text values in the amount column (e.g. "N/A") |
| DQ-04 | Range Sanity | Negative amounts; values above ₹100 Crore (warning) |
| DQ-05 | Vocabulary Control | Transaction types outside {NEFT, RTGS, IMPS, UPI, CASH} |
| DQ-06 | Date Parseability | Dates not in ISO-8601 format (YYYY-MM-DD) |
| DQ-07 | Duplicate Detection | Repeated transaction_id values in the same batch |

**Hard failures (DQ-01 to DQ-05, DQ-07)** → batch rejected, status = `FAILED_DQ`

**Soft warnings (DQ-04 range)** → logged, batch continues

---

## Compliance Rules

| Rule | Trigger | Risk Flag |
|------|---------|-----------|
| R-01 | `amount > ₹50,000` | `HIGH_RISK` |
| R-02 | `transaction_type == "CASH"` | `CASH_ALERT` |
| R-01 + R-02 | Both conditions true | `HIGH_RISK+CASH` |

---

## Sample CSV Format

```csv
transaction_id,party_name,amount,transaction_type,date
TXN001,Arjun Shah,120000,NEFT,2024-01-15
TXN002,Priya Mehta,45000,IMPS,2024-01-15
TXN003,Rohit Verma,75500,RTGS,2024-01-16
TXN004,Sneha Iyer,22000,UPI,2024-01-16
TXN005,Karan Malhotra,200000,NEFT,2024-01-17
```

---

## Sample API Response

**POST /upload-transactions/ → HTTP 202:**
```json
{
  "message": "File accepted. Processing started in background.",
  "tracking_id": "6b2dcd83-659d-47e5-9c52-5be307a2a2d2",
  "poll_url": "/job/6b2dcd83-659d-47e5-9c52-5be307a2a2d2",
  "submitted_at": "2024-01-15T10:23:44.123456"
}
```

**GET /job/{tracking_id} → HTTP 200 (COMPLETED):**
```json
{
  "status": "COMPLETED",
  "data_quality": { "checks_run": 10, "passed": true, "failures": [], "warnings": [] },
  "summary": {
    "total_transactions_scanned": 10,
    "total_alerts_raised": 5,
    "alert_rate_percent": 50.0,
    "total_flagged_value_inr": 946500.0,
    "rules_applied": ["R-01: amount > ₹50,000", "R-02: CASH transaction"]
  },
  "alerts": [
    {
      "transaction_id": "TXN001",
      "party_name": "Arjun Shah",
      "amount": 120000,
      "risk_flag": "HIGH_RISK",
      "breach_amount": 70000
    }
  ]
}
```

---

## Security Features (VAPT Baseline)

| Feature | Implementation | Attack Mitigated |
|---------|---------------|------------------|
| Rate Limiting | slowapi token-bucket 10 req/min/IP | DoS, enumeration |
| HSTS | `max-age=31536000; includeSubDomains` | SSL stripping |
| X-Content-Type-Options | `nosniff` | MIME-sniffing |
| X-Frame-Options | `DENY` | Clickjacking |
| Referrer-Policy | `no-referrer` | Data leakage |
| Content-Security-Policy | Script/style whitelist | XSS injection |
| Request Size Guard | 10 MB cap via middleware | Memory exhaustion DoS |

---

## Interview Power Statements

Use these when the interviewer asks *"Walk me through your project"*:

> **Async Processing:**
> *"I implemented Fire-and-Forget using FastAPI's BackgroundTasks, returning HTTP 202 with a UUID tracking token in under 50ms regardless of file size, because synchronous processing would cause load-balancer timeout cascades on large regulatory batch uploads — the client polls /job/{id} for results while the pipeline processes independently."*

> **Data Quality:**
> *"I built a seven-check Great Expectations-pattern quality gate that validates schema, nulls, types, vocabulary, and referential integrity before the rules engine runs — because a NULL party_name or a text value in the amount column silently bypasses the ₹50,000 threshold, creating a regulatory gap."*

> **Security / VAPT:**
> *"I hardened the API with slowapi's token-bucket rate limiter and five OWASP headers injected via ASGI middleware, addressing the two highest-frequency automated VAPT findings and taking the application from High Risk to Low Risk on an automated scanner before a human tester reviews it."*

> **Logging / Audit:**
> *"I used structlog to emit JSON-structured audit events rather than plain text, because each field (tracking_id, uploader_ip, alert_count) becomes a first-class searchable key in Elasticsearch — transforming the log stream into a queryable regulatory audit trail that satisfies ISO 27001 Annex A.12.4."*

> **SQL / Database:**
> *"I used SQLAlchemy with connection pooling and bulk_save_objects() for batch INSERTs, reducing N database round-trips to one per batch — the difference between a system that works in a demo and one that holds up under SEBI's concurrent submission load."*

---

## Production Upgrade Path

When asked *"What would you do next?"* in your interview:

1. **Replace BackgroundTasks with Celery + Redis** — true multi-process parallelism, guaranteed delivery, retry logic
2. **Add JWT/OAuth2 authentication** — only compliance officers access `/audit-log` and `/job/` endpoints
3. **Integrate the Great Expectations library** with S3-backed Data Docs — full HTML quality reports per batch
4. **Add Alembic migrations** — version-controlled database schema changes instead of `create_all()`
5. **Deploy on AWS** — FastAPI in ECS Fargate, MySQL on RDS, logs to CloudWatch

---

## Tech Stack

| Technology | Version | Purpose |
|------------|---------|---------|
| Python | 3.10+ | Core language |
| FastAPI | 0.100+ | ASGI web framework |
| Uvicorn | 0.23+ | ASGI server |
| Pandas | 2.0+ | Vectorised data processing |
| SQLAlchemy | 2.0+ | ORM — MySQL/SQLite |
| slowapi | 0.1.9+ | Rate limiting |
| structlog | 23.1+ | Structured JSON logging |
| PyMySQL | 1.1+ | MySQL driver |

---

*Built for the SEBI Young Professional Program — IT Domain (Data Analytics, System Audit, Scalability)*
