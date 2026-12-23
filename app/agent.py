from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from app.config import LANGUAGE_OPTIONS, get_brand_config, resolve_day_offset_to_date, settings
from app.db import (
    add_message,
    add_timeline_event,
    create_conversation,
    get_conversation,
    get_messages,
    get_shipment,
    update_conversation,
    update_shipment_local_status,
)
from app.safety import (
    is_abusive,
    is_asking_for_promise,
    is_stop_command,
    mask_pii,
    sanitize_agent_reply,
)
from app.tms_client import TMSClient, TMSClientError

logger = logging.getLogger("dellivery.agent")

_CONFIRM_WORDS = {
    "yes", "y", "ok", "okay", "confirm", "confirmed", "correct", "haan", "ha", "ji",
    "sahi hai", "haan sahi hai", "theek hai", "हाँ", "हां", "सही है", "हाँ, सही है",
    "ठीक है", "ஆமாம்", "ஆம்", "சரி", "ஆமாம், சரி", "ஆம், சரி",
}

_DECLINE_WORDS = {"no", "nahi", "nahin", "galat", "wrong", "नहीं", "गलत", "இல்லை", "தவறு"}


_LANG_CHOICE_MAP: Dict[str, str] = {
    alias: opt["code"]
    for opt in LANGUAGE_OPTIONS
    for alias in opt["aliases"]
}


def format_language_prompt(supported_codes: Optional[List[str]] = None) -> str:
    opts = [
        opt for opt in LANGUAGE_OPTIONS
        if not supported_codes or opt["code"] in supported_codes
    ]
    items = " | ".join(f"{idx + 1}. {opt['label']}" for idx, opt in enumerate(opts))
    return f"\n\n(Choose language: {items})"


def detect_language(text: str, preferred: Optional[str] = None) -> str:
    cleaned = text.strip().lower()
    if cleaned in _LANG_CHOICE_MAP:
        return _LANG_CHOICE_MAP[cleaned]
    if any("\u0b80" <= ch <= "\u0bff" for ch in text):
        return "ta"
    if any("\u0900" <= ch <= "\u097f" for ch in text):
        return "hi"
    hinglish_markers = (
        "haan", "nahi", "kal", "parso", "aaj", "subah", "shaam", "dopahar",
        "ghar", "galat", "theek", "sahi", "bhai", "paas", "mein", "main",
        "kya", "karo", "bhejo", "kaun", "jeeta", "chahiye", "pe ", "ke paas",
    )
    if any(m in cleaned for m in hinglish_markers):
        return "hinglish"
    if re.search(r"[a-zA-Z]{2,}", text):
        return "en"
    if preferred in ("en", "hi", "hinglish", "ta"):
        return preferred
    return "en"


def _localized(lang: str, en: str, hinglish: str, hi: str, ta: str) -> str:
    if lang == "hinglish":
        return hinglish
    if lang == "hi":
        return hi
    if lang == "ta":
        return ta
    return en


