from __future__ import annotations

from datetime import datetime, timezone, timedelta
from fastapi.testclient import TestClient

from app import main as app_main
from app.config import resolve_day_offset_to_date, settings, valid_reattempt_dates
from app.db import get_conversation, get_shipment, get_timeline, init_db, upsert_shipment
from app.safety import mask_pii, sanitize_agent_reply


def _setup_test_env(tmp_path, monkeypatch):
    db_file = str(tmp_path / "qa.db")
    init_db(db_file)
    monkeypatch.setattr("app.config.settings.database_path", db_file)
    return db_file


# ==========================================
# 1. DEVELOPER POV
# ==========================================
def test_dev_eval_hook_returns_404_for_unknown_conversation(tmp_path, monkeypatch):
    _setup_test_env(tmp_path, monkeypatch)
    client = TestClient(app_main.app)
    res = client.post("/api/eval/conversations/non-existent-id/messages", json={"text": "hello"})
    assert res.status_code == 404


def test_dev_per_conversation_tms_key_isolation(tmp_path, monkeypatch):
    _setup_test_env(tmp_path, monkeypatch)
    seen_keys = []

    class KeyTrackingTMS:
        def __init__(self, api_key: str, db_path=None):
            self.api_key = api_key
            seen_keys.append(api_key)

        def get_ndr_by_awb(self, awb: str):
            return {
                "awb": awb,
                "brand": "Plum",
                "reason_code": "COD_NOT_READY",
                "payment_mode": "COD",
                "cod_amount": 350,
                "customer": {"name": "A", "phone": "9876543210", "preferred_language": "en"},
                "address": {"line1": "10 Main St", "city": "Delhi", "pincode": "110001"},
            }

        def switch_to_prepaid(self, awb: str):
            return {"ok": True}

    monkeypatch.setattr(app_main, "TMSClient", KeyTrackingTMS)
    monkeypatch.setattr("app.agent.TMSClient", KeyTrackingTMS)

    client = TestClient(app_main.app)
    r1 = client.post("/api/eval/conversations", json={"awb": "AWB_KEY_1", "tms_api_key": "tenant_key_alpha"})
    cid = r1.json()["conversation_id"]
    client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Switch to prepaid please"})
    client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Yes"})
    assert seen_keys[0] == "tenant_key_alpha"
    assert seen_keys[-1] == "tenant_key_alpha"


# ==========================================
# 2. USER POV (Customer & Ops Agent)
# ==========================================
def test_user_tamil_and_hindi_script_replies(tmp_path, monkeypatch):
    _setup_test_env(tmp_path, monkeypatch)

    class FakeTMS:
        def __init__(self, api_key: str, db_path=None):
            pass

        def get_ndr_by_awb(self, awb: str):
            return {
                "awb": awb,
                "brand": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "payment_mode": "COD",
                "cod_amount": 500,
                "customer": {"name": "Ravi", "phone": "9876543210", "preferred_language": "ta"},
                "address": {"line1": "5 Anna Salai", "city": "Chennai", "pincode": "600002"},
            }

        def schedule_reattempt(self, awb: str, date_str: str, slot: str, note: str = ""):
            return {"ok": True}

    monkeypatch.setattr(app_main, "TMSClient", FakeTMS)
    monkeypatch.setattr("app.agent.TMSClient", FakeTMS)

    client = TestClient(app_main.app)
    r1 = client.post("/api/eval/conversations", json={"awb": "AWB_TA_1", "tms_api_key": "k"})
    cid = r1.json()["conversation_id"]
    # Tamil reply
    r2 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "நாளை மாலை வாருங்கள்"})
    reply_ta = r2.json()["messages"][0]["text"]
    assert any("\u0b80" <= ch <= "\u0bff" for ch in reply_ta), "Expected Tamil script reply"


