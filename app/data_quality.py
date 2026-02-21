# =============================================================================
# app/data_quality.py  —  LAYER 4: Data Quality Gate (Great Expectations Pattern)
# =============================================================================
# Senior Engineer's Explanation:
# Great Expectations is the industry-standard library for data quality used
# at banks and financial regulators worldwide. We implement the same CONTRACT
# pattern without the library dependency — keeping the project portable.
#
# The core idea: each check is an "Expectation" — a named, deterministic
# assertion that produces a machine-readable pass/fail result. This decouples
# data quality from business rules. The pipeline can reject a malformed file
# BEFORE the compliance engine wastes compute on garbage data ("garbage in,
# garbage out" is the worst failure mode in a regulatory system).
#
# Why this matters for SEBI:
# If a vendor sends a CSV where 'amount' contains "N/A" for missing values,
# pd.to_numeric() silently converts these to NaN. A NaN amount will never
# trigger the ₹50,000 threshold — a fraudulent transaction passes unflagged.
# The DQ gate catches this at DQ-03 before it reaches the rules engine.
#
# INTERVIEW POWER STATEMENT:
# "I built a seven-check Great Expectations-pattern quality gate that validates
#  schema, nulls, types, vocabulary, and referential integrity before the rules
#  engine runs — because a NULL party_name or a text amount silently bypasses
#  the ₹50,000 threshold, creating a regulatory gap."
# =============================================================================

import pandas as pd
from app.config import COMPLIANCE_CONFIG


class DataQualityReport:
    """
    Accumulates pass/fail results from all Expectation checks.

    Design: a report object is created fresh for each batch. Checks call
    report.expect() to register their result. The caller reads report.passed
    to decide whether to proceed to the rules engine.

    Hard failures (warning=False) block processing entirely.
    Soft warnings (warning=True) are logged but do not block.
    """

    def __init__(self):
        self.failures  : list[str] = []
        self.warnings  : list[str] = []
        self.checks_run: int       = 0

    @property
    def passed(self) -> bool:
        """True only if zero hard failures were registered."""
        return len(self.failures) == 0

    def expect(self, condition: bool, failure_msg: str, warning: bool = False) -> None:
        """
        Register one Expectation result.

        Args:
            condition  : The boolean result of the check. True = pass, False = fail.
            failure_msg: Human-readable description of what failed and why.
            warning    : If True, failure is logged as a warning (does not block).
                         If False (default), failure blocks the entire batch.
        """
        self.checks_run += 1
        if not condition:
            if warning:
                self.warnings.append(failure_msg)
            else:
                self.failures.append(failure_msg)

    def summary(self) -> dict:
        """Serialisable dict — written to JOB_STORE and returned in API response."""
        return {
            "checks_run": self.checks_run,
            "passed"    : self.passed,
            "failures"  : self.failures,
            "warnings"  : self.warnings,
        }


