from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

load_dotenv()

IST = timezone(timedelta(hours=5, minutes=30))

LANGUAGE_OPTIONS: List[Dict[str, Any]] = [
    {"code": "en", "label": "English", "aliases": ["1", "en", "english"]},
    {"code": "hinglish", "label": "Hinglish", "aliases": ["2", "hinglish"]},
    {"code": "hi", "label": "हिंदी (Hindi)", "aliases": ["3", "hi", "hindi", "हिंदी"]},
    {"code": "ta", "label": "தமிழ் (Tamil)", "aliases": ["4", "ta", "tamil", "தமிழ்"]},
]


@dataclass
class BrandConfig:
    name: str
    tone: str = "warm, concise, helpful"
    allowed_actions: List[str] = field(
        default_factory=lambda: ["reattempt", "address_update", "prepaid", "rto"]
    )
    supported_languages: List[str] = field(
        default_factory=lambda: [opt["code"] for opt in LANGUAGE_OPTIONS]
    )


DEFAULT_BRAND_CONFIG = BrandConfig(name="Default")

BRAND_CONFIGS: Dict[str, BrandConfig] = {
    "Wakefit": BrandConfig(name="Wakefit", tone="friendly and reassuring"),
    "Plum": BrandConfig(name="Plum", tone="upbeat and polite"),
    "boAt": BrandConfig(name="boAt", tone="crisp and energetic"),
    "Sugar Cosmetics": BrandConfig(name="Sugar Cosmetics", tone="warm and courteous"),
    "Mamaearth": BrandConfig(name="Mamaearth", tone="gentle and caring"),
    "Bewakoof": BrandConfig(name="Bewakoof", tone="casual, friendly, and crisp"),
    "Snitch": BrandConfig(name="Snitch", tone="modern and direct"),
}


def get_brand_config(brand: Optional[str]) -> BrandConfig:
    if brand and brand in BRAND_CONFIGS:
        return BRAND_CONFIGS[brand]
    return DEFAULT_BRAND_CONFIG


class Settings:
    tms_base_url: str = os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")
    tms_api_key: str = os.getenv("TMS_API_KEY", "")
    enable_eval_hooks: bool = os.getenv("ENABLE_EVAL_HOOKS", "true").lower() in ("1", "true", "yes")
    llm_api_key: str = os.getenv("LLM_API_KEY") or os.getenv("GROQ_API_KEY") or os.getenv("OPENAI_API_KEY", "")
    llm_base_url: str = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
    llm_model: str = os.getenv("LLM_MODEL") or os.getenv("OPENAI_MODEL", "openai/gpt-oss-20b")
    database_path: str = os.getenv("DATABASE_PATH", "dellivery_ndr.db")
    tms_rate_limit_rpm: int = int(os.getenv("TMS_RATE_LIMIT_RPM", "26"))


settings = Settings()


def now_ist() -> datetime:
    return datetime.now(IST)


def valid_reattempt_dates(reference: Optional[datetime] = None) -> List[str]:
    """Return valid YYYY-MM-DD re-attempt dates in IST: today to +3 days, excluding Sunday."""
    base = (reference or now_ist()).date()
    dates: List[str] = []
    for offset in range(0, 4):
        candidate = base + timedelta(days=offset)
        if candidate.weekday() != 6:  # 6 == Sunday
            dates.append(candidate.isoformat())
    return dates


def resolve_day_offset_to_date(day_offset: int, reference: Optional[datetime] = None) -> str:
    """Resolve 0..3 day offset in IST, skipping Sunday if landed on Sunday."""
    base = (reference or now_ist()).date()
    clamped = max(0, min(3, day_offset))
    candidate = base + timedelta(days=clamped)
    if candidate.weekday() == 6:
        # Move to Monday if within +3 window, else Saturday
        if clamped < 3:
            candidate = candidate + timedelta(days=1)
        else:
            candidate = candidate - timedelta(days=1)
    return candidate.isoformat()
