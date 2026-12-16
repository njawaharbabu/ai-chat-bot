"""Chat orchestration combining guardrails, FEMA rules engine, LLM phrasing, and audit logs."""

import json
from typing import Any, Dict, List, Optional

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


def build_allowance_info(session: WorkspaceSession) -> AllowanceInfo:
    """Compute remaining annual FEMA queries for the workspace."""
    remaining = max(0, session.annual_query_limit - session.queries_used)
    return AllowanceInfo(
        annual_limit=session.annual_query_limit,
        used=session.queries_used,
        remaining=remaining,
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


def _infer_repatriation_request(message: str, session: WorkspaceSession, context: Dict[str, Any]) -> RepatriationRequest:
    lower = message.lower()
    source = str(context.get("source_of_funds", ""))
    if not source:
        if "property" in lower or "sale" in lower or "flat" in lower:
            source = "sale_of_property"
        elif "nre" in lower or "fcnr" in lower:
            source = "nre_fcnr_principal_interest"
        elif "rent" in lower:
            source = "rental_income"
        elif "inherit" in lower or "gift" in lower:
            source = "inheritance_or_gift"
        elif "nro" in lower:
            source = "nro_balances"
        else:
            source = "other"

    amount = float(context.get("amount_inr") or extract_inr_amount(message) or 2_500_000.0)
    return RepatriationRequest(
        session_id=session.session_id,
        source_of_funds=source,
        amount_inr=amount,
        destination_country=str(context.get("destination_country") or session.country_of_residence),
        purpose=str(context.get("purpose") or "Own funds / overseas transfer"),
        fy_already_repatriated_usd=float(context.get("fy_already_repatriated_usd") or 0.0),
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


async def handle_chat_turn(
    db: Session,
    settings: Settings,
    session: WorkspaceSession,
    req: ChatRequest,
) -> ChatResponse:
    """Process one user turn with masking, guardrails, FEMA triage, optional LLM, and persistence."""
    masked_message, mask_flags = mask_sensitive_identifiers(req.message)
    guardrail_flags, override_reply = check_input_guardrails(masked_message, session.consent_granted)
    all_flags = mask_flags + guardrail_flags

    # Persist sanitized user turn
    user_row = ChatMessage(
        session_id=session.session_id,
        role="user",
        content=masked_message,
        intent="pending",
        metadata_json=json.dumps({"guardrail_flags": all_flags}),
    )
    db.add(user_row)
    db.flush()

    assumptions: List[str] = []
    missing_info: List[str] = []
    checklist: List[ChecklistItem] = []
    structured_card: Optional[Dict[str, Any]] = None
    escalation = EscalationCTA()

    if override_reply is not None:
        intent = "guardrail_block"
        grounded_summary = override_reply
        user_row.intent = intent
    else:
        intent = detect_intent(masked_message, req.context)
        user_row.intent = intent

        if "blocked_investment_advice" in guardrail_flags:
            precheck = run_investment_precheck(_infer_investment_request(masked_message, session, req.context))
            assumptions = precheck.assumptions
            missing_info = precheck.missing_info
            structured_card = {"type": "investment_precheck", **precheck.model_dump()}
            grounded_summary = (
                "I cannot recommend specific stocks, mutual funds, or investment products (Screen D8). "
                "Here is the **regulatory pre-check** instead:\n\n"
                f"- **Route:** {precheck.preliminary_route}\n"
                f"- **Regulatory notes:** {' '.join(precheck.regulatory_notes)}\n\n"
                "For specific product selection, please use **Talk to an adviser** so we can connect you to an appropriately authorised partner."
            )
            escalation = EscalationCTA(recommended=True, action_label="Talk to an authorised adviser", owner_role="Authorised Adviser")

        elif "custody_clarification" in guardrail_flags:
            grounded_summary = (
                "NRI India Desk **never holds, pools, or transfers client money** (Screen D7). "
                "Your CA and FEMA Advocate prepare the certification pack (such as Form 15CA/15CB and FEMA review), "
                "and you initiate the remittance directly through your own Indian bank."
            )

        elif "parent_health_privacy" in guardrail_flags:
            grounded_summary = (
                "Parent health and routine notes are stored in a restricted area and are **hidden by default** (Screens B5 & C4). "
                "They can only be viewed with explicit parent consent and authorised role access."
            )

        elif intent == "fema_health_check":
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

        elif intent == "repatriation_planner":
            rep = run_repatriation_check(_infer_repatriation_request(masked_message, session, req.context), settings.indicative_inr_per_usd)
            assumptions = rep.assumptions
            missing_info = rep.missing_info
            checklist = rep.checklist
            structured_card = {"type": "repatriation_check", **rep.model_dump()}
            limit_line = (
                f"Remaining indicative FY limit: **USD {rep.remaining_limit_usd:,.2f}** (out of USD {rep.annual_limit_usd:,.0f})"
                if rep.annual_limit_usd is not None and rep.remaining_limit_usd is not None
                else "NRE/FCNR principal & interest are generally not subject to the USD 1M NRO annual cap."
            )
            grounded_summary = (
                f"**Preliminary Repatriation Eligibility: {rep.preliminary_status.replace('_', ' ').title()}**\n\n"
                f"- Amount: **INR {rep.amount_inr:,.0f}** (~USD {rep.indicative_amount_usd:,.2f} at indicative INR {rep.indicative_fx_rate:.2f}/USD)\n"
                f"- {limit_line}\n"
                f"- Reason: {' '.join(rep.reasons)}\n"
                f"- Checklist generated: **{len(rep.checklist)} items** (including CA certificate 15CA/15CB and Advocate FEMA review where applicable).\n\n"
                f"{rep.custody_notice}"
            )
            escalation = EscalationCTA(recommended=True, action_label="Submit documents & request CA/Advocate review", consumes_allowance=False)

        elif intent == "investment_precheck":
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

        elif intent == "ask_expert":
            allowance = build_allowance_info(session)
            grounded_summary = (
                f"You can escalate this directly to your assigned **FEMA Advocate (A. Kumar)** using the **Send to FEMA Advocate** button.\n\n"
                f"- **Current allowance:** {allowance.remaining} of {allowance.annual_limit} queries remaining in Year 1.\n"
                f"- You can mark the request **Standard** or **Urgent**, and attach supporting documents (sale deed, bank statement, or tax proof).\n"
                f"- Note: A full written legal opinion or CA certification carries a separate approved quote before work begins."
            )
            escalation = EscalationCTA(recommended=True, action_label="Send to FEMA Advocate (uses 1 query)", consumes_allowance=True)

        elif intent == "document_and_tracking":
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

        elif intent == "allowance_and_plan":
            allowance = build_allowance_info(session)
            grounded_summary = (
                f"Your workspace currently has **{allowance.remaining} of {allowance.annual_limit}** FEMA expert queries remaining "
                f"({allowance.used} used).\n\n"
                "Automated pre-checks and document checklist guidance here do **not** consume your expert query allowance—only formal "
                "escalations submitted to your FEMA Advocate (`Ask an expert`) decrement it. Full written opinions and CA certifications "
                "show an explicit fee and turnaround time before work starts (Screens D3, D6, G1)."
            )

        else:
            allowance = build_allowance_info(session)
            grounded_summary = (
                "I'm your **NRI India Desk FEMA Assistant**. I can help you with the four FEMA Desk workflows:\n"
                "1. **FEMA Health Check (`D2`)** — review NRE/NRO/FCNR/resident accounts, property, and status changes.\n"
                "2. **Plan a Repatriation (`D4–D5`)** — check preliminary USD 1M FY limits and generate your 15CA/15CB document checklist.\n"
                "3. **Investment Regulatory Pre-Check (`D8`)** — check repatriable vs. non-repatriable routes (regulatory guidance only).\n"
                "4. **Ask an Expert (`D3`)** — package your question and files for your assigned FEMA Advocate "
                f"({allowance.remaining} of {allowance.annual_limit} queries left).\n\n"
                "Tell me what you'd like to check, or pick one of the quick actions below."
            )

    # Fetch recent chat history for LLM phrasing if an external provider is enabled
    recent_rows = (
        db.query(ChatMessage)
        .filter(ChatMessage.session_id == session.session_id, ChatMessage.id < user_row.id)
        .order_by(ChatMessage.id.desc())
        .limit(6)
        .all()
    )
    history_payload = [{"role": r.role, "content": r.content} for r in reversed(recent_rows)]

    reply_text = (
        grounded_summary
        if override_reply is not None
        else await generate_llm_reply(settings, masked_message, grounded_summary, history_payload)
    )

    assistant_meta = {
        "rule_version": RULE_VERSION,
        "effective_date": EFFECTIVE_DATE,
        "guardrail_flags": all_flags,
        "assumptions": assumptions,
        "missing_info": missing_info,
        "structured_card": structured_card,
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
            details_json=json.dumps({"intent": intent, "guardrail_flags": all_flags}),
        )
    )
    db.commit()

    return ChatResponse(
        session_id=session.session_id,
        reply=reply_text,
        intent=intent,
        rule_version=RULE_VERSION,
        effective_date=EFFECTIVE_DATE,
        preliminary_notice=PRELIMINARY_NOTICE,
        assumptions=assumptions,
        missing_info=missing_info,
        checklist=checklist,
        structured_card=structured_card,
        guardrail_flags=all_flags,
        allowance=build_allowance_info(session),
        escalation=escalation,
    )