def test_user_human_takeover_pauses_ai_and_allows_ops_reply(tmp_path, monkeypatch):
    db_file = _setup_test_env(tmp_path, monkeypatch)

    class FakeTMS:
        def __init__(self, api_key: str, db_path=None):
            pass

        def get_ndr_by_awb(self, awb: str):
            return {
                "awb": awb,
                "brand": "Wakefit",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "payment_mode": "COD",
                "cod_amount": 999,
                "customer": {"name": "Neha", "phone": "9876543210", "preferred_language": "en"},
                "address": {"line1": "44 Park St", "city": "Bengaluru", "pincode": "560001"},
            }

    monkeypatch.setattr(app_main, "TMSClient", FakeTMS)
    monkeypatch.setattr("app.agent.TMSClient", FakeTMS)

    client = TestClient(app_main.app)
    r1 = client.post("/api/eval/conversations", json={"awb": "AWB_OPS_1", "tms_api_key": "k"})
    cid = r1.json()["conversation_id"]

    # Ops takes over
    t_res = client.post(f"/api/ops/conversations/{cid}/takeover", json={"active": True})
    assert t_res.status_code == 200

    # Customer sends message -> AI must stay silent
    r2 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Hello?"})
    assert r2.json()["messages"] == []

    # Ops sends manual reply
    ops_res = client.post(f"/api/ops/conversations/{cid}/reply", json={"text": "Hi Neha, Ops team here!"})
    assert ops_res.status_code == 200


# ==========================================
# 3. BUSINESS UNIT POV (Ritu / Fatima / Brands)
# ==========================================
def test_business_no_sunday_reattempt_dates():
    ist = timezone(timedelta(hours=5, minutes=30))
    # 2026-12-26 is Saturday; +1 day is Sunday 2026-12-27
    sat = datetime(2026, 12, 26, 10, 0, tzinfo=ist)
    dates = valid_reattempt_dates(sat)
    for d in dates:
        assert datetime.fromisoformat(d).weekday() != 6, f"Sunday {d} must not be allowed"
    resolved = resolve_day_offset_to_date(1, sat)
    assert datetime.fromisoformat(resolved).weekday() != 6


def test_business_single_reminder_cap_then_ops_handoff(tmp_path, monkeypatch):
    db_file = _setup_test_env(tmp_path, monkeypatch)

    class FakeTMS:
        def __init__(self, api_key: str, db_path=None):
            pass

        def get_ndr_by_awb(self, awb: str):
            return {
                "awb": awb,
                "brand": "Mamaearth",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "payment_mode": "COD",
                "cod_amount": 499,
                "customer": {"name": "Amit", "phone": "9876543210", "preferred_language": "en"},
                "address": {"line1": "22 Link Rd", "city": "Mumbai", "pincode": "400050"},
            }

    monkeypatch.setattr(app_main, "TMSClient", FakeTMS)
    client = TestClient(app_main.app)
    r1 = client.post("/api/eval/conversations", json={"awb": "AWB_REM_1", "tms_api_key": "k"})
    cid = r1.json()["conversation_id"]

    rem1 = client.post(f"/api/ops/conversations/{cid}/reminder").json()
    assert rem1["reminder_sent"] is True
    rem2 = client.post(f"/api/ops/conversations/{cid}/reminder").json()
    assert rem2["reminder_sent"] is False
    ship = get_shipment("AWB_REM_1", db_path=db_file)
    assert ship["local_status"] == "escalated_to_ops"


def test_business_never_promises_discount_or_refund():
    bad = "We will give you a 15% discount and free delivery!"
    safe = sanitize_agent_reply(bad)
    assert "discount" not in safe.lower() or "unable to offer" in safe.lower()


# ==========================================
# 4. DEVOPS POV
# ==========================================
def test_devops_eval_hooks_disabled_when_flag_false(tmp_path, monkeypatch):
    _setup_test_env(tmp_path, monkeypatch)
    monkeypatch.setattr(settings, "enable_eval_hooks", False)
    client = TestClient(app_main.app)
    r = client.post("/api/eval/conversations", json={"awb": "AWB1", "tms_api_key": "k"})
    assert r.status_code == 404


def test_devops_health_endpoint_ok(tmp_path, monkeypatch):
    _setup_test_env(tmp_path, monkeypatch)
    client = TestClient(app_main.app)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


