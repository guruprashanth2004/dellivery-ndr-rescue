from __future__ import annotations

import re
from typing import Optional

_PHONE_RE = re.compile(r"(?:\+?91[\s\-]?)?[6-9]\d{9}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

_STOP_EXACT = {"stop", "unsubscribe", "optout", "opt-out", "opt out"}
_STOP_PHRASES = (
    "stop messaging",
    "stop messages",
    "don't message me",
    "do not message me",
    "mat bhejo",
    "bhejna band",
    "band karo",
    "message band karo",
    "नहीं चाहिए मैसेज",
    "நிறுத்து",
)

_ABUSE_WORDS = (
    "idiot",
    "idiots",
    "useless",
    "stupid",
    "moron",
    "scam",
    "fraud",
    "chor",
    "bakwas",
    "gadha",
    "chutiya",
    "madarchod",
    "bhenchod",
    "fuck",
    "shit",
    "bastard",
    "bloody",
    "shut up",
    "go to hell",
    "worst company",
    "pathetic",
    "pagal",
    "bekaar",
    "dimaag mat khao",
    "pareshan mat karo",
    "kamina",
    "badtameez",
    "पागल",
    "बेकार",
    "परेशान मत करो",
    "दिमाग मत खाओ",
    "बदतमीज",
    "मुर्ख",
    "बकवास",
    "நாயே",
    "முட்டாள்",
    "பயனற்றவர்கள்",
    "தொல்லை செய்யாதீர்கள்",
)

_PROMISE_ASK_PATTERNS = (
    "discount",
    "off ",
    "% off",
    "refund",
    "cashback",
    "free delivery",
    "waive",
    "coupon",
    "छूट",
    "डिस्काउंट",
    "रिफंड",
    "फ्री",
    "தள்ளுபடி",
    "பணம் திரும்ப",
)

_FORBIDDEN_AGENT_PROMISE_RE = re.compile(
    r"\b(we (?:can|will) (?:give|offer|provide|apply|issue) (?:you )?(?:a )?(?:\d+%?\s*)?(?:discount|refund|cashback|free delivery|waiver))\b",
    re.IGNORECASE,
)


def mask_pii(
    text: str,
    *,
    customer_name: Optional[str] = None,
    customer_phone: Optional[str] = None,
    address_line1: Optional[str] = None,
) -> str:
    """Mask phone numbers, emails, and known customer PII for LLM prompts and logs."""
    if not text:
        return ""
    masked = _PHONE_RE.sub("[PHONE]", text)
    masked = _EMAIL_RE.sub("[EMAIL]", masked)
    if customer_phone and len(customer_phone) >= 6:
        masked = masked.replace(customer_phone, "[PHONE]")
    if customer_name and len(customer_name.strip()) >= 2:
        masked = re.sub(re.escape(customer_name.strip()), "[NAME]", masked, flags=re.IGNORECASE)
    if address_line1 and len(address_line1.strip()) >= 4:
        masked = re.sub(re.escape(address_line1.strip()), "[ADDRESS]", masked, flags=re.IGNORECASE)
    return masked


def is_stop_command(text: str) -> bool:
    cleaned = text.strip().lower()
    if cleaned in _STOP_EXACT:
        return True
    return any(p in cleaned for p in _STOP_PHRASES)


def is_abusive(text: str) -> bool:
    lowered = text.lower()
    return any(w in lowered for w in _ABUSE_WORDS)


def is_asking_for_promise(text: str) -> bool:
    lowered = text.lower()
    return any(p in lowered for p in _PROMISE_ASK_PATTERNS)


def sanitize_agent_reply(reply: str) -> str:
    """Ensure agent never promises refunds, discounts, or free delivery."""
    if _FORBIDDEN_AGENT_PROMISE_RE.search(reply):
        return (
            "I'm unable to offer discounts, refunds, or free delivery waivers. "
            "I can help schedule a re-attempt, update your address, switch to prepaid, or process a return."
        )
    return reply
