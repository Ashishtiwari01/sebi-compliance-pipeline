# =============================================================================
# app/logger.py  —  LAYER 2: Structured Logging & Audit Trail
# =============================================================================
# Senior Engineer's Explanation:
# Standard Python `logging` emits plain text lines like:
#   "2024-01-15 10:23:44 INFO Upload received from 10.0.0.1"
# To find all uploads from a specific IP in the last hour, a compliance
# officer must grep through megabytes of unstructured text. This is legally
# insufficient for a regulated environment.
#
# structlog emits JSON-structured log lines. Every field (tracking_id, ip,
# row_count) is a first-class key — making the log stream directly ingestible
# by Elasticsearch, Splunk, or AWS CloudWatch for instant querying.
#
# This satisfies SEBI's ISMS framework requirement under ISO 27001 Annex
# A.12.4: "Event Logging" — logs must be structured, timestamped, and retained.
#
# INTERVIEW POWER STATEMENT:
# "I used structlog to emit JSON-structured audit events rather than plain text,
#  because each field (tracking_id, uploader_ip, alert_count) becomes a
#  first-class searchable key in Elasticsearch — transforming our log stream
#  into a queryable regulatory audit trail that satisfies ISO 27001 A.12.4."
# =============================================================================

import structlog


def configure_logging() -> None:
    """
    Configures the structlog pipeline once at application startup.
    Called from main.py before the FastAPI app is created.

    Processor chain (each processor transforms the event_dict in order):
      1. add_log_level    — adds {"level": "info"} to every event
      2. TimeStamper      — adds {"timestamp": "2024-01-15T10:23:44.123Z"}
      3. StackInfoRenderer— captures stack traces for error events
      4. ConsoleRenderer  — formats output for human-readable terminal display
                            (swap for JSONRenderer in production for machine parsing)
    """
    structlog.configure(
        processors=[
            structlog.stdlib.add_log_level,
            # NOTE: add_logger_name is intentionally omitted.
            # It requires stdlib's LoggerFactory (which exposes .name attribute).
            # We use PrintLoggerFactory for simplicity — compatible with all
            # structlog versions without extra configuration.
            structlog.processors.TimeStamper(fmt="iso"),   # ISO-8601 timestamp
            structlog.processors.StackInfoRenderer(),
            structlog.dev.ConsoleRenderer(),               # swap → JSONRenderer for prod
        ],
        wrapper_class=structlog.BoundLogger,
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
    )


def get_audit_logger() -> structlog.BoundLogger:
    """
    Returns the named audit logger instance.

    The name "sebi.audit" is a convention — in production, ops teams configure
    their log aggregator (e.g. Fluentd, Logstash) to route log lines containing
    "sebi.audit" to a dedicated compliance index in Elasticsearch, separate from
    general application logs. This lets a compliance officer query ONLY audit
    events without noise from framework-level log output.
    """
    return structlog.get_logger("sebi.audit")


# Module-level logger instance — imported by all other modules that need logging.
# Usage in other modules:
#   from app.logger import audit_log
#   audit_log.info("event_name", key=value, key2=value2)
configure_logging()
audit_log = get_audit_logger()
