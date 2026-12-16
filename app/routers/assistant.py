"""API routers for the NRI India Desk FEMA Assistant."""

import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_db
from app.models import AuditLog, ChatMessage, FemaCaseEscalation, WorkspaceSession
from app.rules.fema_rules import (
    RULE_VERSION,
    run_fema_health_check,
    run_investment_precheck,
    run_repatriation_check,
)
from app.schemas import (
    ChatRequest,
    ChatResponse,
    EscalationRequest,
    EscalationResponse,
    EscalationSummary,
    HealthCheckRequest,
    HealthCheckResult,
    InvestmentPrecheckRequest,
    InvestmentPrecheckResult,
    MessageRecord,
    RepatriationRequest,
    RepatriationResult,
    SessionCreateRequest,
    SessionResponse,
)
from app.services.chat_orchestrator import build_allowance_info, handle_chat_turn
from app.services.guardrails import mask_sensitive_identifiers
from app.services.webhook import dispatch_workbench_webhook

router = APIRouter(prefix="/api/v1", tags=["NRI Desk FEMA Assistant"])


def _get_session_or_404(db: Session, session_id: str) -> WorkspaceSession:
    session = db.query(WorkspaceSession).filter(WorkspaceSession.session_id == session_id).first()
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Session '{session_id}' not found.")
    return session


def _serialize_session(db: Session, session: WorkspaceSession) -> SessionResponse:
    msgs = (
        db.query(ChatMessage)
        .filter(ChatMessage.session_id == session.session_id)
        .order_by(ChatMessage.id.asc())
        .all()
    )
    escs = (
        db.query(FemaCaseEscalation)
        .filter(FemaCaseEscalation.session_id == session.session_id)
        .order_by(FemaCaseEscalation.created_at.desc())
        .all()
    )
    return SessionResponse(
        session_id=session.session_id,
        family_id=session.family_id,
        user_name=session.user_name,
        country_of_residence=session.country_of_residence,
        residency_indication=session.residency_indication,
        consent_granted=session.consent_granted,
        consent_version=session.consent_version,
        allowance=build_allowance_info(session),
        messages=[
            MessageRecord(
                id=m.id,
                role=m.role,
                content=m.content,
                intent=m.intent,
                metadata=json.loads(m.metadata_json or "{}"),
                created_at=m.created_at,
            )
            for m in msgs
        ],
        escalations=[
            EscalationSummary(
                case_id=e.case_id,
                request_type=e.request_type,
                urgency=e.urgency,
                assigned_owner=e.assigned_owner,
                status=e.status,
                summary=e.summary,
                created_at=e.created_at,
            )
            for e in escs
        ],
    )