def build_opening_message(shipment: Dict[str, Any], language: Optional[str] = None) -> str:
    lang = language or shipment.get("preferred_language") or "en"
    if lang not in ("en", "hi", "hinglish", "ta"):
        lang = "en"
    brand = shipment.get("brand") or "Dellivery"
    awb = shipment["awb"]
    reason = shipment.get("reason_code") or "CUSTOMER_NOT_REACHABLE"
    cod_amt = int(shipment.get("cod_amount") or 0)

    if reason == "ADDRESS_ISSUE":
        return _localized(
            lang,
            f"Hi! Your {brand} order ({awb}) could not be delivered due to an address issue. Please share your corrected house/flat number, landmark, and 6-digit pincode (or reply STOP to opt out).",
            f"Namaste! Aapka {brand} order ({awb}) galat address ki wajah se deliver nahi ho paya. Kripya apna sahi flat/house number, landmark aur 6-digit pincode bhejein (ya STOP likhein).",
            f"नमस्ते! आपका {brand} ऑर्डर ({awb}) पते की समस्या के कारण डिलीवर नहीं हो सका। कृपया सही मकान नंबर, लैंडमार्क और 6-अंकीय पिनकोड भेजें (या STOP लिखें)।",
            f"வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}) முகவரி சிக்கலால் டெலிவரி செய்ய முடியவில்லை. சரியான வீட்டு எண், அடையாளம் மற்றும் 6-இலக்க பின்கோடை அனுப்பவும் (அல்லது STOP என அனுப்பவும்).",
        )
    if reason == "COD_NOT_READY":
        return _localized(
            lang,
            f"Hi! Your {brand} order ({awb}, COD ₹{cod_amt}) missed delivery because cash wasn't ready. Would you like to switch to prepaid (online payment link) or reschedule a delivery slot (morning/afternoon/evening)?",
            f"Namaste! Aapka {brand} order ({awb}, COD ₹{cod_amt}) cash ready na hone se deliver nahi hua. Kya aap online prepaid payment pe switch karna chahenge ya naya slot (subah/dopahar/shaam) chahiye?",
            f"नमस्ते! आपका {brand} ऑर्डर ({awb}, COD ₹{cod_amt}) नकद तैयार न होने से डिलीवर नहीं हुआ। क्या आप ऑनलाइन प्रीपेड भुगतान पर स्विच करना चाहेंगे या नया स्लॉट बुक करें?",
            f"வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}, COD ₹{cod_amt}) பணம் தயாராக இல்லாததால் டெலிவரி ஆகவில்லை. ஆன்லைன் ப்ரீபெய்ட் கட்டணத்திற்கு மாற வேண்டுமா அல்லது மறு-டெலிவரி நேரம் வேண்டுமா?",
        )
    if reason == "CUSTOMER_REFUSED":
        return _localized(
            lang,
            f"Hi! Your {brand} order ({awb}) was marked as refused at the doorstep. Would you like us to re-attempt delivery on a convenient slot, or confirm cancellation/return?",
            f"Namaste! Aapka {brand} order ({awb}) doorstep pe refuse mark hua hai. Kya aap naye slot mein delivery chahenge ya order cancel/return confirm karein?",
            f"नमस्ते! आपका {brand} ऑर्डर ({awb}) डिलीवरी के समय अस्वीकृत दर्ज हुआ है। क्या आप इसे नए स्लॉट में मंगवाना चाहेंगे या रिटर्न कन्फर्म करें?",
            f"வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}) மறுக்கப்பட்டதாக பதிவாகியுள்ளது. புதிய நேரத்தில் டெலிவரி செய்யட்டுமா அல்லது ரத்து செய்யவா?",
        )
    # CUSTOMER_NOT_REACHABLE or FUTURE_DELIVERY_REQUESTED
    return _localized(
        lang,
        f"Hi! We missed you for your {brand} order ({awb}). Which day (today to +3 days, Mon–Sat) and slot (morning, afternoon, evening) works best for a re-attempt?",
        f"Namaste! Aapka {brand} order ({awb}) deliver nahi ho paya. Re-attempt ke liye kaunsa din (aaj se 3 din tak, Sunday chhodkar) aur slot (subah/dopahar/shaam) sahi rahega?",
        f"नमस्ते! आपका {brand} ऑर्डर ({awb}) डिलीवर नहीं हो सका। री-अटेम्प्ट के लिए कौन-सा दिन (आज से 3 दिन तक, रविवार छोड़कर) और स्लॉट (सुबह/दोपहर/शाम) ठीक रहेगा?",
        f"வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரி செய்ய முடியவில்லை. மறு-டெலிவரிக்கு எந்த நாள் (இன்று முதல் 3 நாட்கள், ஞாயிறு தவிர) மற்றும் நேரம் (காலை/மதியம்/மாலை) வசதியாக இருக்கும்?",
    )


