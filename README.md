# NRI India Desk — In-App FEMA & Workspace Assistant

Conversational AI & deterministic FEMA rules service built for the **NRI India Desk** product architecture (Screens `D1–D8`, `A4–A7`, `F1–F4`, and Professional Workbench escalation).

## What It Includes
- **Dated FEMA Rules Engine (`app/rules/fema_rules.py`):**
  - **FEMA Health Check (`D2`):** Evaluates NRE/NRO/FCNR, resident savings redesignation flags, property, investments, and status transitions—always listing assumptions and missing information.
  - **Repatriation Planner (`D4–D5`):** Computes indicative USD conversions, tracks the USD 1,000,000/FY NRO limit, and generates source-specific document checklists (including CA Form 15CA/15CB and Advocate FEMA review).
  - **Investment Regulatory Pre-Check (`D8`):** Explains repatriable vs. non-repatriable routes (and agricultural/farmhouse restrictions) without giving investment product advice.
- **Compliance Guardrails (`app/services/guardrails.py`):**
  - Masks PAN, Aadhaar, and bank account numbers before persistence (`A7`).
  - Blocks/rejects Income Tax e-filing passwords (`E4`).
  - Enforces non-custodial notice (`D7`) and non-advisory boundaries (`D8`).
  - Requires explicit consent (`A4`) before processing personal/financial details.
- **Advocate Escalation & Allowance Tracking (`D3`, `G1`):**
  - Tracks annual FEMA query allowances (default `5/year`), creates auditable `FEMA-XXXX` cases in SQLite/PostgreSQL, and optionally dispatches HMAC-signed webhooks to your Professional Workbench.
- **Provider-Agnostic LLM Adapter (`app/services/llm.py`):**
  - Runs out-of-the-box with `LLM_PROVIDER=mock` (no API key required) or switches via `.env` to `gemini`, `openai`, `anthropic`, or `openai_compatible`.
- **UI & 1-Line Embeddable Widget:**
  - Built-in mobile-friendly chat panel at `GET /` and floating widget script at `GET /widget.js`.

## Quick Start

```powershell
copy .env.example .env
uvicorn app.main:app --reload --port 8000
```

Open `http://127.0.0.1:8000/` in your browser, or view interactive Swagger docs at `http://127.0.0.1:8000/docs`.

## Embedding Into Your Client's FEMA App

### Option 1: Drop-in Web Widget (1 line)
```html
<script
  src="http://127.0.0.1:8000/widget.js"
  data-api-base="http://127.0.0.1:8000"
  data-family-id="FAM-123"
  data-user-name="Rahul Menon">
</script>
```

### Option 2: Direct REST API Integration (Web / React Native / iOS / Android)
1. `POST /api/v1/sessions` — initialize/resume workspace session with consent & residency context.
2. `POST /api/v1/chat` — send user message and receive `reply`, `checklist`, `assumptions`, `missing_info`, `allowance`, and `escalation` CTA.
3. `POST /api/v1/fema/health-check`, `POST /api/v1/fema/repatriation-check`, `POST /api/v1/fema/investment-precheck` — structured form endpoints matching Screens `D2`, `D4–D5`, `D8`.
4. `POST /api/v1/fema/escalate` — create a `FEMA-XXXX` Advocate case and decrement query allowance.
