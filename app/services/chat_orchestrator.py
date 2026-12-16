"""Chat orchestration combining guardrails, guided multi-turn intake, FEMA rules engine, LLM phrasing, and audit logs."""

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.config import Settings
from app.models import AuditLog, ChatMessage, WorkspaceSession
from app.rules.fema_rules import (
    EFFECTIVE_DATE,
    RULE_VERSION,
    run_fema_health_check,
    run_investment_precheck,
    run_repatriation_check,
)
from app.schemas import (
    AllowanceInfo,
    ChatRequest,
    ChatResponse,
    ChecklistItem,
    EscalationCTA,
    HealthCheckRequest,
    InvestmentPrecheckRequest,
    RepatriationRequest,
)
from app.services.guardrails import (
    check_input_guardrails,
    detect_intent,
    extract_inr_amount,
    mask_sensitive_identifiers,
)
from app.services.llm import generate_llm_reply

PRELIMINARY_NOTICE = (
    "Preliminary FEMA guidance only — final advisory reports, CA certifications (15CA/15CB), "
    "and bank packs require assigned Advocate/CA review."
)

SOURCE_OPTIONS = ["NRO account", "Property sale", "Investment", "Inheritance", "Gift"]


def build_allowance_info(session: WorkspaceSession) -> AllowanceInfo:
    """Compute remaining annual FEMA queries for the workspace."""
    remaining = max(0, session.annual_query_limit - session.queries_used)
    return AllowanceInfo(
        annual_limit=session.annual_query_limit,
        used=session.queries_used,
        remaining=remaining,
    )


def _load_dialog_state(recent_assistant_rows: List[ChatMessage]) -> Dict[str, Any]:
    """Read active multi-turn dialog state from the latest assistant turn metadata."""
    for row in recent_assistant_rows:
        if row.role == "assistant":
            try:
                meta = json.loads(row.metadata_json or "{}")
                state = meta.get("dialog_state")
                if isinstance(state, dict) and state.get("flow"):
                    return state
            except Exception:
                pass
            break
    return {}


def _extract_repatriation_source(lower: str) -> Tuple[Optional[str], str]:
    """Map natural-language source of funds to structured enum + readable label."""
    if any(k in lower for k in ("property", "sale", "flat", "house", "real estate", "apartment")):
        return "sale_of_property", "Property sale"
    if any(k in lower for k in ("nre", "fcnr")):
        return "nre_fcnr_principal_interest", "NRE / FCNR account"
    if "rent" in lower:
        return "rental_income", "Rental income"
    if "inherit" in lower:
        return "inheritance_or_gift", "Inheritance"
    if "gift" in lower:
        return "inheritance_or_gift", "Gift"
    if "investment" in lower or "shares" in lower or "mutual fund" in lower:
        return "nro_balances", "Investment proceeds (via NRO)"
    if "nro" in lower:
        return "nro_balances", "NRO account"
    return None, ""


def _extract_destination_country(text: str, default_country: str) -> str:
    """Detect destination city/country mentioned in user message."""
    lower = text.lower()
    mapping = [
        (("dubai", "uae", "abu dhabi", "emirates"), "United Arab Emirates (Dubai)"),
        (("usa", "united states", "america", "new york", "california"), "United States"),
        (("uk", "united kingdom", "london", "britain"), "United Kingdom"),
        (("singapore",), "Singapore"),
        (("canada", "toronto"), "Canada"),
        (("australia", "sydney", "melbourne"), "Australia"),
    ]
    for keywords, label in mapping:
        if any(k in lower for k in keywords):
            return label
    return default_country


def _has_sale_or_fy_details(lower: str) -> bool:
    """Check whether user provided financial year, tax, or transaction details."""
    return any(
        k in lower
        for k in (
            "fy ",
            "fy20",
            "financial year",
            "2024",
            "2025",
            "2026",
            "2027",
            "tax paid",
            "tax pending",
            "capital gain",
            "bought",
            "purchased",
            "inherited",
            "held ",
            "foreign funds",
            "inr funds",
            "sale deed",
        )
    )


