from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Generator, List, Optional

from app.config import settings

_LOCK = threading.Lock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def init_db(db_path: Optional[str] = None) -> None:
    path = db_path or settings.database_path
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS shipments (
                awb TEXT PRIMARY KEY,
                ndr_id TEXT,
                brand TEXT,
                reason_code TEXT,
                courier_remark TEXT,
                attempt_no INTEGER DEFAULT 1,
                attempted_at TEXT,
                payment_mode TEXT,
                cod_amount REAL DEFAULT 0,
                customer_name TEXT,
                customer_phone TEXT,
                preferred_language TEXT,
                address_line1 TEXT,
                address_city TEXT,
                address_pincode TEXT,
                items_json TEXT DEFAULT '[]',
                tms_status TEXT DEFAULT 'open',
                local_status TEXT DEFAULT 'open',
                tms_api_key TEXT DEFAULT '',
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                awb TEXT NOT NULL,
                channel TEXT DEFAULT 'whatsapp',
                language TEXT DEFAULT 'en',
                state TEXT DEFAULT 'awaiting_reply',
                pending_action_json TEXT,
                reminder_sent INTEGER DEFAULT 0,
                opted_out INTEGER DEFAULT 0,
                human_takeover INTEGER DEFAULT 0,
                resolved_action TEXT,
                cost_inr REAL DEFAULT 0.0,
                created_at TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                text TEXT NOT NULL,
                redacted_text TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS timeline_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                awb TEXT NOT NULL,
                event_type TEXT NOT NULL,
                summary TEXT NOT NULL,
                metadata_json TEXT DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS idempotency_records (
                idempotency_key TEXT PRIMARY KEY,
                awb TEXT NOT NULL,
                action_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL,
                response_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.commit()


@contextmanager
def get_conn(db_path: Optional[str] = None) -> Generator[sqlite3.Connection, None, None]:
    path = db_path or settings.database_path
    with _LOCK:
        conn = sqlite3.connect(path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


def upsert_shipment(data: Dict[str, Any], tms_api_key: str = "", db_path: Optional[str] = None) -> None:
    customer = data.get("customer") or {}
    address = data.get("address") or {}
    now = _utc_now()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO shipments (
                awb, ndr_id, brand, reason_code, courier_remark, attempt_no, attempted_at,
                payment_mode, cod_amount, customer_name, customer_phone, preferred_language,
                address_line1, address_city, address_pincode, items_json, tms_status,
                local_status, tms_api_key, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(awb) DO UPDATE SET
                ndr_id=COALESCE(excluded.ndr_id, shipments.ndr_id),
                brand=COALESCE(excluded.brand, shipments.brand),
                reason_code=COALESCE(excluded.reason_code, shipments.reason_code),
                courier_remark=COALESCE(excluded.courier_remark, shipments.courier_remark),
                attempt_no=COALESCE(excluded.attempt_no, shipments.attempt_no),
                attempted_at=COALESCE(excluded.attempted_at, shipments.attempted_at),
                payment_mode=COALESCE(excluded.payment_mode, shipments.payment_mode),
                cod_amount=COALESCE(excluded.cod_amount, shipments.cod_amount),
                customer_name=COALESCE(excluded.customer_name, shipments.customer_name),
                customer_phone=COALESCE(excluded.customer_phone, shipments.customer_phone),
                preferred_language=COALESCE(excluded.preferred_language, shipments.preferred_language),
                address_line1=COALESCE(excluded.address_line1, shipments.address_line1),
                address_city=COALESCE(excluded.address_city, shipments.address_city),
                address_pincode=COALESCE(excluded.address_pincode, shipments.address_pincode),
                items_json=COALESCE(excluded.items_json, shipments.items_json),
                tms_status=COALESCE(excluded.tms_status, shipments.tms_status),
                tms_api_key=CASE WHEN excluded.tms_api_key != '' THEN excluded.tms_api_key ELSE shipments.tms_api_key END,
                updated_at=excluded.updated_at
            """,
            (
                data["awb"],
                data.get("ndr_id"),
                data.get("brand"),
                data.get("reason_code"),
                data.get("courier_remark"),
                data.get("attempt_no", 1),
                data.get("attempted_at"),
                data.get("payment_mode", "COD"),
                data.get("cod_amount", 0),
                customer.get("name") or data.get("customer_name"),
                customer.get("phone") or data.get("customer_phone"),
                customer.get("preferred_language") or data.get("preferred_language"),
                address.get("line1") or data.get("address_line1"),
                address.get("city") or data.get("address_city"),
                address.get("pincode") or data.get("address_pincode"),
                json.dumps(data.get("items", [])),
                data.get("status", "open"),
                data.get("local_status", "open"),
                tms_api_key,
                now,
            ),
        )


def update_shipment_local_status(awb: str, local_status: str, tms_status: Optional[str] = None, db_path: Optional[str] = None) -> None:
    with get_conn(db_path) as conn:
        if tms_status is not None:
            conn.execute(
                "UPDATE shipments SET local_status=?, tms_status=?, updated_at=? WHERE awb=?",
                (local_status, tms_status, _utc_now(), awb),
            )
        else:
            conn.execute(
                "UPDATE shipments SET local_status=?, updated_at=? WHERE awb=?",
                (local_status, _utc_now(), awb),
            )


def get_shipment(awb: str, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM shipments WHERE awb=?", (awb,)).fetchone()
        return dict(row) if row else None


def create_conversation(
    conv_id: str,
    awb: str,
    language: str = "en",
    channel: str = "whatsapp",
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    now = _utc_now()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO conversations (
                id, awb, channel, language, state, pending_action_json,
                reminder_sent, opted_out, human_takeover, resolved_action,
                cost_inr, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'awaiting_reply', NULL, 0, 0, 0, NULL, 0.0, ?, ?)
            """,
            (conv_id, awb, channel, language, now, now),
        )
        row = conn.execute("SELECT * FROM conversations WHERE id=?", (conv_id,)).fetchone()
        return dict(row)


def get_conversation(conv_id: str, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id=?", (conv_id,)).fetchone()
        return dict(row) if row else None


def get_conversation_by_awb(awb: str, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM conversations WHERE awb=? ORDER BY created_at DESC LIMIT 1",
            (awb,),
        ).fetchone()
        return dict(row) if row else None


def update_conversation(conv_id: str, db_path: Optional[str] = None, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = _utc_now()
    cols = ", ".join(f"{k}=?" for k in fields.keys())
    vals = list(fields.values()) + [conv_id]
    with get_conn(db_path) as conn:
        conn.execute(f"UPDATE conversations SET {cols} WHERE id=?", vals)


def add_message(
    conv_id: str,
    sender: str,
    text: str,
    redacted_text: str,
    db_path: Optional[str] = None,
) -> None:
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO messages (conversation_id, sender, text, redacted_text, created_at) VALUES (?, ?, ?, ?, ?)",
            (conv_id, sender, text, redacted_text, _utc_now()),
        )


def get_messages(conv_id: str, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM messages WHERE conversation_id=? ORDER BY id ASC",
            (conv_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def add_timeline_event(
    awb: str,
    event_type: str,
    summary: str,
    metadata: Optional[Dict[str, Any]] = None,
    db_path: Optional[str] = None,
) -> None:
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO timeline_events (awb, event_type, summary, metadata_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (awb, event_type, summary, json.dumps(metadata or {}), _utc_now()),
        )


def get_timeline(awb: str, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM timeline_events WHERE awb=? ORDER BY id ASC",
            (awb,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_idempotency_record(key: str, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM idempotency_records WHERE idempotency_key=?", (key,)
        ).fetchone()
        return dict(row) if row else None


def save_idempotency_record(
    key: str,
    awb: str,
    action_type: str,
    payload: Dict[str, Any],
    status: str,
    response: Optional[Dict[str, Any]] = None,
    db_path: Optional[str] = None,
) -> None:
    now = _utc_now()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO idempotency_records (
                idempotency_key, awb, action_type, payload_json, status, response_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(idempotency_key) DO UPDATE SET
                status=excluded.status,
                response_json=excluded.response_json,
                updated_at=excluded.updated_at
            """,
            (
                key,
                awb,
                action_type,
                json.dumps(payload, sort_keys=True),
                status,
                json.dumps(response) if response is not None else None,
                now,
                now,
            ),
        )


def list_ops_shipments(
    status_filter: Optional[str] = None,
    reason_filter: Optional[str] = None,
    brand_filter: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    query = """
        SELECT s.*, c.id AS conversation_id, c.language, c.state AS conv_state,
               c.reminder_sent, c.opted_out, c.human_takeover, c.resolved_action, c.cost_inr
        FROM shipments s
        LEFT JOIN conversations c ON c.awb = s.awb
        WHERE 1=1
    """
    params: List[Any] = []
    if status_filter and status_filter != "all":
        query += " AND s.local_status = ?"
        params.append(status_filter)
    if reason_filter and reason_filter != "all":
        query += " AND s.reason_code = ?"
        params.append(reason_filter)
    if brand_filter and brand_filter != "all":
        query += " AND s.brand = ?"
        params.append(brand_filter)
    if search:
        query += " AND (s.awb LIKE ? OR s.brand LIKE ? OR s.address_city LIKE ?)"
        like = f"%{search}%"
        params.extend([like, like, like])
    query += " ORDER BY s.updated_at DESC LIMIT ?"
    params.append(limit)
    with get_conn(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]


def compute_ops_metrics(db_path: Optional[str] = None) -> Dict[str, Any]:
    with get_conn(db_path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM shipments").fetchone()[0]
        contacted = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        resolved = conn.execute(
            "SELECT COUNT(*) FROM shipments WHERE local_status IN ('rescued', 'rto_confirmed', 'opted_out')"
        ).fetchone()[0]
        rescued = conn.execute(
            "SELECT COUNT(*) FROM shipments WHERE local_status = 'rescued'"
        ).fetchone()[0]
        rto = conn.execute(
            "SELECT COUNT(*) FROM shipments WHERE local_status = 'rto_confirmed'"
        ).fetchone()[0]
        opted_out = conn.execute(
            "SELECT COUNT(*) FROM conversations WHERE opted_out = 1"
        ).fetchone()[0]
        human_takeover = conn.execute(
            "SELECT COUNT(*) FROM conversations WHERE human_takeover = 1"
        ).fetchone()[0]
        total_cost = conn.execute("SELECT COALESCE(SUM(cost_inr), 0) FROM conversations").fetchone()[0]

        # Median time to resolve (seconds) among resolved conversations
        resolved_rows = conn.execute(
            """
            SELECT c.created_at, c.updated_at
            FROM conversations c
            JOIN shipments s ON s.awb = c.awb
            WHERE s.local_status IN ('rescued', 'rto_confirmed', 'opted_out')
            """
        ).fetchall()
        durations: List[float] = []
        for r in resolved_rows:
            try:
                t0 = datetime.fromisoformat(r["created_at"])
                t1 = datetime.fromisoformat(r["updated_at"])
                durations.append(max(0.0, (t1 - t0).total_seconds()))
            except Exception:
                pass
        durations.sort()
        median_sec = durations[len(durations) // 2] if durations else 0.0

        rescued_pct = round((rescued / contacted * 100.0), 1) if contacted else 0.0
        cost_per_rescued = round((total_cost / rescued), 2) if rescued else 0.0
        estimated_savings_inr = rescued * 175  # midpoint of ₹150-₹200 RTO cost

        return {
            "total_shipments": total,
            "contacted": contacted,
            "resolved": resolved,
            "rescued": rescued,
            "rto_confirmed": rto,
            "opted_out": opted_out,
            "human_takeover": human_takeover,
            "rescued_pct": rescued_pct,
            "median_time_to_resolve_sec": round(median_sec, 1),
            "cost_per_rescued_inr": cost_per_rescued,
            "estimated_savings_inr": estimated_savings_inr,
        }
