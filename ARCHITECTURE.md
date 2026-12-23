# Architecture — Dellivery NDR Rescue

## 1. System Diagram

```mermaid
flowchart TB
    TMS["Dellivery TMS Sandbox<br/>(Paginated Poll + Webhooks + Pincodes + Write-backs)"]
    Client["TMSClient (app/tms_client.py)<br/>26 RPM Token Bucket · 429/5xx Backoff · Idempotency-Key · Read-Before-Retry"]
    Agent["Multilingual NDR Agent (app/agent.py)<br/>English Greeting + Dynamic Language Switch (EN/Hinglish/HI/TA)<br/>Deterministic State Machine + Groq NLU Fallback"]
    Safety["Safety Layer (app/safety.py)<br/>PII Masking · STOP Opt-Out · Abuse Close · No-Promise Filter"]
    DB["SQLite WAL (app/db.py)<br/>shipments · conversations · messages · timeline_events · idempotency_records"]
    API["FastAPI Server (app/main.py)<br/>/api/eval/* · /api/ops/* · /api/chat/* · /api/webhooks/tms"]
    UI["Ops Console & WhatsApp Simulator (app/static/index.html)<br/>Live Filters · Human Takeover · Brand Rules · Audit Timeline"]

    TMS <--> Client
    Client <--> Agent
    Safety <--> Agent
    Agent <--> DB
    API <--> Agent
    API <--> DB
    UI <--> API
```

---

## 2. Data Model (`app/db.py` — SQLite WAL)

| Table | Key Columns | Purpose |
| :--- | :--- | :--- |
| **`shipments`** | `awb` (PK), `ndr_id`, `brand`, `reason_code`, `payment_mode`, `cod_amount`, `customer_*`, `address_*`, `tms_status`, `local_status`, `tms_api_key` | Local mirror of TMS NDR state and per-conversation tenant key isolation. |
| **`conversations`** | `id` (PK), `awb`, `channel`, `language`, `state`, `pending_action_json`, `reminder_sent`, `opted_out`, `human_takeover`, `resolved_action`, `cost_inr` | Tracks dialogue state machine, confirmation staging, 1-reminder cap, opt-out, takeover, and ₹ cost. |
| **`messages`** | `id` (PK), `conversation_id`, `sender`, `text`, `redacted_text`, `created_at` | Stores full transcript for Ops Console and PII-redacted text for LLM prompts/logs. |
| **`timeline_events`** | `id` (PK), `awb`, `event_type`, `summary`, `metadata_json`, `created_at` | Append-only per-shipment audit trail (`NDR_INGESTED`, `PINCODE_CHECKED`, `TMS_WRITE_ATTEMPT`, `TMS_WRITE_CONFIRMED`, `OPTED_OUT`, `OUTBOUND_VOICE_CALL`, etc.). |
| **`idempotency_records`** | `idempotency_key` (PK), `awb`, `action_type`, `payload_json`, `status`, `response_json` | Prevents duplicate TMS writes across retries and lost HTTP responses. |

---

## 3. Key Design Decisions & Trade-Offs

1. **Idempotent Write-Backs (`Idempotency-Key` + Read-Before-Retry):**
   - *Choice:* Compute a deterministic SHA-256 `idempotency_key` per `(awb, action_type, payload)`, persist `pending` locally before `POST`, send `Idempotency-Key`, and on any retry verify `GET /v1/shipments/{awb}` first.
   - *Trade-off:* Adds 1 extra `GET` on ambiguous failures, but guarantees zero double-booked courier re-attempts.
2. **Deterministic State Machine + LLM Fallback (`openai/gpt-oss-20b` on Groq):**
   - *Choice:* High-precision multilingual rules + safety pre-checks (`STOP`, abuse, discount asks) run first, with Groq JSON intent parsing for ambiguous turns.
   - *Trade-off:* Keeps AI cost at **₹0.15/rescue** and achieves **300/300 (100%)** on the sample eval set while preventing LLM hallucination of discounts or invalid Sunday dates.
3. **SQLite WAL vs. External Postgres:**
   - *Choice:* SQLite in WAL mode with thread-safe locking for fast, zero-dependency 5-day pilot deployment.
   - *Trade-off:* Ephemeral on Render free tier across redeploys; trivial to swap for Postgres post-pilot via `db.py`.
4. **WhatsApp Web Simulator vs. Live Meta BSP:**
   - *Choice:* Channel-agnostic orchestrator behind `/api/chat/*` and `/api/eval/*`.
   - *Trade-off:* Avoids Meta Business verification lead time in a 5-day sprint while keeping production BSP integration a thin adapter swap.
