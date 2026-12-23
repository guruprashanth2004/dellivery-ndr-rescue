from __future__ import annotations

from fastapi.testclient import TestClient

from app import main as app_main
from app.db import init_db
from app.tms_client import TMSClient


def test_eval_hooks_reattempt_flow(tmp_path, monkeypatch):
    db_file = str(tmp_path / "eval_test.db")
    init_db(db_file)
    monkeypatch.setattr("app.config.settings.database_path", db_file)

    writes = []

    class FakeTMS:
        def __init__(self, api_key: str, db_path=None):
            self.api_key = api_key

        def get_ndr_by_awb(self, awb: str):
            return {
                "awb": awb,
                "brand": "Bewakoof",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "payment_mode": "COD",
                "cod_amount": 499,
                "customer": {"name": "Test User", "phone": "9999999999", "preferred_language": "hinglish"},
                "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400001"},
            }

        def schedule_reattempt(self, awb: str, date_str: str, slot: str, note: str = ""):
            writes.append(("reattempt", awb, date_str, slot))
            return {"ok": True}

    monkeypatch.setattr(app_main, "TMSClient", FakeTMS)
    monkeypatch.setattr("app.agent.TMSClient", FakeTMS)

    client = TestClient(app_main.app)
    r1 = client.post("/api/eval/conversations", json={"awb": "DLVTEST1", "tms_api_key": "k1"})
    assert r1.status_code == 200
    body1 = r1.json()
    cid = body1["conversation_id"]
    assert len(body1["messages"]) == 1

    r2 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Parso subah theek hai"})
    assert r2.status_code == 200
    assert "confirm" in r2.json()["messages"][0]["text"].lower()

    r3 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Haan sahi hai"})
    assert r3.status_code == 200
    assert len(writes) == 1
    assert writes[0][0] == "reattempt"
    assert writes[0][3] == "morning"
