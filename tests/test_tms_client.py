from __future__ import annotations

import json
import httpx
import pytest

from app.db import init_db
from app.tms_client import TMSClient, TokenBucketRateLimiter


def test_pagination_and_500_retry(tmp_path):
    db_file = str(tmp_path / "test.db")
    init_db(db_file)
    calls = {"ndr": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/ndr":
            calls["ndr"] += 1
            if calls["ndr"] == 1:
                return httpx.Response(500, json={"error": "flaky"})
            page = int(request.url.params.get("page", "1"))
            if page == 1:
                return httpx.Response(200, json={"items": [{"awb": "AWB1"}], "next_page": 2})
            return httpx.Response(200, json={"items": [{"awb": "AWB2"}], "next_page": None})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    tms = TMSClient(
        api_key="test-key",
        http_client=client,
        rate_limiter=TokenBucketRateLimiter(1000),
        db_path=db_file,
    )
    items = list(tms.iter_all_ndrs())
    assert [i["awb"] for i in items] == ["AWB1", "AWB2"]
    assert calls["ndr"] == 3  # 1 failed 500 + page 1 + page 2


def test_idempotent_write_handles_lost_response(tmp_path):
    db_file = str(tmp_path / "test_idem.db")
    init_db(db_file)
    state = {"post_calls": 0, "persisted": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/shipments/AWB99/reattempt":
            state["post_calls"] += 1
            state["persisted"] = True
            # Simulate TMS persisting the write, then returning 502 / losing response
            return httpx.Response(502, json={"error": "lost response"})
        if request.url.path == "/v1/shipments/AWB99":
            return httpx.Response(
                200,
                json={
                    "awb": "AWB99",
                    "status": "reattempt_scheduled",
                    "reattempt_date": "2026-12-23",
                    "reattempt_slot": "morning",
                },
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    tms = TMSClient(
        api_key="test-key",
        http_client=client,
        rate_limiter=TokenBucketRateLimiter(1000),
        db_path=db_file,
    )
    res = tms.schedule_reattempt("AWB99", "2026-12-23", "morning")
    assert res["reattempt_slot"] == "morning"
    # Second call with same payload must hit local idempotency cache -> zero extra POSTs
    res2 = tms.schedule_reattempt("AWB99", "2026-12-23", "morning")
    assert res2["reattempt_slot"] == "morning"
    assert state["post_calls"] == 1
