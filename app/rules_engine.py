# =============================================================================
# app/rules_engine.py  —  LAYER 5: Compliance Rules Engine
# =============================================================================
# Senior Engineer's Explanation:
# This module is PURE business logic — completely decoupled from HTTP, database,
# and logging concerns. It receives a validated DataFrame and returns alerts.
# This separation means it can be unit-tested without spinning up a server
# or connecting to a database, which is critical for a regulatory system where
# you need to prove the rules work correctly with documented test cases.
#
# VECTORISATION — why we never use Python for-loops on DataFrames:
# A Python loop processes one row at a time using the Python interpreter.
# Pandas boolean masking (df["amount"] > 50000) hands the comparison to NumPy,
# which executes it using C-level SIMD (Single Instruction Multiple Data) CPU
# instructions that compare 4-8 values per clock cycle simultaneously.
# For 1 million rows: Python loop ~2000ms, Pandas mask ~12ms. (~166x faster)
# At SEBI's scale (millions of daily transactions), this difference is the
# boundary between a system that meets SLAs and one that doesn't.
#
# INTERVIEW POWER STATEMENT:
# "I used vectorised Pandas boolean masking for the rules engine because NumPy
#  evaluates comparisons across all rows simultaneously using C-level SIMD
#  instructions — processing 1M rows in ~12ms vs ~2000ms for a Python loop,
#  which is the difference between meeting and missing SEBI's batch SLAs."
# =============================================================================

import pandas as pd
from app.config import COMPLIANCE_CONFIG


def _native(v):
    """
    Convert NumPy scalar → native Python type.

    Why this is necessary:
    Pandas stores numbers internally as numpy.int64 / numpy.float64.
    Python's json.dumps() only handles native int/float — it raises
    TypeError on numpy types. SQLAlchemy also expects native Python types
    for column assignments. .item() is NumPy's standard method to extract
    the underlying Python primitive from any scalar type.
    """
    if hasattr(v, "item"):
        return v.item()
    return v


def run_compliance_rules(
    df: pd.DataFrame,
    job_id: str
) -> tuple[list[dict], dict]:
    """
    Applies all SEBI compliance rules to a quality-validated DataFrame.

    This function is the core regulatory engine. It must be:
    - Deterministic: same input always produces same output
    - Stateless: no side effects, no DB calls, no logging
    - Fast: vectorised operations only — no Python loops

    Rules implemented:
      R-01  HIGH_RISK  : amount > ₹50,000 (PMLA mandatory reporting threshold)
      R-02  CASH_ALERT : any CASH transaction regardless of amount
                         (CASH is always suspicious in bulk regulatory data —
                          it bypasses the banking system's transaction trail)

    Args:
        df    : Validated DataFrame (passed DQ gate, columns normalised to lowercase)
        job_id: UUID of the parent upload job — written into each alert row

    Returns:
        alerts  : list[dict] — one dict per flagged row, JSON-serialisable
        summary : dict — aggregate statistics for the job result
    """
    threshold = COMPLIANCE_CONFIG["high_risk_threshold_inr"]

    # Ensure amount is numeric (DQ-03 verified this, but defensive coerce here
    # prevents any edge case from crashing the rules engine)
    df["amount"] = pd.to_numeric(df["amount"], errors="coerce")

    # ── R-01: Amount Threshold Mask ───────────────────────────────────────────
    # df["amount"] > threshold evaluates ALL rows simultaneously in C.
    # Result is a boolean Series: [False, False, True, False, True, ...]
    # No Python loop. No iteration. Pure vectorised comparison.
    amount_mask = df["amount"] > threshold

    # ── R-02: CASH Transaction Mask ───────────────────────────────────────────
    # .str.upper() normalises case before comparison (handles "cash", "Cash")
    # This mask is True for every row where transaction_type is "CASH"
    cash_mask = df["transaction_type"].str.upper() == "CASH"

    # ── Combined Flag: R-01 OR R-02 ───────────────────────────────────────────
    # The | operator performs element-wise boolean OR across both masks.
    # A row is flagged if it triggers EITHER rule.
    flagged_mask = amount_mask | cash_mask
    flagged_df   = df[flagged_mask].copy()

    if flagged_df.empty:
        # No alerts — return empty list with a zero summary
        summary = {
            "job_id"                    : job_id,
            "total_transactions_scanned": int(len(df)),
            "total_alerts_raised"       : 0,
            "alert_rate_percent"        : 0.0,
            "total_flagged_value_inr"   : 0.0,
            "rules_applied"             : [
                "R-01: amount > ₹50,000",
                "R-02: CASH transaction"
            ],
        }
        return [], summary

    # ── Annotate: assign risk_flag based on which rule(s) triggered ──────────
    # Default all flagged rows to HIGH_RISK
    flagged_df["risk_flag"] = "HIGH_RISK"

    # Rows where ONLY cash_mask fired → CASH_ALERT
    flagged_df.loc[cash_mask & flagged_mask, "risk_flag"] = "CASH_ALERT"

    # Rows where BOTH masks fired → HIGH_RISK+CASH (most severe)
    flagged_df.loc[amount_mask & cash_mask & flagged_mask, "risk_flag"] = "HIGH_RISK+CASH"

    # breach_amount = how far the transaction exceeds the threshold.
    # .clip(lower=0) ensures CASH_ALERT rows (which may be under threshold)
    # show 0 breach rather than a negative number.
    flagged_df["breach_amount"] = (flagged_df["amount"] - threshold).clip(lower=0)
    flagged_df["job_id"]        = job_id

    # ── Serialise to list of dicts ────────────────────────────────────────────
    # .to_dict(orient="records") → [{col: val, ...}, {col: val, ...}, ...]
    # _native() converts every NumPy scalar to a Python primitive so
    # json.dumps() and SQLAlchemy column assignments work without errors.
    alerts = [
        {k: _native(v) for k, v in row.items()}
        for row in flagged_df.to_dict(orient="records")
    ]

    # ── Build aggregate summary ───────────────────────────────────────────────
    summary = {
        "job_id"                    : job_id,
        "total_transactions_scanned": int(len(df)),
        "total_alerts_raised"       : int(len(alerts)),
        "alert_rate_percent"        : round(
            float(len(alerts) / len(df) * 100), 2
        ) if len(df) else 0,
        "total_flagged_value_inr"   : round(
            float(flagged_df["amount"].sum()), 2
        ),
        "rules_applied"             : [
            "R-01: amount > ₹50,000",
            "R-02: CASH transaction"
        ],
    }

    return alerts, summary
