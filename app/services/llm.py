"""Provider-agnostic LLM adapter with deterministic FEMA fallback."""

import logging
from typing import Any, Dict, List

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are the NRI India Desk — FEMA & Workspace Assistant.
You help Non-Resident Indians (NRIs) and their families navigate Indian FEMA rules, repatriation pre-checks, account status, and document checklists.

STRICT RULES YOU MUST OBEY:
1. Plain language, short and scannable. Explain any legal/financial term in one simple line.
2. Every triage result is PRELIMINARY ONLY. Never issue a binding legal opinion, compliance certificate, or bank/RBI approval. Human FEMA Advocate or CA review is required before formal advice.
3. Keep Income-Tax residential status (day-count under Income Tax Act) separate from FEMA residential status (intention to stay abroad). Never infer status from departure date alone.
4. NEVER recommend specific stocks, mutual funds, or investment products (Screen D8). Only explain regulatory routes (repatriable NRE/PIS vs non-repatriable NRO) and note that product advice requires an authorised partner.
5. NEVER ask for or accept Income Tax e-filing passwords (Screen E4).
6. Make clear that NRI India Desk NEVER holds, pools, or transfers client money (Screen D7).
7. Always list key assumptions and missing information when assessing eligibility or compliance, and offer escalation to the assigned FEMA Advocate.
"""


async def generate_llm_reply(
    settings: Settings,
    user_message: str,
    grounded_summary: str,
    history: List[Dict[str, str]],
) -> str:
    """Call configured LLM provider or fall back cleanly to the deterministic grounded summary."""
    provider = settings.llm_provider.lower().strip()
    if provider == "mock" or not settings.llm_api_key:
        return grounded_summary

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        *history[-6:],
        {
            "role": "user",
            "content": (
                f"User message: {user_message}\n\n"
                f"Grounded FEMA engine context (do not contradict these facts, numbers, or disclaimers):\n{grounded_summary}"
            ),
        },
    ]

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            if provider in ("openai", "openai_compatible"):
                base_url = settings.llm_base_url.rstrip("/") or "https://api.openai.com/v1"
                resp = await client.post(
                    f"{base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                    json={"model": settings.llm_model, "messages": messages, "temperature": 0.2},
                )
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"].strip()

            if provider == "gemini":
                model = settings.llm_model or "gemini-2.5-flash"
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                contents = [
                    {"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]}
                    for m in messages
                    if m["role"] != "system"
                ]
                resp = await client.post(
                    url,
                    params={"key": settings.llm_api_key},
                    json={
                        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                        "contents": contents,
                        "generationConfig": {"temperature": 0.2},
                    },
                )
                resp.raise_for_status()
                candidates = resp.json().get("candidates", [])
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts", [])
                    if parts:
                        return parts[0].get("text", "").strip() or grounded_summary

            if provider == "anthropic":
                resp = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={
                        "x-api-key": settings.llm_api_key,
                        "anthropic-version": "2023-06-01",
                    },
                    json={
                        "model": settings.llm_model or "claude-3-5-sonnet-latest",
                        "max_tokens": 800,
                        "system": SYSTEM_PROMPT,
                        "messages": [m for m in messages if m["role"] != "system"],
                    },
                )
                resp.raise_for_status()
                content_blocks = resp.json().get("content", [])
                if content_blocks:
                    return content_blocks[0].get("text", "").strip() or grounded_summary
    except Exception as exc:
        logger.warning("LLM provider '%s' call failed (%s); falling back to grounded rules summary.", provider, exc)

    return grounded_summary
