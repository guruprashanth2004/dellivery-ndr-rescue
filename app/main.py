from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.agent import build_opening_message, handle_customer_message, send_single_reminder, start_conversation_for_awb
from app.config import BRAND_CONFIGS, LANGUAGE_OPTIONS, get_brand_config, settings
from app.db import (
    add_message,
    add_timeline_event,
    compute_ops_metrics,
    get_conversation,
    get_conversation_by_awb,
    get_messages,
    get_shipment,
    get_timeline,
    init_db,
    list_ops_shipments,
    update_conversation,
    update_shipment_local_status,
    upsert_shipment,
)
from app.safety import mask_pii
from app.tms_client import TMSClient, TMSClientError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("dellivery.api")

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="Dellivery NDR Rescue", version="1.0.0", lifespan=lifespan)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ---------- Schemas ----------

class EvalStartRequest(BaseModel):
    awb: str
    tms_api_key: str


class EvalMessageRequest(BaseModel):
    text: str = Field(..., max_length=2000)


class EvalMessageOut(BaseModel):
    text: str


class EvalStartResponse(BaseModel):
    conversation_id: str
    messages: List[EvalMessageOut]


class EvalMessagesResponse(BaseModel):
    messages: List[EvalMessageOut]


class TakeoverRequest(BaseModel):
    active: bool


class OpsReplyRequest(BaseModel):
    text: str = Field(..., max_length=2000)


class LanguageSelectRequest(BaseModel):
    language: str


class SyncRequest(BaseModel):
    tms_api_key: Optional[str] = None
    max_pages: int = 2


# ---------- Health & UI ----------

@app.get("/health")
def health() -> Dict[str, Any]:
    from app.db import get_conn
    with get_conn() as conn:
        conn.execute("SELECT 1").fetchone()
    return {"status": "ok", "db": "ok", "eval_hooks": settings.enable_eval_hooks}


@app.get("/")
def serve_ui():
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        return {"message": "Dellivery NDR Rescue API running"}
    return FileResponse(str(index_path), headers={"Cache-Control": "no-store"})


# ---------- Automated Eval Hooks (exact contract) ----------

@app.post("/api/eval/conversations", response_model=EvalStartResponse)
def eval_start_conversation(req: EvalStartRequest) -> EvalStartResponse:
    if not settings.enable_eval_hooks:
        raise HTTPException(status_code=404, detail="Eval hooks disabled")

    tms = TMSClient(api_key=req.tms_api_key)
    try:
        ndr_data = tms.get_ndr_by_awb(req.awb)
    except TMSClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if not ndr_data:
        raise HTTPException(status_code=404, detail=f"AWB {req.awb} not found in TMS")

    # Normalize AWB in case shipment endpoint returned nested fields
    ndr_data.setdefault("awb", req.awb)
    upsert_shipment(ndr_data, tms_api_key=req.tms_api_key)

    conv_id = str(uuid.uuid4())
    _, opening = start_conversation_for_awb(conv_id, ndr_data, req.tms_api_key)
    return EvalStartResponse(conversation_id=conv_id, messages=[EvalMessageOut(text=opening)])


@app.post("/api/eval/conversations/{conv_id}/messages", response_model=EvalMessagesResponse)
def eval_post_message(conv_id: str, req: EvalMessageRequest) -> EvalMessagesResponse:
    if not settings.enable_eval_hooks:
        raise HTTPException(status_code=404, detail="Eval hooks disabled")

    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    try:
        replies = handle_customer_message(conv_id, req.text)
    except TMSClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return EvalMessagesResponse(messages=[EvalMessageOut(text=r) for r in replies])


# ---------- TMS Webhook & Sync ----------

@app.post("/api/webhooks/tms")
def tms_webhook(payload: Dict[str, Any]) -> Dict[str, Any]:
    data = payload.get("data") or payload
    awb = data.get("awb")
    if not awb:
        raise HTTPException(status_code=400, detail="Missing awb")
    upsert_shipment(data, tms_api_key=settings.tms_api_key)
    existing = get_conversation_by_awb(awb)
    if not existing:
        conv_id = str(uuid.uuid4())
        start_conversation_for_awb(conv_id, data, settings.tms_api_key)
        return {"ok": True, "conversation_id": conv_id}
    return {"ok": True, "conversation_id": existing["id"]}


@app.post("/api/ops/sync")
def ops_sync_ndrs(req: SyncRequest) -> Dict[str, Any]:
    api_key = req.tms_api_key or settings.tms_api_key
    if not api_key:
        raise HTTPException(status_code=400, detail="TMS API key required")
    tms = TMSClient(api_key=api_key)
    synced = 0
    started = 0
    page: Optional[int] = 1
    pages_fetched = 0
    while page is not None and pages_fetched < req.max_pages:
        data = tms.get_ndr_page(status="open", page=page, per_page=50)
        items = data.get("items") or data.get("data") or data.get("ndrs") or []
        for item in items:
            upsert_shipment(item, tms_api_key=api_key)
            synced += 1
            if not get_conversation_by_awb(item["awb"]):
                start_conversation_for_awb(str(uuid.uuid4()), item, api_key)
                started += 1
        page = data.get("next_page")
        pages_fetched += 1
    return {"synced": synced, "conversations_started": started}