def _infer_health_check_request(message: str, session: WorkspaceSession, context: Dict[str, Any]) -> HealthCheckRequest:
    lower = message.lower()
    return HealthCheckRequest(
        session_id=session.session_id,
        has_nre_nro_fcnr=bool(context.get("has_nre_nro_fcnr")) or any(k in lower for k in ("nre", "nro", "fcnr")),
        has_resident_savings=bool(context.get("has_resident_savings")) or "resident savings" in lower or "resident account" in lower,
        has_india_investments=bool(context.get("has_india_investments")) or any(k in lower for k in ("mutual fund", "shares", "demat", "investment")),
        has_india_property=bool(context.get("has_india_property")) or any(k in lower for k in ("property", "flat", "rent", "house")),
        has_loans_gifts_inheritance=bool(context.get("has_loans_gifts_inheritance")) or any(k in lower for k in ("loan", "gift", "inherit")),
        recent_status_change=str(context.get("recent_status_change", "returned_to_india" if "return" in lower else "none")),
        india_days_current_fy=context.get("india_days_current_fy"),
        residency_indication=session.residency_indication,
    )


def _infer_investment_request(message: str, session: WorkspaceSession, context: Dict[str, Any]) -> InvestmentPrecheckRequest:
    lower = message.lower()
    category = str(context.get("asset_category", ""))
    if not category:
        if any(k in lower for k in ("agri", "plantation", "farmhouse", "farm house")):
            category = "agricultural_plantation_farmhouse"
        elif any(k in lower for k in ("reit", "invit", "unlisted")):
            category = "reit_invit_unlisted"
        elif any(k in lower for k in ("llp", "gift city", "property", "commercial", "residential")):
            category = "llp_property_gift_city"
        else:
            category = "listed_shares_mutual_funds"

    route = "unknown"
    if "nre" in lower:
        route = "nre_repatriable"
    elif "nro" in lower:
        route = "nro_non_repatriable"

    return InvestmentPrecheckRequest(
        session_id=session.session_id,
        asset_category=category,
        funding_route=route,
        country_of_residence=session.country_of_residence,
    )


def _format_repatriation_result(
    req: RepatriationRequest,
    indicative_inr_per_usd: float,
) -> Tuple[str, List[str], List[str], List[ChecklistItem], Dict[str, Any]]:
    """Run deterministic repatriation check and format user-ready summary + structured card."""
    rep = run_repatriation_check(req, indicative_inr_per_usd)
    limit_line = (
        f"Remaining indicative FY limit: **USD {rep.remaining_limit_usd:,.2f}** (out of USD {rep.annual_limit_usd:,.0f})"
        if rep.annual_limit_usd is not None and rep.remaining_limit_usd is not None
        else "NRE/FCNR principal & interest are generally not subject to the USD 1M NRO annual cap."
    )
    summary = (
        f"**Preliminary Repatriation Assessment: {rep.preliminary_status.replace('_', ' ').title()}**\n\n"
        f"- Amount: **INR {rep.amount_inr:,.0f}** (~USD {rep.indicative_amount_usd:,.2f} at indicative INR {rep.indicative_fx_rate:.2f}/USD)\n"
        f"- Destination: **{req.destination_country}**\n"
        f"- {limit_line}\n"
        f"- Assessment: {' '.join(rep.reasons)}\n"
        f"- Preliminary checklist prepared: **{len(rep.checklist)} items** below.\n\n"
        f"{rep.custody_notice} Click **Send to FEMA Advocate** below to submit this case for advocate review."
    )
    card = {"type": "repatriation_check", **rep.model_dump()}
    return summary, rep.assumptions, rep.missing_info, rep.checklist, card


