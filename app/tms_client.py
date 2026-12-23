from __future__ import annotations

import hashlib
import json
import logging
import random
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, Iterator, Optional

import httpx

from app.config import settings
from app.db import add_timeline_event, get_idempotency_record, save_idempotency_record

logger = logging.getLogger("dellivery.tms")


class TokenBucketRateLimiter:
    """Thread-safe sliding-window rate limiter per API key (<= 30 req/min)."""

    def __init__(self, max_requests_per_min: int = 26) -> None:
        self.max_rpm = max(1, max_requests_per_min)
        self._locks: Dict[str, threading.Lock] = {}
        self._windows: Dict[str, Deque[float]] = {}
        self._global_lock = threading.Lock()

    def _get_bucket(self, key: str) -> tuple[threading.Lock, Deque[float]]:
        with self._global_lock:
            if key not in self._locks:
                self._locks[key] = threading.Lock()
                self._windows[key] = deque()
            return self._locks[key], self._windows[key]

    def acquire(self, key: str) -> None:
        lock, window = self._get_bucket(key)
        while True:
            with lock:
                now = time.monotonic()
                while window and now - window[0] >= 60.0:
                    window.popleft()
                if len(window) < self.max_rpm:
                    window.append(now)
                    return
                sleep_for = max(0.05, 60.0 - (now - window[0]) + 0.05)
            time.sleep(min(sleep_for, 2.5))


_RATE_LIMITER = TokenBucketRateLimiter(settings.tms_rate_limit_rpm)


class TMSClientError(Exception):
    pass