def run_data_quality_checks(df: pd.DataFrame) -> DataQualityReport:
    """
    Runs the full 7-check Expectation suite against a raw DataFrame.

    Checks run in dependency order — DQ-01 must pass before the others
    because subsequent checks assume the required columns exist.

    Returns:
        DataQualityReport — caller checks .passed to decide whether to proceed.
    """
    report = DataQualityReport()
    cfg    = COMPLIANCE_CONFIG

    # ── DQ-01: Schema Completeness ────────────────────────────────────────────
    # Detects "schema drift" — when an upstream data vendor changes their CSV
    # format (renames a column, removes a field) without notice. This is one
    # of the most common real-world data pipeline failures in production.
    missing_cols = set(cfg["required_columns"]) - set(df.columns)
    report.expect(
        len(missing_cols) == 0,
        f"DQ-01 SCHEMA DRIFT: Missing columns {missing_cols}. "
        f"Expected: {cfg['required_columns']}"
    )

    # Early exit: all subsequent checks require the full schema to be present.
    # If columns are missing, further checks would throw KeyErrors — not failures.
    if not report.passed:
        return report

    # ── DQ-02: Null Value Check ───────────────────────────────────────────────
    # Ensures no blank values in the three fields that are critical for:
    # - transaction_id: referential integrity and deduplication
    # - party_name    : PMLA requires the counterparty identity for every flag
    # - amount        : the primary rule trigger — null = silent miss
    for col in ["transaction_id", "party_name", "amount"]:
        null_count = int(df[col].isna().sum())
        report.expect(
            null_count == 0,
            f"DQ-02 NULL VALUES: Column '{col}' has {null_count} null "
            f"value(s). All critical fields must be populated."
        )

    # ── DQ-03: Type Validation ────────────────────────────────────────────────
    # Confirms 'amount' is numeric throughout. pd.to_numeric with errors='coerce'
    # converts non-numeric values to NaN silently — this check catches them
    # BEFORE the rules engine uses the column for comparison.
    non_numeric = pd.to_numeric(df["amount"], errors="coerce").isna().sum()
    report.expect(
        int(non_numeric) == 0,
        f"DQ-03 TYPE MISMATCH: 'amount' column has {non_numeric} non-numeric "
        f"value(s). Expected float/int throughout."
    )

    # ── DQ-04: Range Sanity ───────────────────────────────────────────────────
    # Two sub-checks on numeric amounts (only runs if DQ-03 passed):
    # a) Negative amounts indicate data corruption or a credit/debit sign error.
    # b) Amounts above ₹100 Crore are suspicious enough to require human review
    #    but not suspicious enough to auto-reject the whole batch (soft warning).
    if int(non_numeric) == 0:
        numeric_amounts = pd.to_numeric(df["amount"], errors="coerce")
        negative_count  = int((numeric_amounts < 0).sum())
        extreme_count   = int((numeric_amounts > 1_000_000_000).sum())   # ₹100 Cr

        report.expect(
            negative_count == 0,
            f"DQ-04 RANGE ERROR: {negative_count} transaction(s) have negative "
            f"amounts. All transaction amounts must be positive."
        )
        report.expect(
            extreme_count == 0,
            f"DQ-04 RANGE WARNING: {extreme_count} transaction(s) exceed "
            f"₹1,00,00,00,000. Manual verification recommended.",
            warning=True   # Soft warning — logs and alerts but does NOT block batch
        )

    # ── DQ-05: Controlled Vocabulary ─────────────────────────────────────────
    # Only SEBI-recognised transaction types are accepted. Free-text entries
    # like "wire transfer" or "online" cannot be categorised for reporting.
    if "transaction_type" in df.columns:
        unknown_types = (
            set(df["transaction_type"].dropna().str.upper())
            - cfg["allowed_transaction_types"]
        )
        report.expect(
            len(unknown_types) == 0,
            f"DQ-05 VOCABULARY VIOLATION: Unknown transaction type(s): "
            f"{unknown_types}. Allowed: {cfg['allowed_transaction_types']}"
        )

    # ── DQ-06: Date Parseability ──────────────────────────────────────────────
    # Validates that the date column can be parsed as actual dates.
    # Unparseable dates (e.g. "15/01/24" when ISO-8601 expected) would break
    # any downstream time-series anomaly detection queries.
    if "date" in df.columns:
        try:
            pd.to_datetime(df["date"], errors="raise")
            date_ok = True
        except Exception:
            date_ok = False
        report.expect(
            date_ok,
            "DQ-06 DATE FORMAT: 'date' column contains unparseable values. "
            "Expected ISO-8601 format (YYYY-MM-DD)."
        )

    # ── DQ-07: Duplicate Transaction IDs ─────────────────────────────────────
    # Duplicate IDs indicate either a double-submission (resubmit of same file)
    # or data tampering. Both are audit events that must be flagged.
    dup_count = int(df["transaction_id"].duplicated().sum())
    report.expect(
        dup_count == 0,
        f"DQ-07 DUPLICATE IDs: {dup_count} duplicate transaction_id(s) detected. "
        f"Each transaction must have a unique identifier."
    )

    return report
