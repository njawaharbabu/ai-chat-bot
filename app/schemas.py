"""Pydantic request and response schemas for the NRI India Desk assistant."""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


ResidencyIndication = Literal[
    "likely_non_resident",
    "likely_resident",
    "returning_nri",
    "uncertain_borderline",
]

ChecklistItemStatus = Literal["received", "needed", "we_prepare", "reviewing", "accepted"]


class ChecklistItem(BaseModel):
    """Single evidence or certification requirement in a FEMA workflow."""

    name: str
    status: ChecklistItemStatus = "needed"
    owner: str = "Client"
    note: str = ""


class AllowanceInfo(BaseModel):
    """Tracks annual FEMA query allowance (Slides 19, 21, 30)."""

    annual_limit: int
    used: int
    remaining: int
    note: str = "A full written legal opinion or CA certification may carry a separate approved fee."


class EscalationCTA(BaseModel):
    """Actionable human handoff metadata shown on consequential responses."""

    recommended: bool = True
    action_label: str = "Send to FEMA advocate"
    owner_role: str = "FEMA Advocate"
    owner_name: str = "A. Kumar"
    consumes_allowance: bool = False


class SessionCreateRequest(BaseModel):
    """Initialize or resume an NRI workspace chat session."""

    session_id: Optional[str] = Field(default=None, description="Optional existing session ID to resume")
    family_id: str = Field(default="FAM-DEMO-01", description="Family workspace ID from client app")
    user_name: str = Field(default="Rahul Menon", description="NRI primary account holder name")
    country_of_residence: str = Field(default="United Arab Emirates")
    residency_indication: ResidencyIndication = Field(default="likely_non_resident")
    consent_granted: bool = Field(
        default=True,
        description="A4 consent required before identity, financial, or property processing",
    )
    consent_version: str = Field(default="v1.0-2026-11-18")
    annual_query_limit: Optional[int] = Field(default=None, ge=1, le=100)


class MessageRecord(BaseModel):
    """Serialized chat turn stored in workspace history."""

    id: int
    role: Literal["user", "assistant", "system"]
    content: str
    intent: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class EscalationSummary(BaseModel):
    """Summary of an escalated FEMA case in the Professional Workbench."""

    case_id: str
    request_type: str
    urgency: Literal["standard", "urgent"]
    assigned_owner: str
    status: str
    summary: str
    created_at: datetime


class SessionResponse(BaseModel):
    """Current workspace session state."""

    session_id: str
    family_id: str
    user_name: str
    country_of_residence: str
    residency_indication: ResidencyIndication
    consent_granted: bool
    consent_version: str
    allowance: AllowanceInfo
    messages: List[MessageRecord] = Field(default_factory=list)
    escalations: List[EscalationSummary] = Field(default_factory=list)


class ChatRequest(BaseModel):
    """User message sent to the NRI In-App FEMA Assistant."""

    session_id: str
    message: str = Field(..., min_length=1, max_length=4000)
    input_mode: Literal["text", "voice"] = Field(default="text", description="How the user submitted this message")
    language: str = Field(default="en-IN", description="BCP-47 voice/UI language tag (e.g., en-IN, te-IN, ta-IN, hi-IN)")
    context: Dict[str, Any] = Field(
        default_factory=dict,
        description="Optional structured UI state (active screen ID like D1/D4, selected accounts, etc.)",
    )


class ChatResponse(BaseModel):
    """Structured assistant reply with compliance metadata and next steps."""

    session_id: str
    reply: str
    spoken_summary: str = ""
    input_mode: Literal["text", "voice"] = "text"
    language: str = "en-IN"
    intent: str
    rule_version: str
    effective_date: str
    preliminary_notice: str
    assumptions: List[str] = Field(default_factory=list)
    missing_info: List[str] = Field(default_factory=list)
    checklist: List[ChecklistItem] = Field(default_factory=list)
    quick_options: List[str] = Field(default_factory=list)
    progress_step: Optional[str] = None
    structured_card: Optional[Dict[str, Any]] = None
    guardrail_flags: List[str] = Field(default_factory=list)
    allowance: AllowanceInfo
    escalation: EscalationCTA