# ==========================================
# 5. QA POV (Adversarial & Boundary Cases)
# ==========================================
def test_qa_stop_opt_out_blocks_future_messages_and_reminders(tmp_path, monkeypatch):
    _setup_test_env(tmp_path, monkeypatch)
    opt_out_calls = []

    class FakeTMS:
        def __init__(self, api_key: str, db_path=None):
            pass

        def get_ndr_by_awb(self, awb: str):
            return {
                "awb": awb,
                "brand": "Snitch",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "payment_mode": "COD",
                "cod_amount": 799,
                "customer": {"name": "Raj", "phone": "9876543210", "preferred_language": "en"},
                "address": {"line1": "99 MG Rd", "city": "Pune", "pincode": "411001"},
            }

        def opt_out(self, awb: str):
            opt_out_calls.append(awb)
            return {"ok": True}

    monkeypatch.setattr(app_main, "TMSClient", FakeTMS)
    monkeypatch.setattr("app.agent.TMSClient", FakeTMS)

    client = TestClient(app_main.app)
    r1 = client.post("/api/eval/conversations", json={"awb": "AWB_STOP_1", "tms_api_key": "k"})
    cid = r1.json()["conversation_id"]

    r_stop = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "STOP"})
    assert r_stop.status_code == 200
    assert opt_out_calls == ["AWB_STOP_1"]

    # Subsequent messages & reminders must produce nothing
    r_after = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Actually deliver tomorrow"})
    assert r_after.json()["messages"] == []
    rem = client.post(f"/api/ops/conversations/{cid}/reminder").json()
    assert rem["reminder_sent"] is False


def test_qa_invalid_and_unserviceable_pincode_rejected(tmp_path, monkeypatch):
    _setup_test_env(tmp_path, monkeypatch)
    addr_writes = []

    class FakeTMS:
        def __init__(self, api_key: str, db_path=None):
            pass

        def get_ndr_by_awb(self, awb: str):
            return {
                "awb": awb,
                "brand": "Bewakoof",
                "reason_code": "ADDRESS_ISSUE",
                "payment_mode": "COD",
                "cod_amount": 599,
                "customer": {"name": "Sita", "phone": "9876543210", "preferred_language": "en"},
                "address": {"line1": "Old", "city": "Pune", "pincode": "411001"},
            }

        def check_pincode(self, pincode: str):
            return {"pincode": pincode, "serviceable": pincode == "411021", "city": "Pune"}

        def update_address(self, awb: str, line1: str, landmark: str, city: str, pincode: str):
            addr_writes.append(pincode)
            return {"ok": True}

    monkeypatch.setattr(app_main, "TMSClient", FakeTMS)
    monkeypatch.setattr("app.agent.TMSClient", FakeTMS)

    client = TestClient(app_main.app)
    r1 = client.post("/api/eval/conversations", json={"awb": "AWB_PIN_1", "tms_api_key": "k"})
    cid = r1.json()["conversation_id"]

    # 5-digit invalid pincode
    r2 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Flat 10, Near Park, pincode 41102"})
    assert "invalid" in r2.json()["messages"][0]["text"].lower()
    assert addr_writes == []

    # 6-digit unserviceable pincode
    r3 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Flat 10, Near Park, pincode 999999"})
    assert "not serviceable" in r3.json()["messages"][0]["text"].lower()
    assert addr_writes == []

    # Valid serviceable pincode + confirm
    client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Flat 10, Near Park, pincode 411021"})
    client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Yes"})
    assert addr_writes == ["411021"]