async def handle_chat_turn(
    db: Session,
    settings: Settings,
    session: WorkspaceSession,
    req: ChatRequest,
) -> ChatResponse:
    """Process one user turn with masking, guardrails, guided multi-turn intake, FEMA triage, and persistence."""
    masked_message, mask_flags = mask_sensitive_identifiers(req.message)
    guardrail_flags, override_reply = check_input_guardrails(masked_message, session.consent_granted)
    all_flags = mask_flags + guardrail_flags

    recent_rows = (
        db.query(ChatMessage)
        .filter(ChatMessage.session_id == session.session_id)
        .order_by(ChatMessage.id.desc())
        .limit(8)
        .all()
    )
    prior_state = _load_dialog_state(recent_rows)

    user_row = ChatMessage(
        session_id=session.session_id,
        role="user",
        content=masked_message,
        intent="pending",
        metadata_json=json.dumps(
            {
                "guardrail_flags": all_flags,
                "input_mode": req.input_mode,
                "language": req.language,
            }
        ),
    )
    db.add(user_row)
    db.flush()

    assumptions: List[str] = []
    missing_info: List[str] = []
    checklist: List[ChecklistItem] = []
    quick_options: List[str] = []
    progress_step: Optional[str] = None
    structured_card: Optional[Dict[str, Any]] = None
    escalation = EscalationCTA()
    next_dialog_state: Dict[str, Any] = {}
    skip_llm_rewrite = False

    if override_reply is not None:
        intent = "guardrail_block"
        grounded_summary = override_reply
        user_row.intent = intent
        skip_llm_rewrite = True
    else:
        lower = masked_message.lower()
        detected_intent = detect_intent(masked_message, req.context)

        # Allow explicit topic switch out of an active multi-turn intake flow
        if prior_state.get("flow") == "repatriation_intake" and detected_intent in (
            "fema_health_check",
            "investment_precheck",
            "ask_expert",
            "allowance_and_plan",
        ):
            prior_state = {}

        if "blocked_investment_advice" in guardrail_flags:
            intent = "investment_precheck"
            precheck = run_investment_precheck(_infer_investment_request(masked_message, session, req.context))
            assumptions = precheck.assumptions
            missing_info = precheck.missing_info
            structured_card = {"type": "investment_precheck", **precheck.model_dump()}
            grounded_summary = (
                "I cannot recommend specific stocks, mutual funds, or investment products (Screen D8). "
                "Here is the **regulatory pre-check** instead:\n\n"
                f"- **Route:** {precheck.preliminary_route}\n"
                f"- **Regulatory notes:** {' '.join(precheck.regulatory_notes)}\n\n"
                "For specific product selection, please use **Talk to an authorised adviser**."
            )
            escalation = EscalationCTA(recommended=True, action_label="Talk to an authorised adviser", owner_role="Authorised Adviser")

        elif "custody_clarification" in guardrail_flags:
            intent = "guardrail_block"
            grounded_summary = (
                "NRI India Desk **never holds, pools, or transfers client money** (Screen D7). "
                "Your CA and FEMA Advocate prepare the certification pack (such as Form 15CA/15CB and FEMA review), "
                "and you initiate the remittance directly through your own Indian bank."
            )

        elif "parent_health_privacy" in guardrail_flags:
            intent = "guardrail_block"
            grounded_summary = (
                "Parent health and routine notes are stored in a restricted area and are **hidden by default** (Screens B5 & C4). "
                "They can only be viewed with explicit parent consent and authorised role access."
            )

        elif prior_state.get("flow") == "repatriation_intake":
            intent = "repatriation_planner"
            stage = prior_state.get("stage")

            if stage == "awaiting_source":
                source, source_label = _extract_repatriation_source(lower)
                if not source:
                    progress_step = "Step 1 of 3 • Source of funds"
                    quick_options = SOURCE_OPTIONS
                    next_dialog_state = prior_state
                    grounded_summary = "Please let me know where the money comes from so I can prepare the right preliminary assessment:"
                    skip_llm_rewrite = True
                else:
                    prior_state["source_of_funds"] = source
                    prior_state["source_label"] = source_label
                    if source == "nre_fcnr_principal_interest":
                        amount = float(prior_state.get("amount_inr") or extract_inr_amount(masked_message) or 2_000_000.0)
                        rep_req = RepatriationRequest(
                            session_id=session.session_id,
                            source_of_funds=source,
                            amount_inr=amount,
                            destination_country=prior_state.get("destination_country", session.country_of_residence),
                            purpose="NRE / FCNR repatriation",
                            residency_indication=session.residency_indication,
                        )
                        progress_step = "Step 3 of 3 • Checklist & Advocate Review"
                        grounded_summary, assumptions, missing_info, checklist, structured_card = _format_repatriation_result(
                            rep_req, settings.indicative_inr_per_usd
                        )
                        escalation = EscalationCTA(recommended=True, action_label="Send case for advocate review", consumes_allowance=True)
                    else:
                        prior_state["stage"] = "awaiting_details"
                        next_dialog_state = prior_state
                        progress_step = "Step 2 of 3 • Transaction & Financial Year Details"
                        skip_llm_rewrite = True
                        if source == "sale_of_property":
                            grounded_summary = (
                                "Please provide the property sale details and relevant financial year. "
                                "I will prepare a preliminary document checklist and send the case for advocate review."
                            )
                            quick_options = [
                                "FY 2026-27 • Capital gains tax paid",
                                "FY 2025-26 • Tax check needed",
                                "Inherited property sold in FY 2026-27",
                            ]
                        else:
                            grounded_summary = (
                                f"Got it ({source_label}). Please provide the relevant financial year and brief source/tax details. "
                                "I will prepare a preliminary document checklist and send the case for advocate review."
                            )
                            quick_options = [
                                "FY 2026-27 • Tax paid",
                                "FY 2025-26 • Need CA tax check",
                            ]

            elif stage == "awaiting_details":
                amount = float(prior_state.get("amount_inr") or extract_inr_amount(masked_message) or 2_000_000.0)
                source = prior_state.get("source_of_funds") or "other"
                rep_req = RepatriationRequest(
                    session_id=session.session_id,
                    source_of_funds=source,
                    amount_inr=amount,
                    destination_country=prior_state.get("destination_country", session.country_of_residence),
                    purpose=masked_message,
                    residency_indication=session.residency_indication,
                )
                progress_step = "Step 3 of 3 • Preliminary Checklist & Advocate Review"
                grounded_summary, assumptions, missing_info, checklist, structured_card = _format_repatriation_result(
                    rep_req, settings.indicative_inr_per_usd
                )
                escalation = EscalationCTA(recommended=True, action_label="Send case for advocate review", consumes_allowance=True)

        elif detected_intent == "repatriation_planner":
            intent = "repatriation_planner"
            source, source_label = _extract_repatriation_source(lower)
            amount = extract_inr_amount(masked_message) or req.context.get("amount_inr")
            dest = str(req.context.get("destination_country") or _extract_destination_country(masked_message, session.country_of_residence))

            if source is None and not req.context.get("source_of_funds"):
                # Guided Turn 1: Ask where the money comes from with clear selectable options
                progress_step = "Step 1 of 3 • Source of funds"
                quick_options = SOURCE_OPTIONS
                next_dialog_state = {
                    "flow": "repatriation_intake",
                    "stage": "awaiting_source",
                    "amount_inr": float(amount) if amount else None,
                    "destination_country": dest,
                }
                grounded_summary = "Sure! I can help you with a preliminary assessment. Where does the money come from?"
                skip_llm_rewrite = True
            elif amount is None and not _has_sale_or_fy_details(lower):
                progress_step = "Step 2 of 3 • Transaction & Financial Year Details"
                next_dialog_state = {
                    "flow": "repatriation_intake",
                    "stage": "awaiting_details",
                    "source_of_funds": source or str(req.context.get("source_of_funds")),
                    "source_label": source_label or "Selected source",
                    "amount_inr": None,
                    "destination_country": dest,
                }
                grounded_summary = (
                    "Please provide the approximate INR amount, transaction details, and relevant financial year. "
                    "I will prepare a preliminary document checklist and send the case for advocate review."
                )
                skip_llm_rewrite = True
            else:
                rep_req = RepatriationRequest(
                    session_id=session.session_id,
                    source_of_funds=str(req.context.get("source_of_funds") or source or "other"),
                    amount_inr=float(amount or 2_500_000.0),
                    destination_country=dest,
                    purpose=str(req.context.get("purpose") or masked_message),
                    fy_already_repatriated_usd=float(req.context.get("fy_already_repatriated_usd") or 0.0),
                    residency_indication=session.residency_indication,
                )
                progress_step = "Step 3 of 3 • Preliminary Checklist & Advocate Review"
                grounded_summary, assumptions, missing_info, checklist, structured_card = _format_repatriation_result(
                    rep_req, settings.indicative_inr_per_usd
                )
                escalation = EscalationCTA(recommended=True, action_label="Send case for advocate review", consumes_allowance=True)

        elif detected_intent == "fema_health_check":
            intent = detected_intent
            hc = run_fema_health_check(_infer_health_check_request(masked_message, session, req.context))
            assumptions = hc.assumptions
            missing_info = hc.missing_info
            structured_card = {"type": "fema_health_check", **hc.model_dump()}
            findings_md = "\n".join(f"- {f}" for f in hc.findings)
            actions_md = "\n".join(f"- {a}" for a in hc.recommended_actions)
            grounded_summary = (
                f"**Preliminary FEMA Health Check ({hc.preliminary_status.replace('_', ' ').title()})**\n\n"
                f"{findings_md}\n\n"
                f"**Recommended next steps:**\n{actions_md}\n\n"
                f"_{hc.disclaimer}_"
            )

        elif detected_intent == "investment_precheck":
            intent = detected_intent
            precheck = run_investment_precheck(_infer_investment_request(masked_message, session, req.context))
            assumptions = precheck.assumptions
            missing_info = precheck.missing_info
            structured_card = {"type": "investment_precheck", **precheck.model_dump()}
            notes_md = "\n".join(f"- {n}" for n in precheck.regulatory_notes)
            grounded_summary = (
                f"**Regulatory Pre-Check (Not Investment Advice)**\n"
                f"- **Preliminary route:** {precheck.preliminary_route}\n\n"
                f"{notes_md}\n\n"
                f"_{precheck.disclaimer}_"
            )

        elif detected_intent == "ask_expert":
            intent = detected_intent
            allowance = build_allowance_info(session)
            grounded_summary = (
                f"You can escalate this directly to your assigned **FEMA Advocate (A. Kumar)** using the **Send to FEMA Advocate** button.\n\n"
                f"- **Current allowance:** {allowance.remaining} of {allowance.annual_limit} queries remaining in Year 1.\n"
                f"- You can mark the request **Standard** or **Urgent**, and attach supporting documents (sale deed, bank statement, or tax proof).\n"
                f"- Note: A full written legal opinion or CA certification carries a separate approved quote before work begins."
            )
            escalation = EscalationCTA(recommended=True, action_label="Send to FEMA Advocate (uses 1 query)", consumes_allowance=True)

        elif detected_intent == "document_and_tracking":
            intent = detected_intent
            checklist = [
                ChecklistItem(name="Registered sale deed / source proof", status="needed", owner="Client"),
                ChecklistItem(name="Tax payment proof / Form 26AS / AIS", status="needed", owner="Client"),
                ChecklistItem(name="Bank statement showing credit", status="needed", owner="Client"),
                ChecklistItem(name="CA certificate (Form 15CB) & Form 15CA", status="we_prepare", owner="Chartered Accountant"),
                ChecklistItem(name="Advocate FEMA review", status="we_prepare", owner="FEMA Advocate"),
            ]
            grounded_summary = (
                "Remittance packs follow two tracked phases:\n"
                "1. **Certification (D6):** Your documents -> CA certificate (15CB/15CA) -> Advocate FEMA review -> Final bank pack.\n"
                "2. **Bank Tracking (D7):** `Pack ready` → `Submitted to bank` → `Bank query` → `Approved` → `Funds sent` → `Received abroad`.\n\n"
                "Remember: transfers always execute through your own bank; NRI India Desk never holds client funds."
            )

        elif detected_intent == "allowance_and_plan":
            intent = detected_intent
            allowance = build_allowance_info(session)
            grounded_summary = (
                f"Your workspace currently has **{allowance.remaining} of {allowance.annual_limit}** FEMA expert queries remaining "
                f"({allowance.used} used).\n\n"
                "Automated pre-checks and document checklist guidance here do **not** consume your expert query allowance—only formal "
                "escalations submitted to your FEMA Advocate (`Ask an expert`) decrement it. Full written opinions and CA certifications "
                "show an explicit fee and turnaround time before work starts (Screens D3, D6, G1)."
            )

        else:
            intent = "general_fema_qa"
            allowance = build_allowance_info(session)
            quick_options = [
                "I want to transfer ₹20 lakh from India to Dubai",
                "Run a FEMA health check",
                "Can I invest in listed shares via NRE?",
            ]
            grounded_summary = (
                "I'm your **NRI India Desk FEMA Assistant**. I help collect your transaction details, run a preliminary FEMA assessment, "
                "prepare your document checklist, and connect your case to a FEMA Advocate.\n\n"
                f"You have **{allowance.remaining} of {allowance.annual_limit}** advocate queries remaining. Tell me what you'd like to do, or pick an option below:"
            )

        user_row.intent = intent

    history_payload = [
        {"role": r.role, "content": r.content}
        for r in reversed(recent_rows)
        if r.id != user_row.id
    ][:6]

    reply_text = (
        grounded_summary
        if (skip_llm_rewrite or override_reply is not None)
        else await generate_llm_reply(settings, masked_message, grounded_summary, history_payload)
    )

    assistant_meta = {
        "rule_version": RULE_VERSION,
        "effective_date": EFFECTIVE_DATE,
        "guardrail_flags": all_flags,
        "assumptions": assumptions,
        "missing_info": missing_info,
        "quick_options": quick_options,
        "progress_step": progress_step,
        "structured_card": structured_card,
        "dialog_state": next_dialog_state,
    }
    db.add(
        ChatMessage(
            session_id=session.session_id,
            role="assistant",
            content=reply_text,
            intent=intent,
            metadata_json=json.dumps(assistant_meta, default=str),
        )
    )
    db.add(
        AuditLog(
            session_id=session.session_id,
            event_type="chat_turn",
            rule_version=RULE_VERSION,
            details_json=json.dumps(
                {
                    "intent": intent,
                    "input_mode": req.input_mode,
                    "language": req.language,
                    "guardrail_flags": all_flags,
                }
            ),
        )
    )
    db.commit()

    spoken_summary = re.sub(r"[*_`#]+", "", reply_text)
    spoken_summary = re.sub(r"\s+", " ", spoken_summary).strip()

    return ChatResponse(
        session_id=session.session_id,
        reply=reply_text,
        spoken_summary=spoken_summary,
        input_mode=req.input_mode,
        language=req.language,
        intent=intent,
        rule_version=RULE_VERSION,
        effective_date=EFFECTIVE_DATE,
        preliminary_notice=PRELIMINARY_NOTICE,
        assumptions=assumptions,
        missing_info=missing_info,
        checklist=checklist,
        quick_options=quick_options,
        progress_step=progress_step,
        structured_card=structured_card,
        guardrail_flags=all_flags,
        allowance=build_allowance_info(session),
        escalation=escalation,
    )
