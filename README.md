# Dellivery NDR Rescue

AI-powered WhatsApp-style NDR rescue agent, resilient TMS integration, and live Ops Console for Dellivery.

## Architecture

`TMS (Paginated Poll + Webhooks)` → `Rate-Limited Idempotent TMSClient` → `Multilingual NDR Agent + Safety Guardrails` → `WhatsApp Web Chat & Ops Console`

- **Discovery Note:** [`docs/discovery.md`](docs/discovery.md)
- **Backend:** FastAPI + SQLite WAL (`app/main.py`, `app/db.py`, `app/tms_client.py`, `app/agent.py`, `app/safety.py`)
- **UI:** WhatsApp Simulator + Live Ops Console + Per-Shipment Timeline (`app/static/index.html`)
- **Eval Harness:** `eval/run_eval.py` (runs against the 300 sample conversations in `pilot_pack/sample_conversations.jsonl`)

## Quickstart

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000` for the Ops Console & WhatsApp Simulator.

## Automated Eval Hooks

Enabled when `ENABLE_EVAL_HOOKS=true`:
- `POST /api/eval/conversations` with `{"awb", "tms_api_key"}` → `{"conversation_id", "messages": [{"text"}]}`
- `POST /api/eval/conversations/{id}/messages` with `{"text"}` → `{"messages": [{"text"}]}`

## Running Tests & 300-Conversation Eval

```bash
pytest -v
python -m eval.run_eval
```