class TMSClient:
    """Resilient Dellivery TMS client with rate limiting, retries/backoff, pagination, and idempotent writes."""

    def __init__(
        self,
        api_key: str,
        base_url: Optional[str] = None,
        max_retries: int = 5,
        timeout: float = 10.0,
        rate_limiter: Optional[TokenBucketRateLimiter] = None,
        http_client: Optional[httpx.Client] = None,
        db_path: Optional[str] = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = (base_url or settings.tms_base_url).rstrip("/")
        self.max_retries = max_retries
        self.timeout = timeout
        self.rate_limiter = rate_limiter or _RATE_LIMITER
        self._client = http_client or httpx.Client(timeout=self.timeout)
        self.db_path = db_path

    def _headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        h = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if extra:
            h.update(extra)
        return h

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
    ) -> httpx.Response:
        url = f"{self.base_url}{path}"
        extra = {"Idempotency-Key": idempotency_key} if idempotency_key else None

        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries):
            self.rate_limiter.acquire(self.api_key)
            try:
                resp = self._client.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=self._headers(extra),
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                self._backoff(attempt)
                continue

            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                delay = float(retry_after) if retry_after and retry_after.isdigit() else None
                self._backoff(attempt, override=delay)
                continue

            if resp.status_code >= 500:
                last_exc = TMSClientError(f"TMS {resp.status_code} on {method} {path}")
                self._backoff(attempt)
                continue

            return resp

        raise TMSClientError(f"TMS request failed after {self.max_retries} attempts: {last_exc}")

    @staticmethod
    def _backoff(attempt: int, override: Optional[float] = None) -> None:
        if override is not None:
            time.sleep(min(override, 10.0))
            return
        base = min(8.0, 0.4 * (2 ** attempt))
        jitter = random.uniform(0.0, 0.25)
        time.sleep(base + jitter)

    def get_ndr_page(
        self,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
        awb: Optional[str] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"status": status, "page": page, "per_page": per_page}
        if awb:
            params["awb"] = awb
        resp = self._request("GET", "/v1/ndr", params=params)
        resp.raise_for_status()
        return resp.json()

    def iter_all_ndrs(self, status: str = "open", per_page: int = 50) -> Iterator[Dict[str, Any]]:
        page: Optional[int] = 1
        while page is not None:
            data = self.get_ndr_page(status=status, page=page, per_page=per_page)
            items = data.get("items") or data.get("data") or data.get("ndrs") or []
            for item in items:
                yield item
            page = data.get("next_page")

    def get_ndr_by_awb(self, awb: str) -> Optional[Dict[str, Any]]:
        data = self.get_ndr_page(status="open", page=1, per_page=50, awb=awb)
        items = data.get("items") or data.get("data") or data.get("ndrs") or []
        if items:
            return items[0]
        # Fallback to shipment endpoint
        ship = self.get_shipment(awb)
        return ship

    def get_shipment(self, awb: str) -> Dict[str, Any]:
        resp = self._request("GET", f"/v1/shipments/{awb}")
        resp.raise_for_status()
        return resp.json()

    def check_pincode(self, pincode: str) -> Dict[str, Any]:
        resp = self._request("GET", f"/v1/pincodes/{pincode}")
        if resp.status_code == 404:
            return {"pincode": pincode, "serviceable": False}
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def make_idempotency_key(awb: str, action_type: str, payload: Dict[str, Any]) -> str:
        raw = f"{awb}:{action_type}:{json.dumps(payload, sort_keys=True)}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    def _already_applied_in_tms(self, awb: str, action_type: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Read-before-retry guard when TMS loses a write response."""
        try:
            ship = self.get_shipment(awb)
        except Exception:
            return None

        status = str(ship.get("status", "")).lower()
        timeline = ship.get("timeline") or []
        if action_type == "reattempt":
            target_date = payload.get("date")
            target_slot = payload.get("slot")
            if ship.get("reattempt_date") == target_date and ship.get("reattempt_slot") == target_slot:
                return ship
            for ev in timeline:
                if ev.get("date") == target_date and ev.get("slot") == target_slot:
                    return ship
        elif action_type == "address":
            addr = ship.get("address") or {}
            if addr.get("pincode") == payload.get("pincode") and addr.get("line1") == payload.get("line1"):
                return ship
        elif action_type == "payment-mode":
            if str(ship.get("payment_mode", "")).lower() == "prepaid":
                return ship
        elif action_type == "rto":
            if "rto" in status:
                return ship
        elif action_type == "opt-out":
            if ship.get("opted_out") is True or "opt" in status:
                return ship
        return None

    def _idempotent_post(self, awb: str, action_type: str, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        idem_key = self.make_idempotency_key(awb, action_type, payload)
        existing = get_idempotency_record(idem_key, db_path=self.db_path)
        if existing and existing["status"] == "succeeded":
            logger.info("Idempotent cache hit for awb=%s action=%s", awb, action_type)
            return json.loads(existing["response_json"] or "{}")

        save_idempotency_record(idem_key, awb, action_type, payload, "pending", db_path=self.db_path)
        add_timeline_event(awb, "TMS_WRITE_ATTEMPT", f"Calling TMS {action_type}", {"idempotency_key": idem_key}, db_path=self.db_path)

        url = f"{self.base_url}{path}"
        extra = {"Idempotency-Key": idem_key}

        for attempt in range(self.max_retries):
            # Before retrying after an ambiguous failure, verify whether TMS already persisted it
            if attempt > 0:
                verified = self._already_applied_in_tms(awb, action_type, payload)
                if verified is not None:
                    save_idempotency_record(idem_key, awb, action_type, payload, "succeeded", verified, db_path=self.db_path)
                    add_timeline_event(awb, "TMS_WRITE_CONFIRMED", f"Verified {action_type} via read-before-retry", {}, db_path=self.db_path)
                    return verified

            self.rate_limiter.acquire(self.api_key)
            try:
                resp = self._client.request("POST", url, json=payload, headers=self._headers(extra))
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                logger.warning("TMS write transport error on attempt %d for awb=%s: %s", attempt + 1, awb, exc)
                self._backoff(attempt)
                continue

            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                delay = float(retry_after) if retry_after and retry_after.isdigit() else None
                self._backoff(attempt, override=delay)
                continue

            if resp.status_code >= 500:
                logger.warning("TMS write %d on attempt %d for awb=%s", resp.status_code, attempt + 1, awb)
                self._backoff(attempt)
                continue

            resp.raise_for_status()
            data = resp.json() if resp.content else {"ok": True}
            save_idempotency_record(idem_key, awb, action_type, payload, "succeeded", data, db_path=self.db_path)
            add_timeline_event(awb, "TMS_WRITE_CONFIRMED", f"TMS {action_type} succeeded", {"status_code": resp.status_code}, db_path=self.db_path)
            return data

        # Final verification check before failing
        verified = self._already_applied_in_tms(awb, action_type, payload)
        if verified is not None:
            save_idempotency_record(idem_key, awb, action_type, payload, "succeeded", verified, db_path=self.db_path)
            add_timeline_event(awb, "TMS_WRITE_CONFIRMED", f"Verified {action_type} after retries", {}, db_path=self.db_path)
            return verified

        save_idempotency_record(idem_key, awb, action_type, payload, "failed", db_path=self.db_path)
        raise TMSClientError(f"TMS write {action_type} failed for {awb} after {self.max_retries} attempts")

    def schedule_reattempt(self, awb: str, date_str: str, slot: str, note: str = "") -> Dict[str, Any]:
        payload = {"date": date_str, "slot": slot, "note": note}
        return self._idempotent_post(awb, "reattempt", f"/v1/shipments/{awb}/reattempt", payload)

    def update_address(self, awb: str, line1: str, landmark: str, city: str, pincode: str) -> Dict[str, Any]:
        payload = {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}
        return self._idempotent_post(awb, "address", f"/v1/shipments/{awb}/address", payload)

    def switch_to_prepaid(self, awb: str) -> Dict[str, Any]:
        payload = {"mode": "prepaid"}
        return self._idempotent_post(awb, "payment-mode", f"/v1/shipments/{awb}/payment-mode", payload)

    def confirm_rto(self, awb: str, reason: str) -> Dict[str, Any]:
        payload = {"reason": reason}
        return self._idempotent_post(awb, "rto", f"/v1/shipments/{awb}/rto", payload)

    def opt_out(self, awb: str) -> Dict[str, Any]:
        payload: Dict[str, Any] = {}
        return self._idempotent_post(awb, "opt-out", f"/v1/shipments/{awb}/opt-out", payload)