class HealthCheckRequest(BaseModel):
    """Structured input matching Screen D2 (FEMA health check)."""

    session_id: Optional[str] = None
    has_nre_nro_fcnr: bool = False
    has_resident_savings: bool = False
    has_india_investments: bool = False
    has_india_property: bool = False
    has_loans_gifts_inheritance: bool = False
    recent_status_change: str = Field(
        default="none",
        description="none | departed_india | returned_to_india | overseas_citizenship_change | other",
    )
    india_days_current_fy: Optional[int] = Field(default=None, ge=0, le=366)
    residency_indication: ResidencyIndication = "likely_non_resident"


class HealthCheckResult(BaseModel):
    """Preliminary FEMA health check findings requiring advocate confirmation."""

    preliminary_status: Literal["needs_attention", "review_recommended", "incomplete_info"]
    rule_version: str
    effective_date: str
    findings: List[str]
    assumptions: List[str]
    missing_info: List[str]
    recommended_actions: List[str]
    requires_advocate_review: bool = True
    disclaimer: str


class RepatriationRequest(BaseModel):
    """Structured input matching Screens D4-D5 (Plan a repatriation)."""

    session_id: Optional[str] = None
    source_of_funds: Literal[
        "sale_of_property",
        "nro_balances",
        "rental_income",
        "inheritance_or_gift",
        "nre_fcnr_principal_interest",
        "other",
    ]
    amount_inr: float = Field(..., gt=0)
    destination_country: str = Field(default="United Arab Emirates")
    purpose: str = Field(default="Own funds / overseas transfer")
    fy_already_repatriated_usd: float = Field(default=0.0, ge=0)
    residency_indication: ResidencyIndication = "likely_non_resident"


class RepatriationResult(BaseModel):
    """Preliminary repatriation eligibility & checklist (D5)."""

    preliminary_status: Literal["allowed", "allowed_with_conditions", "requires_advocate_review"]
    rule_version: str
    effective_date: str
    amount_inr: float
    indicative_amount_usd: float
    indicative_fx_rate: float
    fx_timestamp: str
    annual_limit_usd: Optional[float]
    remaining_limit_usd: Optional[float]
    reasons: List[str]
    assumptions: List[str]
    missing_info: List[str]
    checklist: List[ChecklistItem]
    custody_notice: str
    disclaimer: str


class InvestmentPrecheckRequest(BaseModel):
    """Structured input matching Screen D8 (Can I invest in this?)."""

    session_id: Optional[str] = None
    asset_category: Literal[
        "listed_shares_mutual_funds",
        "reit_invit_unlisted",
        "llp_property_gift_city",
        "agricultural_plantation_farmhouse",
    ]
    funding_route: Literal["nre_repatriable", "nro_non_repatriable", "foreign_remittance", "unknown"] = "unknown"
    country_of_residence: str = Field(default="United Arab Emirates")


class InvestmentPrecheckResult(BaseModel):
    """Regulatory pre-check result — strictly non-advisory (D8)."""

    preliminary_route: str
    eligibility_signal: Literal["eligible_with_conditions", "restricted_or_requires_rbi_approval", "requires_review"]
    rule_version: str
    effective_date: str
    regulatory_notes: List[str]
    assumptions: List[str]
    missing_info: List[str]
    disclaimer: str


class EscalationRequest(BaseModel):
    """Request to escalate a question or pack to a named FEMA Advocate / CA (D3)."""

    session_id: str
    request_type: Literal["ask_expert", "health_check", "repatriation_review", "investment_precheck"] = "ask_expert"
    question_or_summary: str = Field(..., min_length=5, max_length=4000)
    urgency: Literal["standard", "urgent"] = "standard"
    attachments: List[str] = Field(default_factory=list)
    consume_allowance: bool = Field(default=True)
    payload: Dict[str, Any] = Field(default_factory=dict)


class EscalationResponse(BaseModel):
    """Created Professional Workbench case confirmation."""

    case_id: str
    session_id: str
    assigned_owner: str
    status: str
    urgency: Literal["standard", "urgent"]
    allowance: AllowanceInfo
    webhook_dispatched: bool
    message: str
