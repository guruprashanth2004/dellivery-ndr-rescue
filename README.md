# Dellivery NDR Rescue

**Multilingual AI WhatsApp Agent, Idempotent TMS Integration & Live Ops Console to rescue failed Cash-on-Delivery (COD) shipments.**

![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)
![Tests](https://img.shields.io/badge/pytest-18%2F18%20passed-22c55e)
![Eval](https://img.shields.io/badge/Eval%20Accuracy-300%2F300%20(100%25)-10b981)
![Cost](https://img.shields.io/badge/AI%20Cost%2FRescue-%E2%82%B90.15-0ea5e9)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-Render-46E3B7?logo=render&logoColor=white)](https://dellivery-ndr-rescue-xb3o.onrender.com)

**Live Deployment:** https://dellivery-ndr-rescue-xb3o.onrender.com

> **The Problem:** ~18% of D2C COD orders fail on the first delivery attempt, costing brands **₹150–₹200 per RTO**. Manual NDR calling reaches only ~35% of customers—often too late.  
> **The Solution:** Reach customers on WhatsApp in **English, Hinglish, Hindi (Devanagari), or Tamil**, resolve the delivery issue with deterministic guardrails, and write back idempotently to the TMS.

![Dellivery NDR Rescue Ops Console](docs/ops-console.png)

---

## Architecture

```mermaid
flowchart LR
    TMS["Dellivery TMS Sandbox<br/>(Paginated Poll + Webhooks)"] -->|"< 26 RPM · Retry 5xx/429"| Client["Idempotent TMS Client<br/>(Idempotency-Key + Read-Before-Retry)"]
    Client --> Orch["Multilingual NDR Agent<br/>(State Machine + Groq LLM + Safety)"]
    Orch <-->|"EN / Hinglish / HI / TA"| Chat["WhatsApp Web Simulator<br/>& Eval Hooks"]
    Orch --> DB["SQLite WAL<br/>(Shipments · Timeline · Idempotency)"]
    DB --> Ops["Live Ops Console<br/>(Filters · Human Takeover · Metrics)"]
```

---

## Key Capabilities

| Area | What's Built |
| :--- | :--- |
| **Resilient TMS Integration** | Token-bucket rate limiter (`26 RPM < 30 RPM`), exponential backoff + jitter on `429`/`5xx`, paginated `GET /v1/ndr`, and **idempotent write-backs** (`Idempotency-Key` + `read-before-retry` when write responses are lost). |
| **Multilingual NDR Agent** | English greeting by default with dynamic language dropdown (`GET /api/languages`) + auto-detection for **English, Hinglish, Hindi (हिंदी), and Tamil (தமிழ்)**. Handles re-attempts (`today..+3` IST, no Sundays), address updates (with TMS pincode serviceability check), COD-to-Prepaid switch, and confirmed RTO. |
| **Safety & Compliance** | PII masking (`[PHONE]`, `[EMAIL]`, `[NAME]`, `[ADDRESS]`) in LLM prompts and logs, deterministic `STOP` opt-out, zero refund/discount promises, polite close on abuse, and a strict **1-reminder cap**. |
| **Ops Console** | Live NDR queue with search, status, reason, and brand filters; **Brand Rules** modal (`G2`); per-AWB audit timeline; **Human Takeover**; **1x Reminder**; **Outbound Voice Call** fallback; and real-time rescue/cost metrics. |

---

## Verification & Benchmarks

| Suite | Result | Details |
| :--- | :---: | :--- |
| **Unit, Integration & 5-POV QA Tests** | **18 / 18 passed** | TMS 500/lost-response idempotency, PII masking, `STOP` opt-out, no-Sunday dates, pincode rejection, Tamil/Hindi scripts, XSS & healthcheck (`pytest -v`). |
| **300-Conversation Eval Harness** | **300 / 300 (100.0%)** | Evaluated across `pilot_pack/sample_conversations.jsonl` (`python -m eval.run_eval`). |
| **AI Cost per Rescued Shipment** | **₹0.15** | Well under the **₹10** ops ceiling (vs. ₹150–₹200 RTO saved). |

---

## Quickstart (Local)

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
# Add TMS_API_KEY and GROQ_API_KEY to .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open `http://127.0.0.1:8000` and click **Sync TMS NDRs**.

---

## Deploy on Render

This repo includes [`render.yaml`](render.yaml) for one-click Render Blueprint deployment:
1. **New + → Blueprint** on Render → select this repository.
2. Provide `TMS_API_KEY` and `GROQ_API_KEY`.
3. Verify `/health` returns `{"status":"ok","db":"ok","eval_hooks":true}`.

---

## Automated Eval Hooks

Enabled when `ENABLE_EVAL_HOOKS=true`:
- `POST /api/eval/conversations` with `{"awb", "tms_api_key"}` → `{"conversation_id", "messages": [{"text"}]}`
- `POST /api/eval/conversations/{id}/messages` with `{"text"}` → `{"messages": [{"text"}]}`

---

## Project Docs & Submission Checklist

- **Architecture, Data Model & Trade-Offs:** [`ARCHITECTURE.md`](ARCHITECTURE.md)
- **Discovery & Scoping Note (≤ 2 pages):** [`docs/discovery.md`](docs/discovery.md)
- **Test Suites:** [`tests/`](tests/) (`18/18` passed)
- **Eval Harness:** [`eval/run_eval.py`](eval/run_eval.py) (`300/300` — `100.0%`)

### Feature Status

| Requirement | Status | Notes |
| :--- | :---: | :--- |
| M1 Discovery (`docs/discovery.md`) | Done | Users, metrics, scope/non-scope, risks |
| M2 TMS Client (Rate limit, 5xx, Pagination, Idempotency) | Done | `26 RPM` bucket + `Idempotency-Key` + read-before-retry |
| M3 Multilingual Agent (EN, Hinglish, HI, TA) | Done | English greeting + dynamic language dropdown + 1 reminder |
| M4 Write-back & Per-AWB Timeline | Done | Append-only `timeline_events` + TMS sync |
| M5 Ops Console & Human Takeover | Done | Filters, Brand Rules modal, metrics, XSS escaping |
| M6 Safety (PII Masking, STOP, No Promises) | Done | Verified across unit + eval suites |
| G1 Eval Harness & Cost/Rescue | Done | 300/300 (100%), ₹0.15/rescue |
| G2 Per-Brand Config | Done | Tone, allowed actions, languages via `/api/ops/brands` |
| Bonus (Pincode check, HI/TA scripts, Voice fallback) | Done | Live pincode API + native scripts + `OUTBOUND_VOICE_CALL` trigger |

### AI Usage Log

- **Runtime NLU Model:** Groq-hosted open-weights `openai/gpt-oss-20b` (`LLM_BASE_URL=https://api.groq.com/openai/v1`) used strictly for PII-masked JSON intent fallback; average AI cost **₹0.15 per rescued shipment**.
- **Engineering Workflow:** Built iteratively with AI coding assistance, verified end-to-end with `pytest` (18/18) and the 300-conversation eval harness against the live Dellivery TMS sandbox.
