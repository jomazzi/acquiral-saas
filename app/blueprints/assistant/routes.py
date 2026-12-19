"""HTTP endpoints for the Acquiral AI Help & Customer Agent."""
from __future__ import annotations

import threading
import time
from collections import deque

from flask import Blueprint, jsonify, request, session
from flask_login import current_user

from app.assistant.service import MAX_HISTORY_TURNS, MAX_MESSAGE_CHARS, answer_question
from app.extensions import db

assistant_bp = Blueprint("assistant", __name__)

_RATE_LOCK = threading.Lock()
_RATE_BUCKETS: dict[str, deque[float]] = {}
_RATE_LIMIT_PER_MIN = 20
_RATE_LIMIT_PER_HOUR = 120


def _client_bucket_key() -> str:
    if current_user.is_authenticated:
        return f"user:{current_user.id}"
    ip = (request.remote_addr or "unknown").strip()
    return f"ip:{ip}"


def _check_rate_limit(key: str) -> tuple[bool, int]:
    """Sliding-window per-user/IP rate limiter. Returns (allowed, retry_after_sec)."""
    now = time.monotonic()
    with _RATE_LOCK:
        # Opportunistic cleanup to keep memory bounded
        if len(_RATE_BUCKETS) > 2000:
            stale = [k for k, dq in _RATE_BUCKETS.items() if not dq or (now - dq[-1]) > 3600]
            for k in stale:
                _RATE_BUCKETS.pop(k, None)

        dq = _RATE_BUCKETS.setdefault(key, deque())
        while dq and (now - dq[0]) > 3600:
            dq.popleft()

        if len(dq) >= _RATE_LIMIT_PER_HOUR:
            return False, max(1, int(3600 - (now - dq[0])))

        recent_min = sum(1 for ts in dq if (now - ts) <= 60)
        if recent_min >= _RATE_LIMIT_PER_MIN:
            return False, 15

        dq.append(now)
        return True, 0


def build_request_context(current_path: str | None = None) -> dict:
    """Build safe, non-sensitive workspace context for the AI Help Agent."""
    path = (current_path or request.path or "/").strip()[:160]
    if not path.startswith("/"):
        path = "/"

    if current_user.is_authenticated and current_user.organization:
        org = current_user.organization
        return {
            "is_authenticated": True,
            "is_admin": bool(getattr(current_user, "is_admin", False)),
            "is_demo": bool(getattr(org, "is_demo", False)),
            "role": str(getattr(current_user, "role", "staff") or "staff"),
            "country": "UK" if org.is_uk else "NG",
            "org_type": "sme" if org.is_sme else "ngo",
            "current_path": path,
        }

    # Public visitor: allow optional query/hint override (e.g. pricing page toggle)
    hint_pkg = (request.args.get("package") or "").strip().lower()
    org_type = "sme" if hint_pkg == "sme" else "ngo"
    return {
        "is_authenticated": False,
        "is_admin": False,
        "is_demo": False,
        "role": "visitor",
        "country": "NG",
        "org_type": org_type,
        "current_path": path,
    }


@assistant_bp.route("/api/assistant/chat", methods=["POST"])
def chat():
    allowed, retry_after = _check_rate_limit(_client_bucket_key())
    if not allowed:
        return jsonify({
            "error": "You're sending messages too quickly. Please wait a moment and try again.",
            "retry_after": retry_after,
        }), 429

    payload = request.get_json(silent=True) or {}
    message = str(payload.get("message") or "").strip()
    if not message:
        return jsonify({"error": "Please type a question first."}), 400
    if len(message) > MAX_MESSAGE_CHARS:
        message = message[:MAX_MESSAGE_CHARS]

    raw_history = payload.get("history")
    history: list[dict[str, str]] = []
    if isinstance(raw_history, list):
        for item in raw_history[-MAX_HISTORY_TURNS:]:
            if not isinstance(item, dict):
                continue
            role = "assistant" if item.get("role") == "assistant" else "user"
            content = str(item.get("content") or "").strip()[:MAX_MESSAGE_CHARS]
            if content:
                history.append({"role": role, "content": content})

    page_path = str(payload.get("page") or request.path or "/")
    ctx = build_request_context(page_path)

    # Allow public visitors on /pricing to pass their selected package/currency toggle cleanly
    if not ctx["is_authenticated"]:
        hint_mode = str(payload.get("mode_hint") or "").strip().lower()
        if hint_mode in ("sme", "ngo"):
            ctx["org_type"] = hint_mode
        hint_country = str(payload.get("country_hint") or "").strip().upper()
        if hint_country in ("UK", "NG"):
            ctx["country"] = hint_country

    result = answer_question(message, ctx, history=history)
    return jsonify(result), 200


@assistant_bp.route("/api/assistant/welcome-pref", methods=["POST"])
def welcome_pref():
    """Persist the logged-in user's preference for Mivon's login welcome note."""
    if not current_user.is_authenticated:
        return jsonify({"error": "Authentication required."}), 401

    payload = request.get_json(silent=True) or {}
    enabled = bool(payload.get("enabled"))

    # Shared demo tenant is read-only — store preference only in the ephemeral cookie session (zero DB writes)
    if current_user.organization and current_user.organization.is_demo:
        session["demo_mivon_welcome"] = enabled
        return jsonify({"enabled": enabled, "demo": True}), 200

    current_user.show_mivon_welcome = enabled
    db.session.commit()
    return jsonify({"enabled": enabled}), 200
