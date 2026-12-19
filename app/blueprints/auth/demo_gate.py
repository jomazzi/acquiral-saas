"""Stateless, zero-database-write registration and email confirmation gate
for the Acquiral Live Demo sandbox.

Security properties:
- Every field submitted on /demo is strictly screened against allowlists and
  length bounds (no HTML, scripts, control characters, SQL punctuation, or
  disposable email domains).
- Registration data is NEVER written to PostgreSQL. It travels only inside an
  HMAC-signed, time-limited confirmation token (24h TTL) and, after email
  confirmation, inside the visitor's signed Flask session cookie — and is
  wiped completely on sign-out.
- In production (APP_ENV=production or SMTP configured), email confirmation is
  strictly mandatory; demo access cannot be granted until the recipient clicks
  the signed link delivered to their inbox.
"""
from __future__ import annotations

import os
import re
import secrets
import time
from markupsafe import escape
from flask import current_app, session, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app import mailer
from app.blueprints.auth.routes import (
    DISPOSABLE_EMAIL_DOMAINS,
    EMAIL_RE,
    _rate_limited,
    _turnstile_site_key,
    _verify_turnstile,
)

DEMO_TOKEN_SALT = "demo-access-verify"
DEMO_VERIFY_MAX_AGE = 24 * 3600  # 24 hours
DEMO_RESEND_COOLDOWN_SEC = 60

DEMO_INTERESTS = {
    "ng_ngo": "Nigeria — NGO / Charity (NGN)",
    "ng_sme": "Nigeria — SME / Business (NGN)",
    "uk_ngo": "United Kingdom — Charity / NGO (GBP)",
    "uk_sme": "United Kingdom — SME / Business (GBP)",
    "global": "Other / Global Organisation",
}

DEMO_SESSION_KEYS = (
    "demo_verified",
    "demo_visitor_name",
    "demo_visitor_email",
    "demo_visitor_org",
    "demo_visitor_interest",
    "demo_pending",
    "demo_dev_confirm_url",
    "demo_mivon_welcome",
)

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_MULTI_SPACE_RE = re.compile(r"\s+")
_DISALLOWED_SEQ_RE = re.compile(r"(--|/\*|\*/|<|>|javascript:|data:|vbscript:|http://|https://)", re.IGNORECASE)


def _demo_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt=DEMO_TOKEN_SALT)


def is_production_env() -> bool:
    return (os.environ.get("APP_ENV") or "").strip().lower() == "production"


def clear_demo_session() -> None:
    """Erase all visitor-entered demo session data on sign-out or reset."""
    for key in DEMO_SESSION_KEYS:
        session.pop(key, None)


def _normalize_text(raw: str) -> str:
    if not isinstance(raw, str):
        return ""
    if _CTRL_RE.search(raw):
        return ""
    return _MULTI_SPACE_RE.sub(" ", raw).strip()


def validate_demo_registration(raw_name: str, raw_email: str, raw_org: str, raw_interest: str) -> tuple[dict | None, str | None]:
    """Strictly screen and sanitize demo registration inputs.
    Returns (cleaned_dict, None) on success or (None, error_message) on failure."""
    name = _normalize_text(raw_name or "")
    org = _normalize_text(raw_org or "")
    email = (raw_email or "").strip().lower()
    interest = (raw_interest or "ng_ngo").strip().lower()
    if interest not in DEMO_INTERESTS:
        interest = "ng_ngo"

    # Full name screening: 2..80 chars, Unicode letters + space / hyphen / apostrophe / period only
    if len(name) < 2 or len(name) > 80:
        return None, "Please enter your full name (2 to 80 characters)."
    if _DISALLOWED_SEQ_RE.search(name) or not all(ch.isalpha() or ch in " '-." for ch in name):
        return None, "Full name may only contain letters, spaces, hyphens, apostrophes, or periods."
    if not any(ch.isalpha() for ch in name):
        return None, "Please enter a valid full name."

    # Email screening: RFC format, length <= 120, no control chars, block disposable domains
    if not email or len(email) > 120 or _CTRL_RE.search(email) or not EMAIL_RE.match(email):
        return None, "Please enter a valid work or organisation email address."
    domain = email.rsplit("@", 1)[-1].lower()
    if domain in DISPOSABLE_EMAIL_DOMAINS:
        return None, "Please use a permanent work, organisation, or personal email address (disposable email addresses are not accepted)."

    # Organisation name screening: 2..100 chars, alphanumerics + standard business punctuation only
    if len(org) < 2 or len(org) > 100:
        return None, "Please enter your organisation or business name (2 to 100 characters)."
    if _DISALLOWED_SEQ_RE.search(org) or not all(ch.isalnum() or ch in " &-.,'()/" for ch in org):
        return None, "Organisation name contains unsupported characters. Use letters, numbers, and standard punctuation only."
    if not any(ch.isalnum() for ch in org):
        return None, "Please enter a valid organisation or business name."

    return {
        "name": name,
        "email": email,
        "org": org,
        "interest": interest,
    }, None


def build_demo_token(cleaned: dict) -> str:
    payload = {
        "name": cleaned["name"],
        "email": cleaned["email"],
        "org": cleaned["org"],
        "interest": cleaned["interest"],
        "nonce": secrets.token_hex(8),
    }
    return _demo_serializer().dumps(payload)