@router.post("/sessions", response_model=SessionResponse)
def create_or_resume_session(
    req: SessionCreateRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> SessionResponse:
    """Create a new workspace chat session or resume an existing one."""
    if req.session_id:
        existing = db.query(WorkspaceSession).filter(WorkspaceSession.session_id == req.session_id).first()
        if existing:
            existing.consent_granted = req.consent_granted
            existing.residency_indication = req.residency_indication
            db.commit()
            db.refresh(existing)
            return _serialize_session(db, existing)

    sid = req.session_id or f"sess_{uuid.uuid4().hex[:12]}"
    session = WorkspaceSession(
        session_id=sid,
        family_id=req.family_id,
        user_name=req.user_name,
        country_of_residence=req.country_of_residence,
        residency_indication=req.residency_indication,
        consent_granted=req.consent_granted,
        consent_version=req.consent_version,
        annual_query_limit=req.annual_query_limit or settings.default_annual_fema_query_allowance,
        queries_used=0,
    )
    db.add(session)
    db.add(
        AuditLog(
            session_id=sid,
            event_type="session_created",
            rule_version=RULE_VERSION,
            details_json=json.dumps({"consent_granted": req.consent_granted, "consent_version": req.consent_version}),
        )
    )
    db.commit()
    db.refresh(session)
    return _serialize_session(db, session)


@router.get("/sessions/{session_id}", response_model=SessionResponse)
def get_session(session_id: str, db: Session = Depends(get_db)) -> SessionResponse:
    """Fetch workspace session history, query allowance, and escalated FEMA cases."""
    session = _get_session_or_404(db, session_id)
    return _serialize_session(db, session)


@router.post("/chat", response_model=ChatResponse)
async def chat_endpoint(
    req: ChatRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ChatResponse:
    """Send a conversational turn to the NRI In-App FEMA Assistant."""
    session = _get_session_or_404(db, req.session_id)
    return await handle_chat_turn(db, settings, session, req)


@router.post("/fema/health-check", response_model=HealthCheckResult)
def fema_health_check_endpoint(req: HealthCheckRequest, db: Session = Depends(get_db)) -> HealthCheckResult:
    """Run structured Screen D2 FEMA health check triage."""
    result = run_fema_health_check(req)
    if req.session_id:
        db.add(
            AuditLog(
                session_id=req.session_id,
                event_type="fema_health_check",
                rule_version=result.rule_version,
                details_json=json.dumps({"preliminary_status": result.preliminary_status}),
            )
        )
        db.commit()
    return result


@router.post("/fema/repatriation-check", response_model=RepatriationResult)
def fema_repatriation_endpoint(
    req: RepatriationRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RepatriationResult:
    """Run structured Screens D4-D5 repatriation eligibility & checklist check."""
    result = run_repatriation_check(req, settings.indicative_inr_per_usd)
    if req.session_id:
        db.add(
            AuditLog(
                session_id=req.session_id,
                event_type="repatriation_check",
                rule_version=result.rule_version,
                details_json=json.dumps(
                    {
                        "source": req.source_of_funds,
                        "amount_inr": req.amount_inr,
                        "status": result.preliminary_status,
                    }
                ),
            )
        )
        db.commit()
    return result


@router.post("/fema/investment-precheck", response_model=InvestmentPrecheckResult)
def fema_investment_precheck_endpoint(req: InvestmentPrecheckRequest, db: Session = Depends(get_db)) -> InvestmentPrecheckResult:
    """Run structured Screen D8 investment regulatory pre-check (non-advisory)."""
    result = run_investment_precheck(req)
    if req.session_id:
        db.add(
            AuditLog(
                session_id=req.session_id,
                event_type="investment_precheck",
                rule_version=result.rule_version,
                details_json=json.dumps({"asset_category": req.asset_category, "signal": result.eligibility_signal}),
            )
        )
        db.commit()
    return result


@router.post("/fema/escalate", response_model=EscalationResponse)
async def escalate_to_advocate(
    req: EscalationRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> EscalationResponse:
    """Create an auditable FEMA Advocate case (Screen D3) and optionally push to client workbench webhook."""
    session = _get_session_or_404(db, req.session_id)
    if not session.consent_granted:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Service data processing consent (Screen A4) is required before escalating a case.",
        )

    allowance = build_allowance_info(session)
    if req.consume_allowance and allowance.remaining <= 0:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=(
                f"All {allowance.annual_limit} included FEMA queries for this period have been used. "
                "Please approve an additional query pack or written opinion fee in your plan."
            ),
        )

    masked_summary, _ = mask_sensitive_identifiers(req.question_or_summary)
    case_num = 2481 + db.query(FemaCaseEscalation).count() + 1
    case_id = f"FEMA-{case_num}"
    assigned_owner = "A. Kumar (FEMA Advocate)"

    escalation = FemaCaseEscalation(
        case_id=case_id,
        session_id=session.session_id,
        service="FEMA",
        request_type=req.request_type,
        urgency=req.urgency,
        assigned_owner=assigned_owner,
        status="intake",
        summary=masked_summary,
        attachments_json=json.dumps(req.attachments),
        payload_json=json.dumps(req.payload, default=str),
    )
    db.add(escalation)

    if req.consume_allowance:
        session.queries_used += 1

    db.add(
        AuditLog(
            session_id=session.session_id,
            event_type="fema_advocate_escalation",
            rule_version=RULE_VERSION,
            details_json=json.dumps({"case_id": case_id, "urgency": req.urgency, "consumed_allowance": req.consume_allowance}),
        )
    )
    db.commit()
    db.refresh(session)

    webhook_sent = await dispatch_workbench_webhook(
        settings,
        {
            "event": "fema.case.created",
            "case_id": case_id,
            "family_id": session.family_id,
            "user_name": session.user_name,
            "request_type": req.request_type,
            "urgency": req.urgency,
            "assigned_owner": assigned_owner,
            "summary": masked_summary,
            "attachments": req.attachments,
            "rule_version": RULE_VERSION,
        },
    )

    updated_allowance = build_allowance_info(session)
    return EscalationResponse(
        case_id=case_id,
        session_id=session.session_id,
        assigned_owner=assigned_owner,
        status="intake",
        urgency=req.urgency,
        allowance=updated_allowance,
        webhook_dispatched=webhook_sent,
        message=(
            f"Case {case_id} created and routed to {assigned_owner}. "
            f"Remaining FEMA allowance: {updated_allowance.remaining} of {updated_allowance.annual_limit}."
        ),
    )
