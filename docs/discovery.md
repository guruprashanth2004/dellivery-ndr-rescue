# Dellivery NDR Rescue — Discovery & Scoping Note

**Author:** Forward Deployed Engineer (5-Day Pilot)  
**Stakeholders:** Ritu Malhotra (Head of Last-Mile Ops), Fatima (NDR Desk Lead), Karan (TMS Engineering)  
**Date:** December 2026  

---

## 1. Problem & Today's Process

Dellivery ships for ~2,000 D2C brands. Roughly **18% of Cash-on-Delivery (COD) orders fail on the first delivery attempt**, generating a Non-Delivery Report (NDR) across five primary reasons:
- `CUSTOMER_NOT_REACHABLE` (~38%)
- `ADDRESS_ISSUE` (~23%)
- `FUTURE_DELIVERY_REQUESTED` (~13.5%)
- `CUSTOMER_REFUSED` (~13.3%)
- `COD_NOT_READY` (~12.3%)

**Current workflow:** A 40-person NDR desk in Gurugram manually calls customers from a spreadsheet. They reach only **~35%** of customers, often *after* the courier has already marked the shipment for Return-to-Origin (RTO). Each RTO costs the D2C brand **₹150–₹200** in two-way freight, driving brand churn.

---

## 2. Target Users

| User | Needs in the Pilot |
| :--- | :--- |
| **End Customers** | Fast, low-friction WhatsApp-style resolution in their language (**English, Hindi Devanagari, Hinglish, Tamil**) without spam or arguments. |
| **NDR Desk Agents & Lead (Fatima)** | Single live console showing all active/resolved NDRs, filterable by status/reason/brand, with full event timelines and instant **human takeover**. |
| **Head of Last-Mile Ops (Ritu)** | Measurable RTO reduction, >70% re-attempt success, median resolution <2h, and AI cost per rescued shipment **below ₹10**. |
| **TMS & Couriers (Karan)** | Clean, idempotent write-backs (no duplicate re-attempts on courier run sheets), validated serviceable pincodes, and zero rate-limit saturation. |

---

## 3. Success Metrics (4-Week Pilot Targets)

| Metric | Baseline | 4-Week Pilot Target |
| :--- | :--- | :--- |
| **RTO Rate (pilot brands)** | 31% | **< 24%** |
| **Re-attempt Delivery Success** | — | **> 70%** |
| **Median Time to Resolve** | Hours / missed window | **< 2 hours** (first outreach **< 30 min**) |
| **Contact Rate** | ~35% (manual calls) | **> 65%** (automated chat + 1 reminder) |
| **AI Cost per Rescued Shipment** | Manual desk labor | **< ₹10** |

---

## 4. Pilot Scope & Non-Scope

### In Scope (5-Day Build)
1. **Resilient TMS Integration:** Polls paginated `GET /v1/ndr` (50/page) alongside webhook ingestion, enforces `< 30 req/min` rate limiting, retries `5xx` with exponential backoff + jitter, and guarantees **idempotent write-backs** (`Idempotency-Key` + read-before-retry on lost responses).
2. **Multilingual NDR Agent:** Reason-specific outreach in English, Hinglish, Hindi (Devanagari), and Tamil; collects and confirms structured outcomes:
   - Re-attempt (`today` to `+3 days` IST, **no Sundays**, slots: `morning` / `afternoon` / `evening`)
   - Address correction (`line1`, `landmark`, `city`, `pincode` validated via `GET /v1/pincodes/{pincode}` before write-back)
   - COD-to-Prepaid switch (`POST /v1/shipments/{awb}/payment-mode`)
   - Confirmed RTO (`POST /v1/shipments/{awb}/rto`)
3. **Safety & Compliance:**
   - PII masking (`phone`, `address`, `name`) in all LLM prompts and application logs.
   - Zero promises of refunds, discounts, or free delivery.
   - Immediate deterministic `STOP` opt-out (`POST /v1/shipments/{awb}/opt-out`).
   - Maximum **1 reminder** on no-reply, then handoff to ops; polite close on abuse.
4. **Ops Console & Customer Channel:** WhatsApp-style web chat, live ops dashboard with filters, per-shipment timeline, human takeover, metrics, and per-brand config (tone, allowed actions, languages).
5. **Eval Harness:** Automated evaluation across the 300 sample conversations + ₹ cost/rescue tracking.

### Explicit Non-Scope
- Offering or processing refunds, discounts, or promotional waivers.
- Modifying courier route optimization or carrier selection.
- Multi-day automated follow-up campaigns beyond the single reminder.
- Full WhatsApp Business API / Meta BSP approval (simulated via WhatsApp-style web chat + eval hooks; channel-agnostic orchestrator makes BSP swap trivial post-pilot).

---

## 5. Key Risks & Mitigations

| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| **Duplicate re-attempt write-backs** (lost HTTP response or retry) | Courier penalized; double-booked run sheet | Persist `idempotency_key` before POST, send `Idempotency-Key` header, and perform **read-before-retry** (`GET /v1/shipments/{awb}`) on any timeout/5xx. |
| **TMS 429 / 500 outages** | Dropped NDRs or failed updates | Token-bucket rate limiter (<25 req/min per key) + bounded exponential backoff + local SQLite queue. |
| **PII leakage to LLM / logs** | Legal/compliance violation | Deterministic regex + field-level PII redaction before LLM calls and logging; re-hydrate only for validated TMS write-backs. |
| **Hallucinated discounts or wrong dates** | Brand chargebacks; Sunday/invalid bookings | Strict JSON tool schema + deterministic date/Sunday validator + post-generation promise filter + explicit customer confirmation step before TMS write. |