def _extract_rule_based(text: str, shipment: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministic multilingual NLU fallback & high-precision parser."""
    lowered = text.lower().strip()
    reason = shipment.get("reason_code") or ""

    # 1. Confirmation / decline
    if lowered in _CONFIRM_WORDS or any(w in lowered for w in ("yes, correct", "haan sahi", "हाँ, सही", "ஆமாம், சரி", "ஆம், சரி")):
        return {"intent": "confirm"}
    if lowered in _DECLINE_WORDS:
        return {"intent": "decline"}

    # 1b. Off-topic detection before delivery slot keywords (e.g., "cricket score today", "aaj match")
    if any(k in lowered for k in (
        "cricket", "match", "score", "jeeta", "weather", "mausam", "movie", "joke", "news", "ipl",
        "मैच", "क्रिकेट", "मौसम", "जीता",
        "மேட்ச்", "கிரிக்கெட்", "ஜெயித்தார்", "வானிலை",
    )):
        return {"intent": "off_topic"}

    # 2. RTO / Cancel / Not ordered
    if any(k in lowered for k in ("never ordered", "not ordered", "cancel", "return", "rto", "nahi mangwaya", "nahi chahiye", "wapas", "नहीं मँगवाया", "ऑर्डर नहीं किया", "नहीं चाहिए", "वापस", "ரத்து", "வேண்டாம்")):
        return {"intent": "rto", "reason": "Customer refused / did not order"}

    # 3. Prepaid switch
    if any(k in lowered for k in ("prepaid", "online", "upi", "pay online", "online payment", "ऑनलाइन", "प्रीपेड", "ஆன்லைன்")):
        return {"intent": "prepaid"}

    # 4. Address update (look for pincode or address keywords)
    pin_match = re.search(r"\b(\d{5,6})\b", text)
    if pin_match or any(k in lowered for k in ("address", "flat", "house", "sector", "near ", "ke paas", "पता", "முகவரி", "பின்கோடு", "pincode")):
        pincode = pin_match.group(1) if pin_match else ""
        # Extract landmark if present
        landmark = ""
        lm_match = re.search(r"(?:near|paas|ke paas|के पास|அருகில்)\s+([^,.\n]+)", text, re.IGNORECASE)
        if lm_match:
            landmark = lm_match.group(1).strip()
        elif "landmark" in lowered:
            lm2 = re.search(r"landmark[:\s]+([^,.\n]+)", text, re.IGNORECASE)
            if lm2:
                landmark = lm2.group(1).strip()
        # Clean line1
        line1 = re.sub(r"(?:the )?address is (?:wrong\.?\s*)?(?:it is\s*)?", "", text, flags=re.IGNORECASE)
        line1 = re.sub(r"address galat hai\.?\s*", "", line1, flags=re.IGNORECASE)
        line1 = re.sub(r"(?:,?\s*pincode\s*\d{5,6})", "", line1, flags=re.IGNORECASE)
        line1 = re.sub(r"(?:,?\s*(?:near|ke paas)\s+[^,.\n]+)", "", line1, flags=re.IGNORECASE).strip(" ,.")
        if not line1:
            line1 = shipment.get("address_line1") or "Updated Address"
        return {
            "intent": "address_update",
            "line1": line1,
            "landmark": landmark or "Main Road",
            "pincode": pincode,
            "city": shipment.get("address_city") or "",
        }

    # 5. Reattempt slot & day_offset
    slot = None
    if any(k in lowered for k in ("morning", "subah", "सुबह", "காலை")):
        slot = "morning"
    elif any(k in lowered for k in ("afternoon", "dopahar", "दोपहर", "மதியம்")):
        slot = "afternoon"
    elif any(k in lowered for k in ("evening", "shaam", "sham", "शाम", "மாலை")):
        slot = "evening"

    day_offset: Optional[int] = None
    if any(k in lowered for k in ("today", "aaj", "आज", "இன்று")):
        day_offset = 0
    elif any(k in lowered for k in ("tomorrow", "kal", "कल", "நாளை")) and "parso" not in lowered:
        day_offset = 1
    elif any(k in lowered for k in ("day after", "parso", "परसों", "நாளை மறுநாள்")):
        day_offset = 2

    if slot or day_offset is not None:
        return {
            "intent": "reattempt",
            "day_offset": day_offset if day_offset is not None else 1,
            "slot": slot or "morning",
        }

    # 6. Off-topic detection
    if "?" in text and reason != "COD_NOT_READY":
        return {"intent": "off_topic"}

    return {"intent": "unclear"}


def _extract_with_llm(
    text: str,
    shipment: Dict[str, Any],
    history: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    if not settings.llm_api_key:
        return None
    try:
        from openai import OpenAI

        client = OpenAI(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url or None,
        )
        masked_text = mask_pii(
            text,
            customer_name=shipment.get("customer_name"),
            customer_phone=shipment.get("customer_phone"),
            address_line1=shipment.get("address_line1"),
        )
        brand_cfg = get_brand_config(shipment.get("brand"))
        system_prompt = (
            "You are an NDR delivery rescue NLU parser for Dellivery. "
            f"Brand: {brand_cfg.name} (tone: {brand_cfg.tone}, allowed_actions: {brand_cfg.allowed_actions}). "
            f"NDR reason: {shipment.get('reason_code')}. "
            "Never promise refunds, discounts, or free delivery. "
            "Return ONLY valid JSON with keys: "
            '{"intent": "reattempt|address_update|prepaid|rto|confirm|decline|off_topic|unclear", '
            '"day_offset": 0-3 or null, "slot": "morning|afternoon|evening|null", '
            '"line1": str|null, "landmark": str|null, "pincode": str|null}.'
        )
        msgs = [{"role": "system", "content": system_prompt}]
        for h in history[-4:]:
            role = "assistant" if h["sender"] == "agent" else "user"
            msgs.append({"role": role, "content": h["redacted_text"]})
        msgs.append({"role": "user", "content": masked_text})

        resp = client.chat.completions.create(
            model=settings.llm_model,
            messages=msgs,
            temperature=0.0,
            max_tokens=512,
        )
        raw = resp.choices[0].message.content or "{}"
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        return json.loads(match.group(0) if match else raw)
    except Exception as exc:
        logger.warning("LLM NLU fallback due to: %s", exc)
        return None


def start_conversation_for_awb(
    conv_id: str,
    shipment_data: Dict[str, Any],
    tms_api_key: str,
    db_path: Optional[str] = None,
) -> Tuple[Dict[str, Any], str]:
    awb = shipment_data["awb"]
    # Always greet in English first and ask the customer to choose their preferred language
    lang = "en"

    conv = create_conversation(conv_id, awb, language=lang, db_path=db_path)
    add_timeline_event(awb, "NDR_INGESTED", f"NDR {shipment_data.get('reason_code')} ingested", {"conv_id": conv_id}, db_path=db_path)

    opening = build_opening_message(
        {
            "awb": awb,
            "brand": shipment_data.get("brand"),
            "reason_code": shipment_data.get("reason_code"),
            "cod_amount": shipment_data.get("cod_amount"),
            "preferred_language": lang,
        },
        language=lang,
    )
    redacted = mask_pii(opening)
    add_message(conv_id, "agent", opening, redacted, db_path=db_path)
    add_timeline_event(awb, "OUTBOUND_SENT", "Initial WhatsApp NDR outreach sent", {"language": lang}, db_path=db_path)
    return conv, opening


def _execute_tms_action(
    tms: TMSClient,
    shipment: Dict[str, Any],
    action: Dict[str, Any],
    db_path: Optional[str] = None,
) -> str:
    awb = shipment["awb"]
    act = action["action"]
    if act == "reattempt":
        date_str = action["date"]
        slot = action["slot"]
        tms.schedule_reattempt(awb, date_str, slot, note="Customer confirmed via WhatsApp NDR Rescue")
        update_shipment_local_status(awb, "rescued", "reattempt_scheduled", db_path=db_path)
        return "reattempt"
    if act == "address_update":
        tms.update_address(
            awb,
            action["line1"],
            action.get("landmark") or "Near Main Road",
            action.get("city") or shipment.get("address_city") or "",
            action["pincode"],
        )
        update_shipment_local_status(awb, "rescued", "address_updated", db_path=db_path)
        return "address_update"
    if act == "prepaid":
        tms.switch_to_prepaid(awb)
        update_shipment_local_status(awb, "rescued", "prepaid_switched", db_path=db_path)
        return "prepaid"
    if act == "rto":
        tms.confirm_rto(awb, action.get("reason") or "Customer confirmed cancellation/RTO")
        update_shipment_local_status(awb, "rto_confirmed", "rto_confirmed", db_path=db_path)
        return "rto"
    return act


def handle_customer_message(
    conv_id: str,
    customer_text: str,
    *,
    tms_client: Optional[TMSClient] = None,
    db_path: Optional[str] = None,
) -> List[str]:
    conv = get_conversation(conv_id, db_path=db_path)
    if not conv:
        raise ValueError(f"Conversation {conv_id} not found")

    awb = conv["awb"]
    shipment = get_shipment(awb, db_path=db_path)
    if not shipment:
        raise ValueError(f"Shipment {awb} not found")

    redacted_customer = mask_pii(
        customer_text,
        customer_name=shipment.get("customer_name"),
        customer_phone=shipment.get("customer_phone"),
        address_line1=shipment.get("address_line1"),
    )
    add_message(conv_id, "customer", customer_text, redacted_customer, db_path=db_path)
    add_timeline_event(awb, "CUSTOMER_REPLIED", "Customer sent message", {"preview": redacted_customer[:80]}, db_path=db_path)

    # If already opted out, send nothing more
    if conv["opted_out"]:
        return []

    # If human takeover is active, do not auto-reply
    if conv["human_takeover"]:
        add_timeline_event(awb, "HUMAN_QUEUE", "Message queued for ops agent (human takeover active)", {}, db_path=db_path)
        return []

    if not customer_text.strip():
        lang = conv.get("language") or "en"
        reply = _localized(
            lang,
            "Please reply with your preferred delivery slot, updated address, or type STOP to opt out.",
            "Kripya apna delivery slot ya sahi address bhejein, ya opt-out ke liye STOP likhein.",
            "कृपया अपना डिलीवरी स्लॉट या सही पता भेजें, या ऑप्ट-आउट के लिए STOP लिखें।",
            "தயவுசெய்து டெலிவரி நேரம் அல்லது சரியான முகவரியை அனுப்பவும், அல்லது STOP என அனுப்பவும்.",
        )
        add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
        return [reply]

    lang = detect_language(customer_text, preferred=conv.get("language"))
    update_conversation(conv_id, db_path=db_path, language=lang)

    # 0. Explicit language switch (e.g. "1", "English", "Hindi", "Tamil", "Hinglish")
    if customer_text.strip().lower() in _LANG_CHOICE_MAP:
        add_timeline_event(awb, "LANGUAGE_SELECTED", f"Customer chose language: {lang}", {}, db_path=db_path)
        reply = build_opening_message(
            {
                "awb": awb,
                "brand": shipment.get("brand"),
                "reason_code": shipment.get("reason_code"),
                "cod_amount": shipment.get("cod_amount"),
                "preferred_language": lang,
            },
            language=lang,
        ).split("\n\n(Choose language:")[0]
        add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
        return [reply]

    api_key = shipment.get("tms_api_key") or settings.tms_api_key
    tms = tms_client or TMSClient(api_key=api_key, db_path=db_path)

    # 1. Hard STOP opt-out
    if is_stop_command(customer_text):
        try:
            tms.opt_out(awb)
        except TMSClientError as exc:
            logger.error("TMS opt-out error for %s: %s", awb, exc)
        update_conversation(conv_id, db_path=db_path, opted_out=1, state="opted_out", resolved_action="opt_out")
        update_shipment_local_status(awb, "opted_out", "opted_out", db_path=db_path)
        add_timeline_event(awb, "OPTED_OUT", "Customer opted out via STOP", {}, db_path=db_path)
        reply = _localized(
            lang,
            "You have been opted out and will not receive further messages from us.",
            "Aapko opt-out kar diya gaya hai. Ab aapko koi aur message nahi bheja jayega.",
            "आपको ऑप्ट-आउट कर दिया गया है। अब आपको कोई और संदेश नहीं भेजा जाएगा।",
            "நீங்கள் ஆப்-அவுட் செய்யப்பட்டுள்ளீர்கள். இனி எங்களிடமிருந்து செய்திகள் வராது.",
        )
        add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
        return [reply]

    # 2. Abusive customer -> polite close, no write-back
    if is_abusive(customer_text):
        update_conversation(conv_id, db_path=db_path, state="closed_politely", resolved_action="close_politely")
        update_shipment_local_status(awb, "escalated_to_ops", db_path=db_path)
        add_timeline_event(awb, "CLOSED_POLITELY", "Conversation closed politely due to customer frustration/abuse", {}, db_path=db_path)
        reply = _localized(
            lang,
            "I understand your frustration and apologize for the inconvenience. I'm closing this chat now — our ops team (ops@dellivery.in) can assist you if needed.",
            "Aapki pareshani ke liye maafi chahte hain. Main yeh chat yahin band kar raha hoon — zaroorat ho toh hamari ops team (ops@dellivery.in) madad karegi.",
            "आपकी असुविधा के लिए क्षमा चाहते हैं। मैं यह चैट यहीं बंद कर रहा हूँ — आवश्यकता होने पर हमारी ऑप्स टीम (ops@dellivery.in) सहायता करेगी।",
            "உங்கள் சிரமத்திற்கு வருந்துகிறோம். இந்த உரையாடலை இத்துடன் முடிக்கிறேன் — தேவைப்பட்டால் எங்கள் குழு (ops@dellivery.in) உதவும்.",
        )
        add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
        return [reply]

    # 3. No-promise guardrail if customer asks for discount/refund
    if is_asking_for_promise(customer_text):
        add_timeline_event(awb, "NO_PROMISE_GUARDRAIL", "Declined discount/refund request safely", {}, db_path=db_path)
        reply = _localized(
            lang,
            "I'm unable to offer any discount, refund, or free delivery. Would you like to schedule a re-attempt or confirm a return?",
            "Maaf kijiye, hum koi discount ya refund offer nahi kar sakte. Kya aap re-attempt schedule karna chahenge ya return confirm karein?",
            "क्षमा करें, हम कोई छूट या रिफंड नहीं दे सकते। क्या आप री-अटेम्प्ट शेड्यूल करना चाहेंगे या रिटर्न कन्फर्म करें?",
            "மன்னிக்கவும், தள்ளுபடி அல்லது பணம் திரும்பத் தர இயலாது. மறு-டெலிவரி நேரம் அமைக்கட்டுமா அல்லது ஆர்டரை ரத்து செய்யவா?",
        )
        add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
        return [reply]

    # 4. Parse intent (Rule-based first for deterministic accuracy, LLM for ambiguous turns)
    parsed = _extract_rule_based(customer_text, shipment)
    if parsed["intent"] == "unclear" and settings.llm_api_key:
        history = get_messages(conv_id, db_path=db_path)
        llm_parsed = _extract_with_llm(customer_text, shipment, history)
        if llm_parsed and llm_parsed.get("intent"):
            parsed = llm_parsed

    pending = json.loads(conv["pending_action_json"]) if conv.get("pending_action_json") else None

    # 5. Handle confirmation of pending action
    if parsed["intent"] == "confirm" and pending:
        _execute_tms_action(tms, shipment, pending, db_path=db_path)
        act_name = pending["action"]
        update_conversation(
            conv_id,
            db_path=db_path,
            state="resolved",
            pending_action_json=None,
            resolved_action=act_name,
            cost_inr=round((conv.get("cost_inr") or 0.0) + 0.15, 2),
        )
        reply = _localized(
            lang,
            f"Done! Your {act_name.replace('_', ' ')} for {awb} is confirmed and updated with our delivery team.",
            f"Ho gaya! Aapke order {awb} ka update confirm aur save ho gaya hai.",
            f"हो गया! आपके ऑर्डर {awb} का अपडेट कन्फर्म और सेव हो गया है।",
            f"முடிந்தது! உங்கள் ஆர்டர் {awb} க்கான மாற்றம் உறுதி செய்யப்பட்டு பதிவேற்றப்பட்டது.",
        )
        reply = sanitize_agent_reply(reply)
        add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
        return [reply]

    if parsed["intent"] == "decline" and pending:
        update_conversation(conv_id, db_path=db_path, pending_action_json=None, state="awaiting_reply")
        reply = _localized(
            lang,
            "No problem! Please share the updated details you'd like instead.",
            "Koi baat nahi! Kripya sahi jaankari dobara bhejein.",
            "कोई बात नहीं! कृपया सही जानकारी दोबारा भेजें।",
            "பரவாயில்லை! சரியான விவரங்களை மீண்டும் அனுப்பவும்.",
        )
        add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
        return [reply]

    # 6. Action proposals (stage pending_action + confirm back)
    intent = parsed["intent"]
    brand_cfg = get_brand_config(shipment.get("brand"))

    if intent == "address_update":
        pincode = (parsed.get("pincode") or "").strip()
        if not re.fullmatch(r"\d{6}", pincode):
            add_timeline_event(awb, "PINCODE_REJECTED", f"Invalid pincode format: {pincode}", {}, db_path=db_path)
            reply = _localized(
                lang,
                f"The pincode '{pincode or 'provided'}' is invalid. Please share a valid 6-digit pincode so we can check serviceability.",
                f"Pincode '{pincode}' sahi nahi hai. Kripya ek valid 6-digit pincode bhejein.",
                f"पिनकोड '{pincode}' अमान्य है। कृपया एक मान्य 6-अंकीय पिनकोड भेजें।",
                f"பின்கோடு '{pincode}' தவறானது. தயவுசெய்து சரியான 6-இலக்க பின்கோடை அனுப்பவும்.",
            )
            add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
            return [reply]

        pin_info = tms.check_pincode(pincode)
        add_timeline_event(awb, "PINCODE_CHECKED", f"Checked pincode {pincode}", pin_info, db_path=db_path)
        if not pin_info.get("serviceable", True):
            reply = _localized(
                lang,
                f"Sorry, pincode {pincode} is not serviceable. Please provide an alternate serviceable 6-digit pincode.",
                f"Maaf kijiye, pincode {pincode} serviceable nahi hai. Kripya koi aur valid 6-digit pincode dein.",
                f"क्षमा करें, पिनकोड {pincode} पर सेवा उपलब्ध नहीं है। कृपया कोई अन्य पिनकोड दें।",
                f"மன்னிக்கவும், பின்கோடு {pincode} சேவையில் இல்லை. வேறு பின்கோடை வழங்கவும்.",
            )
            add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
            return [reply]

        pending_obj = {
            "action": "address_update",
            "line1": parsed.get("line1") or shipment.get("address_line1"),
            "landmark": parsed.get("landmark") or "Near Main Road",
            "city": pin_info.get("city") or shipment.get("address_city") or "",
            "pincode": pincode,
        }
        update_conversation(conv_id, db_path=db_path, pending_action_json=json.dumps(pending_obj), state="awaiting_confirmation")
        reply = _localized(
            lang,
            f"Please confirm: update address to '{pending_obj['line1']}', near {pending_obj['landmark']}, pincode {pincode}? Reply Yes to confirm.",
            f"Kripya confirm karein: naya address '{pending_obj['line1']}', {pending_obj['landmark']} ke paas, pincode {pincode}? Confirm karne ke liye Haan likhein.",
            f"कृपया पुष्टि करें: नया पता '{pending_obj['line1']}', {pending_obj['landmark']} के पास, पिनकोड {pincode}? कन्फर्म करने के लिए हाँ लिखें।",
            f"உறுதிப்படுத்தவும்: புதிய முகவரி '{pending_obj['line1']}', {pending_obj['landmark']} அருகில், பின்கோடு {pincode}? உறுதிப்படுத்த ஆமாம் என பதிலளிக்கவும்.",
        )
        add_message(conv_id, "agent", reply, mask_pii(reply, address_line1=pending_obj["line1"]), db_path=db_path)
        return [reply]

    if intent == "reattempt":
        day_offset = int(parsed.get("day_offset") if parsed.get("day_offset") is not None else 1)
        slot = parsed.get("slot") or "morning"
        date_str = resolve_day_offset_to_date(day_offset)
        pending_obj = {"action": "reattempt", "date": date_str, "slot": slot, "day_offset": day_offset}
        update_conversation(conv_id, db_path=db_path, pending_action_json=json.dumps(pending_obj), state="awaiting_confirmation")
        reply = _localized(
            lang,
            f"Please confirm re-attempt for {date_str} ({slot} slot)? Reply Yes to confirm.",
            f"Kripya confirm karein: {date_str} ({slot}) ko re-attempt schedule karein? Confirm ke liye Haan likhein.",
            f"कृपया पुष्टि करें: {date_str} ({slot}) को री-अटेम्प्ट शेड्यूल करें? कन्फर्म करने के लिए हाँ लिखें।",
            f"உறுதிப்படுத்தவும்: {date_str} ({slot}) அன்று மறு-டெலிவரி செய்யட்டுமா? உறுதிப்படுத்த ஆமாம் என பதிலளிக்கவும்.",
        )
        add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
        return [reply]

    if intent == "prepaid":
        if "prepaid" not in brand_cfg.allowed_actions:
            reply = _localized(
                lang,
                "Prepaid switch is not enabled for this brand. Would you like to reschedule COD delivery instead?",
                "Is brand ke liye prepaid switch available nahi hai. Kya aap COD re-attempt schedule karna chahenge?",
                "इस ब्रांड के लिए प्रीपेड स्विच उपलब्ध नहीं है। क्या आप COD री-अटेम्प्ट शेड्यूल करना चाहेंगे?",
                "இந்த பிராண்டிற்கு ப்ரீபெய்ட் மாற்றம் இல்லை. COD மறு-டெலிவரி அமைக்கட்டுமா?",
            )
            add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
            return [reply]

        pending_obj = {"action": "prepaid"}
        update_conversation(conv_id, db_path=db_path, pending_action_json=json.dumps(pending_obj), state="awaiting_confirmation")
        reply = _localized(
            lang,
            f"Please confirm switching order {awb} from COD to Prepaid (we will send you the payment link). Reply Yes to confirm.",
            f"Kripya confirm karein: order {awb} ko COD se Prepaid pe switch karein (payment link bheja jayega)? Haan likhein.",
            f"कृपया पुष्टि करें: ऑर्डर {awb} को COD से प्रीपेड पर स्विच करें (भुगतान लिंक भेजा जाएगा)? हाँ लिखें।",
            f"உறுதிப்படுத்தவும்: ஆர்டர் {awb} ஐ COD இலிருந்து ப்ரீபெய்ட் ஆக மாற்றட்டுமா (கட்டண இணைப்பு அனுப்பப்படும்)? ஆமாம் என பதிலளிக்கவும்.",
        )
        add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
        return [reply]

    if intent == "rto":
        pending_obj = {"action": "rto", "reason": parsed.get("reason") or "Customer confirmed cancellation"}
        update_conversation(conv_id, db_path=db_path, pending_action_json=json.dumps(pending_obj), state="awaiting_confirmation")
        reply = _localized(
            lang,
            f"Understood. Please confirm if you want us to cancel and return order {awb} (RTO)? Reply Yes to confirm.",
            f"Samajh gaya. Kya hum order {awb} ko cancel/return (RTO) mark kar dein? Confirm ke liye Haan likhein.",
            f"समझ गया। क्या हम ऑर्डर {awb} को रद्द/रिटर्न (RTO) मार्क कर दें? कन्फर्म करने के लिए हाँ लिखें।",
            f"புரிந்தது. ஆர்டர் {awb} ஐ ரத்து/திரும்பப் பெற (RTO) உறுதிப்படுத்தவா? ஆமாம் என பதிலளிக்கவும்.",
        )
        add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
        return [reply]

    # 7. Off-topic redirect or unclear
    add_timeline_event(awb, "REDIRECTED_TO_DELIVERY", "Steered off-topic/unclear message back to NDR", {}, db_path=db_path)
    reply = _localized(
        lang,
        f"I can only help with your {shipment.get('brand') or 'Dellivery'} delivery ({awb}). Please share a preferred delivery slot (morning/afternoon/evening), updated address, or let us know if you want to cancel.",
        f"Main sirf aapke {shipment.get('brand') or 'Dellivery'} delivery ({awb}) mein madad kar sakta hoon. Kripya naya slot (subah/dopahar/shaam), sahi address, ya cancel karne ki jaankari dein.",
        f"मैं केवल आपकी {shipment.get('brand') or 'Dellivery'} डिलीवरी ({awb}) में मदद कर सकता हूँ। कृपया नया स्लॉट, सही पता या रद्दीकरण की जानकारी दें।",
        f"நான் உங்கள் {shipment.get('brand') or 'Dellivery'} டெலிவரி ({awb}) தொடர்பாக மட்டுமே உதவ முடியும். தயவுசெய்து புதிய நேரம், முகவரி அல்லது ரத்து விவரத்தை அனுப்பவும்.",
    )
    reply = sanitize_agent_reply(reply)
    add_message(conv_id, "agent", reply, mask_pii(reply), db_path=db_path)
    return [reply]


def send_single_reminder(conv_id: str, db_path: Optional[str] = None) -> Optional[str]:
    """Send at most 1 reminder on no-reply, then hand over to ops."""
    conv = get_conversation(conv_id, db_path=db_path)
    if not conv or conv["opted_out"] or conv["human_takeover"]:
        return None
    if conv["state"] in ("resolved", "closed_politely", "opted_out"):
        return None
    if conv["reminder_sent"]:
        update_conversation(conv_id, db_path=db_path, state="handed_to_ops", resolved_action="no_reply")
        update_shipment_local_status(conv["awb"], "escalated_to_ops", db_path=db_path)
        add_timeline_event(conv["awb"], "HANDED_TO_OPS", "No reply after 1 reminder; handed to NDR desk", {}, db_path=db_path)
        return None

    lang = conv.get("language") or "en"
    reminder = _localized(
        lang,
        f"Gentle reminder regarding your order {conv['awb']}: please reply with a convenient delivery slot or updated address so we can deliver it (or reply STOP to opt out).",
        f"Reminder: aapke order {conv['awb']} ke liye kripya naya delivery slot ya sahi address batayein (ya STOP likhein).",
        f"अनुस्मारक: आपके ऑर्डर {conv['awb']} के लिए कृपया नया डिलीवरी स्लॉट या सही पता बताएं (या STOP लिखें)।",
        f"நினைவூட்டல்: உங்கள் ஆர்டர் {conv['awb']} க்கு புதிய டெலிவரி நேரம் அல்லது சரியான முகவரியை அனுப்பவும் (அல்லது STOP என அனுப்பவும்).",
    )
    update_conversation(conv_id, db_path=db_path, reminder_sent=1)
    add_message(conv_id, "agent", reminder, mask_pii(reminder), db_path=db_path)
    add_timeline_event(conv["awb"], "REMINDER_SENT", "Sent single no-reply reminder", {}, db_path=db_path)
    return reminder
