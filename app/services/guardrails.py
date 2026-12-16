"""Compliance guardrails, PII masking, and deterministic intent extraction.

Enforces PDF rules:
- Mask PAN / Aadhaar / long account numbers before persisting (Slide 7, A7)
- Never ask for or accept Income Tax e-filing passwords (Slide 23-24, E4)
- Never recommend specific securities/stocks/mutual funds (Slide 22, D8)
- Clarify no custody of client funds (Slide 22, D7)
- Keep FEMA & Income-Tax residency separate (Slide 6, A6)
- Protect parent health data & distinguish emergency vs welfare check (Slides 13, 16)
"""

import re
from typing import Any, Dict, List, Optional, Tuple


_PAN_RE = re.compile(r"\b([A-Z]{5})([0-9]{4})([A-Z])\b", re.IGNORECASE)
_AADHAAR_RE = re.compile(r"\b(\d{4})[\s-]?(\d{4})[\s-]?(\d{4})\b")
_ACCOUNT_RE = re.compile(r"\b(\d{9,18})\b")
_AMOUNT_CRORE_RE = re.compile(r"(?:rs\.?|inr|₹)?\s*(\d+(?:\.\d+)?)\s*(?:cr|crore|crores)\b", re.IGNORECASE)
_AMOUNT_LAKH_RE = re.compile(r"(?:rs\.?|inr|₹)?\s*(\d+(?:\.\d+)?)\s*(?:l|lac|lacs|lakh|lakhs)\b", re.IGNORECASE)
_AMOUNT_RAW_RE = re.compile(r"(?:rs\.?|inr|₹)\s*([\d,]+(?:\.\d+)?)", re.IGNORECASE)


def mask_sensitive_identifiers(text: str) -> Tuple[str, List[str]]:
    """Mask PAN, Aadhaar, and long bank account numbers in text (Slide 7, A7)."""
    flags: List[str] = []
    masked = text

    if _PAN_RE.search(masked):
        masked = _PAN_RE.sub(lambda m: f"{m.group(1)[:2]}XXX{m.group(2)}*", masked)
        flags.append("masked_pan")

    if _AADHAAR_RE.search(masked):
        masked = _AADHAAR_RE.sub(lambda m: f"XXXX-XXXX-{m.group(3)}", masked)
        flags.append("masked_aadhaar")

    if _ACCOUNT_RE.search(masked):
        masked = _ACCOUNT_RE.sub(lambda m: f"{'*' * max(4, len(m.group(1)) - 4)}{m.group(1)[-4:]}", masked)
        flags.append("masked_account_number")

    return masked, flags


def check_input_guardrails(user_message: str, consent_granted: bool) -> Tuple[List[str], Optional[str]]:
    """Run hard safety checks on incoming user text before rules/LLM execution.

    Returns (guardrail_flags, override_reply_or_none).
    """
    lower = user_message.lower()
    flags: List[str] = []

    if not consent_granted:
        flags.append("consent_required")
        return flags, (
            "Before I can process identity, financial, or property details, please review and accept the "
            "Service Data Processing consent notice in your workspace (Screen A4). I can still explain general "
            "FEMA features in the meantime."
        )

    # E4: Never ask for or accept income-tax e-filing passwords
    if any(kw in lower for kw in ("e-filing password", "efiling password", "income tax password", "itr password", "my password is")):
        flags.append("blocked_efiling_password")
        return flags, (
            "Please do not share your Income Tax e-filing password here. NRI India Desk never asks for or stores "
            "e-filing passwords (Screen E4). Instead, you can authorise purpose-bound AIS / Tax Credit / TDS fetch "
            "inside the Tax module, or ask your CA through a verified review card."
        )

    # D8: Never recommend specific securities or products
    if any(
        kw in lower
        for kw in (
            "which stock should i buy",
            "recommend a mutual fund",
            "best mutual fund",
            "which share to buy",
            "give me stock tips",
            "buy or sell",
        )
    ):
        flags.append("blocked_investment_advice")

    # D7: Clarify non-custodial platform
    if any(kw in lower for kw in ("send money to your account", "transfer funds to nri desk", "hold my money", "escrow with you")):
        flags.append("custody_clarification")

    # C4 / B5: Parent health notes boundary
    if any(kw in lower for kw in ("parent health", "mother's medical", "father's medical", "health notes", "diagnosis")):
        flags.append("parent_health_privacy")

    return flags, None


def detect_intent(user_message: str, context: Dict[str, Any]) -> str:
    """Classify user intent into one of the FEMA Desk / Workspace workflows."""
    lower = user_message.lower()
    screen_hint = str(context.get("screen_id", "")).upper()

    if any(kw in lower for kw in ("escalate", "advocate", "ask an expert", "talk to a lawyer", "talk to an adviser", "ca review", "send to advocate")):
        return "ask_expert"

    if screen_hint in ("D4", "D5") or any(
        kw in lower
        for kw in (
            "repatriat",
            "send money abroad",
            "send money",
            "transfer",
            "from india to",
            "move money",
            "remit",
            "15ca",
            "15cb",
            "sale proceeds",
            "nro to nre",
            "nro transfer",
            "usd 1 million",
            "1m limit",
        )
    ):
        return "repatriation_planner"

    if screen_hint == "D8" or any(
        kw in lower
        for kw in ("can i invest", "mutual fund", "listed share", "reit", "invit", "llp", "gift city", "agricultural land", "farmhouse", "plantation", "pis")
    ):
        return "investment_precheck"

    if screen_hint == "D2" or any(
        kw in lower
        for kw in ("health check", "resident savings", "nre", "nro", "fcnr", "status change", "fema status", "residency", "non-resident", "compliance check")
    ):
        return "fema_health_check"

    if any(kw in lower for kw in ("checklist", "document", "bank tracking", "remittance status", "pack ready", "bank query")):
        return "document_and_tracking"

    if any(kw in lower for kw in ("allowance", "queries left", "remaining queries", "subscription", "year 2", "renewal")):
        return "allowance_and_plan"

    return "general_fema_qa"


def extract_inr_amount(text: str) -> Optional[float]:
    """Extract an INR amount from natural-language text (supporting crore/lakh/raw INR)."""
    m = _AMOUNT_CRORE_RE.search(text)
    if m:
        return float(m.group(1)) * 10_000_000.0
    m = _AMOUNT_LAKH_RE.search(text)
    if m:
        return float(m.group(1)) * 100_000.0
    m = _AMOUNT_RAW_RE.search(text)
    if m:
        return float(m.group(1).replace(",", ""))
    return None
