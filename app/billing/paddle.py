"""Minimal Paddle Billing (v2) client & UK Bank Transfer config -- stdlib only.

Paddle acts as Merchant of Record (MoR) for UK subscribers: it handles GBP/USD
card, Apple Pay, Google Pay & Direct Debit checkout, UK VAT calculation and
remittance to HMRC, and VAT-compliant invoicing automatically.

Every environment variable is optional; until PADDLE_CLIENT_TOKEN and
PADDLE_API_KEY are set, Paddle checkout stays cleanly dormant without breaking
local dev or Nigerian Paystack billing.
"""
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.request

USER_AGENT = "AcquiralBilling/1.0"


class PaddleError(Exception):
    pass


def environment():
    env = (os.environ.get("PADDLE_ENV") or "sandbox").strip().lower()
    return "production" if env in ("production", "live") else "sandbox"


def api_base():
    return "https://api.paddle.com" if environment() == "production" else "https://sandbox-api.paddle.com"


def client_token():
    return (os.environ.get("PADDLE_CLIENT_TOKEN") or "").strip() or None


def api_key():
    return (os.environ.get("PADDLE_API_KEY") or "").strip() or None


def webhook_secret():
    return (os.environ.get("PADDLE_WEBHOOK_SECRET") or "").strip() or None


def is_configured():
    return bool(client_token() and api_key())


def price_env_var(plan_key, interval, currency):
    return f"PADDLE_PRICE_{plan_key.upper()}_{interval.upper()}_{currency.upper()}"


def price_id(plan_key, interval, currency):
    return (os.environ.get(price_env_var(plan_key, interval, currency)) or "").strip() or None


def price_map():
    """Returns {'starter|monthly|GBP': 'pri_...', ...} for all configured Paddle price IDs."""
    from app.billing import plans
    out = {}
    for key in plans.PLANS:
        for interval in plans.INTERVALS:
            for cur in plans.UK_CURRENCIES:
                pid = price_id(key, interval, cur)
                if pid:
                    out[f"{key}|{interval}|{cur}"] = pid
    return out


def uk_bank_details():
    """UK bank account details for BACS / Faster Payments transfers, configured
    purely via environment variables so bank details are never hardcoded in git."""
    bank_name = (os.environ.get("UK_BILLING_BANK_NAME") or "").strip()
    account_name = (os.environ.get("UK_BILLING_ACCOUNT_NAME") or "").strip()
    sort_code = (os.environ.get("UK_BILLING_SORT_CODE") or "").strip()
    account_number = (os.environ.get("UK_BILLING_ACCOUNT_NUMBER") or "").strip()
    iban = (os.environ.get("UK_BILLING_IBAN") or "").strip()
    email = (os.environ.get("UK_BILLING_EMAIL") or "billing@admiralsentinel.com").strip()
    return {
        "configured": bool(account_name and sort_code and account_number),
        "bank_name": bank_name,
        "account_name": account_name,
        "sort_code": sort_code,
        "account_number": account_number,
        "iban": iban,
        "email": email,
    }


def _request(method, path, payload=None, timeout=20):
    key = api_key()
    if not key:
        raise PaddleError("Paddle is not configured (PADDLE_API_KEY is unset).")
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        api_base() + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raw = ""
        try:
            raw = e.read().decode(errors="replace")
        except Exception:
            pass
        try:
            err = json.loads(raw).get("error", {})
            msg = err.get("detail") or err.get("message") or raw[:200]
        except Exception:
            msg = raw.strip()[:200]
        raise PaddleError(f"Paddle returned HTTP {e.code}: {msg}".strip())
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise PaddleError(f"Could not reach Paddle: {e}")
    return body.get("data", body)


def cancel_subscription(subscription_id, effective_from="next_billing_period"):
    """Cancels an active Paddle subscription at the end of the current paid period."""
    return _request(
        "POST",
        f"/subscriptions/{subscription_id}/cancel",
        {"effective_from": effective_from},
    )


def valid_webhook_signature(raw_body, signature_header, secret=None):
    """Verifies Paddle Billing v2 `Paddle-Signature` header (`ts=...;h1=...`).
    Signed payload is `{ts}:{raw_body}` with HMAC-SHA256."""
    secret = secret or webhook_secret()
    if not secret or not signature_header:
        return False
    parts = {}
    for seg in signature_header.split(";"):
        if "=" in seg:
            k, v = seg.split("=", 1)
            parts[k.strip()] = v.strip()
    ts, h1 = parts.get("ts"), parts.get("h1")
    if not ts or not h1:
        return False
    signed = ts.encode() + b":" + raw_body
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, h1.lower())