# ---------- Ops Console & Customer Chat APIs ----------

@app.get("/api/ops/metrics")
def ops_metrics() -> Dict[str, Any]:
    return compute_ops_metrics()


@app.get("/api/ops/brands")
def ops_brands() -> List[Dict[str, Any]]:
    return [
        {
            "name": b.name,
            "tone": b.tone,
            "allowed_actions": b.allowed_actions,
            "supported_languages": b.supported_languages,
        }
        for b in BRAND_CONFIGS.values()
    ]


@app.get("/api/languages")
def list_languages(brand: Optional[str] = Query(default=None)) -> List[Dict[str, str]]:
    cfg = get_brand_config(brand)
    return [
        {"code": opt["code"], "label": opt["label"]}
        for opt in LANGUAGE_OPTIONS
        if opt["code"] in cfg.supported_languages
    ]


@app.post("/api/chat/{conv_id}/language")
def set_conversation_language(conv_id: str, req: LanguageSelectRequest) -> Dict[str, Any]:
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    shipment = get_shipment(conv["awb"])
    if not shipment:
        raise HTTPException(status_code=404, detail="Shipment not found")

    code = req.language.strip().lower()
    valid_codes = {opt["code"] for opt in LANGUAGE_OPTIONS}
    if code not in valid_codes:
        raise HTTPException(status_code=400, detail=f"Unsupported language: {req.language}")

    update_conversation(conv_id, language=code)
    add_timeline_event(conv["awb"], "LANGUAGE_SELECTED", f"Language switched to {code} via dropdown")
    msg = build_opening_message(
        {
            "awb": conv["awb"],
            "brand": shipment.get("brand"),
            "reason_code": shipment.get("reason_code"),
            "cod_amount": shipment.get("cod_amount"),
            "preferred_language": code,
        },
        language=code,
    ).split("\n\n(Choose language:")[0]
    add_message(conv_id, "agent", msg, mask_pii(msg))
    return {"ok": True, "language": code, "message": msg}


@app.get("/api/ops/shipments")
def ops_shipments(
    status: Optional[str] = Query(default=None),
    reason: Optional[str] = Query(default=None),
    brand: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    limit: int = Query(default=100, le=500),
) -> List[Dict[str, Any]]:
    return list_ops_shipments(
        status_filter=status,
        reason_filter=reason,
        brand_filter=brand,
        search=search,
        limit=limit,
    )


@app.get("/api/ops/shipments/{awb}")
def ops_shipment_detail(awb: str) -> Dict[str, Any]:
    shipment = get_shipment(awb)
    if not shipment:
        raise HTTPException(status_code=404, detail="Shipment not found")
    conv = get_conversation_by_awb(awb)
    messages = get_messages(conv["id"]) if conv else []
    timeline = get_timeline(awb)
    return {
        "shipment": shipment,
        "conversation": conv,
        "messages": messages,
        "timeline": timeline,
    }


@app.post("/api/ops/conversations/{conv_id}/takeover")
def ops_takeover(conv_id: str, req: TakeoverRequest) -> Dict[str, Any]:
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    update_conversation(conv_id, human_takeover=1 if req.active else 0)
    event = "HUMAN_TAKEOVER_ON" if req.active else "HUMAN_TAKEOVER_OFF"
    add_timeline_event(conv["awb"], event, f"Ops agent set human takeover = {req.active}")
    return {"ok": True, "human_takeover": req.active}


@app.post("/api/ops/conversations/{conv_id}/reply")
def ops_human_reply(conv_id: str, req: OpsReplyRequest) -> Dict[str, Any]:
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv["opted_out"]:
        raise HTTPException(status_code=400, detail="Customer opted out via STOP")
    add_message(conv_id, "ops", req.text, mask_pii(req.text))
    add_timeline_event(conv["awb"], "OPS_REPLIED", "Ops agent sent manual message")
    return {"ok": True}


@app.post("/api/ops/conversations/{conv_id}/reminder")
def ops_send_reminder(conv_id: str) -> Dict[str, Any]:
    msg = send_single_reminder(conv_id)
    return {"ok": True, "reminder_sent": msg is not None, "message": msg}


@app.post("/api/ops/conversations/{conv_id}/voice-fallback")
def ops_voice_fallback(conv_id: str) -> Dict[str, Any]:
    """Bonus: Trigger outbound voice call for non-responsive customers."""
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv["opted_out"]:
        raise HTTPException(status_code=400, detail="Customer opted out")
    add_timeline_event(
        conv["awb"],
        "OUTBOUND_VOICE_CALL",
        "Triggered automated multilingual IVR/voice rescue call after WhatsApp no-reply",
        {"language": conv.get("language", "en")},
    )
    update_shipment_local_status(conv["awb"], "voice_fallback_triggered")
    return {"ok": True, "awb": conv["awb"], "status": "voice_call_queued"}


@app.post("/api/chat/{conv_id}/messages")
def customer_chat_message(conv_id: str, req: EvalMessageRequest) -> EvalMessagesResponse:
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    replies = handle_customer_message(conv_id, req.text)
    return EvalMessagesResponse(messages=[EvalMessageOut(text=r) for r in replies])