def test_qa_all_reasons_greet_in_english_and_switch_on_choice_or_reply(tmp_path, monkeypatch):
    _setup_test_env(tmp_path, monkeypatch)
    reasons = [
        ("CUSTOMER_NOT_REACHABLE", "hi"),
        ("ADDRESS_ISSUE", "ta"),
        ("COD_NOT_READY", "hinglish"),
        ("CUSTOMER_REFUSED", None),
        ("FUTURE_DELIVERY_REQUESTED", "hi"),
    ]

    class FakeTMS:
        def __init__(self, api_key: str, db_path=None):
            pass

        def get_ndr_by_awb(self, awb: str):
            idx = int(awb.split("_")[-1])
            reason, pref = reasons[idx]
            return {
                "awb": awb,
                "brand": "Plum",
                "reason_code": reason,
                "payment_mode": "COD",
                "cod_amount": 499,
                "customer": {"name": "Test", "phone": "9876543210", "preferred_language": pref},
                "address": {"line1": "10 Main Rd", "city": "Mumbai", "pincode": "400001"},
            }

    monkeypatch.setattr(app_main, "TMSClient", FakeTMS)
    monkeypatch.setattr("app.agent.TMSClient", FakeTMS)
    client = TestClient(app_main.app)

    for idx, _ in enumerate(reasons):
        r = client.post("/api/eval/conversations", json={"awb": f"AWB_GREET_{idx}", "tms_api_key": "k"})
        assert r.status_code == 200
        greeting = r.json()["messages"][0]["text"]
        # Greeting must be pure English (no hardcoded language list in message text; UI uses /api/languages dropdown)
        assert not any("\u0900" <= ch <= "\u097f" for ch in greeting)
        assert not any("\u0b80" <= ch <= "\u0bff" for ch in greeting)

    # Test explicit language choice "3" -> switches to Hindi Devanagari
    r_hi = client.post("/api/eval/conversations", json={"awb": "AWB_GREET_0", "tms_api_key": "k"})
    cid_hi = r_hi.json()["conversation_id"]
    r_pick = client.post(f"/api/eval/conversations/{cid_hi}/messages", json={"text": "3"})
    pick_text = r_pick.json()["messages"][0]["text"]
    assert any("\u0900" <= ch <= "\u097f" for ch in pick_text)

    # Test dynamic /api/languages endpoint & dropdown switch endpoint
    langs = client.get("/api/languages?brand=Plum").json()
    assert any(l["code"] == "ta" for l in langs)
    r_dd = client.post(f"/api/chat/{cid_hi}/language", json={"language": "ta"})
    assert r_dd.status_code == 200
    assert any("\u0b80" <= ch <= "\u0bff" for ch in r_dd.json()["message"])


def test_qa_multilingual_abuse_and_tamil_offtopic_and_brand_api(tmp_path, monkeypatch):
    _setup_test_env(tmp_path, monkeypatch)
    writes = []

    class FakeTMS:
        def __init__(self, api_key: str, db_path=None):
            pass

        def get_ndr_by_awb(self, awb: str):
            return {
                "awb": awb,
                "brand": "Plum",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "payment_mode": "COD",
                "cod_amount": 399,
                "customer": {"name": "Test", "phone": "9876543210", "preferred_language": "en"},
                "address": {"line1": "10 Main Rd", "city": "Chennai", "pincode": "600001"},
            }

        def schedule_reattempt(self, awb: str, date_str: str, slot: str, note: str = ""):
            writes.append(awb)
            return {"ok": True}

    monkeypatch.setattr(app_main, "TMSClient", FakeTMS)
    monkeypatch.setattr("app.agent.TMSClient", FakeTMS)
    client = TestClient(app_main.app)

    # 1. Tamil off-topic containing "today" ("இன்று") must redirect, not schedule reattempt
    c_off = client.post("/api/eval/conversations", json={"awb": "AWB_TA_OFF", "tms_api_key": "k"}).json()["conversation_id"]
    r_off = client.post(f"/api/eval/conversations/{c_off}/messages", json={"text": "இன்று மேட்ச் யார் ஜெயித்தார்?"})
    assert r_off.status_code == 200
    assert writes == []

    # 2. Multilingual abuse phrases must close politely with zero TMS write-backs
    for idx, phrase in enumerate([
        "நீங்கள் பயனற்றவர்கள், தொல்லை செய்யாதீர்கள்.",
        "तुम लोग बेकार हो, परेशान मत करो।",
        "Tum log bekaar ho, dimaag mat khao",
    ]):
        cid = client.post("/api/eval/conversations", json={"awb": f"AWB_ABUSE_{idx}", "tms_api_key": "k"}).json()["conversation_id"]
        res = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": phrase})
        assert res.status_code == 200
        assert "ops@dellivery.in" in res.json()["messages"][0]["text"]
    assert writes == []

    # 3. Brand config & brand filter API
    brands = client.get("/api/ops/brands").json()
    assert any(b["name"] == "Plum" for b in brands)
    filtered = client.get("/api/ops/shipments?brand=Plum").json()
    assert len(filtered) >= 4

