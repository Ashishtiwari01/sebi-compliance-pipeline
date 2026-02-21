# =============================================================================
# app/security.py  —  LAYER 6: Security Hardening (VAPT Focus)
# =============================================================================
# Senior Engineer's Explanation:
#
# VAPT (Vulnerability Assessment and Penetration Testing) is a formal security
# evaluation mandated by SEBI's IT framework for all regulated entities. A VAPT
# team runs automated scanners (OWASP ZAP, Burp Suite) and then manual tests
# against your application. The two most common automated findings on unprotected
# APIs are: (1) missing security headers, and (2) no rate limiting.
# This module addresses both, taking the application from a default "High Risk"
# classification to a "Low Risk" baseline before a human tester even looks at it.
#
# RATE LIMITING — Token Bucket Algorithm:
# slowapi wraps the token-bucket algorithm around endpoints. Each IP starts
# with N tokens. Each request costs 1 token. Tokens refill at N/minute.
# When the bucket empties → HTTP 429 Too Many Requests.
# Mitigates: DoS via file-flood, brute-force tracking_id enumeration,
# credential stuffing against future authentication endpoints.
#
# SECURITY HEADERS — OWASP Baseline:
# HTTP response headers are the first line of defence a browser sees.
# A VAPT scanner checks for these headers on every response — including
# error responses (404, 500). Using ASGI middleware guarantees headers
# are injected on ALL responses, not just successful ones.
#
# INTERVIEW POWER STATEMENT:
# "I hardened the API against VAPT findings by implementing slowapi's
#  token-bucket rate limiter at 10 requests/minute per IP to mitigate DoS
#  and enumeration attacks, and injecting five OWASP headers via ASGI
#  middleware — taking the application from High Risk to Low Risk on an
#  automated VAPT scanner before a human tester reviews it."
# =============================================================================

from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded


# ── Rate Limiter Instance ─────────────────────────────────────────────────────
# key_func=get_remote_address → rate limit is applied PER CLIENT IP.
# This instance is imported by main.py and attached to app.state.
# Individual endpoints apply their own limit via @limiter.limit("N/minute").
limiter = Limiter(key_func=get_remote_address)


def get_security_headers() -> dict:
    """
    Returns the five OWASP-recommended HTTP security headers as a plain dict.

    Headers are defined as strings directly — version-proof, no third-party
    library dependency. The values are fixed OWASP-recommended strings.

    What each header does (what a VAPT tester checks):
    ─────────────────────────────────────────────────────────────────────────
    Strict-Transport-Security:
        Forces all future connections to use HTTPS for 1 year (includeSubDomains).
        Prevents SSL stripping attacks where an attacker downgrades HTTPS to HTTP
        to intercept transaction data in transit.

    X-Content-Type-Options: nosniff
        Tells the browser to trust the server's declared Content-Type and not
        try to "sniff" the actual content. Without this, a browser may execute
        a CSV file as JavaScript if it contains script-like content.

    X-Frame-Options: DENY
        Prevents the application from being embedded inside an <iframe> on
        another site. Blocks "clickjacking" attacks where an attacker overlays
        an invisible iframe on a fake page to trick a user into uploading data.

    Referrer-Policy: no-referrer
        Prevents the browser from including the full URL in the HTTP Referer
        header when navigating away. Without this, a tracking_id in a URL
        could leak to a third-party analytics service.

    Content-Security-Policy:
        Whitelist of allowed content sources. default-src 'self' blocks all
        external scripts/styles. We explicitly allow cdn.jsdelivr.net because
        FastAPI's Swagger UI (/docs) loads its assets from there.
        In production (Swagger disabled), revert to: "default-src 'self'"
    ─────────────────────────────────────────────────────────────────────────
    """
    return {
        "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
        "X-Content-Type-Options"   : "nosniff",
        "X-Frame-Options"          : "DENY",
        "Referrer-Policy"          : "no-referrer",
        # CSP allows cdn.jsdelivr.net for Swagger UI assets.
        # Revert to "default-src 'self'" when /docs is disabled in production.
        "Content-Security-Policy"  : (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' cdn.jsdelivr.net; "
            "img-src 'self' data:"
        ),
    }


# Module-level constant — computed once at import, reused on every request.
# Avoids rebuilding the dict on every HTTP response (micro-optimisation).
SECURITY_HEADERS = get_security_headers()