def parse_demo_token(token: str) -> tuple[dict | None, str | None]:
    """Verify signed confirmation token and re-screen its payload."""
    if not token or len(token) > 2048:
        return None, "That demo confirmation link is invalid."
    try:
        raw = _demo_serializer().loads(token, max_age=DEMO_VERIFY_MAX_AGE)
    except SignatureExpired:
        return None, "That demo confirmation link has expired. Please register again to receive a fresh link."
    except (BadSignature, ValueError, TypeError):
        return None, "That demo confirmation link is invalid. Please register again."

    if not isinstance(raw, dict):
        return None, "That demo confirmation link is invalid."

    cleaned, err = validate_demo_registration(
        raw.get("name", ""),
        raw.get("email", ""),
        raw.get("org", ""),
        raw.get("interest", "ng_ngo"),
    )
    if err or not cleaned:
        return None, "That demo confirmation link is no longer valid."
    return cleaned, None


def send_demo_confirmation_email(cleaned: dict) -> tuple[bool, str, bool]:
    """Send the signed demo confirmation email.
    Returns (ok, confirm_url, used_dev_fallback)."""
    token = build_demo_token(cleaned)
    link = url_for("demo_confirm", token=token, _external=True)
    name = cleaned["name"]
    org = cleaned["org"]
    interest_label = DEMO_INTERESTS.get(cleaned["interest"], DEMO_INTERESTS["ng_ngo"])

    text = (
        f"Hello {name},\n\n"
        f"Thank you for registering for the Acquiral Live Demo ({org} — {interest_label}).\n\n"
        f"Click the link below to confirm your email address and unlock the read-only Acquiral sandbox:\n\n"
        f"{link}\n\n"
        "This link works for 24 hours. The demo sandbox is strictly read-only — you can explore "
        "sample accounts, payroll, fixed assets, donor/financial reports, and Word/PDF exports safely. "
        "Your registration details are never stored in the demo database and are cleared when you sign out.\n\n"
        "If you did not request this demo link, you can safely ignore this email.\n\n"
        "Acquiral by Admiral Sentinel"
    )
    html = (
        f"<p>Hello {escape(name)},</p>"
        f"<p>Thank you for registering for the <strong>Acquiral Live Demo</strong> "
        f"({escape(org)} &mdash; {escape(interest_label)}).</p>"
        "<p>Confirm your email address to unlock the read-only interactive Acquiral sandbox:</p>"
        f'<p style="margin:20px 0;"><a href="{link}" '
        'style="display:inline-block;background:#141518;color:#F4DE76;padding:12px 24px;'
        'border-radius:999px;text-decoration:none;font-weight:700;">Confirm Email &amp; Enter Live Demo &rarr;</a></p>'
        f'<p style="font-size:12px;color:#5A6270;">Or copy this link into your browser:<br>{escape(link)}</p>'
        "<p style='font-size:13px;color:#3C424F;'>This link is valid for 24 hours. The sandbox is strictly read-only "
        "so you can explore sample data, filter reports, and export PDF/Word packs freely. Nothing you enter is stored "
        "in the database and your session clears completely when you sign out.</p>"
        "<p>If you didn't request this, you can safely ignore this email.<br><strong>Acquiral</strong></p>"
    )

    if mailer.mail_enabled():
        ok = mailer.send_email(cleaned["email"], "Confirm your email to enter the Acquiral Live Demo", text, html)
        return ok, link, False

    if is_production_env():
        current_app.logger.error("Demo confirmation email failed: SMTP not configured in production.")
        return False, link, False

    # Local dev/testing only: never bypass confirmation, but surface the signed link for testing
    current_app.logger.info("[LOCAL DEV DEMO CONFIRM LINK] %s -> %s", cleaned["email"], link)
    return True, link, True


def notify_owner_demo_confirmed(cleaned: dict) -> None:
    """Optional plain-text notification to CONTACT_EMAIL when a visitor confirms
    their demo email — keeps lead visibility without writing untrusted rows to DB."""
    if not mailer.mail_enabled():
        return
    contact = (os.environ.get("CONTACT_EMAIL") or "info@admiralsentinel.com").strip()
    if not contact or not EMAIL_RE.match(contact):
        return
    interest_label = DEMO_INTERESTS.get(cleaned["interest"], cleaned["interest"])
    text = (
        "A visitor confirmed their email and entered the Acquiral Live Demo sandbox:\n\n"
        f"Name:         {cleaned['name']}\n"
        f"Email:        {cleaned['email']}\n"
        f"Organisation: {cleaned['org']}\n"
        f"Interest:     {interest_label}\n"
        f"Timestamp:    {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}\n\n"
        "(Stateless verified demo session — zero rows written to the application database.)\n"
    )
    try:
        mailer.send_email(contact, f"Verified Acquiral Live Demo visitor: {cleaned['org']}", text)
    except Exception:
        pass


__all__ = [
    "DEMO_INTERESTS",
    "DEMO_RESEND_COOLDOWN_SEC",
    "DEMO_SESSION_KEYS",
    "clear_demo_session",
    "is_production_env",
    "notify_owner_demo_confirmed",
    "parse_demo_token",
    "send_demo_confirmation_email",
    "validate_demo_registration",
    "_rate_limited",
    "_turnstile_site_key",
    "_verify_turnstile",
]
