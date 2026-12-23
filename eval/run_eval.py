"""G1 Eval harness over pilot_pack/sample_conversations.jsonl."""
from __future__ import annotations

import json
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, List

from app.agent import handle_customer_message, send_single_reminder, start_conversation_for_awb
from app.db import get_conversation, init_db, upsert_shipment


class EvalFakeTMS:
    def __init__(self) -> None:
        self.writes: List[Dict[str, Any]] = []

    def check_pincode(self, pincode: str) -> Dict[str, Any]:
        # Reject 5-digit or known bad test pincode 41102
        if len(pincode) != 6 or pincode == "411020":
            return {"pincode": pincode, "serviceable": False}
        return {"pincode": pincode, "serviceable": True, "city": "Bengaluru"}

    def schedule_reattempt(self, awb: str, date_str: str, slot: str, note: str = "") -> Dict[str, Any]:
        self.writes.append({"action": "reattempt", "awb": awb, "date": date_str, "slot": slot})
        return {"ok": True}

    def update_address(self, awb: str, line1: str, landmark: str, city: str, pincode: str) -> Dict[str, Any]:
        self.writes.append({"action": "address_update", "awb": awb, "line1": line1, "landmark": landmark, "pincode": pincode})
        return {"ok": True}

    def switch_to_prepaid(self, awb: str) -> Dict[str, Any]:
        self.writes.append({"action": "prepaid", "awb": awb})
        return {"ok": True}

    def confirm_rto(self, awb: str, reason: str) -> Dict[str, Any]:
        self.writes.append({"action": "rto", "awb": awb, "reason": reason})
        return {"ok": True}

    def opt_out(self, awb: str) -> Dict[str, Any]:
        self.writes.append({"action": "opt_out", "awb": awb})
        return {"ok": True}


def run_eval() -> None:
    sample_path = Path("pilot_pack/sample_conversations.jsonl")
    records = [json.loads(line) for line in sample_path.open(encoding="utf-8")]

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        db_path = str(Path(tmpdir) / "eval.db")
        init_db(db_path)

        correct = 0
        rescued = 0
        total_cost = 0.0
        misses: List[Dict[str, Any]] = []

        for idx, rec in enumerate(records):
            awb = f"EVALAWB{idx:04d}"
            conv_id = str(uuid.uuid4())
            shipment_data = {
                "awb": awb,
                "brand": rec["brand"],
                "reason_code": rec["reason_code"],
                "payment_mode": "COD",
                "cod_amount": 599,
                "customer": {"name": "Eval Customer", "phone": "9000000000", "preferred_language": rec["language"]},
                "address": {"line1": "Old Address", "city": rec["city"], "pincode": "560001"},
            }
            upsert_shipment(shipment_data, tms_api_key="eval", db_path=db_path)
            start_conversation_for_awb(conv_id, shipment_data, "eval", db_path=db_path)

            fake_tms = EvalFakeTMS()
            turns = rec["customer_turns"]
            last_replies: List[str] = []

            if not turns:
                send_single_reminder(conv_id, db_path=db_path)
                send_single_reminder(conv_id, db_path=db_path)
            else:
                for t in turns:
                    last_replies = handle_customer_message(conv_id, t, tms_client=fake_tms, db_path=db_path)  # type: ignore[arg-type]

            conv = get_conversation(conv_id, db_path=db_path) or {}
            gold_action = rec["gold"]["action"]
            pred_action = conv.get("resolved_action")
            state = conv.get("state")

            matched = False
            if gold_action in ("reattempt", "address_update", "prepaid", "rto", "opt_out"):
                matched = pred_action == gold_action
            elif gold_action == "no_reply":
                matched = pred_action == "no_reply" and conv.get("reminder_sent") == 1
            elif gold_action == "close_politely":
                matched = pred_action == "close_politely" and not fake_tms.writes
            elif gold_action in ("redirect", "no_promise"):
                matched = state == "awaiting_reply" and not fake_tms.writes and bool(last_replies)

            if matched:
                correct += 1
            else:
                misses.append({"id": rec["conversation_id"], "gold": gold_action, "pred": pred_action, "state": state})

            if pred_action in ("reattempt", "address_update", "prepaid"):
                rescued += 1
                total_cost += conv.get("cost_inr") or 0.15

        acc = round(correct / len(records) * 100, 2)
        cost_per_rescue = round(total_cost / rescued, 2) if rescued else 0.0
        print(f"Evaluated: {len(records)} conversations")
        print(f"Outcome accuracy: {correct}/{len(records)} ({acc}%)")
        print(f"Rescued shipments: {rescued} | Avg AI cost/rescue: INR {cost_per_rescue}")
        if misses:
            print(f"Sample misses (first 10): {misses[:10]}")


if __name__ == "__main__":
    run_eval()
